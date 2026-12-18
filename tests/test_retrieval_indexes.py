"""As consultas da busca híbrida podem ser servidas pelos índices (specs/004-rag-busca-hibrida, FR-002).

Com poucos itens o planner escolhe (com razão) varredura sequencial; aqui os caminhos sem índice são desligados
só no teste para provar que a *forma* das consultas é indexável (HNSW para a ordem por distância, GIN/índice de
documento para o filtro). O plano real com ~10 mil itens é medido e gravado pelo `medir-busca` (T029).
"""

from __future__ import annotations

import math
import random

import pytest
from sqlalchemy import text
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.sql.expression import ClauseElement, Executable

from app.models.content_environment import ContentEnvironmentEnum
from app.models.legal_chunk import LegalChunk
from app.services.retrieval_service import RetrievalService, forced_hnsw, lexical_statement, vector_statement
from tests.test_retrieval_db import _document, _knowledge_base

pytestmark = pytest.mark.db


class Explain(Executable, ClauseElement):
    inherit_cache = False

    def __init__(self, statement: ClauseElement) -> None:
        self.statement = statement


@compiles(Explain)
def _explain(element: Explain, compiler, **kw) -> str:  # noqa: ANN001
    return "EXPLAIN " + compiler.process(element.statement, **kw)


def _random_vector(rnd: random.Random) -> list[float]:
    values = [rnd.gauss(0, 1) for _ in range(64)] + [0.0] * (1536 - 64)
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values]


@pytest.fixture
def corpus(db_session: Session):  # noqa: ANN201
    """Base alvo com 30 itens dentro de um tenant com 120 (a base é uma fração pequena do total)."""
    rnd = random.Random(4)
    alvo = _knowledge_base(db_session, "kb-alvo")
    outra = _knowledge_base(db_session, "kb-outra")
    for kb, n in ((alvo, 30), (outra, 90)):
        document_id = _document(db_session, kb, ContentEnvironmentEnum.PUBLISHED)
        db_session.add_all(
            LegalChunk(document_id=document_id, content=f"consentimento item {i}", embedding=_random_vector(rnd))
            for i in range(n)
        )
    db_session.flush()
    db_session.execute(text("ANALYZE legal_chunks"))
    return alvo, _document(db_session, alvo, ContentEnvironmentEnum.PUBLISHED), _random_vector(rnd)


def _plan(db: Session, statement: ClauseElement) -> str:
    return "\n".join(db.execute(Explain(statement)).scalars())


def test_ordem_por_distancia_e_servida_pelo_hnsw(db_session: Session, corpus) -> None:  # noqa: ANN001
    _, document_id, query = corpus
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(text("SET LOCAL enable_sort = off"))  # só o HNSW entrega a ordem por distância

    plan = _plan(db_session, vector_statement(query, [document_id], 25))

    assert "idx_legal_embedding" in plan
    assert "Seq Scan on legal_chunks" not in plan


def test_filtro_lexico_e_por_documento_usam_indice(db_session: Session, corpus) -> None:  # noqa: ANN001
    _, document_id, query = corpus
    db_session.execute(text("SET LOCAL enable_seqscan = off"))

    plan = _plan(db_session, lexical_statement("'consent'", query, [document_id], 25))

    assert "idx_legal_tsv" in plan or "idx_legal_chunks_document_id" in plan
    assert "Seq Scan on legal_chunks" not in plan


def test_iterative_scan_completa_os_candidatos_da_base(db_session: Session, corpus) -> None:  # noqa: ANN001
    """Sem iterative scan, o HNSW devolveria `ef_search` vizinhos do tenant antes do filtro (research D2)."""
    kb, document_id, query = corpus
    db_session.execute(text("SET LOCAL enable_seqscan = off"))
    db_session.execute(text("SET LOCAL enable_sort = off"))
    db_session.execute(text("SET LOCAL hnsw.ef_search = 10"))
    # O padrão mudou no pgvector 1.0 (off → strict_order): o controle desliga explicitamente.
    db_session.execute(text("SET LOCAL hnsw.iterative_scan = off"))

    sem_iterative = db_session.execute(vector_statement(query, [document_id], 25)).all()
    service = RetrievalService(db_session)
    candidatos = service._vector_candidates(query, service._document_ids(ContentEnvironmentEnum.PUBLISHED, kb), 25)

    assert len(sem_iterative) < 25  # controle: o problema existe neste corpus
    assert len(candidatos) == 25
    assert [c.similarity for c in candidatos] == sorted((c.similarity for c in candidatos), reverse=True)


# --- HNSW forçado na parte vetorial (decisão do usuário após o EXPLAIN em escala, T030) -----------------


def _planner(db: Session) -> tuple[str, str]:
    return tuple(db.execute(text("SELECT current_setting('enable_seqscan'), current_setting('enable_sort')")).one())


def test_parte_vetorial_usa_hnsw_mesmo_quando_o_planner_preferiria_varredura(db_session: Session, corpus) -> None:  # noqa: ANN001
    """Com 10 mil itens o planner escolheu Seq Scan + Sort (40 ms) em vez do HNSW (6 ms); o serviço força o
    índice só na consulta vetorial. Aqui o planner fica no padrão: quem desliga a varredura é o serviço."""
    _, document_id, query = corpus
    # controle: sem o ajuste o planner não usa o HNSW (varre a tabela ou o índice de documento e ordena)
    assert "idx_legal_embedding" not in _plan(db_session, vector_statement(query, [document_id], 25))

    with forced_hnsw(db_session):
        plan = _plan(db_session, vector_statement(query, [document_id], 25))

    assert "idx_legal_embedding" in plan
    assert "Seq Scan on legal_chunks" not in plan


