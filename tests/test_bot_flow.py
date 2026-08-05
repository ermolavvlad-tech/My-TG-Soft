from __future__ import annotations

# ruff: noqa: ASYNC109 -- method signatures are defined by aiogram BaseSession.
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery,
    EditMessageText,
    SendDocument,
    SendMessage,
    SetMyCommands,
)
from aiogram.types import CallbackQuery, Chat, InlineKeyboardMarkup, Message, Update, User

from tg_parser_bot.bot import (
    BTN_CONNECT,
    BTN_MONITOR,
    BTN_PARSE,
    configure_commands,
    create_dispatcher,
)
from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.exporter import Exporter
from tg_parser_bot.models import (
    ParseMode,
    ParseOptions,
    VpnComplaint,
    VpnComplaintCategory,
    VpnComplaintSeverity,
)
from tg_parser_bot.telegram_client import AuthorizationState, TelegramClientManager
from tg_parser_bot.vpn_monitor import VpnMonitor
from tg_parser_bot.worker import JobManager, JobProgressCallback


class RecordingSession(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.methods: list[Any] = []
        self.messages: list[Message] = []
        self._message_id = 100

    async def close(self) -> None:
        return None

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        if False:
            yield b""

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        self.methods.append(method)
        if isinstance(method, (SendMessage, EditMessageText)):
            self._message_id += 1
            chat_id = int(method.chat_id)
            message_id = (
                int(method.message_id) if isinstance(method, EditMessageText) else self._message_id
            )
            message = Message(
                message_id=message_id,
                date=datetime.now(UTC),
                chat=Chat(id=chat_id, type="private"),
                from_user=User(id=123456789, is_bot=True, first_name="Parser Bot"),
                text=method.text,
                reply_markup=(
                    method.reply_markup
                    if isinstance(method.reply_markup, InlineKeyboardMarkup)
                    else None
                ),
            ).as_(bot)
            self.messages.append(message)
            return message
        if isinstance(method, AnswerCallbackQuery):
            return True
        return True


class AuthorizedTelegram:
    async def status(self) -> AuthorizationState:
        return AuthorizationState(True, "Owner", "+79991234567")

    async def cancel_authorization(self) -> None:
        return None


class AuthorizationTelegram:
    def __init__(self) -> None:
        self.phone: str | None = None
        self.code: str | None = None
        self.password: str | None = None

    async def status(self) -> AuthorizationState:
        return AuthorizationState(False)

    async def send_code(self, phone: str) -> None:
        self.phone = phone

    async def sign_in_code(self, code: str) -> str:
        self.code = code
        return "password_required"

    async def sign_in_password(self, password: str) -> None:
        self.password = password

    async def cancel_authorization(self) -> None:
        return None


class RecordingJobs:
    def __init__(self) -> None:
        self.options: list[ParseOptions] = []

    @property
    def active_job_id(self) -> None:
        return None

    async def submit(
        self,
        owner_id: int,
        options: ParseOptions,
        callback: JobProgressCallback | None = None,
    ) -> str:
        assert owner_id == 42
        assert callback is not None
        self.options.append(options)
        return f"job{len(self.options)}"


class RecordingMonitor:
    def __init__(self, database: Database) -> None:
        self.database = database
        self.sync_requested = False

    def status(self) -> dict[str, Any]:
        return self.database.vpn_monitor_summary(42)

    def request_sync(self) -> None:
        self.sync_requested = True


def incoming_message(bot: Bot, message_id: int, text: str) -> Message:
    return Message(
        message_id=message_id,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="Owner"),
        text=text,
    ).as_(bot)


def callback(bot: Bot, query_id: str, data: str, message: Message) -> CallbackQuery:
    return CallbackQuery(
        id=query_id,
        from_user=User(id=42, is_bot=False, first_name="Owner"),
        chat_instance="test",
        data=data,
        message=message,
    ).as_(bot)


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        owner_telegram_id=42,
        telegram_api_id=100500,
        telegram_api_hash="0123456789abcdef0123456789abcdef",
        session_encryption_key="AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        database_path=tmp_path / "app.sqlite3",
        export_dir=tmp_path / "exports",
        default_message_limit=5000,
        max_message_limit=100000,
    )


