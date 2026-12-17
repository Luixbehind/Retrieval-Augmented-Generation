"""add lgpd_provisions (base jurídica da LGPD por dispositivo)

Tabela com a LGPD dividida por inciso/parágrafo (prefixados pelo caput), referência canônica e
embedding, replicada em cada banco de tenant pelo comando `ingerir-lgpd` (feature 003). Escrita à mão.
Sem índice ANN: ~500 linhas por versão dispensam índice; a busca filtra por `law_version`.

Revision ID: t3m9n0o1p2h3
Revises: s2l8m9n0o1g2
Create Date: 2026-12-17 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "t3m9n0o1p2h3"
down_revision: Union[str, Sequence[str], None] = "s2l8m9n0o1g2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "lgpd_provisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("reference", sa.Text(), nullable=False),
        sa.Column("article_number", sa.Integer(), nullable=False),
        sa.Column("article_label", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=False),
        sa.Column("law_version", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("now()"), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("article_number BETWEEN 1 AND 65", name="ck_lgpd_provisions_article_number"),
    )
    op.create_index(
        "uq_lgpd_provisions_version_reference", "lgpd_provisions", ["law_version", "reference"], unique=True
    )
    op.create_index("idx_lgpd_provisions_law_version", "lgpd_provisions", ["law_version"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("idx_lgpd_provisions_law_version", table_name="lgpd_provisions")
    op.drop_index("uq_lgpd_provisions_version_reference", table_name="lgpd_provisions")
    op.drop_table("lgpd_provisions")
