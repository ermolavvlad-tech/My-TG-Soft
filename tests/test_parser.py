from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from telethon import TelegramClient, functions, types
from telethon.errors import FloodWaitError

from tg_parser_bot.database import Database
from tg_parser_bot.models import ParseFilters, ParseMode, ParseOptions
from tg_parser_bot.parser import ParseCancelled, ParseTargetError, Progress, TelegramParser


class FakeMessage:
    def __init__(self, message_id: int, sender: types.User, text: str) -> None:
        self.id = message_id
        self.sender = sender
        self.message = text
        self.date = datetime(2026, 7, 1, tzinfo=UTC)

    async def get_sender(self) -> types.User:
        return self.sender


class FakeClient:
    def __init__(self) -> None:
        self.target = types.Channel(
            id=100,
            title="Test group",
            photo=types.ChatPhotoEmpty(),
            date=datetime(2026, 1, 1, tzinfo=UTC),
            megagroup=True,
            access_hash=123,
        )
        self.alice = types.User(
            id=1,
            access_hash=11,
            first_name="Анна",
            username="anna",
            premium=True,
        )
        self.bob = types.User(
            id=2,
            access_hash=22,
            first_name="Боб",
            username="bob",
            premium=False,
        )

    async def get_entity(self, _: str) -> types.Channel:
        return self.target

    async def iter_participants(self, _: Any) -> AsyncIterator[types.User]:
        yield self.alice

    async def iter_messages(self, _: Any, *, limit: int) -> AsyncIterator[FakeMessage]:
        assert limit == 100
        yield FakeMessage(10, self.alice, "По рекламе пишите anna@example.com")
        yield FakeMessage(9, self.bob, "Обычное сообщение")

    async def __call__(self, request: Any) -> Any:
        if isinstance(request, functions.users.GetFullUserRequest):
            user_id = request.id.id
            bio = "Связь: +7 999 123-45-67" if user_id == 1 else None
            return SimpleNamespace(full_user=SimpleNamespace(about=bio))
        if isinstance(request, functions.photos.GetUserPhotosRequest):
            user_id = request.user_id.id
            return SimpleNamespace(count=3 if user_id == 1 else 0, photos=[])
        raise AssertionError(f"Unexpected request: {request!r}")


@pytest.mark.asyncio
async def test_hybrid_parser_merges_sources_and_enriches(database: Database) -> None:
    fake = FakeClient()
    options = ParseOptions(
        target="@test",
        mode=ParseMode.HYBRID,
        message_limit=100,
        max_users=10,
        filters=ParseFilters(premium=True, min_photos=1),
    )
    job_id = database.create_job(42, options)
    parser = TelegramParser(
        cast(TelegramClient, fake),
        database,
        request_delay_seconds=0,
    )

    result = await parser.parse(job_id, options)
    rows = database.list_job_results(job_id)

    assert result.discovered == 2
    assert result.processed == 2
    assert result.matched == 1
    alice = next(row for row in rows if row["telegram_user_id"] == 1)
    assert set(alice["sources"]) == {"participant", "message_author"}
    assert alice["photos_count"] == 3
    assert alice["gender"] == "female"
    assert {item["value"] for item in alice["contacts"]} == {
        "anna@example.com",
        "+79991234567",
    }


@pytest.mark.asyncio
async def test_parser_rejects_user_as_target(database: Database) -> None:
    fake = FakeClient()
    fake.target = fake.alice  # type: ignore[assignment]
    options = ParseOptions(target="@anna", mode=ParseMode.MESSAGES, message_limit=100)
    job_id = database.create_job(42, options)
    parser = TelegramParser(cast(TelegramClient, fake), database, request_delay_seconds=0)

    with pytest.raises(ParseTargetError, match="группой"):
        await parser.parse(job_id, options)


@pytest.mark.asyncio
async def test_empty_history_completes_with_actionable_warning(database: Database) -> None:
    class EmptyClient(FakeClient):
        async def iter_messages(self, _: Any, *, limit: int) -> AsyncIterator[FakeMessage]:
            if False:
                yield FakeMessage(1, self.alice, "")

    fake = EmptyClient()
    options = ParseOptions(target="@empty", mode=ParseMode.MESSAGES, message_limit=100)
    job_id = database.create_job(42, options)
    parser = TelegramParser(cast(TelegramClient, fake), database, request_delay_seconds=0)

    result = await parser.parse(job_id, options)

    assert result.discovered == 0
    assert any("не найдено" in warning for warning in result.warnings)


@pytest.mark.asyncio
async def test_user_cap_still_scans_activity_for_already_discovered_users(
    database: Database,
) -> None:
    class CappedClient(FakeClient):
        async def iter_messages(self, _: Any, *, limit: int) -> AsyncIterator[FakeMessage]:
            yield FakeMessage(10, self.bob, "Новое лицо сверх лимита")
            yield FakeMessage(9, self.alice, "Сообщение уже найденного участника")

    fake = CappedClient()
    options = ParseOptions(
        target="@capped",
        mode=ParseMode.HYBRID,
        message_limit=100,
        max_users=1,
    )
    job_id = database.create_job(42, options)
    parser = TelegramParser(cast(TelegramClient, fake), database, request_delay_seconds=0)

    result = await parser.parse(job_id, options)
    rows = database.list_job_results(job_id)

    assert result.discovered == 1
    assert [row["telegram_user_id"] for row in rows] == [1]
    assert rows[0]["message_count"] == 1


@pytest.mark.asyncio
async def test_flood_wait_can_be_cancelled(database: Database) -> None:
    class FloodClient(FakeClient):
        async def __call__(self, request: Any) -> Any:
            raise FloodWaitError(request, capture=60)

    fake = FloodClient()
    options = ParseOptions(target="@flood", mode=ParseMode.MESSAGES, message_limit=100)
    job_id = database.create_job(42, options)
    parser = TelegramParser(cast(TelegramClient, fake), database, request_delay_seconds=0)
    cancel_event = asyncio.Event()

    async def progress(snapshot: Progress) -> None:
        if snapshot.stage == "flood_wait":
            cancel_event.set()

    with pytest.raises(ParseCancelled):
        await parser.parse(job_id, options, cancel_event=cancel_event, progress=progress)
