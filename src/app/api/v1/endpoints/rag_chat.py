"""Chat de consulta RAG de uma knowledge base.

Endpoint dedicado e independente de publicação: a base nunca precisa estar PUBLISHED para ser
testada aqui. A resposta do rascunho (EDIT) é sempre gerada; a versão publicada (PUBLISHED) só
entra na resposta quando já existir, para comparação lado a lado.
"""

from __future__ import annotations

import asyncio
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.tenant_db import get_tenant_db
from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.rag_query import RagQuery
from app.schemas.rag_chat import RagChatRequest, RagChatResponse, RetrievedChunk
from app.services.answer_generation import generate_report_answer
from app.services.document_processing import normalize_embedding, request_embedding
from app.services.retrieval_service import RetrievalService, retrieval_params

router = APIRouter(prefix="/knowledge-bases", tags=["rag-chat"])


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
    responses={404: {"description": "Knowledge base not found"}},
)
async def rag_chat_query(
    knowledge_base_id: UUID,
    payload: RagChatRequest,
    db: Session = Depends(get_tenant_db),
) -> RagChatResponse:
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

    started_at = time.perf_counter()

    # As chamadas ao Ollama e ao banco abaixo são síncronas/bloqueantes; rodá-las em threadpool evita
    # travar o event loop para as demais requisições da API enquanto elas estão em andamento.
    embedding = await run_in_threadpool(request_embedding, payload.query)
    normalized_embedding = normalize_embedding(embedding)
    engine = db.get_bind()

    def retrieve(environment: ContentEnvironmentEnum) -> list[dict]:
        # Uma sessão por ambiente (a Session não é thread-safe), no mesmo engine do tenant da requisição.
        session = Session(bind=engine)
        service = RetrievalService(session)
        try:
            found = service.candidates(
                normalized_embedding,
                payload.query,
                environment=environment,
                knowledge_base_id=knowledge_base_id,
                params=params,
            )
        finally:
            session.close()
        # O reranker (LLM) roda com a sessão já fechada, sem segurar conexão do pool.
        return service.finish(payload.query, found, params)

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

    (edited_results, edited_answer), (published_results, published_answer) = await asyncio.gather(edited(), published())

    latency_ms = int((time.perf_counter() - started_at) * 1000)
    best_edited_score = max((item["score"] for item in edited_results), default=None)
    best_published_score = max((item["score"] for item in published_results), default=None)

    db.add(
        RagQuery(
            knowledge_base_id=knowledge_base_id,
            question=payload.query,
            edited_response=edited_answer,
            edited_score=best_edited_score,
            published_response=published_answer,
            published_score=best_published_score,
            latency_ms=latency_ms,
            model_name=settings.llm_model,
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
