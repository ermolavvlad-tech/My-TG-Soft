from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Literal

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.security import SessionCipher


class TelegramAuthorizationError(RuntimeError):
    """Human-readable Telegram authorization failure."""


@dataclass(frozen=True, slots=True)
class AuthorizationState:
    authorized: bool
    display_name: str | None = None
    phone: str | None = None


SignInStatus = Literal["authorized", "password_required"]


class TelegramClientManager:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        cipher: SessionCipher,
    ) -> None:
        self.settings = settings
        self.database = database
        self.cipher = cipher
        self._client: TelegramClient | None = None
        self._auth_client: TelegramClient | None = None
        self._auth_phone: str | None = None
        self._phone_code_hash: str | None = None
        self._lock = asyncio.Lock()

    def _new_client(self, session: StringSession) -> TelegramClient:
        return TelegramClient(
            session,
            self.settings.telegram_api_id,
            self.settings.telegram_api_hash,
            device_model="My-TG-Soft",
            system_version="1.0",
            app_version="1.0.0",
            lang_code="ru",
            system_lang_code="ru-RU",
            sequential_updates=True,
            flood_sleep_threshold=300,
        )

    async def connect_saved(self) -> bool:
        async with self._lock:
            if self._client and self._client.is_connected():
                return bool(await self._client.is_user_authorized())
            record = self.database.load_session(self.settings.owner_telegram_id)
            if not record:
                return False
            session = self.cipher.decrypt(str(record["encrypted_session"]))
            client = self._new_client(StringSession(session))
            await client.connect()
            if not await client.is_user_authorized():
                await client.disconnect()
                self.database.delete_session(self.settings.owner_telegram_id)
                return False
            self._client = client
            return True

    async def get_client(self) -> TelegramClient:
        if not await self.connect_saved() or self._client is None:
            raise TelegramAuthorizationError(
                "Telegram-аккаунт не подключён. Нажмите «🔐 Подключить Telegram»."
            )
        return self._client

    async def status(self) -> AuthorizationState:
        if not await self.connect_saved() or self._client is None:
            return AuthorizationState(False)
        me = await self._client.get_me()
        display_name = " ".join(
            part for part in (getattr(me, "first_name", ""), getattr(me, "last_name", "")) if part
        ).strip()
        return AuthorizationState(
            True,
            display_name=display_name or getattr(me, "username", None) or str(me.id),
            phone=getattr(me, "phone", None),
        )

    async def send_code(self, phone: str) -> None:
        async with self._lock:
            await self._discard_auth_client()
            client = self._new_client(StringSession())
            await client.connect()
            try:
                sent = await client.send_code_request(phone)
            except PhoneNumberInvalidError as exc:
                await client.disconnect()
                raise TelegramAuthorizationError("Неверный номер телефона.") from exc
            except FloodWaitError as exc:
                await client.disconnect()
                raise TelegramAuthorizationError(
                    f"Telegram просит подождать {exc.seconds} секунд перед повтором."
                ) from exc
            self._auth_client = client
            self._auth_phone = phone
            self._phone_code_hash = sent.phone_code_hash

    async def sign_in_code(self, code: str) -> SignInStatus:
        async with self._lock:
            if not self._auth_client or not self._auth_phone or not self._phone_code_hash:
                raise TelegramAuthorizationError("Сначала запросите код авторизации.")
            try:
                await self._auth_client.sign_in(
                    phone=self._auth_phone,
                    code=code,
                    phone_code_hash=self._phone_code_hash,
                )
            except SessionPasswordNeededError:
                return "password_required"
            except PhoneCodeInvalidError as exc:
                raise TelegramAuthorizationError("Код неверный. Попробуйте ещё раз.") from exc
            except PhoneCodeExpiredError as exc:
                await self._discard_auth_client()
                raise TelegramAuthorizationError(
                    "Срок действия кода истёк. Начните подключение заново."
                ) from exc
            await self._persist_authorized_client()
            return "authorized"

    async def sign_in_password(self, password: str) -> None:
        async with self._lock:
            if not self._auth_client:
                raise TelegramAuthorizationError("Нет активной авторизации.")
            try:
                await self._auth_client.sign_in(password=password)
            except PasswordHashInvalidError as exc:
                raise TelegramAuthorizationError("Неверный пароль 2FA.") from exc
            await self._persist_authorized_client()

    async def _persist_authorized_client(self) -> None:
        if not self._auth_client or not await self._auth_client.is_user_authorized():
            raise TelegramAuthorizationError("Авторизация Telegram не завершена.")
        session = self._auth_client.session.save()
        if not session:
            raise TelegramAuthorizationError("Не удалось сохранить Telegram-сессию.")
        self.database.save_session(
            self.settings.owner_telegram_id,
            self.cipher.encrypt(session),
            self._auth_phone,
        )
        if self._client and self._client is not self._auth_client:
            await self._client.disconnect()
        self._client = self._auth_client
        self._auth_client = None
        self._phone_code_hash = None

    async def log_out(self) -> None:
        async with self._lock:
            if self._client:
                try:
                    await self._client.log_out()
                finally:
                    await self._client.disconnect()
                    self._client = None
            self.database.delete_session(self.settings.owner_telegram_id)
            await self._discard_auth_client()

    async def cancel_authorization(self) -> None:
        async with self._lock:
            await self._discard_auth_client()

    async def disconnect(self) -> None:
        async with self._lock:
            if self._client:
                await self._client.disconnect()
                self._client = None
            await self._discard_auth_client()

    async def _discard_auth_client(self) -> None:
        if self._auth_client:
            await self._auth_client.disconnect()
        self._auth_client = None
        self._auth_phone = None
        self._phone_code_hash = None
