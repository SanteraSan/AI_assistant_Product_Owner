"""Вход POST /agent/documents. Старые /agent/chat и /rag/chat этим кодом не обслуживаются."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session

from app.dependencies.auth import get_current_user, require_user_id
from app.services.access_policy import UserContext
from app.services.harness_seam import HistoryReplica, SeamSession
from app.services.harness_seam.client import (
    DocumentsScreen,
    SeamSessions,
    ask_documents,
    screen_public,
)

logger = logging.getLogger(__name__)

DocumentId = Annotated[str, Field(min_length=1, max_length=128)]


class DocumentsHistoryItem(BaseModel):
    role: str = Field(min_length=1, max_length=32)
    content: str = Field(max_length=8000)


class DocumentsRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    history: list[DocumentsHistoryItem] = Field(default_factory=list, max_length=40)
    bucket_id: str | None = Field(default=None, max_length=64)
    active_file_id: str | None = Field(default=None, max_length=64)
    document_ids: list[DocumentId] = Field(default_factory=list, max_length=100)


class _AsyncSessions:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def call(self, fn: Callable[[Session], object]) -> object:
        async with self._factory() as session:
            return await session.run_sync(fn)


def create_harness_documents_router(
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    sessions: SeamSessions | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolve_user: Callable[..., UserContext] | None = None,
) -> APIRouter:
    if sessions is not None:
        opener = sessions
    elif session_factory is not None:
        opener = _AsyncSessions(session_factory)
    else:
        raise TypeError("session_factory")
    user_dependency = resolve_user if resolve_user is not None else get_current_user
    router = APIRouter(tags=["documents"])

    @router.post("/agent/documents")
    async def documents(
        payload: DocumentsRequest,
        user: UserContext = Depends(user_dependency),
    ) -> dict[str, object]:
        user_id = require_user_id(user)
        history = [HistoryReplica(item.role, item.content) for item in payload.history]
        # Токен сессии в связку не кладётся. Снимок собирает постановка из этих полей.
        seam_session = SeamSession(
            tenant_id=user.tenant_id,
            user_id=user_id,
            bucket_id=payload.bucket_id,
            active_file_id=payload.active_file_id,
            chat_document_ids=tuple(payload.document_ids),
            session_token="",
            model_query="",
        )
        try:
            screen = await ask_documents(
                opener,
                seam_session=seam_session,
                question=payload.message,
                history=history,
                transport=transport,
            )
        except Exception as exc:
            logger.error("экран документов не собран: %s", type(exc).__name__)
            screen = DocumentsScreen(
                run_id=None,
                final_text=None,
                sources=(),
                notices=(),
                error_code="failed",
            )
        return screen_public(screen)

    return router
