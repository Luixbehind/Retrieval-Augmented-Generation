"""add índice em legal_chunks.document_id (busca híbrida por base)

A busca do chat filtra os itens do relatório pelos documentos da base e do ambiente. Sem índice na FK,
uma base pequena num tenant grande obrigava a varrer todos os itens do tenant (specs/004-rag-busca-hibrida,
FR-002; decisão do usuário). Escrita à mão.

Revision ID: u4n0o1p2q3i4
Revises: t3m9n0o1p2h3
Create Date: 2026-12-17 00:00:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "u4n0o1p2q3i4"
down_revision: Union[str, Sequence[str], None] = "t3m9n0o1p2h3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_index("idx_legal_chunks_document_id", "legal_chunks", ["document_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("idx_legal_chunks_document_id", table_name="legal_chunks")
