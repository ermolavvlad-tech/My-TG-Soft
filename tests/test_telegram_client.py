from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from telethon import TelegramClient

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.security import SessionCipher
from tg_parser_bot.telegram_client import TelegramAuthorizationError, TelegramClientManager


class FakeSession:
    def save(self) -> str:
        return "saved-string-session"


class FakeClient:
    def __init__(
        self,
        *,
        authorized: bool = True,
        send_error: Exception | None = None,
        connect_error: Exception | None = None,
    ) -> None:
        self.authorized = authorized
        self.send_error = send_error
        self.connect_error = connect_error
        self.connected = False
        self.disconnected = False
        self.logged_out = False
        self.session = FakeSession()

    async def connect(self) -> None:
        if self.connect_error:
            raise self.connect_error
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected and not self.disconnected

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def disconnect(self) -> None:
        self.disconnected = True

    async def send_code_request(self, _: str) -> Any:
        if self.send_error:
            raise self.send_error
        return SimpleNamespace(phone_code_hash="hash")

    async def sign_in(self, **_: Any) -> None:
        self.authorized = True

    async def log_out(self) -> None:
        self.logged_out = True
        if self.send_error:
            raise self.send_error


def make_manager(tmp_path: Path) -> tuple[TelegramClientManager, Database, SessionCipher]:
    cipher = SessionCipher(SessionCipher.generate_key())
    settings = Settings(
        bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        owner_telegram_id=42,
        telegram_api_id=100500,
        telegram_api_hash="0123456789abcdef0123456789abcdef",
        session_encryption_key=SessionCipher.generate_key(),
        database_path=tmp_path / "app.sqlite3",
        export_dir=tmp_path / "exports",
    )
    database = Database(settings.database_path)
    database.initialize()
    return TelegramClientManager(settings, database, cipher), database, cipher


@pytest.mark.asyncio
async def test_authorization_flow_persists_encrypted_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, database, cipher = make_manager(tmp_path)
    fake = FakeClient(authorized=False)
    monkeypatch.setattr(manager, "_new_client", lambda _: cast(TelegramClient, fake))

    await manager.send_code("+79991234567")
    assert await manager.sign_in_code("12345") == "authorized"

    record = database.load_session(42)
    assert record is not None
    assert cipher.decrypt(str(record["encrypted_session"])) == "saved-string-session"
    assert await manager.get_client() is cast(TelegramClient, fake)
    database.close()


@pytest.mark.asyncio
async def test_revoked_connected_session_is_removed(tmp_path: Path) -> None:
    manager, database, cipher = make_manager(tmp_path)
    database.save_session(42, cipher.encrypt("old-session"), "+79991234567")
    fake = FakeClient(authorized=False)
    fake.connected = True
    manager._client = cast(TelegramClient, fake)

    assert not await manager.connect_saved()
    assert fake.disconnected
    assert database.load_session(42) is None
    database.close()


@pytest.mark.asyncio
async def test_send_code_network_error_is_human_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, database, _ = make_manager(tmp_path)
    fake = FakeClient(authorized=False, send_error=OSError("offline"))
    monkeypatch.setattr(manager, "_new_client", lambda _: cast(TelegramClient, fake))

    with pytest.raises(TelegramAuthorizationError, match="Telegram отклонил"):
        await manager.send_code("+79991234567")
    assert fake.disconnected
    database.close()


@pytest.mark.asyncio
async def test_send_code_connect_error_is_human_readable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager, database, _ = make_manager(tmp_path)
    fake = FakeClient(authorized=False, connect_error=OSError("offline"))
    monkeypatch.setattr(manager, "_new_client", lambda _: cast(TelegramClient, fake))

    with pytest.raises(TelegramAuthorizationError, match="Telegram отклонил"):
        await manager.send_code("+79991234567")
    assert fake.disconnected
    database.close()


@pytest.mark.asyncio
async def test_logout_deletes_local_session_even_when_remote_logout_fails(tmp_path: Path) -> None:
    manager, database, cipher = make_manager(tmp_path)
    database.save_session(42, cipher.encrypt("old-session"), "+79991234567")
    fake = FakeClient(send_error=OSError("offline"))
    fake.connected = True
    manager._client = cast(TelegramClient, fake)

    await manager.log_out()

    assert database.load_session(42) is None
    assert fake.disconnected
    database.close()
