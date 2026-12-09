"""Клиент постановки и экран. Имена кейсов — из раздела SEAM-3c."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.routers.harness_documents import create_harness_documents_router
from app.services.access_policy import UserContext
from app.services.harness_seam import HistoryReplica, SeamSession, find_binding
from app.services.harness_seam.client import DocumentsScreen, ask_documents
from app.services.harness_seam.models import HarnessSeamBinding, HarnessSeamSource
from app.services.harness_seam.sources import record_source

HUB = "http://127.0.0.1:8787"
TOKEN = "test-secret-value"
NO_SEARCH_NOTE = "Поиска по документам не было."
TRUNCATION_NOTE = "История диалога обрезана."
FORBIDDEN_LEAK = "FINAL-SHOULD-NOT-LEAK-FORBIDDEN"
UNAVAILABLE_LEAK = "FINAL-SHOULD-NOT-LEAK-UNAVAILABLE"
MODEL_JSON = '{"tool_calls":[{"name":"rag_search","arguments":{"query":"сырой-json-модели"}}]}'
RAW_CHUNK = "СЫРОЙ-ЧАНК-НЕ-ДЛЯ-ЭКРАНА"


@compiles(JSONB, "sqlite")
def _compile_jsonb_as_json(type_, compiler, **kw):  # noqa: ANN001
    del type_, compiler, kw
    return "JSON"


class Database:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    async def call(self, fn: Callable[[Session], object]) -> object:
        session = Session(self._engine)
        try:
            return fn(session)
        finally:
            session.close()


@pytest.fixture()
def seam_db(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'seam.sqlite'}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    HarnessSeamBinding.metadata.create_all(
        engine,
        tables=[HarnessSeamBinding.__table__, HarnessSeamSource.__table__],
    )
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def hub_token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("HARNESS_API_TOKEN", TOKEN)
    return TOKEN


def _seam_session() -> SeamSession:
    return SeamSession(
        tenant_id="tenant-a",
        user_id="user-a",
        bucket_id="bucket-1",
        active_file_id="file-9",
        chat_document_ids=("doc-1",),
        session_token=TOKEN,
        model_query="поле-запроса-модели",
    )


def _documents_user() -> UserContext:
    return UserContext(tenant_id="tenant-a", user_id="user-a", roles=frozenset())


def _dump(screen: DocumentsScreen) -> str:
    return json.dumps(asdict(screen), ensure_ascii=False, sort_keys=True)


def _binding_visible(engine: Engine, key: str) -> bool:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "select idempotency_key from harness_seam_bindings "
                "where idempotency_key = :key"
            ),
            {"key": key},
        ).one_or_none()
    return row is not None


def _check_post(request: httpx.Request, body: Mapping[str, object]) -> None:
    assert str(request.url) == f"{HUB}/v1/runs"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    assert body["agent_slug"] == "documents"
    assert "chat_id" not in body
    assert isinstance(body["idempotency_key"], str)
    uuid.UUID(body["idempotency_key"])
    assert isinstance(body["message"], str)


def _view(
    run_id: str,
    *,
    status: str,
    final_text: str | None,
    error: str | None,
    idempotency_key: str,
    steps: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "run": {
            "id": run_id,
            "status": status,
            "error": error,
            "final_text": final_text,
            "idempotency_key": idempotency_key,
        },
        "steps": steps,
    }


def _tool_step(error: str | None, excerpt: str | None) -> dict[str, object]:
    return {
        "kind": "tool_result",
        "tool_name": "rag_search",
        "error": error,
        "response_excerpt": excerpt,
    }


def _ask(
    engine: Engine,
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    question: str,
    history: list[HistoryReplica] | None = None,
) -> DocumentsScreen:
    screen = asyncio.run(
        ask_documents(
            Database(engine),
            seam_session=_seam_session(),
            question=question,
            history=[] if history is None else history,
            transport=httpx.MockTransport(handler),
        )
    )
    assert isinstance(screen, DocumentsScreen)
    return screen


def test_должен_поставить_запуск_только_после_коммита_связки(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен поставить запуск только после коммита связки."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c1"
    question = "Когда придёт поставка?"
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            key = str(body["idempotency_key"])
            seen["visible"] = _binding_visible(seam_db, key)
            seen["key"] = key
            seen["message"] = body["message"]
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        assert request.method == "GET"
        assert str(request.url) == f"{HUB}/v1/runs/{run_id}"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text="Срок в документе.",
                error=None,
                idempotency_key=str(seen["key"]),
                steps=[_tool_step(None, "выдержка")],
            ),
        )

    screen = _ask(seam_db, handler, question=question)
    assert seen["visible"] is True
    assert seen["message"] == question
    assert screen.run_id == run_id
    with Session(seam_db) as session:
        stored = find_binding(session, str(seen["key"]))
    assert stored is not None
    assert stored.run_id == uuid.UUID(run_id)
    assert stored.user_id == "user-a"


def test_должен_повторить_потерянный_ответ_тем_же_ключом_и_не_создать_второй(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен повторить потерянный ответ тем же ключом и не создать второй."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c2"
    posts: list[str] = []
    created: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            key = str(body["idempotency_key"])
            posts.append(key)
            if key not in created:
                created[key] = run_id
            if len(posts) == 1:
                raise httpx.RemoteProtocolError("response lost")
            return httpx.Response(
                200,
                json={"id": created[key], "reason": "replay", "status": "queued"},
            )
        assert str(request.url) == f"{HUB}/v1/runs/{run_id}"
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text="повтор",
                error=None,
                idempotency_key=posts[0],
                steps=[_tool_step(None, "выдержка")],
            ),
        )

    screen = _ask(seam_db, handler, question="Повтори постановку")
    assert len(posts) == 2
    assert posts[0] == posts[1]
    assert len(created) == 1
    assert screen.run_id == run_id
    with Session(seam_db) as session:
        stored = find_binding(session, posts[0])
    assert stored is not None
    assert stored.run_id == uuid.UUID(run_id)
    with seam_db.connect() as connection:
        count = connection.execute(text("select count(*) from harness_seam_bindings")).scalar_one()
    assert int(count) == 1


def test_должен_показать_ошибку_если_хаб_не_ответил_и_не_начать_поиск(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен показать ошибку, если хаб не ответил, и не начать поиск."""
    del hub_token
    posts: list[str] = []
    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            gets.append(str(request.url))
            raise AssertionError("поиск и опрос без run_id")
        body = json.loads(request.content.decode("utf-8"))
        assert isinstance(body, dict)
        _check_post(request, body)
        key = str(body["idempotency_key"])
        posts.append(key)
        assert _binding_visible(seam_db, key) is True
        raise httpx.ConnectError("hub down")

    screen = _ask(seam_db, handler, question="Хаб молчит")
    assert len(posts) == 3
    assert len(set(posts)) == 1
    assert gets == []
    assert screen.run_id is None
    assert screen.final_text is None
    assert screen.error_code == "hub_silent"
    assert screen.sources == ()
    with Session(seam_db) as session:
        stored = find_binding(session, posts[0])
    assert stored is not None
    assert stored.run_id is None
    with seam_db.connect() as connection:
        sources = connection.execute(text("select count(*) from harness_seam_sources")).scalar_one()
    assert int(sources) == 0
    assert "hub down" not in _dump(screen)


