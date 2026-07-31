from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from telethon import TelegramClient, functions, types, utils
from telethon.errors import ChatAdminRequiredError, FloodWaitError, RPCError

from tg_parser_bot.contacts import extract_public_contacts
from tg_parser_bot.database import Database
from tg_parser_bot.gender import estimate_gender
from tg_parser_bot.models import (
    ParseMode,
    ParseOptions,
    PublicContact,
    UserObservation,
    UserProfile,
    profile_matches,
)


class ParseCancelled(Exception):
    """Internal cooperative cancellation signal."""


class ParseTargetError(RuntimeError):
    """Human-readable error for an inaccessible or unsupported target."""


@dataclass(frozen=True, slots=True)
class Progress:
    stage: str
    discovered: int
    processed: int
    matched: int
    detail: str = ""


@dataclass(frozen=True, slots=True)
class ParseResult:
    discovered: int
    processed: int
    matched: int
    warnings: tuple[str, ...]


@dataclass(slots=True)
class _Candidate:
    user: types.User
    observation: UserObservation


ProgressCallback = Callable[[Progress], Awaitable[None]]


async def _noop_progress(_: Progress) -> None:
    return None


class TelegramParser:
    def __init__(
        self,
        client: TelegramClient,
        database: Database,
        *,
        gender_inference_enabled: bool = True,
        request_delay_seconds: float = 0.2,
    ) -> None:
        self.client = client
        self.database = database
        self.gender_inference_enabled = gender_inference_enabled
        self.request_delay_seconds = request_delay_seconds

    async def parse(
        self,
        job_id: str,
        options: ParseOptions,
        *,
        cancel_event: asyncio.Event | None = None,
        progress: ProgressCallback = _noop_progress,
    ) -> ParseResult:
        cancel_event = cancel_event or asyncio.Event()
        warnings: list[str] = []
        candidates: dict[int, _Candidate] = {}

        await self._check_cancel(cancel_event)
        await progress(Progress("resolving", 0, 0, 0, options.target))
        entity = await self._resolve_target(options.target)
        title = self._entity_title(entity)
        target_id = str(utils.get_peer_id(entity))
        self.database.set_resolved_target(job_id, title, target_id)

        if options.mode in {ParseMode.HYBRID, ParseMode.PARTICIPANTS}:
            await progress(Progress("participants", len(candidates), 0, 0, title))
            try:
                await self._collect_participants(
                    entity, candidates, options.max_users, cancel_event, progress
                )
            except ChatAdminRequiredError:
                suffix = (
                    "Продолжаю по сообщениям."
                    if options.mode is ParseMode.HYBRID
                    else "Запустите режим «По сообщениям» или «Гибрид»."
                )
                warning = (
                    "Telegram не отдал список участников: нужны права администратора "
                    f"или список скрыт. {suffix}"
                )
                warnings.append(warning)
                await progress(Progress("warning", len(candidates), 0, 0, warning))
            except RPCError as exc:
                warning = f"Список участников недоступен: {type(exc).__name__}."
                warnings.append(warning)
                await progress(Progress("warning", len(candidates), 0, 0, warning))

        if options.mode in {ParseMode.HYBRID, ParseMode.MESSAGES}:
            await progress(Progress("messages", len(candidates), 0, 0, title))
            try:
                await self._collect_messages(
                    entity,
                    candidates,
                    options,
                    source="message_author",
                    cancel_event=cancel_event,
                    progress=progress,
                )
            except RPCError as exc:
                if not candidates:
                    raise ParseTargetError(
                        f"Telegram не дал прочитать историю: {type(exc).__name__}. "
                        "Проверьте доступ аккаунта к чату."
                    ) from exc
                warning = f"История прочитана частично: Telegram вернул {type(exc).__name__}."
                warnings.append(warning)
                await progress(Progress("warning", len(candidates), 0, 0, warning))

            if options.include_linked_discussion:
                linked = await self._linked_discussion(entity)
                if linked is not None and utils.get_peer_id(linked) != utils.get_peer_id(entity):
                    await progress(
                        Progress(
                            "linked_discussion",
                            len(candidates),
                            0,
                            0,
                            self._entity_title(linked),
                        )
                    )
                    try:
                        await self._collect_messages(
                            linked,
                            candidates,
                            options,
                            source="linked_discussion",
                            cancel_event=cancel_event,
                            progress=progress,
                        )
                    except RPCError as exc:
                        warning = (
                            "Связанное обсуждение прочитано частично или недоступно: "
                            f"{type(exc).__name__}."
                        )
                        warnings.append(warning)
                        await progress(Progress("warning", len(candidates), 0, 0, warning))

        discovered = len(candidates)
        if discovered == 0:
            warning = (
                "Доступных пользователей не найдено. Проверьте режим, период и доступ "
                "подключённого аккаунта к истории."
            )
            warnings.append(warning)
            await progress(Progress("warning", 0, 0, 0, warning))
        processed = 0
        matched = 0
        self.database.update_progress(
            job_id,
            stage="enriching",
            discovered=discovered,
            processed=processed,
            matched=matched,
        )
        await progress(Progress("enriching", discovered, processed, matched, title))

        for candidate in candidates.values():
            await self._check_cancel(cancel_event)
            await self._enrich(candidate, cancel_event, progress, discovered, processed, matched)
            self.database.upsert_observation(job_id, candidate.observation)
            processed += 1
            if profile_matches(candidate.observation.profile, options.filters):
                matched += 1
            self.database.update_progress(
                job_id,
                stage="enriching",
                discovered=discovered,
                processed=processed,
                matched=matched,
            )
            if processed == discovered or processed % 10 == 0:
                await progress(Progress("enriching", discovered, processed, matched, title))

        return ParseResult(discovered, processed, matched, tuple(warnings))

    async def _collect_participants(
        self,
        entity: Any,
        candidates: dict[int, _Candidate],
        max_users: int,
        cancel_event: asyncio.Event,
        progress: ProgressCallback,
    ) -> None:
        last_reported = 0
        async for user in self.client.iter_participants(entity):
            await self._check_cancel(cancel_event)
            if isinstance(user, types.User):
                self._add_candidate(candidates, user, "participant", max_users=max_users)
            if len(candidates) >= max_users:
                break
            if len(candidates) - last_reported >= 250:
                last_reported = len(candidates)
                await progress(Progress("participants", len(candidates), 0, 0))

    async def _collect_messages(
        self,
        entity: Any,
        candidates: dict[int, _Candidate],
        options: ParseOptions,
        *,
        source: str,
        cancel_event: asyncio.Event,
        progress: ProgressCallback,
    ) -> None:
        cutoff = datetime.now(UTC) - timedelta(days=options.days) if options.days else None
        scanned = 0
        async for message in self.client.iter_messages(entity, limit=options.message_limit):
            await self._check_cancel(cancel_event)
            message_date = getattr(message, "date", None)
            if cutoff and message_date and message_date < cutoff:
                break
            scanned += 1
            sender = getattr(message, "sender", None)
            if sender is None:
                with contextlib.suppress(RPCError, ValueError):
                    sender = await message.get_sender()
            if isinstance(sender, types.User):
                candidate = self._add_candidate(
                    candidates,
                    sender,
                    source,
                    max_users=options.max_users,
                )
                if candidate:
                    timestamp = message_date.isoformat() if message_date else None
                    candidate.observation.message_count += 1
                    if timestamp:
                        current_first = candidate.observation.first_message_at
                        current_last = candidate.observation.last_message_at
                        candidate.observation.first_message_at = (
                            min(current_first, timestamp) if current_first else timestamp
                        )
                        candidate.observation.last_message_at = (
                            max(current_last, timestamp) if current_last else timestamp
                        )
                    text = getattr(message, "message", None)
                    contacts = extract_public_contacts(
                        text,
                        source=f"message:{utils.get_peer_id(entity)}:{message.id}",
                        require_business_intent=True,
                    )
                    if contacts and len(candidate.observation.contacts) < 25:
                        candidate.observation.contacts.extend(
                            contacts[: 25 - len(candidate.observation.contacts)]
                        )
            if scanned % 500 == 0:
                await progress(
                    Progress(source, len(candidates), 0, 0, f"просмотрено {scanned} сообщений")
                )

    def _add_candidate(
        self,
        candidates: dict[int, _Candidate],
        user: types.User,
        source: str,
        *,
        max_users: int | None = None,
    ) -> _Candidate | None:
        if not user.id:
            return None
        candidate = candidates.get(user.id)
        if candidate is None:
            if max_users is not None and len(candidates) >= max_users:
                return None
            profile = self._profile_from_user(user)
            candidate = _Candidate(user, UserObservation(profile=profile, sources={source}))
            candidates[user.id] = candidate
        else:
            candidate.observation.sources.add(source)
            if getattr(candidate.user, "min", False) and not getattr(user, "min", False):
                candidate.user = user
                candidate.observation.profile = self._profile_from_user(user)
        return candidate

    def _profile_from_user(self, user: types.User) -> UserProfile:
        first_name = user.first_name or ""
        last_name = user.last_name or ""
        gender = estimate_gender(
            first_name,
            last_name,
            enabled=self.gender_inference_enabled,
        )
        return UserProfile(
            telegram_user_id=user.id,
            username=user.username,
            first_name=first_name,
            last_name=last_name,
            phone=user.phone,
            premium=bool(getattr(user, "premium", False)),
            gender=gender.value,
            gender_confidence=gender.confidence,
            gender_source=gender.source,
            is_bot=bool(user.bot),
            is_deleted=bool(user.deleted),
            is_verified=bool(user.verified),
            is_scam=bool(getattr(user, "scam", False)),
            is_fake=bool(getattr(user, "fake", False)),
            lang_code=getattr(user, "lang_code", None),
        )

    async def _enrich(
        self,
        candidate: _Candidate,
        cancel_event: asyncio.Event,
        progress: ProgressCallback,
        discovered: int,
        processed: int,
        matched: int,
    ) -> None:
        profile = candidate.observation.profile
        try:
            full = await self._call_with_flood_wait(
                functions.users.GetFullUserRequest(candidate.user),
                cancel_event,
                progress,
                discovered,
                processed,
                matched,
            )
            profile.bio = getattr(full.full_user, "about", None)
        except (RPCError, ValueError):
            profile.bio = None

        await self._check_cancel(cancel_event)
        try:
            photos = await self._call_with_flood_wait(
                functions.photos.GetUserPhotosRequest(
                    user_id=candidate.user,
                    offset=0,
                    max_id=0,
                    limit=1,
                ),
                cancel_event,
                progress,
                discovered,
                processed,
                matched,
            )
            profile.photos_count = int(getattr(photos, "count", len(photos.photos)))
        except (RPCError, ValueError):
            profile.photos_count = 1 if getattr(candidate.user, "photo", None) else 0

        self._append_contacts(
            candidate.observation,
            extract_public_contacts(profile.bio, source="profile_bio"),
        )
        if profile.phone:
            normalized = profile.phone if profile.phone.startswith("+") else f"+{profile.phone}"
            self._append_contacts(
                candidate.observation,
                [
                    PublicContact(
                        kind="telegram_phone",
                        value=normalized,
                        source="telegram_profile",
                        evidence="Telegram API returned this phone to the authorized account",
                    )
                ],
            )

    async def _resolve_target(self, target: str) -> types.Chat | types.Channel:
        entity_input: str | int = target
        if target.lstrip("-").isdigit():
            entity_input = int(target)
        try:
            entity = await self.client.get_entity(entity_input)
        except (OSError, TypeError, ValueError) as exc:
            raise ParseTargetError(
                "Не удалось найти чат или канал. Проверьте @username/ссылку и доступ аккаунта."
            ) from exc
        except RPCError as exc:
            raise ParseTargetError(
                f"Telegram не открыл цель: {type(exc).__name__}. "
                "Аккаунт должен иметь доступ к этому чату или каналу."
            ) from exc
        if not isinstance(entity, (types.Chat, types.Channel)):
            raise ParseTargetError("Цель должна быть группой, супергруппой или каналом.")
        return entity

    @staticmethod
    def _append_contacts(
        observation: UserObservation,
        contacts: list[PublicContact],
    ) -> None:
        existing = {
            (contact.kind, contact.value, contact.source) for contact in observation.contacts
        }
        for contact in contacts:
            key = (contact.kind, contact.value, contact.source)
            if key not in existing and len(observation.contacts) < 50:
                observation.contacts.append(contact)
                existing.add(key)

    async def _call_with_flood_wait(
        self,
        request: Any,
        cancel_event: asyncio.Event,
        progress: ProgressCallback,
        discovered: int,
        processed: int,
        matched: int,
    ) -> Any:
        while True:
            await self._check_cancel(cancel_event)
            try:
                result = await self.client(request)
                if self.request_delay_seconds:
                    await asyncio.sleep(self.request_delay_seconds)
                return result
            except FloodWaitError as exc:
                await progress(
                    Progress(
                        "flood_wait",
                        discovered,
                        processed,
                        matched,
                        f"Telegram попросил подождать {exc.seconds} с",
                    )
                )
                try:
                    await asyncio.wait_for(cancel_event.wait(), timeout=exc.seconds + 1)
                except TimeoutError:
                    continue
                raise ParseCancelled from exc

    async def _linked_discussion(self, entity: Any) -> Any | None:
        if not isinstance(entity, types.Channel) or not entity.broadcast:
            return None
        try:
            full = await self.client(functions.channels.GetFullChannelRequest(entity))
        except (OSError, RPCError):
            return None
        linked_id = getattr(full.full_chat, "linked_chat_id", None)
        if not linked_id:
            return None
        for chat in full.chats:
            if getattr(chat, "id", None) == linked_id:
                return chat
        with contextlib.suppress(RPCError, ValueError):
            return await self.client.get_entity(types.PeerChannel(linked_id))
        return None

    @staticmethod
    def _entity_title(entity: Any) -> str:
        title = getattr(entity, "title", None)
        if title:
            return str(title)
        name = " ".join(
            part
            for part in (getattr(entity, "first_name", ""), getattr(entity, "last_name", ""))
            if part
        ).strip()
        return name or getattr(entity, "username", None) or str(getattr(entity, "id", "target"))

    @staticmethod
    async def _check_cancel(cancel_event: asyncio.Event) -> None:
        if cancel_event.is_set():
            raise ParseCancelled
