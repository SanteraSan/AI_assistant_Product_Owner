"""Источник поиска: документ и место. Сырой чанк в строку не входит."""

from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app.services.harness_seam.mask import mask_chunk
from app.services.harness_seam.models import HarnessSeamSource


def record_source(
    session: Session,
    *,
    run_id: UUID,
    tool_call_id: str,
    document_id: str,
    place: str,
    chunk_text: str,
) -> None:
    if not isinstance(chunk_text, str):
        raise TypeError("chunk_text must be str")
    session.add(
        HarnessSeamSource(
            id=uuid4(),
            run_id=run_id,
            tool_call_id=tool_call_id,
            document_id=document_id,
            place=mask_chunk(place),
        )
    )
    session.commit()
