"""Текст постановки: вопрос целиком, затем история с метками ролей."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

MESSAGE_LIMIT = 8000


class SeamRefusal(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class HistoryReplica:
    role: str
    content: str


@dataclass(frozen=True)
class AssembledMessage:
    message: str
    history_truncated: bool


def assemble_message(
    question: str,
    history: Sequence[HistoryReplica],
) -> AssembledMessage:
    if len(question) > MESSAGE_LIMIT:
        raise SeamRefusal("question_too_long")
    kept = list(history)
    truncated = False
    while kept and len(_render(question, kept)) > MESSAGE_LIMIT:
        kept.pop(0)
        truncated = True
    return AssembledMessage(
        message=_render(question, kept),
        history_truncated=truncated,
    )


def _render(question: str, replicas: Sequence[HistoryReplica]) -> str:
    if not replicas:
        return question
    lines = "\n".join(f"{item.role}: {item.content}" for item in replicas)
    return f"{question}\n\n{lines}"
