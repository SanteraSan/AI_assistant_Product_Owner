"""Таблицы связки и источников. Сырого чанка и токена сессии в схеме нет."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, Text, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class SeamBase(DeclarativeBase):
    pass


class HarnessSeamBinding(SeamBase):
    __tablename__ = "harness_seam_bindings"

    idempotency_key: Mapped[str] = mapped_column(Text, primary_key=True)
    run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    scope_snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
    )


class HarnessSeamSource(SeamBase):
    __tablename__ = "harness_seam_sources"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "tool_call_id",
            "document_id",
            name="uq_harness_seam_sources_run_tool_document",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tool_call_id: Mapped[str] = mapped_column(Text, nullable=False)
    document_id: Mapped[str] = mapped_column(Text, nullable=False)
    place: Mapped[str] = mapped_column(Text, nullable=False)