def test_ajuste_do_planner_nao_vaza_para_a_parte_lexica(db_session: Session, corpus) -> None:  # noqa: ANN001
    """A léxica casa com boa parte da base e fica mais rápida com varredura: o planner volta ao que era."""
    kb, _, query = corpus
    antes = _planner(db_session)
    planner_na_lexica: list[tuple[str, str]] = []
    service = RetrievalService(db_session)
    original = service._lexical_candidates

    def lexica(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        planner_na_lexica.append(_planner(db_session))
        return original(*args, **kwargs)

    service._lexical_candidates = lexica  # type: ignore[method-assign]
    service.retrieve(
        query, "consentimento do item 7", environment=ContentEnvironmentEnum.PUBLISHED, knowledge_base_id=kb
    )

    assert antes == ("on", "on")
    assert planner_na_lexica == [antes]
    assert _planner(db_session) == antes


def test_forced_hnsw_restaura_o_valor_anterior(db_session: Session) -> None:
    db_session.execute(text("SET LOCAL enable_sort = off"))

    with forced_hnsw(db_session):
        assert _planner(db_session) == ("off", "off")

    assert _planner(db_session) == ("on", "off")


def test_servico_forca_o_hnsw_so_na_consulta_vetorial(
    db_session: Session,
    corpus,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    from contextlib import contextmanager

    from sqlalchemy import event

    from app.services import retrieval_service

    kb, _, query = corpus
    dentro = {"ativo": False}
    consultas: list[tuple[bool, str]] = []

    @contextmanager
    def espiao(session: Session):  # noqa: ANN202
        dentro["ativo"] = True
        with forced_hnsw(session):
            yield
        dentro["ativo"] = False

    def registra(conn, cursor, statement, parameters, context, executemany) -> None:  # noqa: ANN001, ARG001
        # só as duas consultas de candidatos (a contagem de frequência dos lexemas também lê legal_chunks)
        if "ts_rank_cd" in statement:
            consultas.append((dentro["ativo"], "lexica"))
        elif "<=>" in statement:
            consultas.append((dentro["ativo"], "vetorial"))

    monkeypatch.setattr(retrieval_service, "forced_hnsw", espiao)
    monkeypatch.setattr(retrieval_service, "HNSW_MIN_ITEMS", 30)  # a base do corpus tem 30 itens
    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", registra)
    try:
        RetrievalService(db_session).retrieve(
            query, "consentimento do item 7", environment=ContentEnvironmentEnum.PUBLISHED, knowledge_base_id=kb
        )
    finally:
        event.remove(engine, "before_cursor_execute", registra)

    assert sorted(consultas, key=lambda c: c[1]) == [(False, "lexica"), (True, "vetorial")]


def test_base_pequena_usa_o_plano_do_banco_e_busca_exata(
    db_session: Session,
    corpus,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    """Abaixo de HNSW_MIN_ITEMS o HNSW (aproximado) não é forçado: o resultado é o da busca exata."""
    from app.services import retrieval_service

    kb, document_id, query = corpus
    chamadas: list[int] = []
    original = retrieval_service.forced_hnsw

    def espiao(session: Session):  # noqa: ANN202
        chamadas.append(1)
        return original(session)

    monkeypatch.setattr(retrieval_service, "forced_hnsw", espiao)
    monkeypatch.setattr(retrieval_service, "HNSW_MIN_ITEMS", 31)  # a base do corpus tem 30 itens
    service = RetrievalService(db_session)
    candidatos = service._vector_candidates(query, [document_id], 10)
    exatos = db_session.execute(
        text(
            "SELECT id FROM legal_chunks WHERE document_id = :d ORDER BY embedding <=> CAST(:q AS vector), id LIMIT 10"
        ),
        {"d": document_id, "q": str(query)},
    ).scalars()

    assert chamadas == []
    assert [c.id for c in candidatos] == [str(i) for i in exatos]


def test_base_pequena_em_proporcao_ao_tenant_nao_forca_o_hnsw(
    db_session: Session,
    corpus,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    """O iterative scan para em hnsw.max_scan_tuples (20 mil) do tenant inteiro: uma base que é fração pequena
    do tenant receberia poucos candidatos. Abaixo de HNSW_MIN_TENANT_FRACTION vale a busca exata (review)."""
    from app.services import retrieval_service

    _, document_id, query = corpus  # base com 30 de 120 itens do tenant (25%)
    chamadas: list[int] = []
    original = retrieval_service.forced_hnsw

    def espiao(session: Session):  # noqa: ANN202
        chamadas.append(1)
        return original(session)

    monkeypatch.setattr(retrieval_service, "forced_hnsw", espiao)
    monkeypatch.setattr(retrieval_service, "HNSW_MIN_ITEMS", 30)
    service = RetrievalService(db_session)

    monkeypatch.setattr(retrieval_service, "HNSW_MIN_TENANT_FRACTION", 0.3)
    service._vector_candidates(query, [document_id], 10)
    assert chamadas == []  # 25% < 30%: não força

    monkeypatch.setattr(retrieval_service, "HNSW_MIN_TENANT_FRACTION", 0.2)
    service._vector_candidates(query, [document_id], 10)
    assert chamadas == [1]  # 25% ≥ 20%: força
