"""Streaming do chat por SSE (specs/005-rag-modelo-llm, FR-007, FR-009 e FR-010).

Busca, embedding e Ollama são falsos; nenhum banco é usado.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.api.v1.endpoints import rag_chat
from app.core.tenant_db import get_tenant_db
from app.main import app
from app.models.content_environment import ContentEnvironmentEnum
from app.services import answer_generation
from app.services.document_processing import ContextLimitExceeded, OllamaModelError
from app.services.lgpd_retrieval import AnswerTruncated, PromptTruncated

KB_ID = uuid4()
URL = f"/api/v1/knowledge-bases/{KB_ID}/rag-chat/stream"


def _chunk(cid: str, content: str, score: float = 0.5) -> dict:
    return {"id": cid, "content": content, "article": None, "section": None, "score": score, "source": "LGPD",
            "fusion_score": 0.03, "origem": "ambas"}  # fmt: skip


class _TenantDb:
    existe = True
    rerank = False

    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202, ARG002
        return self

    def scalar(self):  # noqa: ANN202
        return (
            SimpleNamespace(id=KB_ID, config={"similarity_threshold": 0.1, "rerank_enabled": self.rerank})
            if self.existe
            else None
        )

    def get_bind(self) -> object:
        return "engine-do-tenant"

    def rollback(self) -> None: ...


@pytest.fixture
def stream(monkeypatch: pytest.MonkeyPatch):
    estado = SimpleNamespace(
        gravados=[], geracoes=[], ordem=[], fechadas=0, resultados={}, gerar=None, tenant=_TenantDb(), sessoes=[]
    )

    class _Session:
        def __init__(self, bind: object) -> None:
            estado.sessoes.append(bind)

        def add(self, obj: object) -> None:
            estado.gravados.append(obj)

        def commit(self) -> None: ...

        def close(self) -> None: ...

        def __enter__(self):  # noqa: ANN204
            return self

        def __exit__(self, *exc) -> None: ...  # noqa: ANN002

    class _Retrieval:
        def __init__(self, session: object) -> None: ...

        def candidates(self, *args, environment, **kwargs):  # noqa: ANN002, ANN003, ANN202, ARG002
            estado.ordem.append(environment.name)
            resultado = estado.resultados[environment]
            if isinstance(resultado, Exception):
                raise resultado
            return resultado

        def finish(self, query, found, params):  # noqa: ANN001, ANN202, ARG002
            return found

    async def gerar_padrao(query, chunks):  # noqa: ANN001, ANN202, ARG001
        estado.geracoes.append([c["content"] for c in chunks])
        estado.ordem.append("gerar")
        for chunk in chunks:
            yield f"<{chunk['content']}>"

    estado.gerar = gerar_padrao
    monkeypatch.setattr(rag_chat, "Session", _Session)
    monkeypatch.setattr(rag_chat, "RetrievalService", _Retrieval)
    monkeypatch.setattr(rag_chat, "request_embedding", lambda query: [1.0])
    monkeypatch.setattr(rag_chat, "normalize_embedding", lambda embedding: embedding)
    monkeypatch.setattr(rag_chat, "stream_report_answer", lambda query, chunks: estado.gerar(query, chunks))
    app.dependency_overrides[get_tenant_db] = lambda: estado.tenant

    async def chamar(edit, published) -> tuple[httpx.Response, list[tuple[str, dict]]]:  # noqa: ANN001
        estado.resultados = {ContentEnvironmentEnum.EDIT: edit, ContentEnvironmentEnum.PUBLISHED: published}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resposta = await client.post(URL, json={"query": "pergunta"}, headers={"X-Client-Slug": "acme"})
        return resposta, _eventos(resposta.text)

    estado.chamar = chamar
    yield estado
    app.dependency_overrides.pop(get_tenant_db, None)


def _eventos(texto: str) -> list[tuple[str, dict]]:
    eventos = []
    for bloco in texto.strip().split("\n\n"):
        linhas = dict(linha.split(": ", 1) for linha in bloco.splitlines() if ": " in linha)
        if "event" in linhas:
            eventos.append((linhas["event"], json.loads(linhas["data"])))
    return eventos


EDIT = [_chunk("e1", "A", 0.8), _chunk("e2", "B", 0.4)]
PUBLICADO = [_chunk("p1", "C", 0.7)]


@pytest.mark.asyncio
async def test_trechos_depois_rascunho_depois_publicada_e_fim(stream) -> None:  # noqa: ANN001
    resposta, eventos = await stream.chamar(EDIT, PUBLICADO)

    assert resposta.status_code == 200
    assert resposta.headers["content-type"].startswith("text/event-stream")
    assert [nome for nome, _ in eventos] == ["trechos", "texto", "texto", "texto", "fim"]
    assert [c["id"] for c in eventos[0][1]["edited"]] == ["e1", "e2"]
    assert [c["id"] for c in eventos[0][1]["published"]] == ["p1"]
    assert [(d["versao"], d["texto"]) for nome, d in eventos if nome == "texto"] == [
        ("edited", "<A>"), ("edited", "<B>"), ("published", "<C>")
    ]  # fmt: skip
    fim = eventos[-1][1]
    assert (fim["edited_answer"], fim["published_answer"]) == ("<A><B>", "<C>")
    assert set(fim) == set(rag_chat.RagChatResponse.model_fields)


@pytest.mark.asyncio
async def test_consulta_completa_registrada_uma_vez(stream) -> None:  # noqa: ANN001
    _, eventos = await stream.chamar(EDIT, PUBLICADO)

    (registro,) = stream.gravados
    assert (registro.question, registro.edited_response, registro.published_response) == ("pergunta", "<A><B>", "<C>")
    assert (registro.edited_score, registro.published_score) == (0.8, 0.7)
    assert registro.latency_ms == eventos[-1][1]["latency_ms"]
    assert registro.model_name == rag_chat.chat_generation().model
    assert set(stream.sessoes) == {"engine-do-tenant"}


@pytest.mark.asyncio
async def test_trechos_iguais_geram_uma_vez_para_ambas(stream) -> None:  # noqa: ANN001
    _, eventos = await stream.chamar(EDIT, [_chunk("p1", "A"), _chunk("p2", "B")])

    assert stream.geracoes == [["A", "B"]]
    assert {d["versao"] for nome, d in eventos if nome == "texto"} == {"ambas"}
    assert eventos[-1][1]["edited_answer"] == eventos[-1][1]["published_answer"] == "<A><B>"


@pytest.mark.asyncio
async def test_com_reranking_a_busca_da_publicada_espera_o_rascunho(stream) -> None:  # noqa: ANN001
    """O reranker usa o Ollama: a busca da publicada antes do rascunho atrasaria o primeiro texto."""
    stream.tenant.rerank = True

    _, eventos = await stream.chamar(EDIT, PUBLICADO)

    assert stream.ordem == ["EDIT", "gerar", "PUBLISHED", "gerar"]
    assert [nome for nome, _ in eventos] == ["trechos", "texto", "texto", "trechos", "texto", "fim"]
    assert eventos[0][1]["published"] == [] and eventos[0][1]["published_pending"] is True
    assert [c["id"] for c in eventos[3][1]["published"]] == ["p1"]
    assert eventos[3][1]["published_pending"] is False
    assert (eventos[-1][1]["edited_answer"], eventos[-1][1]["published_answer"]) == ("<A><B>", "<C>")


@pytest.mark.asyncio
async def test_com_reranking_trechos_iguais_reaproveitam_a_resposta(stream) -> None:  # noqa: ANN001
    stream.tenant.rerank = True

    _, eventos = await stream.chamar(EDIT, [_chunk("p1", "A"), _chunk("p2", "B")])

    assert stream.geracoes == [["A", "B"]]
    assert eventos[-2] == ("texto", {"versao": "published", "texto": "<A><B>"})
    assert eventos[-1][1]["published_answer"] == "<A><B>"


@pytest.mark.asyncio
async def test_separador_de_linha_unicode_nao_vai_cru_no_evento(stream) -> None:  # noqa: ANN001
    resposta, eventos = await stream.chamar([_chunk("e1", "a\u2028b\u0085c")], [])

    assert "\u2028" not in resposta.text and "\u0085" not in resposta.text
    assert eventos[0][1]["edited"][0]["content"] == "a\u2028b\u0085c"


@pytest.mark.asyncio
async def test_sem_publicada(stream) -> None:  # noqa: ANN001
    _, eventos = await stream.chamar(EDIT, [])

    assert eventos[-1][0] == "fim"
    assert eventos[-1][1]["published_answer"] is None and eventos[-1][1]["published"] == []


@pytest.mark.asyncio
async def test_falha_na_publicada_vira_erro_e_nada_e_registrado(stream, caplog) -> None:  # noqa: ANN001
    original = stream.gerar

    async def falha_na_segunda(query, chunks):  # noqa: ANN001, ANN202
        if chunks[0]["content"] == "C":
            yield "parcial"
            raise RuntimeError("detalhe interno com pergunta")
        async for texto in original(query, chunks):
            yield texto

    stream.gerar = falha_na_segunda
    _, eventos = await stream.chamar(EDIT, PUBLICADO)

    assert [nome for nome, _ in eventos] == ["trechos", "texto", "texto", "texto", "erro"]
    assert "detalhe interno" not in eventos[-1][1]["mensagem"]
    assert "detalhe interno" not in caplog.text
    assert stream.gravados == []


@pytest.mark.asyncio
async def test_erro_de_modelo_ausente_chega_com_o_nome(stream) -> None:  # noqa: ANN001
    async def sem_modelo(query, chunks):  # noqa: ANN001, ANN202, ARG001
        raise OllamaModelError("o modelo 'x' não está instalado")
        yield ""

    stream.gerar = sem_modelo
    _, eventos = await stream.chamar(EDIT, PUBLICADO)

    assert eventos[-1] == ("erro", {"mensagem": "o modelo 'x' não está instalado"})


@pytest.mark.asyncio
async def test_falha_na_busca_vira_erro(stream) -> None:  # noqa: ANN001
    _, eventos = await stream.chamar(RuntimeError("banco"), PUBLICADO)

    assert [nome for nome, _ in eventos] == ["erro"]
    assert stream.gravados == []


@pytest.mark.asyncio
async def test_base_inexistente_responde_404(stream) -> None:  # noqa: ANN001
    stream.tenant.existe = False

    resposta, _ = await stream.chamar(EDIT, [])

    assert resposta.status_code == 404
    assert resposta.json()["detail"] == "Knowledge base not found"


@pytest.mark.asyncio
async def test_desconexao_cancela_a_geracao_e_nao_registra(stream) -> None:  # noqa: ANN001
    """Servidor ASGI avisa `http.disconnect` depois do primeiro texto: o gerador do modelo é fechado."""
    stream.resultados = {ContentEnvironmentEnum.EDIT: EDIT, ContentEnvironmentEnum.PUBLISHED: PUBLICADO}
    primeiro_texto, fechado = asyncio.Event(), asyncio.Event()

    async def sem_fim(query, chunks):  # noqa: ANN001, ANN202, ARG001
        try:
            yield "começo"
            await asyncio.sleep(60)
            yield "nunca"
        finally:
            fechado.set()

    stream.gerar = sem_fim
    corpo = json.dumps({"query": "pergunta"}).encode()
    mensagens = [{"type": "http.request", "body": corpo, "more_body": False}]

    async def receive() -> dict:
        if mensagens:
            return mensagens.pop()
        await primeiro_texto.wait()
        return {"type": "http.disconnect"}

    async def send(mensagem: dict) -> None:
        if "event: texto" in mensagem.get("body", b"").decode():
            primeiro_texto.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
        "scheme": "http", "path": URL, "raw_path": URL.encode(), "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"application/json"), (b"x-client-slug", b"acme"), (b"host", b"test")],
        "client": ("127.0.0.1", 1), "server": ("test", 80),
    }  # fmt: skip

    await asyncio.wait_for(app(scope, receive, send), timeout=5)

    await asyncio.wait_for(fechado.wait(), timeout=1)
    assert stream.gravados == []


# --- leitura do streaming do Ollama ----------------------------------------------------------------------


def _ollama(monkeypatch: pytest.MonkeyPatch, resposta: httpx.Response) -> list[dict]:
    enviados: list[dict] = []

    def responder(request: httpx.Request) -> httpx.Response:
        enviados.append(json.loads(request.content))
        return resposta

    monkeypatch.setattr(
        answer_generation,
        "_async_client",
        lambda: httpx.AsyncClient(base_url="http://ollama", transport=httpx.MockTransport(responder)),
    )
    return enviados


def _linhas(*linhas: dict) -> httpx.Response:
    return httpx.Response(200, text="".join(json.dumps(linha) + "\n" for linha in linhas))


async def _coletar(chunks: list[dict]) -> list[str]:
    return [texto async for texto in answer_generation.stream_report_answer("q", chunks)]


@pytest.mark.asyncio
async def test_stream_do_ollama_entrega_pedacos_sem_raciocinio(monkeypatch: pytest.MonkeyPatch) -> None:
    enviados = _ollama(
        monkeypatch,
        _linhas({"response": " \n"}, {"thinking": "x", "response": ""}, {"response": " Olá"}, {"response": " mundo"},
                {"response": "", "done": True}),
    )  # fmt: skip

    assert await _coletar([{"content": "t"}]) == ["Olá", " mundo"]
    assert enviados[0]["stream"] is True and enviados[0]["think"] is False
    assert enviados[0]["options"]["num_ctx"] == 8192
    assert enviados[0]["truncate"] is False  # o que não cabe é recusado, nunca cortado em silêncio


@pytest.mark.asyncio
async def test_stream_do_ollama_com_separador_unicode_no_texto(monkeypatch: pytest.MonkeyPatch) -> None:
    linhas = [{"response": "x\u0085y\u2028z"}, {"response": "", "done": True}]
    corpo = "".join(json.dumps(linha, ensure_ascii=False) + "\n" for linha in linhas)
    _ollama(monkeypatch, httpx.Response(200, content=corpo.encode()))

    assert await _coletar([{"content": "t"}]) == ["x\u0085y\u2028z"]


@pytest.mark.asyncio
async def test_stream_do_ollama_sem_contexto_nao_chama_o_modelo(monkeypatch: pytest.MonkeyPatch) -> None:
    enviados = _ollama(monkeypatch, _linhas({"done": True}))

    assert await _coletar([{"content": None}]) == []
    assert enviados == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("resposta", "erro"),
    [
        (httpx.Response(404, json={"error": "model 'm' not found"}), OllamaModelError),
        (httpx.Response(500, json={"error": "falhou"}), RuntimeError),
        (_linhas({"response": "a"}, {"error": "caiu"}), RuntimeError),
        (_linhas({"response": "a"}), RuntimeError),  # terminou sem `done`
        (
            httpx.Response(
                400, json={"error": "request (9000 tokens) exceeds the available context size (8192 tokens)"}
            ),
            ContextLimitExceeded,
        ),
        (_linhas({"response": "a", "done": True, "done_reason": "length"}), AnswerTruncated),
        (_linhas({"response": "a", "done": True, "prompt_eval_count": 8000, "eval_count": 500}), PromptTruncated),
    ],
)
async def test_stream_do_ollama_com_falha(
    monkeypatch: pytest.MonkeyPatch, resposta: httpx.Response, erro: type[Exception]
) -> None:
    _ollama(monkeypatch, resposta)

    with pytest.raises(erro):
        await _coletar([{"content": "t"}])


@pytest.mark.asyncio
async def test_stream_do_ollama_para_no_tempo_maximo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Uma resposta em repetição manda texto sem parar, e o timeout de leitura nunca dispara."""
    monkeypatch.setattr(answer_generation, "MAX_SECONDS", -1)
    _ollama(monkeypatch, _linhas({"response": "a"}, {"response": "a"}, {"done": True}))

    with pytest.raises(TimeoutError):
        await _coletar([{"content": "t"}])


