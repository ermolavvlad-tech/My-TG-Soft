from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from telethon import TelegramClient, types, utils

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.telegram_client import TelegramClientManager
from tg_parser_bot.vpn_monitor import VpnMonitor


class FakeMessage:
    def __init__(
        self,
        message_id: int,
        sender: types.User,
        text: str,
        *,
        reply_to: int | None = None,
        forwarded: bool = False,
    ) -> None:
        self.id = message_id
        self.sender = sender
        self.message = text
        self.date = datetime(2026, 8, 6, 10, message_id % 60, tzinfo=UTC)
        self.reply_to_msg_id = reply_to
        self.fwd_from = object() if forwarded else None
        self.via_bot_id = None

    async def get_sender(self) -> types.User:
        return self.sender


class FakeClient:
    def __init__(self) -> None:
        self.vpn_group = types.Channel(
            id=100,
            title="FastVPN Support",
            photo=types.ChatPhotoEmpty(),
            date=datetime(2026, 1, 1, tzinfo=UTC),
            megagroup=True,
            access_hash=123,
            username="fastvpn_support",
        )
        self.other_group = types.Channel(
            id=200,
            title="Cooking club",
            photo=types.ChatPhotoEmpty(),
            date=datetime(2026, 1, 1, tzinfo=UTC),
            megagroup=True,
            access_hash=456,
            username="cooking_club",
        )
        self.human = types.User(
            id=1,
            access_hash=11,
            first_name="Анна",
            username="anna",
            premium=True,
        )
        self.bot = types.User(
            id=2,
            access_hash=22,
            first_name="Support bot",
            username="support_bot",
            bot=True,
        )
        self.messages: list[FakeMessage] = [
            FakeMessage(3, self.human, "У меня вообще не работает"),
            FakeMessage(2, self.human, "Всё уже работает, спасибо"),
            FakeMessage(1, self.human, "Поддержка молчит, верните деньги"),
        ]

    async def get_entity(self, target: Any) -> types.Channel:
        if target in {"@fastvpn_support", -100100}:
            return self.vpn_group
        raise ValueError(target)

    async def iter_dialogs(self) -> AsyncIterator[Any]:
        yield SimpleNamespace(entity=self.vpn_group)
        yield SimpleNamespace(entity=self.other_group)

    async def iter_messages(
        self,
        entity: Any,
        *,
        limit: int,
        min_id: int = 0,
        max_id: int = 0,
        reverse: bool = False,
        wait_time: float | None = None,
    ) -> AsyncIterator[FakeMessage]:
        if getattr(entity, "id", None) == self.other_group.id:
            yield FakeMessage(1, self.human, "Обсуждаем рецепт супа")
            return
        messages = [
            message
            for message in self.messages
            if message.id > min_id and (not max_id or message.id < max_id)
        ]
        messages.sort(key=lambda item: item.id, reverse=not reverse)
        for message in messages[:limit]:
            yield message


class FakeTelegram:
    def __init__(self, client: FakeClient) -> None:
        self.client = client

    async def get_client(self) -> TelegramClient:
        return cast(TelegramClient, self.client)


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        owner_telegram_id=42,
        telegram_api_id=100500,
        telegram_api_hash="0123456789abcdef0123456789abcdef",
        session_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        database_path=tmp_path / "app.sqlite3",
        export_dir=tmp_path / "exports",
        vpn_monitor_batch_size=2,
        vpn_monitor_max_batches_per_cycle=1,
        vpn_monitor_backfill_days=365,
    )


@pytest.mark.asyncio
async def test_monitor_backfills_then_tracks_new_messages_idempotently(
    database: Database,
    tmp_path: Path,
) -> None:
    fake = FakeClient()
    settings = make_settings(tmp_path)
    monitor = VpnMonitor(
        settings,
        database,
        cast(TelegramClientManager, FakeTelegram(fake)),
    )
    added = await monitor.add_source("@fastvpn_support")

    first = await monitor.sync_once()
    source = database.get_vpn_source(int(added.source["id"]), 42)
    assert first.complaints_inserted == 1
    assert source is not None and not source["backfill_complete"]

    second = await monitor.sync_once()
    source = database.get_vpn_source(int(added.source["id"]), 42)
    assert second.complaints_inserted == 1
    assert source is not None and source["backfill_complete"]

    fake.messages.extend(
        [
            FakeMessage(4, fake.bot, "VPN не работает"),
            FakeMessage(5, fake.human, "Скорость упала, всё тормозит"),
        ]
    )
    third = await monitor.sync_once()
    fourth = await monitor.sync_once()

    rows = database.list_vpn_complaints(42)
    assert third.messages_scanned == 2
    assert third.complaints_inserted == 1
    assert fourth.complaints_inserted == 0
    assert [row["telegram_message_id"] for row in rows] == [1, 3, 5]
    assert rows[-1]["message_url"] == "https://t.me/fastvpn_support/5"
    assert rows[-1]["author_premium"] is True


