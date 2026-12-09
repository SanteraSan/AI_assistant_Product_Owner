"""Отдельное приложение инструмента. Слушает только 127.0.0.1, не публичный API."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from typing import Iterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session
from uvicorn import Config, Server

from app.services.harness_seam.search_bridge import (
    BoundUserSearch,
    DocumentSearch,
    run_rag_search,
)

CONTRACT = "harness.tool.v2"
TOOL_HOST = "127.0.0.1"
BODY_LIMIT = 32 * 1024
_BEARER_PREFIX = "Bearer "
_ALLOWED_FIELDS = frozenset(
    {
        "contract",
        "run_id",
        "tool_call_id",
        "agent_id",
        "service",
        "name",
        "arguments",
        "nonce",
    }
)
_BANNED_KEYS = frozenset({"__proto__", "constructor", "prototype"})
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TOOL_CALL_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SCAN_DEPTH_MAX = 32


@dataclass(frozen=True)
class _Call:
    run_id: str
    nonce: str
    tool_call_id: str
    query: str


@dataclass(frozen=True)
class _Reject:
    status_code: int
    reason: str


class AsyncSessionRunner:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def call(self, fn: Callable[[Session], object]) -> object:
        async with self._session_factory() as session:
            return await session.run_sync(fn)


class _QuietServer(Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        # Сигналы остаются у публичного uvicorn. Этот сервер их не перехватывает.
        yield


@dataclass
class ToolListener:
    server: _QuietServer
    task: asyncio.Task[None]
    client: httpx.AsyncClient


def create_tool_app(
    *,
    expected_bearer: str,
    session_runner: object,
    document_search: DocumentSearch,
    harness_client: httpx.AsyncClient,
    harness_token: str | None = None,
) -> FastAPI:
    # Отдельный токен постановки. Без него остаётся bearer сервиса.
    token = expected_bearer if harness_token is None else harness_token
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/v1/tools/rag_search")
    async def rag_search(request: Request) -> JSONResponse:
        if not _bearer_matches(expected_bearer, request.headers.get("authorization")):
            return JSONResponse({"reason": "unauthorized"}, status_code=401)
        started = perf_counter()
        parsed = await _read_call(request)
        if isinstance(parsed, _Reject):
            return JSONResponse({"reason": parsed.reason}, status_code=parsed.status_code)
        if not hasattr(session_runner, "call"):
            raise TypeError("session_runner")
        body = await run_rag_search(
            session_runner=session_runner,
            document_search=document_search,
            harness_client=harness_client,
            harness_token=token,
            run_id=parsed.run_id,
            nonce=parsed.nonce,
            tool_call_id=parsed.tool_call_id,
            query=parsed.query,
            started=started,
        )
        return JSONResponse(body)

    return app


def _bearer_matches(expected: str, header_value: str | None) -> bool:
    """SHA-256 обоих значений, затем сравнение буферов одной длины.

    Пустой ожидаемый секрет не пускает никого. Строки секрета между собой не сравниваются.
    """

    if header_value is None or len(expected) == 0:
        return False
    if len(header_value) < len(_BEARER_PREFIX) or not header_value.startswith(_BEARER_PREFIX):
        return False
    presented = header_value[len(_BEARER_PREFIX) :]
    expected_digest = hashlib.sha256(expected.encode("utf-8")).digest()
    presented_digest = hashlib.sha256(presented.encode("utf-8")).digest()
    return hmac.compare_digest(expected_digest, presented_digest)


async def _read_call(request: Request) -> _Call | _Reject:
    declared = request.headers.get("content-length")
    if declared is not None and (len(declared) > 10 or not declared.isdigit() or int(declared) > BODY_LIMIT):
        return _Reject(413, "payload_too_large")
    raw = await request.body()
    if len(raw) > BODY_LIMIT:
        return _Reject(413, "payload_too_large")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return _Reject(400, "invalid_envelope")
    if not isinstance(payload, dict) or _banned(payload, 0):
        return _Reject(400, "unknown_field" if isinstance(payload, dict) else "invalid_envelope")
    if any(key not in _ALLOWED_FIELDS for key in payload):
        return _Reject(400, "unknown_field")
    contract = payload.get("contract")
    header = request.headers.get("x-contract-version")
    if contract != CONTRACT or header != CONTRACT:
        return _Reject(400, "unsupported_version")
    run_id = payload.get("run_id")
    nonce = payload.get("nonce")
    tool_call_id = payload.get("tool_call_id")
    agent_id = payload.get("agent_id")
    arguments = payload.get("arguments")
    if (
        not isinstance(run_id, str)
        or not isinstance(nonce, str)
        or not isinstance(tool_call_id, str)
        or not isinstance(agent_id, str)
        or not isinstance(arguments, dict)
        or payload.get("service") != "taskflow"
        or payload.get("name") != "rag_search"
        or not _uuid(run_id)
        or not _uuid(nonce)
        or not _uuid(agent_id)
        or not _tool_call_id(tool_call_id)
    ):
        return _Reject(400, "invalid_envelope")
    query = arguments.get("query")
    if not isinstance(query, str) or not 1 <= len(query) <= 4000:
        return _Reject(400, "invalid_envelope")
    return _Call(run_id=run_id, nonce=nonce, tool_call_id=tool_call_id, query=query)


def _uuid(value: str) -> bool:
    return len(value) == 36 and _UUID_RE.fullmatch(value) is not None


def _tool_call_id(value: str) -> bool:
    return len(value) <= 128 and _TOOL_CALL_RE.fullmatch(value) is not None


def _banned(value: object, depth: int) -> bool:
    if depth > _SCAN_DEPTH_MAX:
        return True
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key in _BANNED_KEYS or _banned(item, depth + 1):
                return True
        return False
    if isinstance(value, list):
        return any(_banned(item, depth + 1) for item in value)
    return False


def _configured_text(settings: object, attribute: str, env_name: str, default: str = "") -> str:
    raw = getattr(settings, attribute, None)
    if isinstance(raw, str) and len(raw) > 0:
        return raw
    return os.environ.get(env_name, default)


def _tool_port(settings: object) -> int | None:
    raw = getattr(settings, "harness_seam_tool_port", None)
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        raw = os.environ.get("HARNESS_SEAM_TOOL_PORT", "")
    if raw is None or str(raw).strip() == "":
        return None
    text = str(raw).strip()
    if len(text) > 5 or not text.isdigit():
        raise ValueError("порт инструмента вне диапазона")
    port = int(text)
    if port < 1 or port > 65535:
        raise ValueError("порт инструмента вне диапазона")
    return port


async def start_seam_tool_listener(
    *,
    settings: object,
    session_factory: async_sessionmaker[AsyncSession],
    bucket_service: object,
    rag_service: object,
) -> ToolListener | None:
    """Второй сервер процесса. Хост только 127.0.0.1, порт из конфигурации."""

    port = _tool_port(settings)
    if port is None:
        return None
    base_url = _configured_text(
        settings,
        "harness_api_base_url",
        "HARNESS_API_BASE_URL",
        "http://127.0.0.1:8787",
    ).strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ValueError("адрес API HARNESS должен быть http")
    client = httpx.AsyncClient(base_url=base_url, timeout=5.0, follow_redirects=False)
    app = create_tool_app(
        expected_bearer=_configured_text(settings, "taskflow_service_bearer", "TASKFLOW_SERVICE_BEARER"),
        session_runner=AsyncSessionRunner(session_factory),
        document_search=BoundUserSearch(bucket_service=bucket_service, rag_service=rag_service),
        harness_client=client,
        harness_token=_configured_text(settings, "harness_api_token", "HARNESS_API_TOKEN"),
    )
    server = _QuietServer(
        Config(
            app=app,
            host=TOOL_HOST,
            port=port,
            log_level="warning",
            access_log=False,
        )
    )
    task = asyncio.create_task(server.serve(), name="seam-rag-search")
    return ToolListener(server=server, task=task, client=client)


async def stop_seam_tool_listener(listener: ToolListener | None) -> None:
    if listener is None:
        return
    listener.server.should_exit = True
    await listener.task
    await listener.client.aclose()
