"""Busca híbrida contra PostgreSQL + pgvector real (specs/002-rag-cenario-avaliacao, US3: FR-008, SC-004).

Ranking sobre corpus fixo, filtro de ambiente EDIT/PUBLISHED e isolamento entre bases de conhecimento.
"""

from __future__ import annotations

import asyncio
import math
from uuid import UUID

import pytest
from sqlalchemy.orm import Session

from app.models.content_environment import ContentEnvironmentEnum
from app.models.knowledge_base import KnowledgeBase
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum
from app.services.retrieval_service import RetrievalService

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


def _search(db: Session, knowledge_base_id: UUID | None, environment: ContentEnvironmentEnum) -> list[str]:
    results = asyncio.run(
        RetrievalService(db).retrieve_lgpd(
            QUERY_VECTOR, QUERY, environment=environment, knowledge_base_id=knowledge_base_id
        )
    )
    return [item["id"] for item in results]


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

    ids = _search(db_session, kb, ContentEnvironmentEnum.PUBLISHED)

    assert ids == [completo, parcial, distante]
    assert ortogonal not in ids  # similaridade vetorial 0 fica abaixo do limiar, mesmo com BM25 alto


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
