"""Запись связки. Коммит до возврата. Токен сессии и запрос модели не пишутся."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.harness_seam.message import (
    HistoryReplica,
    SeamRefusal,
    assemble_message,
)
from app.services.harness_seam.models import HarnessSeamBinding


@dataclass(frozen=True)
class SeamSession:
    tenant_id: str
    user_id: str
    bucket_id: str | None
    active_file_id: str | None
    chat_document_ids: tuple[str, ...]
    session_token: str
    model_query: str


@dataclass(frozen=True)
class SubmitResult:
    idempotency_key: str
    message: str
    history_truncated: bool


@dataclass(frozen=True)
class BindingRecord:
    idempotency_key: str
    run_id: UUID | None
    tenant_id: str
    user_id: str
    scope_snapshot: dict[str, object]
    created_at: datetime


def submit_documents_question(
    session: Session,
    *,
    seam_session: SeamSession,
    question: str,
    history: Sequence[HistoryReplica],
    idempotency_key: str,
) -> SubmitResult:
    assembled = assemble_message(question, history)
    existing = session.get(HarnessSeamBinding, idempotency_key)
    if existing is not None:
        if (
            existing.user_id != seam_session.user_id
            or existing.tenant_id != seam_session.tenant_id
        ):
            raise SeamRefusal("binding_user_mismatch")
        return SubmitResult(
            idempotency_key=existing.idempotency_key,
            message=assembled.message,
            history_truncated=assembled.history_truncated,
        )
    session.add(
        HarnessSeamBinding(
            idempotency_key=idempotency_key,
            run_id=None,
            tenant_id=seam_session.tenant_id,
            user_id=seam_session.user_id,
            scope_snapshot=_scope_snapshot(seam_session),
        )
    )
    session.commit()
    return SubmitResult(
        idempotency_key=idempotency_key,
        message=assembled.message,
        history_truncated=assembled.history_truncated,
    )


def find_binding(session: Session, idempotency_key: str) -> BindingRecord | None:
    row = session.get(HarnessSeamBinding, idempotency_key)
    if row is None:
        return None
    created_at = row.created_at
    if not isinstance(created_at, datetime):
        raise SeamRefusal("binding_clock_invalid")
    return BindingRecord(
        idempotency_key=row.idempotency_key,
        run_id=_optional_uuid(row.run_id),
        tenant_id=row.tenant_id,
        user_id=row.user_id,
        scope_snapshot=_scope_dict(row.scope_snapshot),
        created_at=created_at,
    )


def _scope_snapshot(seam_session: SeamSession) -> dict[str, object]:
    # В снимок входят только бакет, активный файл и документы этого чата.
    return {
        "bucket_id": seam_session.bucket_id,
        "active_file_id": seam_session.active_file_id,
        "document_ids": list(seam_session.chat_document_ids),
    }


def _optional_uuid(value: object) -> UUID | None:
    if value is None or isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    raise SeamRefusal("run_id_invalid")


def _scope_dict(value: object) -> dict[str, object]:
    parsed = json.loads(value) if isinstance(value, str) else value
    if not isinstance(parsed, dict):
        raise SeamRefusal("scope_snapshot_invalid")
    return {str(key): item for key, item in parsed.items()}
