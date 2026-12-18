"""Busca híbrida antiga (develop `10fac83`), congelada só para medição (specs/004-rag-busca-hibrida, FR-018).

Cópia literal de `RetrievalService.retrieve_lgpd`/`_bm25_scores`/`_tokenize` antes da feature 004, em
forma síncrona, para que o comando `medir-busca` compare a busca antiga e a nova no mesmo banco e com os
mesmos vetores. Não é usada pela API.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from rank_bm25 import BM25Okapi
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models.content_environment import ContentEnvironmentEnum
from app.models.legal_chunk import LegalChunk
from app.models.legal_document import LegalDocument, LegalDocumentProcessingStatusEnum


def _tokenize(text_value: str | None) -> list[str]:
    if not text_value:
        return []
    tokens: list[str] = []
    for token in text_value.lower().split():
        clean = token.strip(".,;:!?\"'()[]{}-_")
        if clean:
            tokens.append(clean)
    return tokens


def _bm25_scores(query: str, documents: list[str]) -> list[float]:
    query_tokens = _tokenize(query)
    if not query_tokens or not documents:
        return [0.0] * len(documents)

    corpus_tokens = [_tokenize(doc) for doc in documents]
    bm25 = BM25Okapi(corpus_tokens)
    raw_scores = bm25.get_scores(query_tokens)
    max_score = max(raw_scores, default=0.0)
    if max_score <= 0:
        return [0.0] * len(documents)
    return [float(score) / max_score for score in raw_scores]


def buscar_legada(
    session: Session,
    embedding: list[float],
    query: str = "",
    *,
    environment: ContentEnvironmentEnum = ContentEnvironmentEnum.PUBLISHED,
    knowledge_base_id: UUID | None = None,
    top_k: int = 10,
    similarity_threshold: float = 0.1,
    hybrid_weight_bm25: float = 0.7,
    hybrid_weight_vector: float = 0.3,
) -> list[dict[str, Any]]:
    conditions = [
        LegalDocument.deleted_at.is_(None),
        LegalDocument.environment == environment,
        LegalDocument.processing_status == LegalDocumentProcessingStatusEnum.COMPLETED,
    ]
    if knowledge_base_id is not None:
        conditions.append(LegalDocument.knowledge_base_id == knowledge_base_id)

    stmt = (
        select(
            LegalChunk.id,
            LegalChunk.content,
            LegalChunk.article,
            LegalChunk.section,
            LegalChunk.embedding.cosine_distance(embedding).label("distance"),
        )
        .join(LegalDocument, LegalDocument.id == LegalChunk.document_id)
        .where(*conditions)
        .order_by(text("distance"))
    )

    results = session.execute(stmt).fetchall()
    bm25_scores = _bm25_scores(query, [row.content or "" for row in results])

    scored: list[dict[str, Any]] = []
    for row, bm25_score in zip(results, bm25_scores, strict=True):
        similarity = float(1 - row.distance) if row.distance is not None else 0.0
        if similarity < similarity_threshold:
            continue
        score = (hybrid_weight_vector * similarity) + (hybrid_weight_bm25 * bm25_score)
        scored.append(
            {
                "id": str(row.id),
                "content": row.content,
                "article": row.article,
                "section": row.section,
                "score": score,
                "source": "LGPD",
            }
        )

    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[:top_k]
