"""Chat de consulta RAG de uma knowledge base.

Endpoint dedicado e independente de publicação: a base nunca precisa estar PUBLISHED para ser
testada aqui. A resposta do rascunho (EDIT) é sempre gerada; a versão publicada (PUBLISHED) só
entra na resposta quando já existir, para comparação lado a lado.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.generation import chat_generation
from app.core.tenant_db import get_tenant_db
from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.rag_query import RagQuery
from app.schemas.rag_chat import RagChatRequest, RagChatResponse, RetrievedChunk
from app.services.answer_generation import generate_report_answer, stream_report_answer
from app.services.document_processing import (
    ContextLimitExceeded,
    OllamaModelError,
    normalize_embedding,
    request_embedding,
)
from app.services.lgpd_retrieval import AnswerTruncated, PromptTruncated
from app.services.retrieval_service import RetrievalParams, RetrievalService, retrieval_params

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/knowledge-bases", tags=["rag-chat"])

# Falhas por a pergunta e os trechos não caberem no contexto do modelo. A mensagem só tem contagens.
_NAO_COUBE = (ContextLimitExceeded, PromptTruncated, AnswerTruncated)


def _prompt_fields(item: dict) -> tuple[str | None, str | None]:
    # Os campos que entram no prompt da geração (`[artigo ou seção] conteúdo`, generate_report_answer).
    return (item.get("article") or item.get("section"), item.get("content"))


def _same_content(a: list[dict], b: list[dict]) -> bool:
    """Mesmos trechos na mesma ordem, com os campos que entram no prompt: a geração seria idêntica."""
    return [_prompt_fields(item) for item in a] == [_prompt_fields(item) for item in b]


def _to_retrieved_chunks(items: list[dict]) -> list[RetrievedChunk]:
    return [
        RetrievedChunk(
            id=item["id"],
            content=item.get("content"),
            article=item.get("article"),
            section=item.get("section"),
            score=item["score"],
            source=item["source"],
            fusion_score=item.get("fusion_score"),
            origem=item.get("origem"),
        )
        for item in items
    ]


def _load_params(db: Session, knowledge_base_id: UUID) -> RetrievalParams:
    kb = db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == knowledge_base_id,
            KnowledgeBase.deleted_at.is_(None),
        )
    ).scalar()
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Knowledge base not found")

    params = retrieval_params(kb.config)
    # Encerra a transação de leitura: a conexão do request volta ao pool enquanto as sessões dos ambientes
    # trabalham (sem isso cada chat segurava 3 conexões). O registro em rag_queries abre outra no fim.
    db.rollback()
    return params


def _retriever(
    engine: Any, query: str, embedding: list[float], knowledge_base_id: UUID, params: RetrievalParams
) -> Callable[[ContentEnvironmentEnum], list[dict]]:
    def retrieve(environment: ContentEnvironmentEnum) -> list[dict]:
        # Uma sessão por ambiente (a Session não é thread-safe), no mesmo engine do tenant da requisição.
        session = Session(bind=engine)
        service = RetrievalService(session)
        try:
            found = service.candidates(
                embedding,
                query,
                environment=environment,
                knowledge_base_id=knowledge_base_id,
                params=params,
            )
        finally:
            session.close()
        # O reranker (LLM) roda com a sessão já fechada, sem segurar conexão do pool.
        return service.finish(query, found, params)

    return retrieve


def _finish_query(
    db: Session,
    *,
    knowledge_base_id: UUID,
    question: str,
    params: RetrievalParams,
    started_at: float,
    edited: tuple[list[dict], str | None],
    published: tuple[list[dict], str | None],
) -> RagChatResponse:
    """Registra a consulta completa em `rag_queries` e monta a resposta (mesma nos dois endpoints)."""
    (edited_results, edited_answer), (published_results, published_answer) = edited, published
    latency_ms = int((time.perf_counter() - started_at) * 1000)
    db.add(
        RagQuery(
            knowledge_base_id=knowledge_base_id,
            question=question,
            edited_response=edited_answer,
            edited_score=max((item["score"] for item in edited_results), default=None),
            published_response=published_answer,
            published_score=max((item["score"] for item in published_results), default=None),
            latency_ms=latency_ms,
            model_name=chat_generation().model,
        )
    )
    db.commit()

    return RagChatResponse(
        similarity_threshold=params.similarity_threshold,
        latency_ms=latency_ms,
        edited=_to_retrieved_chunks(edited_results),
        edited_answer=edited_answer,
        published=_to_retrieved_chunks(published_results),
        published_answer=published_answer,
    )


@router.post(
    "/{knowledge_base_id}/rag-chat",
    response_model=RagChatResponse,
    summary="Consultar RAG da knowledge base (chat)",
    description=(
        "Executa a pergunta contra o relatório de compliance em edição (EDIT) da knowledge base — "
        "não exige que a base esteja publicada. Se já houver uma versão publicada (PUBLISHED), a "
        "mesma pergunta também é respondida contra ela, para comparação lado a lado."
    ),
    response_description="Resposta do rascunho e, se existir, da versão publicada.",
    responses={
        400: {"description": "A pergunta e os trechos não cabem no contexto do modelo"},
        404: {"description": "Knowledge base not found"},
        503: {"description": "O modelo do chat ou de embeddings não está instalado no Ollama"},
    },
)
async def rag_chat_query(
    knowledge_base_id: UUID,
    payload: RagChatRequest,
    db: Session = Depends(get_tenant_db),
) -> RagChatResponse:
    try:
        return await _answer_query(knowledge_base_id, payload, db)
    except OllamaModelError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except _NAO_COUBE as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


async def _answer_query(knowledge_base_id: UUID, payload: RagChatRequest, db: Session) -> RagChatResponse:
    params = _load_params(db, knowledge_base_id)
    started_at = time.perf_counter()

    # As chamadas ao Ollama e ao banco abaixo são síncronas/bloqueantes; rodá-las em threadpool evita
    # travar o event loop para as demais requisições da API enquanto elas estão em andamento.
    embedding = await run_in_threadpool(request_embedding, payload.query)
    normalized_embedding = normalize_embedding(embedding)
    retrieve = _retriever(db.get_bind(), payload.query, normalized_embedding, knowledge_base_id, params)

    # EDIT e PUBLISHED em paralelo (specs/004-rag-busca-hibrida, FR-007/FR-008, research D6). O EDIT nunca
    # espera o PUBLISHED; o PUBLISHED espera só a *busca* do EDIT para saber se os trechos são os mesmos e,
    # nesse caso, reaproveita a resposta do EDIT em vez de gerar de novo.
    loop = asyncio.get_running_loop()
    edited_retrieved: asyncio.Future[list[dict]] = loop.create_future()
    edited_generated: asyncio.Future[str | None] = loop.create_future()
    for future in (edited_retrieved, edited_generated):
        # Uma falha do EDIT já sobe pelo gather; marca a exceção como lida se o PUBLISHED não chegar a esperá-la.
        future.add_done_callback(lambda f: f.cancelled() or f.exception())

    async def edited() -> tuple[list[dict], str | None]:
        try:
            results = await run_in_threadpool(retrieve, ContentEnvironmentEnum.EDIT)
        except BaseException as exc:
            edited_retrieved.set_exception(exc)
            raise
        edited_retrieved.set_result(results)
        try:
            answer = await run_in_threadpool(generate_report_answer, payload.query, results)
        except BaseException as exc:
            edited_generated.set_exception(exc)
            raise
        edited_generated.set_result(answer)
        return results, answer

    async def published() -> tuple[list[dict], str | None]:
        results = await run_in_threadpool(retrieve, ContentEnvironmentEnum.PUBLISHED)
        edited_results = await asyncio.shield(edited_retrieved)
        if _same_content(results, edited_results):
            return results, await asyncio.shield(edited_generated)
        return results, await run_in_threadpool(generate_report_answer, payload.query, results)

    edited_result, published_result = await asyncio.gather(edited(), published())

    return _finish_query(
        db,
        knowledge_base_id=knowledge_base_id,
        question=payload.query,
        params=params,
        started_at=started_at,
        edited=edited_result,
        published=published_result,
    )


def _sse(event: str, data: dict[str, Any]) -> str:
    # ASCII de propósito: U+2028 e outros separadores de linha no texto quebrariam o evento na tela.
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def _chat_events(
    engine: Any, knowledge_base_id: UUID, query: str, params: RetrievalParams, started_at: float
) -> AsyncIterator[str]:
    """Eventos do streaming (specs/005-rag-modelo-llm, contracts/rag-chat-stream.md).

    As gerações são em sequência, rascunho primeiro: o Ollama local atende uma por vez (FR-009). Se o cliente
    desconecta, o servidor cancela este gerador: a geração para e nada é registrado (FR-010).

    Com o reranking ligado, a busca da publicada também usa o modelo e disputaria a fila do Ollama com o
    rascunho; por isso ela só começa depois dele, e os trechos dela chegam num segundo evento."""
    try:
        embedding = normalize_embedding(await run_in_threadpool(request_embedding, query))
        retrieve = _retriever(engine, query, embedding, knowledge_base_id, params)
        published: list[dict] | None = None
        if params.rerank_enabled:
            edited = await run_in_threadpool(retrieve, ContentEnvironmentEnum.EDIT)
        else:
            edited, published = await asyncio.gather(
                run_in_threadpool(retrieve, ContentEnvironmentEnum.EDIT),
                run_in_threadpool(retrieve, ContentEnvironmentEnum.PUBLISHED),
            )

        def chunks_event() -> str:
            return _sse(
                "trechos",
                {
                    "edited": [chunk.model_dump() for chunk in _to_retrieved_chunks(edited)],
                    "published": [chunk.model_dump() for chunk in _to_retrieved_chunks(published or [])],
                    "published_pending": published is None,
                    "similarity_threshold": params.similarity_threshold,
                },
            )

        answers: dict[str, str | None] = {}

        async def generate(version: str, chunks: list[dict]) -> AsyncIterator[str]:
            parts: list[str] = []
            async with aclosing(stream_report_answer(query, chunks)) as texts:
                async for text in texts:
                    parts.append(text)
                    yield _sse("texto", {"versao": version, "texto": text})
            answers[version] = "".join(parts).strip() or None

        yield chunks_event()
        same = published is not None and _same_content(edited, published)
        async with aclosing(generate("ambas" if same else "edited", edited)) as events:
            async for event in events:
                yield event
        if same:
            answers["edited"] = answers["published"] = answers["ambas"]
        else:
            if published is None:
                published = await run_in_threadpool(retrieve, ContentEnvironmentEnum.PUBLISHED)
                yield chunks_event()
            if _same_content(edited, published):
                # Só com reranking: a igualdade apareceu depois da geração, e a resposta é reaproveitada.
                answers["published"] = answers["edited"]
                if answers["edited"]:
                    yield _sse("texto", {"versao": "published", "texto": answers["edited"]})
            else:
                async with aclosing(generate("published", published)) as events:
                    async for event in events:
                        yield event

        def record() -> RagChatResponse:
            # Sessão própria: a da requisição pode já estar fechada durante o streaming.
            with Session(bind=engine) as session:
                return _finish_query(
                    session,
                    knowledge_base_id=knowledge_base_id,
                    question=query,
                    params=params,
                    started_at=started_at,
                    edited=(edited, answers["edited"]),
                    published=(published, answers["published"]),
                )

        response = await run_in_threadpool(record)
        yield _sse("fim", response.model_dump(mode="json"))
    except OllamaModelError as exc:
        logger.warning("Streaming do chat falhou: modelo indisponível")
        yield _sse("erro", {"mensagem": str(exc)})
    except _NAO_COUBE as exc:
        logger.warning("Streaming do chat falhou: não coube no contexto do modelo")
        yield _sse("erro", {"mensagem": str(exc)})
    except Exception as exc:  # noqa: BLE001 - com o streaming aberto, a falha só pode ir num evento
        logger.warning("Streaming do chat falhou (%s)", type(exc).__name__)
        yield _sse("erro", {"mensagem": "Não foi possível concluir a resposta. Tente novamente."})


@router.post(
    "/{knowledge_base_id}/rag-chat/stream",
    response_class=StreamingResponse,
    summary="Consultar RAG da knowledge base em streaming (SSE)",
    description=(
        "Mesma consulta de `/rag-chat`, entregue por Server-Sent Events enquanto é gerada: `trechos` (uma vez; "
        "com `rerank_enabled`, de novo quando chegam os da versão publicada; até lá `published_pending` é `true`), "
        "`texto` (a cada pedaço, com `versao` = `edited`, `published` ou `ambas`, quando os trechos são iguais e "
        "há uma só geração) e, por último, `fim` (o mesmo objeto de `/rag-chat`) ou `erro` (`mensagem`). O "
        "rascunho é gerado antes da versão publicada. Se o cliente desconecta, a geração é cancelada. Só "
        "consultas que chegam a `fim` são registradas."
    ),
    responses={
        200: {"description": "Eventos SSE", "content": {"text/event-stream": {"schema": {"type": "string"}}}},
        404: {"description": "Knowledge base not found"},
    },
)
async def rag_chat_stream(
    knowledge_base_id: UUID,
    payload: RagChatRequest,
    db: Session = Depends(get_tenant_db),
) -> StreamingResponse:
    params = _load_params(db, knowledge_base_id)
    return StreamingResponse(
        _chat_events(db.get_bind(), knowledge_base_id, payload.query, params, time.perf_counter()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