# --- falhas com mensagem (streaming e /rag-chat) ---------------------------------------------------------


@pytest.mark.asyncio
async def test_pergunta_que_nao_cabe_chega_com_a_mensagem_e_nao_e_registrada(stream) -> None:  # noqa: ANN001
    async def gerar(query, chunks):  # noqa: ANN001, ANN202, ARG001
        raise ContextLimitExceeded(9000, 8192)
        yield

    stream.gerar = gerar

    _, eventos = await stream.chamar(EDIT, [])

    assert eventos[-1][0] == "erro" and "9000 de 8192" in eventos[-1][1]["mensagem"]
    assert stream.gravados == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("falha", "status"),
    [
        (OllamaModelError("o modelo 'x' não está instalado"), 503),
        (ContextLimitExceeded(9000, 8192), 400),
        (PromptTruncated("o início do prompt foi descartado"), 400),
        (AnswerTruncated("a resposta ficou incompleta"), 400),
    ],
)
async def test_rag_chat_falha_com_a_mensagem(stream, monkeypatch, falha: Exception, status: int) -> None:  # noqa: ANN001
    def gerar(query, chunks):  # noqa: ANN001, ANN202, ARG001
        raise falha

    monkeypatch.setattr(rag_chat, "generate_report_answer", gerar)
    stream.resultados = {ContentEnvironmentEnum.EDIT: EDIT, ContentEnvironmentEnum.PUBLISHED: []}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resposta = await client.post(
            URL.removesuffix("/stream"), json={"query": "pergunta"}, headers={"X-Client-Slug": "acme"}
        )

    assert (resposta.status_code, resposta.json()) == (status, {"detail": str(falha)})
    assert stream.gravados == []
