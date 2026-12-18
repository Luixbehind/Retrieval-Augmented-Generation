"""Busca híbrida contra PostgreSQL + pgvector real.

specs/002-rag-cenario-avaliacao (US3: FR-008, SC-004): ranking, filtro EDIT/PUBLISHED e isolamento entre bases.
specs/004-rag-busca-hibrida (US1): léxico em português, fusão por posição, limiar consistente, campos de
fusão, isolamento por documento e por tenant.
"""

from __future__ import annotations

import math
from datetime import datetime
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.services import reranker
from app.services.retrieval_service import RetrievalParams, RetrievalService, retrieval_params

pytestmark = pytest.mark.db

DIMENSION = 1536
QUERY = "consentimento dados saúde"


def _vector(**weights: float) -> list[float]:
    """Vetor esparso de 1536 posições (ex.: _vector(e0=1.0, e1=1.0)), normalizado para norma 1."""
    vector = [0.0] * DIMENSION
    for key, value in weights.items():
        vector[int(key[1:])] = value
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector]


QUERY_VECTOR = _vector(e0=1.0)
FILLERS = [
    "Controle de acesso baseado em papel.",
    "Pagamento processado pelo gateway.",
    "Agendamento de consultas por vídeo.",
    "Registro profissional do médico no conselho.",
    "Exportação de relatórios em PDF.",
    "Política de cookies do portal.",
]


def _knowledge_base(db: Session, name: str) -> UUID:
    knowledge_base = KnowledgeBase(name=name)
    db.add(knowledge_base)
    db.flush()
    return knowledge_base.id


def _document(db: Session, knowledge_base_id: UUID, environment: ContentEnvironmentEnum) -> UUID:
    """Um documento ativo por base e ambiente (restrição uq_legal_documents_active_kb_report do produto)."""
    document = (
        db.query(LegalDocument)
        .filter_by(knowledge_base_id=knowledge_base_id, environment=environment, deleted_at=None)
        .one_or_none()
    )
    if document is None:
        document = LegalDocument(
            knowledge_base_id=knowledge_base_id,
            title=f"relatório {environment.value}",
            environment=environment,
            processing_status=LegalDocumentProcessingStatusEnum.COMPLETED,
        )
        db.add(document)
        db.flush()
    return document.id


def _chunk(
    db: Session,
    knowledge_base_id: UUID,
    content: str,
    vector: list[float],
    environment: ContentEnvironmentEnum = ContentEnvironmentEnum.PUBLISHED,
) -> str:
    chunk = LegalChunk(document_id=_document(db, knowledge_base_id, environment), content=content, embedding=vector)
    db.add(chunk)
    db.flush()
    return str(chunk.id)


def _retrieve(
    db: Session,
    knowledge_base_id: UUID | None,
    environment: ContentEnvironmentEnum = ContentEnvironmentEnum.PUBLISHED,
    *,
    query: str = QUERY,
    vector: list[float] = QUERY_VECTOR,
    params: RetrievalParams | None = None,
) -> list[dict]:
    return RetrievalService(db).retrieve(
        vector, query, environment=environment, knowledge_base_id=knowledge_base_id, params=params or RetrievalParams()
    )


def _search(db: Session, knowledge_base_id: UUID | None, environment: ContentEnvironmentEnum) -> list[str]:
    return [item["id"] for item in _retrieve(db, knowledge_base_id, environment)]


