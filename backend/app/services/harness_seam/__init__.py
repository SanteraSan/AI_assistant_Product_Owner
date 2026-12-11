"""Связка вопроса, текст постановки и маска чанка. HTTP здесь нет."""

from app.services.harness_seam.binding import (
    BindingRecord,
    SeamSession,
    SubmitResult,
    find_binding,
    submit_documents_question,
)
from app.services.harness_seam.mask import mask_chunk
from app.services.harness_seam.message import (
    AssembledMessage,
    HistoryReplica,
    SeamRefusal,
    assemble_message,
)
from app.services.harness_seam.sources import record_source

__all__ = [
    "AssembledMessage",
    "BindingRecord",
    "HistoryReplica",
    "SeamRefusal",
    "SeamSession",
    "SubmitResult",
    "assemble_message",
    "find_binding",
    "mask_chunk",
    "record_source",
    "submit_documents_question",
]
