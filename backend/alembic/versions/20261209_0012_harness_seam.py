"""связка вопроса и источники поиска

Revision ID: 20261209_0012
Revises: 20261023_0011
Create Date: 2026-12-09 12:40:00+05:00

Токена сессии в связке нет. Сырого чанка в источниках нет.
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20261209_0012"
down_revision: str | None = "20261023_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "harness_seam_bindings",
        sa.Column("idempotency_key", sa.Text(), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column(
            "scope_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_table(
        "harness_seam_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool_call_id", sa.Text(), nullable=False),
        sa.Column("document_id", sa.Text(), nullable=False),
        sa.Column("place", sa.Text(), nullable=False),
        sa.UniqueConstraint(
            "run_id",
            "tool_call_id",
            "document_id",
            name="uq_harness_seam_sources_run_tool_document",
        ),
    )


def downgrade() -> None:
    op.drop_table("harness_seam_sources")
    op.drop_table("harness_seam_bindings")
