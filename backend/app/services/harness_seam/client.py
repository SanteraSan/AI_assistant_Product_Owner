"""Короткий HTTP к хабу и экран вопроса по документам.

Постановка: связка коммитится раньше POST. Потерянный ответ повторяется тем же
ключом, не больше трёх попыток. run_id дописывается после ответа для перезапуска
экрана и не является условием поиска. Очередь и раннер хаба отсюда не вызываются.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.harness_seam.binding import (
    SeamSession,
    SubmitResult,
    submit_documents_question,
)
from app.services.harness_seam.message import HistoryReplica, SeamRefusal
from app.services.harness_seam.models import HarnessSeamBinding, HarnessSeamSource

HUB_ORIGIN = "http://127.0.0.1:8787"
_POST_ATTEMPTS = 3
_POLL_INTERVAL_SECONDS = 0.25
_POLL_DEADLINE_SECONDS = 600.0
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
_NO_SEARCH_NOTE = "Поиска по документам не было."
_TRUNCATION_NOTE = "История диалога обрезана."
_FORBIDDEN_ERRORS = frozenset({"нет связки", "forbidden"})
_UNAVAILABLE_ERRORS = frozenset({"хаб не ответил", "unavailable"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_CODE_RE = re.compile(r"[a-z0-9_]{1,64}")


class SeamSessions(Protocol):
    async def call(self, fn: Callable[[Session], object]) -> object: ...


@dataclass(frozen=True)
class DocumentSource:
    document_id: str
    places: tuple[str, ...]


@dataclass(frozen=True)
class DocumentsScreen:
    run_id: str | None
    final_text: str | None
    sources: tuple[DocumentSource, ...]
    notices: tuple[str, ...]
    error_code: str | None


def screen_public(screen: DocumentsScreen) -> dict[str, object]:
    return {
        "run_id": screen.run_id,
        "final_text": screen.final_text,
        "sources": [
            {"document_id": item.document_id, "places": list(item.places)}
            for item in screen.sources
        ],
        "notices": list(screen.notices),
        "error_code": screen.error_code,
    }


async def ask_documents(
    sessions: SeamSessions,
    *,
    seam_session: SeamSession,
    question: str,
    history: Sequence[HistoryReplica],
    transport: httpx.AsyncBaseTransport | None = None,
) -> DocumentsScreen:
    key = str(uuid4())
    try:
        submitted = await sessions.call(
            _submit(seam_session, question, history, key),
        )
    except SeamRefusal as refusal:
        return _blank(refusal.code)
    message = _submitted_message(submitted)
    truncated = _submitted_truncated(submitted)
    token = os.environ.get("HARNESS_API_TOKEN", "")
    async with httpx.AsyncClient(
        transport=transport,
        timeout=10.0,
        follow_redirects=False,
    ) as client:
        run_id = await _post_run(client, token=token, key=key, message=message)
        if run_id is None:
            return DocumentsScreen(
                run_id=None,
                final_text=None,
                sources=(),
                notices=_notices(truncated, search_note=None),
                error_code="hub_silent",
            )
        await sessions.call(_attach_run(key, run_id))
        view = await _poll(client, token=token, run_id=run_id)
    if view is None:
        return DocumentsScreen(
            run_id=run_id,
            final_text=None,
            sources=(),
            notices=_notices(truncated, search_note=None),
            error_code="hub_silent",
        )
    loaded = await sessions.call(_load_sources(run_id))
    pairs = _source_pairs(loaded)
    return _screen(view, run_id=run_id, sources=pairs, truncated=truncated)


def _submit(
    seam_session: SeamSession,
    question: str,
    history: Sequence[HistoryReplica],
    key: str,
) -> Callable[[Session], object]:
    def _op(session: Session) -> object:
        return submit_documents_question(
            session,
            seam_session=seam_session,
            question=question,
            history=history,
            idempotency_key=key,
        )

    return _op


def _attach_run(key: str, run_id: str) -> Callable[[Session], object]:
    def _op(session: Session) -> object:
        row = session.get(HarnessSeamBinding, key)
        if row is None:
            raise SeamRefusal("binding_missing")
        row.run_id = UUID(run_id)
        session.commit()
        return None

    return _op


def _load_sources(run_id: str) -> Callable[[Session], object]:
    def _op(session: Session) -> object:
        rows = session.scalars(
            select(HarnessSeamSource).where(HarnessSeamSource.run_id == UUID(run_id))
        ).all()
        # Поля копируются до закрытия сессии. Сырой чанк в строке источника не лежит.
        return [(row.document_id, row.place) for row in rows]

    return _op


def _submitted_message(submitted: object) -> str:
    if not isinstance(submitted, SubmitResult):
        raise SeamRefusal("message_invalid")
    return submitted.message


def _submitted_truncated(submitted: object) -> bool:
    if not isinstance(submitted, SubmitResult):
        raise SeamRefusal("message_invalid")
    return submitted.history_truncated


async def _post_run(
    client: httpx.AsyncClient,
    *,
    token: str,
    key: str,
    message: str,
) -> str | None:
    # chat_id нет: общий чат хаба дал бы 409 на второй вопрос.
    payload = {
        "agent_slug": "documents",
        "idempotency_key": key,
        "message": message,
    }
    headers = {"Authorization": f"Bearer {token}"}
    url = f"{HUB_ORIGIN}/v1/runs"
    for _attempt in range(_POST_ATTEMPTS):
        try:
            response = await client.post(url, json=payload, headers=headers)
        except httpx.TransportError:
            continue
        if response.status_code not in {200, 201, 409}:
            if response.status_code >= 500:
                continue
            return None
        run_id = _run_id_of(response)
        if run_id is not None:
            return run_id
    return None


def _run_id_of(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    run_id = payload.get("id")
    if isinstance(run_id, str) and _is_run_id(run_id):
        return run_id
    return None


async def _poll(
    client: httpx.AsyncClient,
    *,
    token: str,
    run_id: str,
) -> Mapping[str, object] | None:
    url = f"{HUB_ORIGIN}/v1/runs/{run_id}"
    headers = {"Authorization": f"Bearer {token}"}
    deadline = monotonic() + _POLL_DEADLINE_SECONDS
    while True:
        try:
            response = await client.get(url, headers=headers)
        except httpx.TransportError:
            response = None
        view = _view_of(response) if response is not None else None
        if view is not None:
            run = view.get("run")
            status = run.get("status") if isinstance(run, dict) else None
            if status in _TERMINAL:
                return view
        if monotonic() >= deadline:
            return None
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)


def _view_of(response: httpx.Response) -> Mapping[str, object] | None:
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    run = payload.get("run")
    if not isinstance(run, dict):
        return None
    return payload


def _screen(
    view: Mapping[str, object],
    *,
    run_id: str,
    sources: Sequence[tuple[str, str]],
    truncated: bool,
) -> DocumentsScreen:
    run = view.get("run")
    status = run.get("status") if isinstance(run, dict) else None
    folded = _fold(sources)
    if status != "succeeded":
        code = "cancelled"
        if status == "failed" and isinstance(run, dict):
            code = _short_code(run.get("error"))
        return DocumentsScreen(
            run_id=run_id,
            final_text=None,
            sources=folded,
            notices=_notices(truncated, search_note=None),
            error_code=code,
        )
    signals = _search_signals(view.get("steps"))
    if folded or "success" in signals:
        return DocumentsScreen(
            run_id=run_id,
            final_text=_final_text(run),
            sources=folded,
            notices=_notices(truncated, search_note=None),
            error_code=None,
        )
    # Успешного поиска не было: отказ прав или обрыв GET не отдаёт текст модели.
    if "forbidden" in signals:
        return DocumentsScreen(
            run_id=run_id,
            final_text=None,
            sources=(),
            notices=_notices(truncated, search_note=None),
            error_code="forbidden",
        )
    if "unavailable" in signals:
        return DocumentsScreen(
            run_id=run_id,
            final_text=None,
            sources=(),
            notices=_notices(truncated, search_note=None),
            error_code="unavailable",
        )
    return DocumentsScreen(
        run_id=run_id,
        final_text=_final_text(run),
        sources=(),
        notices=_notices(truncated, search_note=_NO_SEARCH_NOTE),
        error_code=None,
    )


def _search_signals(steps: object) -> set[str]:
    found: set[str] = set()
    if not isinstance(steps, list):
        return found
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("tool_name") != "rag_search" or step.get("kind") != "tool_result":
            continue
        error = step.get("error")
        if error is None or error == "":
            found.add("success")
        elif isinstance(error, str) and error in _FORBIDDEN_ERRORS:
            found.add("forbidden")
        elif isinstance(error, str) and error in _UNAVAILABLE_ERRORS:
            found.add("unavailable")
        else:
            found.add("other")
    return found


def _fold(pairs: Sequence[tuple[str, str]]) -> tuple[DocumentSource, ...]:
    order: list[str] = []
    places: dict[str, list[str]] = {}
    for document_id, place in pairs:
        bucket = places.get(document_id)
        if bucket is None:
            bucket = []
            places[document_id] = bucket
            order.append(document_id)
        if place not in bucket:
            bucket.append(place)
    return tuple(
        DocumentSource(document_id=document_id, places=tuple(places[document_id]))
        for document_id in order
    )


def _notices(truncated: bool, *, search_note: str | None) -> tuple[str, ...]:
    items: list[str] = []
    if truncated:
        items.append(_TRUNCATION_NOTE)
    if search_note is not None:
        items.append(search_note)
    return tuple(items)


def _final_text(run: object) -> str | None:
    if not isinstance(run, dict):
        return None
    text = run.get("final_text")
    if isinstance(text, str) and text:
        return text
    return None


def _short_code(error: object) -> str:
    if not isinstance(error, str) or error == "":
        return "failed"
    sample = error[:64]
    if sample != error or _CODE_RE.fullmatch(sample) is None:
        return "failed"
    return sample


def _source_pairs(loaded: object) -> list[tuple[str, str]]:
    if not isinstance(loaded, list):
        raise SeamRefusal("sources_invalid")
    pairs: list[tuple[str, str]] = []
    for item in loaded:
        if not isinstance(item, tuple) or len(item) != 2:
            raise SeamRefusal("sources_invalid")
        document_id, place = item
        if not isinstance(document_id, str) or not isinstance(place, str):
            raise SeamRefusal("sources_invalid")
        pairs.append((document_id, place))
    return pairs


def _blank(code: str) -> DocumentsScreen:
    return DocumentsScreen(
        run_id=None,
        final_text=None,
        sources=(),
        notices=(),
        error_code=code,
    )


def _is_run_id(value: str) -> bool:
    sample = value[:36]
    return len(value) == 36 and _UUID_RE.fullmatch(sample) is not None
