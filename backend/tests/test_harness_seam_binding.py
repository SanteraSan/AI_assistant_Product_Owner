"""Связка, текст постановки и маска. Имена кейсов — из раздела SEAM-3a."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session

from app.services.harness_seam import (
    HistoryReplica,
    SeamRefusal,
    SeamSession,
    assemble_message,
    find_binding,
    mask_chunk,
    record_source,
    submit_documents_question,
)
from app.services.harness_seam.models import HarnessSeamBinding, HarnessSeamSource

MESSAGE_LIMIT = 8000


@compiles(JSONB, "sqlite")
def _compile_jsonb_as_json(type_, compiler, **kw):  # noqa: ANN001
    del type_, compiler, kw
    return "JSON"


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


def _seam_session(
    *,
    user_id: str = "user-a",
    tenant_id: str = "tenant-a",
    session_token: str = "test-secret-value",
    model_query: str = "поле-запроса-модели",
) -> SeamSession:
    return SeamSession(
        tenant_id=tenant_id,
        user_id=user_id,
        bucket_id="bucket-1",
        active_file_id="file-9",
        chat_document_ids=("doc-1", "doc-2"),
        session_token=session_token,
        model_query=model_query,
    )


def _long_history() -> tuple[str, list[HistoryReplica], str, str, str]:
    question = "ЦЕЛИКОМ-" + ("В" * 4000)
    oldest = "СТАРАЯ-РЕПЛИКА-" + ("А" * 3000)
    middle = "СРЕДНЯЯ-РЕПЛИКА-" + ("Б" * 2000)
    newest = "НОВАЯ-РЕПЛИКА-" + ("В" * 100)
    history = [
        HistoryReplica("user", oldest),
        HistoryReplica("assistant", middle),
        HistoryReplica("user", newest),
    ]
    return question, history, oldest, middle, newest


def _binding_count(engine: Engine) -> int:
    with engine.connect() as connection:
        count = connection.execute(text("select count(*) from harness_seam_bindings")).scalar_one()
    return int(count)


def _row_text(row: Mapping[str, object]) -> str:
    return json.dumps(dict(row), ensure_ascii=False, default=str, sort_keys=True)


def test_должен_отказать_если_вопрос_длиннее_8000_символов_и_не_создать_связку(
    seam_db: Engine,
) -> None:
    """должен отказать, если вопрос длиннее 8000 символов, и не создать связку."""
    question = "я" * (MESSAGE_LIMIT + 1)
    with pytest.raises(SeamRefusal) as assembled:
        assemble_message(question, [])
    assert assembled.value.code == "question_too_long"

    with Session(seam_db) as session:
        with pytest.raises(SeamRefusal) as posted:
            submit_documents_question(
                session,
                seam_session=_seam_session(),
                question=question,
                history=[HistoryReplica("user", "старая реплика")],
                idempotency_key=str(uuid.uuid4()),
            )
        assert posted.value.code == "question_too_long"

    assert _binding_count(seam_db) == 0


def test_должен_сохранить_вопрос_целиком_и_снять_старую_реплику_с_начала_истории() -> None:
    """должен сохранить вопрос целиком и снять старую реплику с начала истории."""
    question, history, oldest, middle, newest = _long_history()
    assert len(question) <= MESSAGE_LIMIT

    assembled = assemble_message(question, history)

    expected = f"{question}\n\nassistant: {middle}\nuser: {newest}"
    assert len(expected) <= MESSAGE_LIMIT
    assert assembled.message == expected
    assert assembled.message[: len(question)] == question
    assert oldest not in assembled.message
    assert f"assistant: {middle}" in assembled.message
    assert f"user: {newest}" in assembled.message
    assert assembled.history_truncated is True


def test_должен_поставить_метки_ролей_и_флаг_что_история_обрезана() -> None:
    """должен поставить метки ролей и флаг, что история обрезана."""
    short = assemble_message(
        "Короткий вопрос",
        [
            HistoryReplica("user", "ранее"),
            HistoryReplica("assistant", "ответ"),
        ],
    )
    assert short.history_truncated is False
    assert short.message == "Короткий вопрос\n\nuser: ранее\nassistant: ответ"

    question, history, oldest, _middle, _newest = _long_history()
    trimmed = assemble_message(question, history)
    assert trimmed.history_truncated is True
    assert "user: " in trimmed.message
    assert "assistant: " in trimmed.message
    assert oldest not in trimmed.message
    assert len(trimmed.message) <= MESSAGE_LIMIT


def test_должен_закоммитить_связку_до_возврата_постановки(seam_db: Engine) -> None:
    """должен закоммитить связку до возврата постановки."""
    key = str(uuid.uuid4())
    observed: dict[str, tuple[str, str] | None] = {"row": None}

    with Session(seam_db) as session:

        @event.listens_for(session, "after_commit")
        def _after_commit(sync_session: Session) -> None:
            del sync_session
            with seam_db.connect() as connection:
                row = connection.execute(
                    text(
                        "select idempotency_key, user_id from harness_seam_bindings "
                        "where idempotency_key = :key"
                    ),
                    {"key": key},
                ).one_or_none()
            observed["row"] = None if row is None else (str(row[0]), str(row[1]))

        result = submit_documents_question(
            session,
            seam_session=_seam_session(),
            question="Когда придёт поставка?",
            history=[],
            idempotency_key=key,
        )
        assert observed["row"] == (key, "user-a")
        assert result.idempotency_key == key


def test_должен_найти_связку_по_ключу_когда_run_id_ещё_пустой(seam_db: Engine) -> None:
    """должен найти связку по ключу, когда run_id ещё пустой."""
    key = str(uuid.uuid4())
    with Session(seam_db) as session:
        submit_documents_question(
            session,
            seam_session=_seam_session(),
            question="Какие документы в этом чате?",
            history=[],
            idempotency_key=key,
        )
        found = find_binding(session, key)

    assert found is not None
    assert found.idempotency_key == key
    assert found.run_id is None
    assert found.tenant_id == "tenant-a"
    assert found.user_id == "user-a"
    assert found.scope_snapshot == {
        "bucket_id": "bucket-1",
        "active_file_id": "file-9",
        "document_ids": ["doc-1", "doc-2"],
    }
    assert "поле-запроса-модели" not in json.dumps(found.scope_snapshot, ensure_ascii=False)


def test_должен_отказать_повторному_ключу_с_другим_человеком(seam_db: Engine) -> None:
    """должен отказать повторному ключу с другим человеком."""
    key = str(uuid.uuid4())
    with Session(seam_db) as session:
        submit_documents_question(
            session,
            seam_session=_seam_session(user_id="user-a"),
            question="Первый вопрос",
            history=[],
            idempotency_key=key,
        )
        with pytest.raises(SeamRefusal) as refused:
            submit_documents_question(
                session,
                seam_session=_seam_session(user_id="user-b"),
                question="Чужой вопрос",
                history=[],
                idempotency_key=key,
            )
        assert refused.value.code == "binding_user_mismatch"
        session.rollback()
        found = find_binding(session, key)

    assert found is not None
    assert found.user_id == "user-a"
    assert found.tenant_id == "tenant-a"
    assert _binding_count(seam_db) == 1


def test_должен_заменить_телефон_почту_и_длинный_номер_на_PHONE_EMAIL_и_NUMBER() -> None:
    """должен заменить телефон, почту и длинный номер на [PHONE], [EMAIL] и [NUMBER]."""
    chunk = (
        "Позвоните +7 (999) 123-45-67, почта ivan.petrov@example.com, "
        "счёт 998877665544, код 12345678901."
    )
    assert mask_chunk(chunk) == (
        "Позвоните [PHONE], почта [EMAIL], счёт [NUMBER], код 12345678901."
    )


def test_должен_оставить_фамилию_из_вопроса_без_маски_потому_что_маска_вопроса_не_вызывается(
    seam_db: Engine,
) -> None:
    """должен оставить фамилию из вопроса без маски, потому что маска вопроса не вызывается."""
    question = "Найди договор на фамилию Смирнов, телефон +7 (999) 123-45-67"
    assembled = assemble_message(question, [])
    assert assembled.message == question
    assert "Смирнов" in assembled.message
    assert "+7 (999) 123-45-67" in assembled.message

    masked_if_called = mask_chunk(question)
    assert "Смирнов" in masked_if_called
    assert "[PHONE]" in masked_if_called
    assert "+7 (999) 123-45-67" not in masked_if_called

    with Session(seam_db) as session:
        posted = submit_documents_question(
            session,
            seam_session=_seam_session(),
            question=question,
            history=[],
            idempotency_key=str(uuid.uuid4()),
        )
    assert posted.message == question
    assert "Смирнов" in posted.message
    assert "+7 (999) 123-45-67" in posted.message


def test_должен_не_положить_сырой_чанк_в_таблицу_источников(seam_db: Engine) -> None:
    """должен не положить сырой чанк в таблицу источников."""
    run_id = uuid.uuid4()
    chunk_text = "СЫРОЙ-ЧАНК фамилия Кузнецов телефон +7 (999) 000-11-22"
    with Session(seam_db) as session:
        record_source(
            session,
            run_id=run_id,
            tool_call_id="call-1",
            document_id="doc-1",
            place="стр. 4, тел. +7 (999) 123-45-67",
            chunk_text=chunk_text,
        )
        with pytest.raises(IntegrityError):
            record_source(
                session,
                run_id=run_id,
                tool_call_id="call-1",
                document_id="doc-1",
                place="повтор",
                chunk_text=chunk_text,
            )

    with seam_db.connect() as connection:
        columns = {
            str(item[1])
            for item in connection.execute(text("PRAGMA table_info(harness_seam_sources)"))
        }
        row = connection.execute(text("select * from harness_seam_sources")).mappings().one()

    assert columns == {"id", "run_id", "tool_call_id", "document_id", "place"}
    assert row["document_id"] == "doc-1"
    assert row["tool_call_id"] == "call-1"
    assert row["place"] == "стр. 4, тел. [PHONE]"
    stored = _row_text(row)
    assert "СЫРОЙ-ЧАНК" not in stored
    assert "Кузнецов" not in stored
    assert "+7 (999) 000-11-22" not in stored
    assert "+7 (999) 123-45-67" not in stored


def test_должен_не_записать_в_связку_токен_сессии(seam_db: Engine) -> None:
    """должен не записать в связку токен сессии."""
    question = "Когда придёт поставка по фамилии Орлов?"
    with Session(seam_db) as session:
        submit_documents_question(
            session,
            seam_session=_seam_session(
                session_token="test-secret-value",
                model_query="поле-запроса-модели",
            ),
            question=question,
            history=[],
            idempotency_key=str(uuid.uuid4()),
        )

    with seam_db.connect() as connection:
        columns = {
            str(item[1])
            for item in connection.execute(text("PRAGMA table_info(harness_seam_bindings)"))
        }
        row = connection.execute(text("select * from harness_seam_bindings")).mappings().one()

    assert columns == {
        "idempotency_key",
        "run_id",
        "tenant_id",
        "user_id",
        "scope_snapshot",
        "created_at",
    }
    stored = _row_text(row)
    assert "test-secret-value" not in stored
    assert "поле-запроса-модели" not in stored
    assert question not in stored