def test_должен_показать_источники_двух_поисков_без_дубля_одного_документа(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен показать источники двух поисков без дубля одного документа."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c4"
    gets: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            with Session(seam_db) as session:
                record_source(
                    session,
                    run_id=uuid.UUID(run_id),
                    tool_call_id="call-1",
                    document_id="doc-a",
                    place="место-a",
                    chunk_text=RAW_CHUNK,
                )
                record_source(
                    session,
                    run_id=uuid.UUID(run_id),
                    tool_call_id="call-1",
                    document_id="doc-b",
                    place="место-b",
                    chunk_text=RAW_CHUNK + "-b",
                )
                record_source(
                    session,
                    run_id=uuid.UUID(run_id),
                    tool_call_id="call-2",
                    document_id="doc-b",
                    place="место-b2",
                    chunk_text=RAW_CHUNK + "-b2",
                )
                record_source(
                    session,
                    run_id=uuid.UUID(run_id),
                    tool_call_id="call-2",
                    document_id="doc-c",
                    place="место-c",
                    chunk_text=RAW_CHUNK + "-c",
                )
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        gets.append(str(request.url))
        assert str(request.url) == f"{HUB}/v1/runs/{run_id}"
        status = "running" if len(gets) == 1 else "succeeded"
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status=status,
                final_text="Ответ по двум поискам.",
                error=None,
                idempotency_key="key",
                steps=[
                    _tool_step(None, "первый поиск"),
                    _tool_step(None, "второй поиск"),
                ],
            ),
        )

    screen = _ask(seam_db, handler, question="Какие два документа?")
    assert len(gets) >= 2
    ids = [item.document_id for item in screen.sources]
    assert ids == ["doc-a", "doc-b", "doc-c"]
    assert len(ids) == len(set(ids))
    dumped = _dump(screen)
    assert RAW_CHUNK not in dumped
    assert screen.final_text == "Ответ по двум поискам."
    assert screen.error_code is None


def test_должен_при_forbidden_без_успешного_поиска_скрыть_final_text(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен при forbidden без успешного поиска скрыть final_text."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c5"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text=FORBIDDEN_LEAK,
                error=None,
                idempotency_key="key",
                steps=[_tool_step("нет связки", "нет связки")],
            ),
        )

    screen = _ask(seam_db, handler, question="Чужой запуск")
    assert screen.error_code == "forbidden"
    assert screen.final_text is None
    assert screen.sources == ()
    assert FORBIDDEN_LEAK not in _dump(screen)
    assert NO_SEARCH_NOTE not in screen.notices


