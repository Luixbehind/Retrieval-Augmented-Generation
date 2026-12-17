"""Base jurídica da LGPD dividida por dispositivo (specs/003-rag-ingestao-lgpd, data-model.md).

Dado público, replicado em cada banco de tenant pelo comando `ingerir-lgpd`.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pgvector.sqlalchemy import Vector
from sqlalchemy import CheckConstraint, DateTime, Index, Integer, Text, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LgpdProvision(Base):
    __tablename__ = "lgpd_provisions"
    __table_args__ = (
        Index("uq_lgpd_provisions_version_reference", "law_version", "reference", unique=True),
        Index("idx_lgpd_provisions_law_version", "law_version"),
        CheckConstraint("article_number BETWEEN 1 AND 65", name="ck_lgpd_provisions_article_number"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    reference: Mapped[str] = mapped_column(Text, nullable=False)
    article_number: Mapped[int] = mapped_column(Integer, nullable=False)
    article_label: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(1536), nullable=False)
    law_version: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now())
