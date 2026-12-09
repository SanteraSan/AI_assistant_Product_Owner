"""Инструмент rag_search для хаба. Имена кейсов — из раздела SEAM-3b."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

import httpx
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.services.harness_seam import SeamSession, find_binding, submit_documents_question
from app.services.harness_seam.models import HarnessSeamBinding, HarnessSeamSource
from app.services.harness_seam.tool_app import create_tool_app

CONTRACT = "harness.tool.v2"
SECRET = "test-secret-value"
GET_BODY_MARKER = "GET-BODY-MARKER"
ALL_DOCUMENTS_MARKER = "ВСЕ-ДОКУМЕНТЫ-ПОЛЬЗОВАТЕЛЯ"
PHONE = "+7 (999) 123-45-67"
SUCCESS_FIELDS = frozenset(
    {
        "contract",
        "ok",
        "text",
        "truncated",
        "duration_ms",
        "blobs",
        "nonce",
        "run_id",
        "tool_call_id",
    }
)
FAILURE_FIELDS = frozenset(
    {
        "contract",
        "ok",
        "error",
        "error_code",
        "truncated",
        "duration_ms",
        "blobs",
        "nonce",
        "run_id",
        "tool_call_id",
    }
)


@compiles(JSONB, "sqlite")
def _compile_jsonb_as_json(type_, compiler, **kw):  # noqa: ANN001
    del type_, compiler, kw
    return "JSON"


class SessionRunner(Protocol):
    async def call(self, fn: Callable[[Session], object]) -> object: ...


@dataclass(frozen=True)
class Hit:
    document_id: str
    place: str
    content: str


class SyncRunner:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def call(self, fn: Callable[[Session], object]) -> object:
        session = Session(self._engine)
        try:
            return fn(session)
        finally:
            session.close()


class FakeDocuments:
    def __init__(self, hits: list[Hit] | None = None) -> None:
        self.calls: list[dict[str, object]] = []
        self.hits = list(hits or [])
        self.listed_all = False

    async def search(
        self,
        *,
        tenant_id: str,
        user_id: str,
        query: str,
        scope_snapshot: Mapping[str, object],
    ) -> list[Hit]:
        snapshot = dict(scope_snapshot)
        document_ids = snapshot.get("document_ids")
        if isinstance(document_ids, list):
            snapshot["document_ids"] = list(document_ids)
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "query": query,
                "scope_snapshot": snapshot,
            }
        )
        return list(self.hits)

    async def list_available_documents(self, **_kwargs: object) -> list[str]:
        self.listed_all = True
        return ["every-document"]


class GatedDocuments:
    def __init__(self) -> None:
        self.entered = 0
        self.release = asyncio.Event()
        self.calls: list[dict[str, object]] = []

    async def search(
        self,
        *,
        tenant_id: str,
        user_id: str,
        query: str,
        scope_snapshot: Mapping[str, object],
    ) -> list[Hit]:
        self.calls.append(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "query": query,
                "scope_snapshot": dict(scope_snapshot),
            }
        )
        self.entered += 1
        if self.entered < 2:
            await asyncio.wait_for(self.release.wait(), timeout=1)
        else:
            self.release.set()
        document_ids = scope_snapshot.get("document_ids")
        document_id = document_ids[0] if isinstance(document_ids, list) and document_ids else "none"
        if not isinstance(document_id, str):
            document_id = "none"
        return [Hit(document_id, "место", f"текст-{document_id}")]


class FakeHub:
    def __init__(self) -> None:
        self.paths: list[str] = []
        self.authorizations: list[str | None] = []
        self.by_run: dict[str, str] = {}
        self.abort = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        self.authorizations.append(request.headers.get("authorization"))
        if self.abort:
            raise httpx.ConnectError("aborted")
        run_id = request.url.path.removeprefix("/v1/runs/")
        key = self.by_run.get(run_id)
        if key is None:
            return httpx.Response(
                404,
                json={"reason": "not_found", "final_text": GET_BODY_MARKER},
            )
        return httpx.Response(
            200,
            json={
                "run": {
                    "id": run_id,
                    "idempotency_key": key,
                    "final_text": GET_BODY_MARKER,
                    "status": "running",
                },
                "steps": [{"response_excerpt": GET_BODY_MARKER}],
            },
        )


@pytest.fixture()
def seam_db(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'seam.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    HarnessSeamBinding.metadata.create_all(
        engine,
        tables=[HarnessSeamBinding.__table__, HarnessSeamSource.__table__],
    )
    try:
        yield engine
    finally:
        engine.dispose()


def _bind(
    engine: Engine,
    *,
    key: str,
    user_id: str = "user-a",
    tenant_id: str = "tenant-a",
    document_ids: tuple[str, ...] = ("doc-1", "doc-2"),
    bucket_id: str | None = "bucket-1",
    active_file_id: str | None = "file-9",
) -> None:
    with Session(engine) as session:
        submit_documents_question(
            session,
            seam_session=SeamSession(
                tenant_id=tenant_id,
                user_id=user_id,
                bucket_id=bucket_id,
                active_file_id=active_file_id,
                chat_document_ids=document_ids,
                session_token=SECRET,
                model_query="поле-запроса-модели",
            ),
            question="Когда поставка?",
            history=[],
            idempotency_key=key,
        )


def _envelope(
    *,
    run_id: str,
    nonce: str,
    tool_call_id: str = "call_1",
    arguments: Mapping[str, object] | None = None,
) -> dict[str, object]:
    return {
        "contract": CONTRACT,
        "run_id": run_id,
        "tool_call_id": tool_call_id,
        "agent_id": "00000000-0000-4000-8000-0000000000a1",
        "service": "taskflow",
        "name": "rag_search",
        "arguments": dict(arguments or {"query": "Когда поставка?"}),
        "nonce": nonce,
    }


def _assert_echo(body: Mapping[str, object], *, run_id: str, nonce: str, tool_call_id: str) -> None:
    assert body["contract"] == CONTRACT
    assert body["nonce"] == nonce
    assert body["run_id"] == run_id
    assert body["tool_call_id"] == tool_call_id
    assert body["truncated"] is False
    assert body["blobs"] == []
    duration_ms = body["duration_ms"]
    assert isinstance(duration_ms, int)
    assert 0 <= duration_ms <= 600_000


def _assert_failure(
    body: Mapping[str, object],
    *,
    error_code: str,
    run_id: str,
    nonce: str,
    tool_call_id: str,
) -> None:
    assert set(body) == set(FAILURE_FIELDS)
    assert body["ok"] is False
    assert body["error_code"] == error_code
    assert "text" not in body
    error = body["error"]
    assert isinstance(error, str)
    assert 1 <= len(error) <= 200
    assert all(ord(char) >= 0x20 for char in error)
    _assert_echo(body, run_id=run_id, nonce=nonce, tool_call_id=tool_call_id)


def _assert_success(
    body: Mapping[str, object],
    *,
    run_id: str,
    nonce: str,
    tool_call_id: str,
) -> None:
    assert set(body) == set(SUCCESS_FIELDS)
    assert body["ok"] is True
    assert "error" not in body
    assert "error_code" not in body
    assert isinstance(body["text"], str)
    _assert_echo(body, run_id=run_id, nonce=nonce, tool_call_id=tool_call_id)


async def _post(
    app: object,
    body: Mapping[str, object],
    *,
    authorization: str | None,
) -> httpx.Response:
    headers = {
        "content-type": "application/json; charset=utf-8",
        "x-contract-version": CONTRACT,
    }
    if authorization is not None:
        headers["authorization"] = authorization
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://tool.local") as client:
        return await client.post("/v1/tools/rag_search", json=body, headers=headers)


def _app(
    engine: Engine,
    *,
    expected_bearer: str,
    documents: FakeDocuments | GatedDocuments,
    hub: FakeHub,
) -> tuple[object, httpx.AsyncClient]:
    harness = httpx.AsyncClient(
        transport=httpx.MockTransport(hub.handler),
        base_url="http://harness.local",
        timeout=5.0,
    )
    app = create_tool_app(
        expected_bearer=expected_bearer,
        session_runner=SyncRunner(engine),
        document_search=documents,
        harness_client=harness,
    )
    return app, harness


def test_должен_отвергнуть_неверный_bearer_кодом_401_и_не_открыть_документы(
    seam_db: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """должен отвергнуть неверный bearer кодом 401 и не открыть документы."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d1"
        _bind(seam_db, key=key)
        documents = FakeDocuments(hits=[Hit("doc-1", "место", "текст документа")])
        hub = FakeHub()
        hub.by_run["00000000-0000-4000-8000-0000000000b1"] = key
        app, harness = _app(
            seam_db,
            expected_bearer=SECRET,
            documents=documents,
            hub=hub,
        )
        try:
            with caplog.at_level(logging.DEBUG):
                response = await _post(
                    app,
                    _envelope(
                        run_id="00000000-0000-4000-8000-0000000000b1",
                        nonce="00000000-0000-4000-8000-0000000000c1",
                    ),
                    authorization="Bearer wrong-token",
                )
            assert response.status_code == 401
            assert response.json() == {"reason": "unauthorized"}
            assert CONTRACT not in response.text
            assert documents.calls == []
            assert documents.listed_all is False
            assert hub.paths == []
            assert SECRET not in caplog.text
            assert "wrong-token" not in caplog.text
            assert GET_BODY_MARKER not in caplog.text
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_отвергнуть_пустой_bearer(
    seam_db: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """должен отвергнуть пустой bearer."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d2"
        _bind(seam_db, key=key)
        run_id = "00000000-0000-4000-8000-0000000000b2"
        nonce = "00000000-0000-4000-8000-0000000000c2"
        body = _envelope(run_id=run_id, nonce=nonce)
        documents = FakeDocuments(hits=[Hit("doc-1", "место", "текст документа")])
        hub = FakeHub()
        hub.by_run[run_id] = key

        empty_secret, empty_harness = _app(
            seam_db,
            expected_bearer="",
            documents=documents,
            hub=hub,
        )
        missing, missing_harness = _app(
            seam_db,
            expected_bearer=SECRET,
            documents=documents,
            hub=hub,
        )
        blank, blank_harness = _app(
            seam_db,
            expected_bearer=SECRET,
            documents=documents,
            hub=hub,
        )
        try:
            with caplog.at_level(logging.DEBUG):
                empty_response = await _post(
                    empty_secret,
                    body,
                    authorization=f"Bearer {SECRET}",
                )
                missing_response = await _post(missing, body, authorization=None)
                blank_response = await _post(blank, body, authorization="Bearer ")
            for response in (empty_response, missing_response, blank_response):
                assert response.status_code == 401
                assert response.json() == {"reason": "unauthorized"}
                assert CONTRACT not in response.text
            assert documents.calls == []
            assert documents.listed_all is False
            assert hub.paths == []
            assert SECRET not in caplog.text
        finally:
            await empty_harness.aclose()
            await missing_harness.aclose()
            await blank_harness.aclose()

    asyncio.run(scenario())


def test_должен_найти_документы_по_ключу_когда_run_id_в_связке_ещё_пустой(
    seam_db: Engine,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """должен найти документы по ключу, когда run_id в связке ещё пустой."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d3"
        run_id = "00000000-0000-4000-8000-0000000000b3"
        nonce = "00000000-0000-4000-8000-0000000000c3"
        _bind(seam_db, key=key)
        documents = FakeDocuments(hits=[Hit("doc-1", "абзац 2", "найден договор поставки")])
        hub = FakeHub()
        hub.by_run[run_id] = key
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            with caplog.at_level(logging.DEBUG):
                response = await _post(
                    app,
                    _envelope(
                        run_id=run_id,
                        nonce=nonce,
                        arguments={"query": "Когда поставка?"},
                    ),
                    authorization=f"Bearer {SECRET}",
                )
            assert response.status_code == 200
            body = response.json()
            _assert_success(body, run_id=run_id, nonce=nonce, tool_call_id="call_1")
            assert body["text"] == "найден договор поставки"
            assert documents.calls == [
                {
                    "tenant_id": "tenant-a",
                    "user_id": "user-a",
                    "query": "Когда поставка?",
                    "scope_snapshot": {
                        "bucket_id": "bucket-1",
                        "active_file_id": "file-9",
                        "document_ids": ["doc-1", "doc-2"],
                    },
                }
            ]
            assert hub.paths == [f"/v1/runs/{run_id}"]
            assert hub.authorizations == [f"Bearer {SECRET}"]
            assert GET_BODY_MARKER not in response.text
            assert GET_BODY_MARKER not in caplog.text
            assert SECRET not in caplog.text
            with Session(seam_db) as session:
                found = find_binding(session, key)
            assert found is not None
            assert found.run_id is None
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_ответить_forbidden_на_неизвестный_run_id_и_не_открыть_документы(
    seam_db: Engine,
) -> None:
    """должен ответить forbidden на неизвестный run_id и не открыть документы."""

    async def scenario() -> None:
        run_id = "00000000-0000-4000-8000-0000000000b4"
        nonce = "00000000-0000-4000-8000-0000000000c4"
        documents = FakeDocuments(hits=[Hit("doc-1", "место", ALL_DOCUMENTS_MARKER)])
        hub = FakeHub()
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            response = await _post(
                app,
                _envelope(run_id=run_id, nonce=nonce),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_failure(
                body,
                error_code="forbidden",
                run_id=run_id,
                nonce=nonce,
                tool_call_id="call_1",
            )
            assert documents.calls == []
            assert documents.listed_all is False
            assert ALL_DOCUMENTS_MARKER not in response.text
            assert hub.paths == [f"/v1/runs/{run_id}"]
            assert len(hub.authorizations) == 1
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_ответить_unavailable_когда_GET_оборвался_и_не_открыть_документы(
    seam_db: Engine,
) -> None:
    """должен ответить unavailable, когда GET оборвался, и не открыть документы."""

    async def scenario() -> None:
        run_id = "00000000-0000-4000-8000-0000000000b5"
        nonce = "00000000-0000-4000-8000-0000000000c5"
        documents = FakeDocuments(hits=[Hit("doc-1", "место", ALL_DOCUMENTS_MARKER)])
        hub = FakeHub()
        hub.abort = True
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            response = await _post(
                app,
                _envelope(run_id=run_id, nonce=nonce),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_failure(
                body,
                error_code="unavailable",
                run_id=run_id,
                nonce=nonce,
                tool_call_id="call_1",
            )
            assert documents.calls == []
            assert documents.listed_all is False
            assert hub.paths == [f"/v1/runs/{run_id}"]
            assert ALL_DOCUMENTS_MARKER not in response.text
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_выбросить_document_ids_из_аргументов_и_оставить_снимок_связки(
    seam_db: Engine,
) -> None:
    """должен выбросить document_ids из аргументов и оставить снимок связки."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d6"
        run_id = "00000000-0000-4000-8000-0000000000b6"
        nonce = "00000000-0000-4000-8000-0000000000c6"
        _bind(
            seam_db,
            key=key,
            user_id="user-bound",
            document_ids=("doc-bound",),
            bucket_id="bucket-bound",
            active_file_id="file-bound",
        )
        documents = FakeDocuments(hits=[Hit("doc-bound", "место", "чанк связки")])
        hub = FakeHub()
        hub.by_run[run_id] = key
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            response = await _post(
                app,
                _envelope(
                    run_id=run_id,
                    nonce=nonce,
                    arguments={
                        "query": "срок поставки",
                        "document_ids": ["doc-from-model"],
                        "user_id": "user-evil",
                        "bucket_ids": ["bucket-evil"],
                    },
                ),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_success(body, run_id=run_id, nonce=nonce, tool_call_id="call_1")
            assert documents.calls == [
                {
                    "tenant_id": "tenant-a",
                    "user_id": "user-bound",
                    "query": "срок поставки",
                    "scope_snapshot": {
                        "bucket_id": "bucket-bound",
                        "active_file_id": "file-bound",
                        "document_ids": ["doc-bound"],
                    },
                }
            ]
            recorded = json.dumps(documents.calls, ensure_ascii=False)
            assert "doc-from-model" not in recorded
            assert "user-evil" not in recorded
            assert "bucket-evil" not in recorded
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_при_пустом_снимке_не_читать_все_документы_пользователя(
    seam_db: Engine,
) -> None:
    """должен при пустом снимке не читать все документы пользователя."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d7"
        run_id = "00000000-0000-4000-8000-0000000000b7"
        nonce = "00000000-0000-4000-8000-0000000000c7"
        _bind(
            seam_db,
            key=key,
            document_ids=(),
            bucket_id=None,
            active_file_id=None,
        )
        documents = FakeDocuments(hits=[Hit("every-document", "все", ALL_DOCUMENTS_MARKER)])
        hub = FakeHub()
        hub.by_run[run_id] = key
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            response = await _post(
                app,
                _envelope(run_id=run_id, nonce=nonce, arguments={"query": "все документы"}),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_success(body, run_id=run_id, nonce=nonce, tool_call_id="call_1")
            assert body["text"] == ""
            assert documents.calls == []
            assert documents.listed_all is False
            assert ALL_DOCUMENTS_MARKER not in response.text
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_отдать_модели_PHONE_и_не_отдать_исходные_цифры(
    seam_db: Engine,
) -> None:
    """должен отдать модели [PHONE] и не отдать исходные цифры."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d8"
        run_id = "11111111-1111-4111-8111-111111111111"
        nonce = "22222222-2222-4222-8222-222222222222"
        _bind(seam_db, key=key, document_ids=("doc-phone",))
        documents = FakeDocuments(
            hits=[Hit("doc-phone", "абзац 1", f"Связь {PHONE}.")],
        )
        hub = FakeHub()
        hub.by_run[run_id] = key
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            response = await _post(
                app,
                _envelope(
                    run_id=run_id,
                    nonce=nonce,
                    tool_call_id="call_phone",
                    arguments={"query": "телефон в договоре"},
                ),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_success(body, run_id=run_id, nonce=nonce, tool_call_id="call_phone")
            assert isinstance(body["text"], str)
            assert "[PHONE]" in body["text"]
            assert PHONE not in response.text
            assert "999" not in response.text
            assert "79991234567" not in response.text
            assert "123-45-67" not in response.text
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_сохранить_источник_до_ответа_и_не_сохранить_сырой_чанк(
    seam_db: Engine,
) -> None:
    """должен сохранить источник до ответа и не сохранить сырой чанк."""

    async def scenario() -> None:
        key = "00000000-0000-4000-8000-0000000000d9"
        run_id = "00000000-0000-4000-8000-0000000000b9"
        nonce = "00000000-0000-4000-8000-0000000000c9"
        tool_call_id = "call_source"
        chunk = "СЫРОЙ-ЧАНК фамилия Кузнецов"
        place = f"стр. 3, тел. {PHONE}"
        _bind(seam_db, key=key, document_ids=("doc-1",))
        documents = FakeDocuments(hits=[Hit("doc-1", place, chunk)])
        hub = FakeHub()
        hub.by_run[run_id] = key
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        seen: dict[str, object] = {"at_start": False, "rows": []}

        async def probing(scope, receive, send):  # noqa: ANN001
            async def send_wrapper(message: dict[str, object]) -> None:
                if message.get("type") == "http.response.start":
                    with Session(seam_db) as session:
                        rows = list(session.scalars(select(HarnessSeamSource)))
                    seen["at_start"] = True
                    seen["rows"] = rows
                await send(message)

            await app(scope, receive, send_wrapper)

        try:
            response = await _post(
                probing,
                _envelope(
                    run_id=run_id,
                    nonce=nonce,
                    tool_call_id=tool_call_id,
                    arguments={"query": "источник"},
                ),
                authorization=f"Bearer {SECRET}",
            )
            assert response.status_code == 200
            body = response.json()
            _assert_success(body, run_id=run_id, nonce=nonce, tool_call_id=tool_call_id)
            assert seen["at_start"] is True
            rows = seen["rows"]
            assert isinstance(rows, list)
            assert len(rows) == 1
            row = rows[0]
            assert isinstance(row, HarnessSeamSource)
            assert row.run_id == UUID(run_id)
            assert row.tool_call_id == tool_call_id
            assert row.document_id == "doc-1"
            assert row.place == "стр. 3, тел. [PHONE]"
            stored = json.dumps(
                {
                    column.name: getattr(row, column.name)
                    for column in HarnessSeamSource.__table__.columns
                },
                ensure_ascii=False,
                default=str,
            )
            assert chunk not in stored
            assert "Кузнецов" not in stored
            assert "СЫРОЙ-ЧАНК" not in stored
            assert PHONE not in stored
            with seam_db.connect() as connection:
                raw = connection.execute(text("select * from harness_seam_sources")).mappings().one()
            raw_text = json.dumps(dict(raw), ensure_ascii=False, default=str)
            assert chunk not in raw_text
            assert "Кузнецов" not in raw_text
            assert PHONE not in raw_text
        finally:
            await harness.aclose()

    asyncio.run(scenario())


def test_должен_не_держать_блокировку_процесса_на_время_поиска(
    seam_db: Engine,
) -> None:
    """должен не держать блокировку процесса на время поиска: два разных run_id выполняются, не дожидаясь друг друга на общем замке."""

    async def scenario() -> None:
        key_a = "00000000-0000-4000-8000-0000000000ea"
        key_b = "00000000-0000-4000-8000-0000000000eb"
        run_a = "00000000-0000-4000-8000-0000000000f1"
        run_b = "00000000-0000-4000-8000-0000000000f2"
        _bind(seam_db, key=key_a, user_id="user-a", document_ids=("doc-a",))
        _bind(seam_db, key=key_b, user_id="user-b", document_ids=("doc-b",))
        documents = GatedDocuments()
        hub = FakeHub()
        hub.by_run[run_a] = key_a
        hub.by_run[run_b] = key_b
        app, harness = _app(seam_db, expected_bearer=SECRET, documents=documents, hub=hub)
        try:
            first, second = await asyncio.wait_for(
                asyncio.gather(
                    _post(
                        app,
                        _envelope(
                            run_id=run_a,
                            nonce="00000000-0000-4000-8000-0000000000ca",
                            tool_call_id="call_a",
                            arguments={"query": "первый"},
                        ),
                        authorization=f"Bearer {SECRET}",
                    ),
                    _post(
                        app,
                        _envelope(
                            run_id=run_b,
                            nonce="00000000-0000-4000-8000-0000000000cb",
                            tool_call_id="call_b",
                            arguments={"query": "второй"},
                        ),
                        authorization=f"Bearer {SECRET}",
                    ),
                ),
                timeout=3,
            )
            assert first.status_code == 200
            assert second.status_code == 200
            first_body = first.json()
            second_body = second.json()
            _assert_success(
                first_body,
                run_id=run_a,
                nonce="00000000-0000-4000-8000-0000000000ca",
                tool_call_id="call_a",
            )
            _assert_success(
                second_body,
                run_id=run_b,
                nonce="00000000-0000-4000-8000-0000000000cb",
                tool_call_id="call_b",
            )
            assert first_body["text"] == "текст-doc-a"
            assert second_body["text"] == "текст-doc-b"
            assert documents.entered == 2
            assert {call["query"] for call in documents.calls} == {"первый", "второй"}
            assert {call["user_id"] for call in documents.calls} == {"user-a", "user-b"}
        finally:
            await harness.aclose()

    asyncio.run(scenario())