@pytest.mark.asyncio
async def test_monitor_discovers_only_named_vpn_dialogs(database: Database, tmp_path: Path) -> None:
    fake = FakeClient()
    settings = make_settings(tmp_path)
    monitor = VpnMonitor(
        settings,
        database,
        cast(TelegramClientManager, FakeTelegram(fake)),
    )

    result = await monitor.discover_sources()

    sources = database.list_vpn_sources(42)
    assert result.dialogs_scanned == 2
    assert result.candidates == 1
    assert result.created == 1
    assert [source["title"] for source in sources] == ["FastVPN Support"]


@pytest.mark.asyncio
async def test_automatic_discovery_runs_when_due(database: Database, tmp_path: Path) -> None:
    fake = FakeClient()
    settings = make_settings(tmp_path)
    monitor = VpnMonitor(
        settings,
        database,
        cast(TelegramClientManager, FakeTelegram(fake)),
    )

    await monitor._auto_discover_if_due()

    assert [source["title"] for source in database.list_vpn_sources(42)] == ["FastVPN Support"]
    assert monitor.status()["next_discovery_seconds"] > 0


@pytest.mark.asyncio
async def test_general_chat_agreement_inherits_stored_parent_context(
    database: Database,
    tmp_path: Path,
) -> None:
    fake = FakeClient()
    fake.messages = [FakeMessage(1, fake.human, "VPN вообще не работает")]
    settings = make_settings(tmp_path)
    source, _ = database.upsert_vpn_source(
        owner_id=42,
        peer_id=utils.get_peer_id(fake.vpn_group),
        target="@fastvpn_support",
        title="General tech chat",
        username="fastvpn_support",
        source_kind="general",
        discovered_by="dialog_sync",
        backfill_cutoff_at=None,
    )
    monitor = VpnMonitor(
        settings,
        database,
        cast(TelegramClientManager, FakeTelegram(fake)),
    )

    assert (await monitor.sync_once()).complaints_inserted == 1
    fake.messages.append(FakeMessage(2, fake.human, "+", reply_to=1))

    assert (await monitor.sync_once()).complaints_inserted == 1
    rows = database.list_vpn_complaints(42)
    assert [row["telegram_message_id"] for row in rows] == [1, 2]
    assert "reply_agreement" in rows[-1]["reasons"]
    assert rows[-1]["source_id"] == source["id"]


@pytest.mark.asyncio
async def test_deep_discovery_registers_generic_chat_with_stricter_context(
    database: Database,
    tmp_path: Path,
) -> None:
    class DeepDiscoveryClient(FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.tech_group = types.Channel(
                id=300,
                title="Tech club",
                photo=types.ChatPhotoEmpty(),
                date=datetime(2026, 1, 1, tzinfo=UTC),
                megagroup=True,
                access_hash=789,
                username="tech_club",
            )

        async def iter_dialogs(self) -> AsyncIterator[Any]:
            yield SimpleNamespace(entity=self.tech_group)

        async def iter_messages(
            self,
            entity: Any,
            *,
            limit: int,
            min_id: int = 0,
            max_id: int = 0,
            reverse: bool = False,
            wait_time: float | None = None,
        ) -> AsyncIterator[FakeMessage]:
            assert entity is self.tech_group
            messages = [
                FakeMessage(3, self.human, "Какой VPN лучше?"),
                FakeMessage(2, self.human, "Настраиваю WireGuard"),
                FakeMessage(1, self.human, "Обычная тема"),
            ]
            filtered = [
                item for item in messages if item.id > min_id and (not max_id or item.id < max_id)
            ]
            filtered.sort(key=lambda item: item.id, reverse=not reverse)
            for item in filtered[:limit]:
                yield item

    fake = DeepDiscoveryClient()
    settings = make_settings(tmp_path)
    monitor = VpnMonitor(
        settings,
        database,
        cast(TelegramClientManager, FakeTelegram(fake)),
    )

    result = await monitor.discover_sources()

    sources = database.list_vpn_sources(42)
    assert result.candidates == 1
    assert len(sources) == 1
    assert sources[0]["source_kind"] == "general"