def test_ranking_hibrido_sobre_corpus_fixo(db_session: Session) -> None:
    kb = _knowledge_base(db_session, "kb-ranking")
    completo = _chunk(db_session, kb, "Consentimento específico para dados de saúde do paciente.", _vector(e0=1.0))
    parcial = _chunk(db_session, kb, "Consentimento para envio de marketing.", _vector(e0=1.0, e1=1.0))
    distante = _chunk(db_session, kb, "Prazo de retenção de prontuários.", _vector(e0=0.3, e2=1.0))
    ortogonal = _chunk(db_session, kb, "Dados de saúde e consentimento do titular.", _vector(e1=1.0))
    # Trechos sem os termos da consulta: dão ao BM25 um IDF significativo. Com só 4 trechos, termos presentes
    # em metade do corpus têm IDF ~0 e o trecho mais curto venceria (comportamento a rever na feature 4).
    for i, filler in enumerate(FILLERS, start=3):
        _chunk(db_session, kb, filler, _vector(**{f"e{i}": 1.0}))

    resultado = _retrieve(db_session, kb)
    ids = [item["id"] for item in resultado]

    # O melhor nas duas partes vem primeiro; o ortogonal (similaridade 0) fica porque a parte léxica o achou
    # (FR-004 da 004 — na busca antiga ele era descartado pelo limiar vetorial); os fillers (similaridade 0,
    # sem termo da pergunta) caem pelo limiar.
    assert ids[0] == completo
    assert set(ids) == {completo, parcial, distante, ortogonal}
    por_id = {item["id"]: item for item in resultado}
    assert por_id[ortogonal]["score"] == pytest.approx(0.0, abs=1e-6)
    assert por_id[completo]["origem"] == "ambas"


def test_filtro_de_ambiente_edit_published(db_session: Session) -> None:
    kb = _knowledge_base(db_session, "kb-ambiente")
    publicado = _chunk(db_session, kb, "Consentimento publicado.", QUERY_VECTOR, ContentEnvironmentEnum.PUBLISHED)
    rascunho = _chunk(db_session, kb, "Consentimento em edição.", QUERY_VECTOR, ContentEnvironmentEnum.EDIT)

    assert _search(db_session, kb, ContentEnvironmentEnum.PUBLISHED) == [publicado]
    assert _search(db_session, kb, ContentEnvironmentEnum.EDIT) == [rascunho]


def test_isolamento_entre_bases_de_conhecimento(db_session: Session) -> None:
    kb_a = _knowledge_base(db_session, "kb-cliente-a")
    kb_b = _knowledge_base(db_session, "kb-cliente-b")
    trecho_a = _chunk(db_session, kb_a, "Consentimento para dados de saúde, cliente A.", QUERY_VECTOR)
    trecho_b = _chunk(db_session, kb_b, "Consentimento para dados de saúde, cliente B.", QUERY_VECTOR)

    assert _search(db_session, kb_a, ContentEnvironmentEnum.PUBLISHED) == [trecho_a]
    assert _search(db_session, kb_b, ContentEnvironmentEnum.PUBLISHED) == [trecho_b]


# --- specs/004-rag-busca-hibrida, US1 -------------------------------------------------------------------


def _vazio(i: int) -> list[float]:
    """Vetor ortogonal à consulta (posição i ≥ 10), para itens que só a parte léxica pode achar."""
    return _vector(**{f"e{i}": 1.0})


def test_lexico_em_portugues_casa_flexoes(db_session: Session) -> None:
    """FR-001: stemming do português — "consentimentos"/"eliminar" acham "consentimento"/"eliminação"."""
    kb = _knowledge_base(db_session, "kb-flexoes")
    consentimento = _chunk(db_session, kb, "Registro do consentimento do titular.", _vazio(10))
    eliminacao = _chunk(db_session, kb, "Prazo para eliminação dos dados.", _vazio(11))
    _chunk(db_session, kb, "Pagamento processado pelo gateway.", _vazio(12))

    # Vetor da pergunta ortogonal a todos (similaridade 0): o que sobra veio da parte léxica.
    plural = _retrieve(db_session, kb, query="consentimentos", vector=_vazio(20))
    verbo = _retrieve(db_session, kb, query="como eliminar", vector=_vazio(20))

    assert [i["id"] for i in plural] == [consentimento]
    assert [i["id"] for i in verbo] == [eliminacao]