def test_должен_при_unavailable_без_успешного_поиска_скрыть_final_text(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен при unavailable без успешного поиска скрыть final_text."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c6"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text=UNAVAILABLE_LEAK,
                error=None,
                idempotency_key="key",
                steps=[_tool_step("хаб не ответил", "хаб не ответил")],
            ),
        )

    screen = _ask(seam_db, handler, question="Хаб инструмента молчит")
    assert screen.error_code == "unavailable"
    assert screen.final_text is None
    assert screen.sources == ()
    assert UNAVAILABLE_LEAK not in _dump(screen)
    assert NO_SEARCH_NOTE not in screen.notices


def test_должен_при_отсутствии_поиска_показать_пометку(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен при отсутствии поиска показать пометку."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c7"
    answer = "Текст модели без вызова поиска"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text=answer,
                error=None,
                idempotency_key="key",
                steps=[],
            ),
        )

    screen = _ask(seam_db, handler, question="Ответь без поиска")
    assert screen.final_text == answer
    assert screen.error_code is None
    assert screen.sources == ()
    assert NO_SEARCH_NOTE in screen.notices


def test_должен_при_parse_error_показать_короткий_код_не_json_из_текста_модели(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен при parse_error показать короткий код, не JSON из текста модели."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c8"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="failed",
                final_text=MODEL_JSON,
                error="parse_error",
                idempotency_key="key",
                steps=[
                    {
                        "kind": "parse_error",
                        "tool_name": None,
                        "error": "parse_error",
                        "response_excerpt": MODEL_JSON,
                    }
                ],
            ),
        )

    screen = _ask(seam_db, handler, question="Сломанный JSON")
    assert screen.error_code == "parse_error"
    assert screen.final_text is None
    dumped = _dump(screen)
    assert "сырой-json-модели" not in dumped
    assert "tool_calls" not in dumped
    assert "Traceback" not in dumped
    assert MODEL_JSON not in dumped


def test_должен_показать_фразу_об_обрезке_если_история_не_влезла(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен показать фразу об обрезке, если история не влезла."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003c9"
    question = "ЦЕЛИКОМ-" + ("В" * 4000)
    oldest = "СТАРАЯ-РЕПЛИКА-" + ("А" * 3000)
    history = [
        HistoryReplica("user", oldest),
        HistoryReplica("assistant", "СРЕДНЯЯ-РЕПЛИКА-" + ("Б" * 2000)),
        HistoryReplica("user", "НОВАЯ-РЕПЛИКА-" + ("В" * 100)),
    ]
    posted: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            posted["message"] = str(body["message"])
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text="Короткий ответ.",
                error=None,
                idempotency_key="key",
                steps=[_tool_step(None, "выдержка")],
            ),
        )

    screen = _ask(seam_db, handler, question=question, history=history)
    assert TRUNCATION_NOTE in screen.notices
    assert question in posted["message"]
    assert oldest not in posted["message"]
    assert len(posted["message"]) <= 8000


def test_должен_не_вызвать_старый_agent_chat(
    seam_db: Engine,
    hub_token: str,
) -> None:
    """должен не вызвать старый /agent/chat."""
    del hub_token
    run_id = "00000000-0000-4000-8000-0000000003ca"
    calls = {"agent_chat": 0, "hub": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        assert "/agent/chat" not in str(request.url)
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            assert isinstance(body, dict)
            _check_post(request, body)
            calls["hub"] += 1
            return httpx.Response(
                201,
                json={"id": run_id, "reason": "created", "status": "queued"},
            )
        return httpx.Response(
            200,
            json=_view(
                run_id,
                status="succeeded",
                final_text="Экран документов.",
                error=None,
                idempotency_key="key",
                steps=[],
            ),
        )

    app = FastAPI()

    @app.post("/agent/chat")
    async def agent_chat() -> dict[str, str]:
        calls["agent_chat"] += 1
        return {"response": "old-agent"}

    app.include_router(
        create_harness_documents_router(
            sessions=Database(seam_db),
            transport=httpx.MockTransport(handler),
            resolve_user=_documents_user,
        )
    )

    async def _post() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://taskflow") as client:
            return await client.post("/agent/documents", json={"message": "Какие сроки?"})

    response = asyncio.run(_post())
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict)
    assert calls["agent_chat"] == 0
    assert calls["hub"] == 1
    assert payload["run_id"] == run_id
    assert payload["final_text"] == "Экран документов."
    assert NO_SEARCH_NOTE in payload["notices"]
    assert "old-agent" not in response.text
    assert "/agent/chat" not in response.text
