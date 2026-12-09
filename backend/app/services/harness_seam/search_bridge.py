"""Поиск для хаба: ключ из GET, снимок связки, маска и источник до ответа.

Новый клиент Qdrant не создаётся. Пустой снимок не вызывает list_available_documents
и не открывает корпус: RagSearchTool при пустом списке id читает все документы.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import perf_counter
from typing import Protocol
from uuid import UUID

import httpx
from sqlalchemy.orm import Session

from app.services.harness_seam.binding import BindingRecord, find_binding
from app.services.harness_seam.mask import mask_chunk
from app.services.harness_seam.sources import record_source

CONTRACT = "harness.tool.v2"
TEXT_LIMIT = 65536
DURATION_MAX_MS = 600_000


class SessionRunner(Protocol):
    async def call(self, fn: object) -> object: ...


class SearchHit(Protocol):
    document_id: str
    place: str
    content: str


class DocumentSearch(Protocol):
    async def search(
        self,
        *,
        tenant_id: str,
        user_id: str,
        query: str,
        scope_snapshot: Mapping[str, object],
    ) -> Sequence[SearchHit]: ...


@dataclass(frozen=True)
class SeamChunk:
    document_id: str
    place: str
    content: str


class BoundUserSearch:
    """Существующий поиск с проверкой прав человека из связки.

    get_document оставляет can_read_document. В Qdrant уходят только id,
    которые эта проверка пропустила. list_available_documents не вызывается.
    """

    def __init__(self, *, bucket_service: object, rag_service: object) -> None:
        self._bucket_service = bucket_service
        self._rag_service = rag_service

    async def search(
        self,
        *,
        tenant_id: str,
        user_id: str,
        query: str,
        scope_snapshot: Mapping[str, object],
    ) -> list[SeamChunk]:
        document_ids = _snapshot_document_ids(scope_snapshot)
        if not document_ids:
            return []

        from app.services.access_policy import UserContext
        from app.services.bucket_service import BucketService
        from app.services.rag_service import RagService

        if not isinstance(self._bucket_service, BucketService):
            raise TypeError("bucket_service")
        if not isinstance(self._rag_service, RagService):
            raise TypeError("rag_service")

        user = UserContext(tenant_id=tenant_id, user_id=user_id, roles=frozenset())
        allowed: list[str] = []
        paths: list[str] = []
        place_by_id: dict[str, str] = {}
        for document_id in document_ids:
            document = await self._bucket_service.get_document(user=user, document_id=document_id)
            if document is None or document.status != "indexed":
                continue
            allowed.append(document.id)
            source_path = document.source_path or ""
            if source_path:
                paths.append(source_path)
            place_by_id[document.id] = source_path or document.title or document.id
        if not allowed:
            return []

        found = await self._rag_service.search(
            query=query,
            tenant_id=tenant_id,
            document_ids=allowed,
            allowed_source_paths=paths,
        )
        allowed_set = set(allowed)
        chunks: list[SeamChunk] = []
        for source in found.sources:
            document_id = _chunk_document_id(source.metadata, source.source_path, allowed_set, place_by_id)
            if document_id is None:
                continue
            place = source.source_path or source.title or place_by_id.get(document_id, document_id)
            chunks.append(
                SeamChunk(
                    document_id=document_id,
                    place=place,
                    content=source.content,
                )
            )
        return chunks


async def run_rag_search(
    *,
    session_runner: SessionRunner,
    document_search: DocumentSearch,
    harness_client: httpx.AsyncClient,
    harness_token: str,
    run_id: str,
    nonce: str,
    tool_call_id: str,
    query: str,
    started: float,
) -> dict[str, object]:
    hub = await _read_hub_key(
        harness_client=harness_client,
        harness_token=harness_token,
        run_id=run_id,
    )
    if hub.kind == "unavailable":
        return _failure(
            error="хаб не ответил",
            error_code="unavailable",
            started=started,
            nonce=nonce,
            run_id=run_id,
            tool_call_id=tool_call_id,
        )
    if hub.kind != "key" or hub.key is None:
        return _failure(
            error="нет связки",
            error_code="forbidden",
            started=started,
            nonce=nonce,
            run_id=run_id,
            tool_call_id=tool_call_id,
        )
    key = hub.key

    binding = await session_runner.call(_load_binding(key))
    if not isinstance(binding, BindingRecord):
        return _failure(
            error="нет связки",
            error_code="forbidden",
            started=started,
            nonce=nonce,
            run_id=run_id,
            tool_call_id=tool_call_id,
        )

    # Пустой снимок — пустой результат, не выборка всех документов человека.
    if not _snapshot_document_ids(binding.scope_snapshot):
        return _success(
            text="",
            truncated=False,
            started=started,
            nonce=nonce,
            run_id=run_id,
            tool_call_id=tool_call_id,
        )

    chunks = await document_search.search(
        tenant_id=binding.tenant_id,
        user_id=binding.user_id,
        query=query,
        scope_snapshot=binding.scope_snapshot,
    )
    # Источники коммитятся до конверта, который уйдёт хабу.
    masked_parts: list[str] = []
    seen: set[str] = set()
    run_uuid = UUID(run_id)
    for chunk in chunks:
        content = chunk.content
        masked_parts.append(mask_chunk(content))
        document_id = chunk.document_id
        if document_id in seen:
            continue
        seen.add(document_id)
        await session_runner.call(
            _store_source(
                run_uuid=run_uuid,
                tool_call_id=tool_call_id,
                document_id=document_id,
                place=chunk.place,
                chunk_text=content,
            )
        )

    text = "\n".join(masked_parts)
    truncated = False
    if len(text) > TEXT_LIMIT:
        text = text[:TEXT_LIMIT]
        truncated = True
    return _success(
        text=text,
        truncated=truncated,
        started=started,
        nonce=nonce,
        run_id=run_id,
        tool_call_id=tool_call_id,
    )


def _load_binding(key: str):
    def _load(session: Session) -> BindingRecord | None:
        return find_binding(session, key)

    return _load


def _store_source(
    *,
    run_uuid: UUID,
    tool_call_id: str,
    document_id: str,
    place: str,
    chunk_text: str,
):
    def _store(session: Session) -> None:
        record_source(
            session,
            run_id=run_uuid,
            tool_call_id=tool_call_id,
            document_id=document_id,
            place=place,
            chunk_text=chunk_text,
        )

    return _store


@dataclass(frozen=True)
class _HubKey:
    kind: str
    key: str | None = None


async def _read_hub_key(
    *,
    harness_client: httpx.AsyncClient,
    harness_token: str,
    run_id: str,
) -> _HubKey:
    """Один короткий GET. Повтора и сна нет. Из тела берётся только ключ."""

    try:
        response = await harness_client.get(
            f"/v1/runs/{run_id}",
            headers={"Authorization": "Bearer " + harness_token},
            follow_redirects=False,
        )
    except httpx.HTTPError:
        return _HubKey("unavailable")
    if response.status_code == 404:
        return _HubKey("forbidden")
    if response.status_code != 200:
        return _HubKey("unavailable")
    try:
        payload = response.json()
    except ValueError:
        return _HubKey("forbidden")
    key = _key_only(payload)
    if key is None:
        return _HubKey("forbidden")
    return _HubKey("key", key)


def _key_only(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    run = payload.get("run")
    if not isinstance(run, dict):
        return None
    key = run.get("idempotency_key")
    if not isinstance(key, str) or len(key) == 0:
        return None
    return key


def _snapshot_document_ids(scope: Mapping[str, object]) -> list[str]:
    found: list[str] = []
    raw_ids = scope.get("document_ids")
    if isinstance(raw_ids, list):
        for item in raw_ids:
            if isinstance(item, str):
                cleaned = item.strip()
                if cleaned and cleaned not in found:
                    found.append(cleaned)
    active = scope.get("active_file_id")
    if isinstance(active, str):
        cleaned = active.strip()
        if cleaned and cleaned not in found:
            found.append(cleaned)
    return found


def _chunk_document_id(
    metadata: object,
    source_path: str | None,
    allowed: set[str],
    place_by_id: Mapping[str, str],
) -> str | None:
    if isinstance(metadata, dict):
        raw_id = metadata.get("document_id")
        if isinstance(raw_id, str) and raw_id in allowed:
            return raw_id
    if source_path:
        for document_id, place in place_by_id.items():
            if place == source_path and document_id in allowed:
                return document_id
    return None


def _duration_ms(started: float) -> int:
    elapsed = int((perf_counter() - started) * 1000)
    if elapsed < 0:
        return 0
    if elapsed > DURATION_MAX_MS:
        return DURATION_MAX_MS
    return elapsed


def _success(
    *,
    text: str,
    truncated: bool,
    started: float,
    nonce: str,
    run_id: str,
    tool_call_id: str,
) -> dict[str, object]:
    return {
        "contract": CONTRACT,
        "ok": True,
        "text": text,
        "truncated": truncated,
        "duration_ms": _duration_ms(started),
        "blobs": [],
        "nonce": nonce,
        "run_id": run_id,
        "tool_call_id": tool_call_id,
    }


def _failure(
    *,
    error: str,
    error_code: str,
    started: float,
    nonce: str,
    run_id: str,
    tool_call_id: str,
) -> dict[str, object]:
    return {
        "contract": CONTRACT,
        "ok": False,
        "error": error,
        "error_code": error_code,
        "truncated": False,
        "duration_ms": _duration_ms(started),
        "blobs": [],
        "nonce": nonce,
        "run_id": run_id,
        "tool_call_id": tool_call_id,
    }