def test_limiar_so_descarta_candidato_apenas_vetorial(db_session: Session) -> None:
    """FR-004 e FR-009: o léxico isenta do limiar; o `score` (similaridade 0..1) vem em todos."""
    kb = _knowledge_base(db_session, "kb-limiar")
    so_vetor_baixo = _chunk(db_session, kb, "Agendamento de consultas por vídeo.", _vector(e0=0.05, e13=1.0))
    so_lexico = _chunk(db_session, kb, "Eliminação a pedido do titular.", _vazio(14))
    so_vetor_ok = _chunk(db_session, kb, "Agenda do médico.", _vector(e0=1.0, e15=0.5))

    # 2 candidatos por parte: a parte vetorial traz só so_vetor_ok e so_vetor_baixo.
    params = RetrievalParams(similarity_threshold=0.2, candidates_per_part=2)
    resultado = _retrieve(db_session, kb, query="eliminação", params=params)
    por_id = {i["id"]: i for i in resultado}

    assert so_vetor_baixo not in por_id
    assert por_id[so_lexico]["origem"] == "lexica"
    assert por_id[so_vetor_ok]["origem"] == "vetorial"
    for item in resultado:
        assert 0.0 <= item["score"] <= 1.0
        assert item["fusion_score"] > 0
        assert item["source"] == "LGPD"


def test_pergunta_so_com_stopwords_usa_a_parte_vetorial(db_session: Session) -> None:
    kb = _knowledge_base(db_session, "kb-stopwords")
    trecho = _chunk(db_session, kb, "Consentimento do titular.", QUERY_VECTOR)

    resultado = _retrieve(db_session, kb, query="o que é?")

    assert [(i["id"], i["origem"]) for i in resultado] == [(trecho, "vetorial")]


def test_pergunta_com_pontuacao_e_simbolos_nao_quebra_a_consulta(db_session: Session) -> None:
    kb = _knowledge_base(db_session, "kb-simbolos")
    trecho = _chunk(db_session, kb, "Art. 55-J da LGPD e o e-mail contato@exemplo.com.br.", _vazio(16))

    resultado = _retrieve(db_session, kb, query="art. 55-J & contato@exemplo.com.br | (!) 'x'", vector=_vazio(21))

    assert [i["id"] for i in resultado] == [trecho]


def test_base_sem_itens_devolve_lista_vazia(db_session: Session) -> None:
    kb = _knowledge_base(db_session, "kb-vazia")

    assert _retrieve(db_session, kb) == []


def test_no_maximo_dez_trechos(db_session: Session) -> None:
    """FR-005: top_k = 10 fixo, mesmo com a chave `top_k` da base."""
    kb = _knowledge_base(db_session, "kb-dez")
    for i in range(15):
        _chunk(db_session, kb, f"Consentimento item {i}.", _vector(e0=1.0, **{f"e{i + 30}": 0.1}))

    assert len(_retrieve(db_session, kb, params=retrieval_params({"top_k": 3}))) == 10


def test_pesos_obsoletos_nao_mudam_o_resultado(db_session: Session) -> None:
    """FR-010."""
    kb = _knowledge_base(db_session, "kb-pesos")
    _chunk(db_session, kb, "Consentimento do titular.", QUERY_VECTOR)
    _chunk(db_session, kb, "Dados de saúde.", _vector(e0=0.5, e1=1.0))
    _chunk(db_session, kb, "Pagamento.", _vector(e0=0.2, e2=1.0))

    padrao = _retrieve(db_session, kb, params=retrieval_params({}))
    com_pesos = _retrieve(
        db_session, kb, params=retrieval_params({"hybrid_weight_bm25": 1.0, "hybrid_weight_vector": 0.0})
    )

    assert com_pesos == padrao


def test_documento_removido_ou_nao_concluido_nao_aparece(db_session: Session) -> None:
    """FR-013: só documentos ativos e COMPLETED da base e do ambiente pedidos."""
    kb = _knowledge_base(db_session, "kb-documentos")
    valido = _chunk(db_session, kb, "Consentimento válido.", QUERY_VECTOR)
    # Um documento COMPLETED já removido e o documento ativo do EDIT ainda PENDING (um ativo por base e ambiente).
    for status, removido in (
        (LegalDocumentProcessingStatusEnum.COMPLETED, True),
        (LegalDocumentProcessingStatusEnum.PENDING, False),
    ):
        documento = LegalDocument(
            knowledge_base_id=kb,
            title="outro",
            environment=ContentEnvironmentEnum.EDIT,
            processing_status=status,
            deleted_at=datetime(2026, 1, 1) if removido else None,
        )
        db_session.add(documento)
        db_session.flush()
        db_session.add(LegalChunk(document_id=documento.id, content="Consentimento oculto.", embedding=QUERY_VECTOR))
        db_session.flush()

    assert _search(db_session, kb, ContentEnvironmentEnum.PUBLISHED) == [valido]
    assert _search(db_session, kb, ContentEnvironmentEnum.EDIT) == []


