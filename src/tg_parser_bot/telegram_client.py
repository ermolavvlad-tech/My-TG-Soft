from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from typing import Literal

from telethon import TelegramClient
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberInvalidError,
    RPCError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.security import SessionCipher, SessionDecryptionError

logger = logging.getLogger(__name__)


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
            if self._client:
                if self._client.is_connected():
                    try:
                        if await self._client.is_user_authorized():
                            return True
                    except (OSError, RPCError) as exc:
                        raise TelegramAuthorizationError(
                            "Не удалось проверить Telegram-сессию. Проверьте интернет и повторите."
                        ) from exc
                    await self._client.disconnect()
                    self.database.delete_session(self.settings.owner_telegram_id)
                    self._client = None
                    return False
                self._client = None

            record = self.database.load_session(self.settings.owner_telegram_id)
            if not record:
                return False
            try:
                session = self.cipher.decrypt(str(record["encrypted_session"]))
            except SessionDecryptionError as exc:
                raise TelegramAuthorizationError(
                    "Сохранённая Telegram-сессия не расшифровывается. "
                    "Верните прежний SESSION_ENCRYPTION_KEY или удалите data и подключитесь заново."
                ) from exc
            client: TelegramClient | None = None
            try:
                client = self._new_client(StringSession(session))
                await client.connect()
                if not await client.is_user_authorized():
                    await client.disconnect()
                    self.database.delete_session(self.settings.owner_telegram_id)
                    return False
            except (OSError, RPCError, ValueError) as exc:
                if client:
                    with contextlib.suppress(Exception):
                        await client.disconnect()
                raise TelegramAuthorizationError(
                    "Не удалось подключиться к Telegram. Проверьте интернет и настройки API."
                ) from exc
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
        try:
            me = await self._client.get_me()
        except (OSError, RPCError) as exc:
            raise TelegramAuthorizationError(
                "Сессия подключена, но Telegram не отвечает. Проверьте интернет."
            ) from exc
        if me is None:
            raise TelegramAuthorizationError(
                "Telegram не вернул профиль подключённого аккаунта. Подключитесь заново."
            )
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
            try:
                await client.connect()
                sent = await client.send_code_request(phone)
            except PhoneNumberInvalidError as exc:
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise TelegramAuthorizationError("Неверный номер телефона.") from exc
            except FloodWaitError as exc:
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise TelegramAuthorizationError(
                    f"Telegram просит подождать {exc.seconds} секунд перед повтором."
                ) from exc
            except (OSError, RPCError) as exc:
                with contextlib.suppress(Exception):
                    await client.disconnect()
                raise TelegramAuthorizationError(
                    f"Telegram отклонил запрос кода: {type(exc).__name__}."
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
            except FloodWaitError as exc:
                raise TelegramAuthorizationError(
                    f"Telegram просит подождать {exc.seconds} секунд."
                ) from exc
            except (OSError, RPCError) as exc:
                raise TelegramAuthorizationError(
                    f"Telegram не принял код: {type(exc).__name__}."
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
            except FloodWaitError as exc:
                raise TelegramAuthorizationError(
                    f"Telegram просит подождать {exc.seconds} секунд."
                ) from exc
            except (OSError, RPCError) as exc:
                raise TelegramAuthorizationError(
                    f"Telegram не принял пароль: {type(exc).__name__}."
                ) from exc
            await self._persist_authorized_client()

    async def _persist_authorized_client(self) -> None:
        if not self._auth_client:
            raise TelegramAuthorizationError("Авторизация Telegram не завершена.")
        try:
            authorized = await self._auth_client.is_user_authorized()
        except (OSError, RPCError) as exc:
            raise TelegramAuthorizationError(
                "Не удалось проверить результат авторизации Telegram."
            ) from exc
        if not authorized:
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
        self._auth_phone = None
        self._phone_code_hash = None

    async def log_out(self) -> None:
        async with self._lock:
            remote_error: Exception | None = None
            if self._client:
                try:
                    await self._client.log_out()
                except (OSError, RPCError) as exc:
                    remote_error = exc
                finally:
                    with contextlib.suppress(Exception):
                        await self._client.disconnect()
                    self._client = None
            self.database.delete_session(self.settings.owner_telegram_id)
            await self._discard_auth_client()
            if remote_error:
                logger.warning(
                    "Telegram remote logout failed; local session was deleted: %s",
                    remote_error,
                )

    async def cancel_authorization(self) -> None:
        async with self._lock:
            await self._discard_auth_client()

    async def disconnect(self) -> None:
        async with self._lock:
            if self._client:
                with contextlib.suppress(Exception):
                    await self._client.disconnect()
                self._client = None
            await self._discard_auth_client()

    async def _discard_auth_client(self) -> None:
        if self._auth_client:
            with contextlib.suppress(Exception):
                await self._auth_client.disconnect()
        self._auth_client = None
        self._auth_phone = None
        self._phone_code_hash = None
