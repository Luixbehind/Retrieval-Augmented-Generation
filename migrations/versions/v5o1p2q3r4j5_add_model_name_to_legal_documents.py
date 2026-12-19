"""add model_name em legal_documents

Registra o modelo que gerou cada análise (specs/005-rag-modelo-llm, FR-012). Nulo nos relatórios
anteriores. Escrita à mão.

Revision ID: v5o1p2q3r4j5
Revises: u4n0o1p2q3i4
Create Date: 2026-12-18 00:00:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "v5o1p2q3r4j5"
down_revision: Union[str, Sequence[str], None] = "u4n0o1p2q3i4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("legal_documents", sa.Column("model_name", sa.Text(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("legal_documents", "model_name")