def test_isolamento_entre_bases_e_ambientes_pela_parte_lexica(db_session: Session) -> None:
    """FR-013/SC-006: o filtro vale também para candidatos vindos só da parte léxica."""
    kb_a = _knowledge_base(db_session, "kb-lex-a")
    kb_b = _knowledge_base(db_session, "kb-lex-b")
    a_pub = _chunk(db_session, kb_a, "Eliminação A publicada.", _vazio(17))
    a_edit = _chunk(db_session, kb_a, "Eliminação A em edição.", _vazio(17), ContentEnvironmentEnum.EDIT)
    _chunk(db_session, kb_b, "Eliminação B publicada.", _vazio(17))
    _chunk(db_session, kb_b, "Eliminação B em edição.", _vazio(17), ContentEnvironmentEnum.EDIT)

    assert [i["id"] for i in _retrieve(db_session, kb_a, query="eliminar", vector=_vazio(22))] == [a_pub]
    assert [
        i["id"] for i in _retrieve(db_session, kb_a, ContentEnvironmentEnum.EDIT, query="eliminar", vector=_vazio(22))
    ] == [a_edit]


def test_isolamento_entre_tenants(db_session: Session, second_tenant_session: Session) -> None:
    """FR-013/SC-006: a busca só vê o banco do tenant da sessão, mesmo com ids de base iguais no outro."""
    kb_a = _knowledge_base(db_session, "kb-tenant-a")
    trecho_a = _chunk(db_session, kb_a, "Eliminação dos dados do tenant A.", QUERY_VECTOR)
    second_tenant_session.add(KnowledgeBase(id=kb_a, name="kb-tenant-b"))
    second_tenant_session.flush()
    trecho_b = _chunk(second_tenant_session, kb_a, "Eliminação dos dados do tenant B.", QUERY_VECTOR)

    assert [i["id"] for i in _retrieve(db_session, kb_a, query="eliminar")] == [trecho_a]
    assert [i["id"] for i in _retrieve(second_tenant_session, kb_a, query="eliminar")] == [trecho_b]


# --- US4: reranker opcional (FR-011) -------------------------------------------------------------------


def _quinze(db: Session, nome: str) -> UUID:
    kb = _knowledge_base(db, nome)
    for i in range(15):
        _chunk(db, kb, f"Consentimento item {i}.", _vector(e0=1.0, **{f"e{i + 30}": 0.1 * (i + 1)}))
    return kb


