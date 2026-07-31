from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from telethon import TelegramClient, types

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.models import JobStatus, ParseMode, ParseOptions
from tg_parser_bot.parser import Progress
from tg_parser_bot.telegram_client import TelegramClientManager
from tg_parser_bot.worker import JobManager


class BlockingTelegram:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_client(self) -> None:
        self.started.set()
        await self.release.wait()


class EmptyClient:
    def __init__(self) -> None:
        self.target = types.Channel(
            id=100,
            title="Empty group",
            photo=types.ChatPhotoEmpty(),
            date=datetime(2026, 1, 1, tzinfo=UTC),
            megagroup=True,
            access_hash=123,
        )

    async def get_entity(self, _: str) -> types.Channel:
        return self.target

    async def iter_messages(self, _: Any, *, limit: int) -> AsyncIterator[Any]:
        if False:
            yield None


class EmptyTelegram:
    def __init__(self) -> None:
        self.client = EmptyClient()

    async def get_client(self) -> TelegramClient:
        return cast(TelegramClient, self.client)


def make_job_manager(tmp_path: Path) -> tuple[JobManager, Database, BlockingTelegram]:
    settings = Settings(
        bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        owner_telegram_id=42,
        telegram_api_id=100500,
        telegram_api_hash="0123456789abcdef0123456789abcdef",
        session_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        database_path=tmp_path / "app.sqlite3",
        export_dir=tmp_path / "exports",
    )
    database = Database(settings.database_path)
    database.initialize()
    telegram = BlockingTelegram()
    manager = JobManager(settings, database, cast(TelegramClientManager, telegram))
    return manager, database, telegram


@pytest.mark.asyncio
async def test_submit_requires_running_worker(tmp_path: Path) -> None:
    manager, database, _ = make_job_manager(tmp_path)

    with pytest.raises(RuntimeError, match="не запущен"):
        await manager.submit(42, ParseOptions(target="@example"))
    database.close()


@pytest.mark.asyncio
async def test_shutdown_interrupts_active_and_queued_jobs(tmp_path: Path) -> None:
    manager, database, telegram = make_job_manager(tmp_path)
    await manager.start()
    active_id = await manager.submit(42, ParseOptions(target="@active"))
    await asyncio.wait_for(telegram.started.wait(), timeout=1)
    queued_id = await manager.submit(42, ParseOptions(target="@queued"))
    cancelled_id = await manager.submit(42, ParseOptions(target="@cancelled"))
    assert await manager.cancel(cancelled_id, 42)

    await manager.shutdown()

    assert database.get_job(active_id)["status"] == JobStatus.INTERRUPTED.value  # type: ignore[index]
    assert database.get_job(queued_id)["status"] == JobStatus.INTERRUPTED.value  # type: ignore[index]
    assert database.get_job(cancelled_id)["status"] == JobStatus.CANCELLED.value  # type: ignore[index]
    database.close()


@pytest.mark.asyncio
async def test_worker_executes_job_to_completion(tmp_path: Path) -> None:
    manager, database, _ = make_job_manager(tmp_path)
    manager.telegram = cast(TelegramClientManager, EmptyTelegram())
    completed = asyncio.Event()
    snapshots: list[Progress] = []

    async def callback(_: str, snapshot: Progress) -> None:
        snapshots.append(snapshot)
        if snapshot.stage == "completed":
            completed.set()

    await manager.start()
    job_id = await manager.submit(
        42,
        ParseOptions(target="@empty", mode=ParseMode.MESSAGES, message_limit=100),
        callback,
    )
    await asyncio.wait_for(completed.wait(), timeout=2)

    assert database.get_job(job_id)["status"] == JobStatus.COMPLETED.value  # type: ignore[index]
    assert any("не найдено" in snapshot.detail for snapshot in snapshots)
    await manager.shutdown()
    database.close()
