"""Chat da base: busca fora do event loop e EDIT/PUBLISHED concorrentes (specs/004-rag-busca-hibrida).

US2 (FR-006) e US3 (FR-007, FR-008, FR-013, FR-016). Busca, embedding e geração são falsos, com tempos
conhecidos; nenhum banco ou Ollama é usado.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.api.v1.endpoints import rag_chat
from app.core.tenant_db import get_tenant_db
from app.main import app
from app.models.content_environment import ContentEnvironmentEnum
from app.models.rag_query import RagQuery

KB_ID = uuid4()
HEADERS = {"X-Client-Slug": "acme"}


class FakeTenantDb:
    """Sessão do request: só lê a base e grava `rag_queries`."""

    def __init__(self) -> None:
        self.engine = object()
        self.added: list[object] = []
        self.commits = 0
        self.eventos: list[str] = []  # ordem: liberação da conexão do request × sessões dos ambientes

    def execute(self, *args, **kwargs):  # noqa: ANN002, ANN003, ANN202, ARG002
        return self

    def scalar(self) -> SimpleNamespace:
        return SimpleNamespace(id=KB_ID, config={"similarity_threshold": 0.1}, deleted_at=None)

    def get_bind(self) -> object:
        return self.engine

    def add(self, obj: object) -> None:
        self.added.append(obj)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.eventos.append("request liberou a conexão")


def _chunk(cid: str, content: str, score: float) -> dict:
    return {
        "id": cid,
        "content": content,
        "article": None,
        "section": None,
        "score": score,
        "source": "LGPD",
        "fusion_score": 0.03,
        "origem": "ambas",
    }


@pytest.fixture
def tenant_db() -> FakeTenantDb:
    db = FakeTenantDb()
    app.dependency_overrides[get_tenant_db] = lambda: db
    yield db
    app.dependency_overrides.pop(get_tenant_db, None)


@pytest.fixture(autouse=True)
def _embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rag_chat, "request_embedding", lambda query: [1.0])
    monkeypatch.setattr(rag_chat, "normalize_embedding", lambda embedding: embedding)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_busca_lenta_nao_bloqueia_outras_requisicoes(monkeypatch: pytest.MonkeyPatch, tenant_db) -> None:  # noqa: ANN001
    """FR-006: a busca (bloqueante, 1 s) roda fora do event loop."""

    class SlowRetrieval:
        def __init__(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
            pass

        def candidates(self, *args, **kwargs) -> list:  # noqa: ANN002, ANN003, ARG002
            time.sleep(1.0)
            return []

        def finish(self, query, candidates, params) -> list[dict]:  # noqa: ANN001, ARG002
            return []

    monkeypatch.setattr(rag_chat, "RetrievalService", SlowRetrieval)
    monkeypatch.setattr(rag_chat, "generate_report_answer", lambda query, chunks: None)

    async with _client() as client:
        inicio = time.perf_counter()
        chat = asyncio.create_task(
            client.post(f"/api/v1/knowledge-bases/{KB_ID}/rag-chat", json={"query": "q"}, headers=HEADERS)
        )
        await asyncio.sleep(0.1)  # o chat já entrou na busca
        raiz = await client.get("/")
        tempo_raiz = time.perf_counter() - inicio  # desde o disparo do chat: inclui um eventual bloqueio do loop
        resposta = await chat

    assert raiz.status_code == 200
    assert tempo_raiz < 0.5
    assert resposta.status_code == 200


# --- US3: EDIT e PUBLISHED concorrentes (FR-007, FR-008, FR-013, FR-016) ---------------------------------


class FakeSession:
    """Sessão própria de cada ambiente (`Session(bind=engine do tenant)` no endpoint)."""

    created: list[FakeSession] = []

    eventos: list[str] | None = None

    def __init__(self, bind: object) -> None:
        self.bind = bind
        self.closed = False
        FakeSession.created.append(self)
        if FakeSession.eventos is not None:
            FakeSession.eventos.append("sessão de ambiente aberta")

    def close(self) -> None:
        self.closed = True


class FakeRetrieval:
    """Busca falsa: 1 s por ambiente, resultado configurável, registra a sessão usada."""

    results: dict[ContentEnvironmentEnum, list[dict]] = {}
    sessions: dict[ContentEnvironmentEnum, object] = {}
    sessao_fechada_no_finish: list[bool] = []

    def __init__(self, session: object) -> None:
        self.session = session

    def candidates(self, embedding, query, *, environment, knowledge_base_id, params) -> list[dict]:  # noqa: ANN001, ARG002
        time.sleep(1.0)
        FakeRetrieval.sessions[environment] = self.session
        return FakeRetrieval.results[environment]

    def finish(self, query, candidates, params) -> list[dict]:  # noqa: ANN001, ARG002
        # o reranker (LLM, até 60 s) roda aqui: a conexão do ambiente já deve ter voltado ao pool
        FakeRetrieval.sessao_fechada_no_finish.append(self.session.closed)
        return candidates


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch, tenant_db):  # noqa: ANN001, ANN201
    FakeSession.created = []
    FakeSession.eventos = tenant_db.eventos
    FakeRetrieval.sessions = {}
    FakeRetrieval.sessao_fechada_no_finish = []
    geracoes: list[list[str]] = []
    lock = threading.Lock()

    def gerar(query: str, chunks: list[dict]) -> str | None:
        if not chunks:
            return None  # como o generate_report_answer real: sem contexto, sem chamada ao modelo
        with lock:
            geracoes.append([c["content"] for c in chunks])
        time.sleep(1.0)
        return "resposta: " + " | ".join(c["content"] for c in chunks)

    monkeypatch.setattr(rag_chat, "Session", FakeSession)
    monkeypatch.setattr(rag_chat, "RetrievalService", FakeRetrieval)
    monkeypatch.setattr(rag_chat, "generate_report_answer", gerar)

    async def chamar(edit: list[dict], published: list[dict]) -> tuple[httpx.Response, float]:
        FakeRetrieval.results = {ContentEnvironmentEnum.EDIT: edit, ContentEnvironmentEnum.PUBLISHED: published}
        async with _client() as client:
            inicio = time.perf_counter()
            resposta = await client.post(
                f"/api/v1/knowledge-bases/{KB_ID}/rag-chat", json={"query": "pergunta"}, headers=HEADERS
            )
            return resposta, time.perf_counter() - inicio

    return SimpleNamespace(chamar=chamar, geracoes=geracoes, db=tenant_db)


EDIT = [_chunk("e1", "rascunho A", 0.8), _chunk("e2", "rascunho B", 0.4)]
PUBLICADO = [_chunk("p1", "publicado A", 0.7)]


@pytest.mark.asyncio
async def test_edit_e_published_rodam_em_paralelo(chat) -> None:  # noqa: ANN001
    """FR-007: busca (1 s) + geração (1 s) por ambiente → ~2 s no total, não ~4 s."""
    resposta, tempo = await chat.chamar(EDIT, PUBLICADO)

    assert resposta.status_code == 200
    assert tempo < 3.0
    assert len(chat.geracoes) == 2
    corpo = resposta.json()
    assert corpo["edited_answer"] == "resposta: rascunho A | rascunho B"
    assert corpo["published_answer"] == "resposta: publicado A"


@pytest.mark.asyncio
async def test_trechos_identicos_geram_uma_vez(chat) -> None:  # noqa: ANN001
    """FR-008: mesmo conteúdo na mesma ordem nos dois ambientes → uma geração, respostas iguais."""
    publicado_igual = [_chunk("p1", "rascunho A", 0.8), _chunk("p2", "rascunho B", 0.4)]

    resposta, _ = await chat.chamar(EDIT, publicado_igual)

    corpo = resposta.json()
    assert chat.geracoes == [["rascunho A", "rascunho B"]]
    assert corpo["published_answer"] == corpo["edited_answer"] == "resposta: rascunho A | rascunho B"
    assert [c["id"] for c in corpo["published"]] == ["p1", "p2"]  # os trechos de cada ambiente são mantidos


@pytest.mark.asyncio
async def test_mesmos_trechos_em_outra_ordem_geram_duas_vezes(chat) -> None:  # noqa: ANN001
    resposta, _ = await chat.chamar(EDIT, list(reversed(EDIT)))

    assert resposta.status_code == 200
    assert len(chat.geracoes) == 2


@pytest.mark.asyncio
async def test_sem_versao_publicada_mantem_o_comportamento(chat) -> None:  # noqa: ANN001
    resposta, _ = await chat.chamar(EDIT, [])

    corpo = resposta.json()
    assert corpo["published"] == []
    assert corpo["published_answer"] is None
    assert corpo["edited_answer"] == "resposta: rascunho A | rascunho B"


@pytest.mark.asyncio
async def test_rag_queries_gravado_com_os_mesmos_campos(chat) -> None:  # noqa: ANN001
    """FR-016: edited_score/published_score = maior similaridade (score), como antes."""
    resposta, _ = await chat.chamar(EDIT, PUBLICADO)

    assert resposta.status_code == 200
    assert chat.db.commits == 1
    (registro,) = chat.db.added
    assert isinstance(registro, RagQuery)
    assert registro.knowledge_base_id == KB_ID
    assert registro.question == "pergunta"
    assert registro.edited_score == 0.8
    assert registro.published_score == 0.7
    assert registro.edited_response == "resposta: rascunho A | rascunho B"
    assert registro.published_response == "resposta: publicado A"
    assert registro.latency_ms == resposta.json()["latency_ms"]


@pytest.mark.asyncio
async def test_cada_ambiente_usa_sessao_propria_do_engine_do_tenant(chat) -> None:  # noqa: ANN001
    """FR-013: sessões distintas por ambiente, ligadas ao engine do tenant da requisição, e fechadas."""
    await chat.chamar(EDIT, PUBLICADO)

    edit_session = FakeRetrieval.sessions[ContentEnvironmentEnum.EDIT]
    published_session = FakeRetrieval.sessions[ContentEnvironmentEnum.PUBLISHED]
    assert edit_session is not published_session
    assert {id(s) for s in FakeSession.created} == {id(edit_session), id(published_session)}
    assert all(s.bind is chat.db.engine and s.closed for s in FakeSession.created)


@pytest.mark.asyncio
async def test_falha_na_busca_do_edit_nao_trava_o_published(chat, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    """O PUBLISHED espera a busca do EDIT: se ela falhar, a requisição termina com erro, sem ficar presa."""
    original = FakeRetrieval.candidates

    def falha_no_edit(self, embedding, query, *, environment, knowledge_base_id, params):  # noqa: ANN001, ANN202
        if environment is ContentEnvironmentEnum.EDIT:
            raise RuntimeError("banco indisponível")
        return original(
            self, embedding, query, environment=environment, knowledge_base_id=knowledge_base_id, params=params
        )

    monkeypatch.setattr(FakeRetrieval, "candidates", falha_no_edit)

    with pytest.raises(RuntimeError, match="banco indisponível"):
        await asyncio.wait_for(chat.chamar(EDIT, PUBLICADO), timeout=5)
    assert chat.db.added == []


# --- Review (code-review, ciclo 1) ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_request_libera_a_conexao_antes_das_sessoes_dos_ambientes(chat) -> None:  # noqa: ANN001
    """Sem liberar, cada chat segurava 3 conexões e ~5 chats simultâneos esgotavam o pool do tenant."""
    await chat.chamar(EDIT, PUBLICADO)

    assert chat.db.eventos[0] == "request liberou a conexão"
    assert chat.db.eventos[1:] == ["sessão de ambiente aberta"] * 2


@pytest.mark.asyncio
async def test_reranker_roda_com_a_sessao_do_ambiente_fechada(chat) -> None:  # noqa: ANN001
    await chat.chamar(EDIT, PUBLICADO)

    assert FakeRetrieval.sessao_fechada_no_finish == [True, True]


@pytest.mark.asyncio
async def test_mesmo_conteudo_com_artigo_diferente_gera_duas_vezes(chat) -> None:  # noqa: ANN001
    """O prompt usa `[artigo ou seção] conteúdo`: artigo diferente = prompt diferente = gera de novo."""
    publicado = [dict(c, article="Art. 7") for c in EDIT]

    resposta, _ = await chat.chamar(EDIT, publicado)

    assert resposta.status_code == 200
    assert len(chat.geracoes) == 2