@pytest.mark.asyncio
async def test_complete_bot_parse_flow_and_stale_button_guard(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_path)
    database.initialize()
    session = RecordingSession()
    bot = Bot(settings.bot_token, session=session)
    jobs = RecordingJobs()
    dispatcher = create_dispatcher(
        settings,
        database,
        cast(TelegramClientManager, AuthorizedTelegram()),
        cast(JobManager, jobs),
        Exporter(database, settings.export_dir),
    )
    await configure_commands(bot)
    configured = next(method for method in session.methods if isinstance(method, SetMyCommands))
    assert {command.command for command in configured.commands} >= {"resume", "logout", "monitor"}

    update_id = 1

    async def feed_message(text: str) -> None:
        nonlocal update_id
        await dispatcher.feed_update(
            bot,
            Update(update_id=update_id, message=incoming_message(bot, update_id, text)),
        )
        update_id += 1

    async def feed_callback(data: str, message: Message) -> None:
        nonlocal update_id
        await dispatcher.feed_update(
            bot,
            Update(
                update_id=update_id,
                callback_query=callback(bot, str(update_id), data, message),
            ),
        )
        update_id += 1

    await feed_message(BTN_PARSE)
    await feed_message("https://t.me/example_chat/123")
    await feed_callback("parse_mode:messages", session.messages[-1])
    await feed_callback("parse_limit:1000", session.messages[-1])
    period_message = session.messages[-1]
    await feed_callback("parse_days:30", period_message)

    assert len(jobs.options) == 1
    assert jobs.options[0].target == "@example_chat"
    assert jobs.options[0].mode is ParseMode.MESSAGES
    assert jobs.options[0].message_limit == 1000
    assert jobs.options[0].days == 30

    await feed_callback("parse_days:30", period_message)
    stale_answer = next(
        method for method in reversed(session.methods) if isinstance(method, AnswerCallbackQuery)
    )
    assert stale_answer.show_alert is True
    assert "устарела" in str(stale_answer.text)

    await feed_message(BTN_PARSE)
    await feed_message("@second_chat")
    await feed_callback("parse_mode:participants", session.messages[-1])

    assert len(jobs.options) == 2
    assert jobs.options[1].mode is ParseMode.PARTICIPANTS
    assert jobs.options[1].days is None

    await dispatcher.storage.close()
    await bot.session.close()
    database.close()


@pytest.mark.asyncio
async def test_complete_bot_authorization_flow_with_2fa(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_path)
    database.initialize()
    session = RecordingSession()
    bot = Bot(settings.bot_token, session=session)
    telegram = AuthorizationTelegram()
    dispatcher = create_dispatcher(
        settings,
        database,
        cast(TelegramClientManager, telegram),
        cast(JobManager, RecordingJobs()),
        Exporter(database, settings.export_dir),
    )

    for update_id, text in enumerate(
        (BTN_CONNECT, "+7 (999) 123-45-67", "1 2 3 4 5", "cloud-password"),
        start=1,
    ):
        await dispatcher.feed_update(
            bot,
            Update(update_id=update_id, message=incoming_message(bot, update_id, text)),
        )

    assert telegram.phone == "+79991234567"
    assert telegram.code == "12345"
    assert telegram.password == "cloud-password"
    assert any(message.text == "✅ Telegram-аккаунт подключён." for message in session.messages)

    await dispatcher.storage.close()
    await bot.session.close()
    database.close()


@pytest.mark.asyncio
async def test_complete_vpn_monitor_txt_export_flow(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    database = Database(settings.database_path)
    database.initialize()
    source, _ = database.upsert_vpn_source(
        owner_id=42,
        peer_id=-100100,
        target="@vpn_support",
        title="VPN Support",
        username="vpn_support",
        source_kind="vpn",
        discovered_by="manual",
        backfill_cutoff_at=None,
    )
    database.insert_vpn_complaint(
        VpnComplaint(
            owner_id=42,
            source_id=int(source["id"]),
            telegram_message_id=10,
            sent_at=datetime.now(UTC).isoformat(),
            text="VPN не работает",
            category=VpnComplaintCategory.CONNECTION,
            severity=VpnComplaintSeverity.HIGH,
            score=7,
            confidence=0.9,
            reasons=("not_working",),
            author_id=7,
            author_username="anna",
            author_name="Анна",
            author_premium=False,
            message_url="https://t.me/vpn_support/10",
        )
    )
    session = RecordingSession()
    bot = Bot(settings.bot_token, session=session)
    monitor = RecordingMonitor(database)
    dispatcher = create_dispatcher(
        settings,
        database,
        cast(TelegramClientManager, AuthorizedTelegram()),
        cast(JobManager, RecordingJobs()),
        Exporter(database, settings.export_dir),
        cast(VpnMonitor, monitor),
    )

    await dispatcher.feed_update(
        bot,
        Update(update_id=1, message=incoming_message(bot, 1, BTN_MONITOR)),
    )
    await dispatcher.feed_update(
        bot,
        Update(
            update_id=2,
            callback_query=callback(bot, "2", "vpn_export_menu", session.messages[-1]),
        ),
    )
    await dispatcher.feed_update(
        bot,
        Update(
            update_id=3,
            callback_query=callback(bot, "3", "vpn_period:7d", session.messages[-1]),
        ),
    )

    documents = [method for method in session.methods if isinstance(method, SendDocument)]
    assert len(documents) == 1
    assert "1</b> недовольных" in str(documents[0].caption)

    await dispatcher.storage.close()
    await bot.session.close()
    database.close()