def test_reranker_nao_e_chamado_sem_rerank_enabled(db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    kb = _quinze(db_session, "kb-sem-rerank")
    chamadas: list[int] = []

    def espiao(pergunta: str, candidatos: list) -> list:
        chamadas.append(len(candidatos))
        return candidatos

    monkeypatch.setattr(reranker, "rerank", espiao)
    sem_rerank = _retrieve(db_session, kb, params=retrieval_params({"rerank_enabled": False}))
    RetrievalService(db_session, reranker=espiao).retrieve(
        QUERY_VECTOR,
        QUERY,
        environment=ContentEnvironmentEnum.PUBLISHED,
        knowledge_base_id=kb,
        params=RetrievalParams(),
    )

    assert chamadas == []
    assert len(sem_rerank) == 10


def test_com_rerank_enabled_a_ordem_vem_do_reranker_e_os_campos_sao_preservados(db_session: Session) -> None:
    kb = _quinze(db_session, "kb-rerank")
    recebidos: list[list[str]] = []

    def inverte(pergunta: str, candidatos: list) -> list:
        recebidos.append([c.id for c in candidatos])
        return list(reversed(candidatos))

    fusao = {item["id"]: item for item in _retrieve(db_session, kb, params=RetrievalParams(top_k=20))}
    resultado = RetrievalService(db_session, reranker=inverte).retrieve(
        QUERY_VECTOR,
        QUERY,
        environment=ContentEnvironmentEnum.PUBLISHED,
        knowledge_base_id=kb,
        params=retrieval_params({"rerank_enabled": True}),
    )

    (enviados,) = recebidos
    assert len(enviados) == 15  # todos os candidatos da fusão, até 20
    assert [item["id"] for item in resultado] == list(reversed(enviados))[:10]
    for item in resultado:
        original = fusao[item["id"]]
        assert (item["score"], item["fusion_score"], item["origem"]) == (
            original["score"],
            original["fusion_score"],
            original["origem"],
        )


def test_com_rerank_enabled_sem_injecao_usa_o_reranker_padrao(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    kb = _quinze(db_session, "kb-rerank-padrao")
    chamadas: list[str] = []

    def padrao(pergunta: str, candidatos: list) -> list:
        chamadas.append(pergunta)
        return candidatos[::-1]

    monkeypatch.setattr(reranker, "rerank", padrao)
    resultado = _retrieve(db_session, kb, params=retrieval_params({"rerank_enabled": True}))

    assert chamadas == [QUERY]
    assert len(resultado) == 10


def test_busca_e_reranker_nao_logam_conteudo_nem_pergunta(
    db_session: Session, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Constituição IV (LGPD): nem no caminho de falha do reranker aparecem trechos ou a pergunta."""
    import logging

    kb = _quinze(db_session, "kb-logs")
    pergunta = "Quais dados sensíveis do paciente Fulano são compartilhados?"

    def falha(path: str, payload: dict, timeout: float) -> dict:
        raise TimeoutError("timed out")

    monkeypatch.setattr(reranker, "_post_ollama", falha)
    caplog.set_level(logging.DEBUG)

    resultado = _retrieve(db_session, kb, query=pergunta, params=retrieval_params({"rerank_enabled": True}))

    assert len(resultado) == 10
    assert any(r.levelno == logging.WARNING for r in caplog.records)  # o log foi de fato capturado
    assert pergunta not in caplog.text and "Fulano" not in caplog.text
    assert "Consentimento item" not in caplog.text


# --- Lexemas comuns ignorados na parte léxica (decisão do usuário após a investigação da G10) --------------


def _base_com(db: Session, nome: str, n: int, raros: dict[str, int]) -> UUID:
    """`n` itens que contêm "dados pessoais"; `raros[palavra]` = em quantos deles a palavra aparece."""
    kb = _knowledge_base(db, nome)
    for i in range(n):
        extras = " ".join(palavra for palavra, quantos in raros.items() if i < quantos)
        # similaridade ~0,7 com a pergunta: acima do limiar, os itens seguem pela parte vetorial
        _chunk(db, kb, f"Tratamento de dados pessoais número {i}. {extras}", _vector(e0=1.0, **{f"e{i + 1}": 1.0}))
    return kb


def _lexicos(db: Session, kb: UUID, pergunta: str) -> int:
    service = RetrievalService(db)
    docs = service._document_ids(ContentEnvironmentEnum.PUBLISHED, kb)
    return len(service._lexical_candidates(pergunta, QUERY_VECTOR, docs, 50))


def test_lexema_presente_em_mais_de_30_por_cento_da_base_e_ignorado(db_session: Session) -> None:
    kb = _base_com(db_session, "kb-df", 25, {"retenção": 1})

    assert _lexicos(db_session, kb, "retenção de dados pessoais") == 1  # só "retenc" conta; "dad"/"pesso" não
    resultado = _retrieve(db_session, kb, query="retenção de dados pessoais")
    assert [item["origem"] for item in resultado].count("vetorial") == 9  # os demais vêm só da vetorial


def test_pergunta_so_com_lexemas_comuns_usa_so_a_parte_vetorial(db_session: Session) -> None:
    kb = _base_com(db_session, "kb-df-comuns", 25, {})

    assert _lexicos(db_session, kb, "dados pessoais") == 0
    assert {item["origem"] for item in _retrieve(db_session, kb, query="dados pessoais")} == {"vetorial"}


def test_limite_de_30_por_cento_inclusive(db_session: Session) -> None:
    kb = _base_com(db_session, "kb-df-limite", 20, {"auditoria": 6, "anonimização": 7})

    assert _lexicos(db_session, kb, "auditoria") == 6  # 6/20 = 30%: fica
    assert _lexicos(db_session, kb, "anonimização") == 0  # 7/20 = 35%: sai


def test_base_com_menos_de_20_itens_usa_todos_os_lexemas(db_session: Session) -> None:
    kb = _base_com(db_session, "kb-df-pequena", 19, {})

    assert _lexicos(db_session, kb, "dados pessoais") == 19


def test_frequencia_e_contada_so_na_base_e_ambiente_da_busca(db_session: Session) -> None:
    """Itens de outra base e do outro ambiente não entram na contagem (nem no total)."""
    kb = _base_com(db_session, "kb-df-isolada", 20, {"portabilidade": 2})
    outra = _knowledge_base(db_session, "kb-df-outra")
    for i in range(30):
        _chunk(db_session, outra, f"Pedido de portabilidade {i}.", _vector(e2=1.0))
        _chunk(db_session, kb, f"Rascunho de portabilidade {i}.", _vector(e2=1.0), ContentEnvironmentEnum.EDIT)

    assert _lexicos(db_session, kb, "portabilidade") == 2


def test_copias_identicas_em_edit_e_published_ficam_na_mesma_ordem(db_session: Session) -> None:
    """Regressão (medição do SC-004): empates no ts_rank_cd eram desempatados pelo `id`, que difere entre as
    cópias EDIT e PUBLISHED do mesmo item; a ordem mudava e a geração não era reaproveitada (FR-008)."""
    kb = _knowledge_base(db_session, "kb-copias")
    textos = [f"Consentimento registrado no item {letra}." for letra in "ABCDEFGH"]  # mesmo ts_rank_cd
    for ambiente in (ContentEnvironmentEnum.EDIT, ContentEnvironmentEnum.PUBLISHED):
        for i, conteudo in enumerate(textos):
            # pares de vetores iguais: empates também na similaridade e na fusão
            _chunk(db_session, kb, conteudo, _vector(e0=1.0, **{f"e{i // 2 + 1}": 0.5}), ambiente)

    edit = [item["content"] for item in _retrieve(db_session, kb, ContentEnvironmentEnum.EDIT, query="consentimento")]
    publicado = [
        item["content"] for item in _retrieve(db_session, kb, ContentEnvironmentEnum.PUBLISHED, query="consentimento")
    ]

    assert len(edit) == 8
    assert edit == publicado


def test_pergunta_enorme_usa_no_maximo_32_lexemas_dos_primeiros_4000_caracteres(db_session: Session) -> None:
    """Review (ciclo 2): sem limite, cada lexema virava uma contagem na base e > 1 MB quebrava o to_tsvector."""
    from app.services.retrieval_service import lexical_tsquery

    kb = _knowledge_base(db_session, "kb-pergunta-enorme")
    _chunk(db_session, kb, "Consentimento do titular.", _vector(e0=1.0))
    docs = RetrievalService(db_session)._document_ids(ContentEnvironmentEnum.PUBLISHED, kb)
    palavras = [f"cod{i:04d}x" for i in range(200)]  # 200 lexemas distintos (alfanuméricos: sem stemming)
    tsquery = lexical_tsquery(db_session, " ".join(palavras), docs)
    termos = tsquery.split(" | ")

    assert len(termos) == 32
    assert termos == sorted(f"'{p}'" for p in palavras[:32])  # os primeiros da pergunta, não os 32 em ordem alfabética
    # depois dos 4.000 primeiros caracteres nada conta, e um texto acima de 1 MB não quebra a busca
    assert lexical_tsquery(db_session, "x " * 2000 + "consentimento", docs) == "'x'"  # "consent" ficou de fora
    resultado = _retrieve(db_session, kb, query="consentimento " + "a" * 1_100_000)
    assert len(resultado) == 1
