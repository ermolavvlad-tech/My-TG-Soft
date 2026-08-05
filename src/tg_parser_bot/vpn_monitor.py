from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from telethon import TelegramClient, functions, types, utils
from telethon.errors import FloodWaitError, RPCError

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.models import VpnComplaint
from tg_parser_bot.telegram_client import TelegramAuthorizationError, TelegramClientManager
from tg_parser_bot.vpn_classifier import (
    classify_vpn_complaint,
    is_complaint_agreement,
    looks_like_vpn_context,
)

logger = logging.getLogger(__name__)

VPN_DIALOG_PATTERN = re.compile(
    r"(?:vpn|впн|wireguard|openvpn|outline|amnezia|амнези|shadowsocks|vless|vmess|xray|"
    r"trojan|прокси)",
    re.IGNORECASE,
)


class VpnMonitorError(RuntimeError):
    """Human-readable VPN monitor failure."""


@dataclass(frozen=True, slots=True)
class AddedSource:
    source: dict[str, Any]
    created: bool
    redirected_to_discussion: bool = False


@dataclass(frozen=True, slots=True)
class DiscoveryResult:
    dialogs_scanned: int
    candidates: int
    created: int
    already_registered: int


@dataclass(frozen=True, slots=True)
class SyncResult:
    sources_scanned: int
    messages_scanned: int
    complaints_inserted: int


class VpnMonitor:
    """Persistent source-first complaint monitor using the authorized user session."""

    def __init__(
        self,
        settings: Settings,
        database: Database,
        telegram: TelegramClientManager,
    ) -> None:
        self.settings = settings
        self.database = database
        self.telegram = telegram
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._sync_lock = asyncio.Lock()
        self._stopping = False
        self._suspended = False
        self._blocked_until = 0.0
        self._dialog_cache: dict[int, Any] = {}
        self._last_dialog_refresh = 0.0
        self._next_discovery_at = 0.0

    async def start(self) -> None:
        if not self.settings.vpn_monitor_enabled:
            return
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._next_discovery_at = 0.0
        self._task = asyncio.create_task(self._loop(), name="vpn-complaint-monitor")

    async def shutdown(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def pause(self) -> None:
        self._suspended = True
        async with self._sync_lock:
            return

    def resume(self) -> None:
        self._suspended = False
        self.request_sync()

    def request_sync(self) -> None:
        self._wake.set()

    def request_discovery(self) -> None:
        self._next_discovery_at = 0.0
        self.request_sync()

    def status(self) -> dict[str, Any]:
        summary = self.database.vpn_monitor_summary(self.settings.owner_telegram_id)
        summary["enabled"] = self.settings.vpn_monitor_enabled
        summary["running"] = bool(self._task and not self._task.done())
        summary["suspended"] = self._suspended
        summary["flood_wait_seconds"] = max(0, round(self._blocked_until - time.monotonic()))
        summary["auto_discovery"] = self.settings.vpn_monitor_auto_discovery
        summary["next_discovery_seconds"] = (
            max(0, round(self._next_discovery_at - time.monotonic()))
            if self.settings.vpn_monitor_auto_discovery
            else None
        )
        return summary

    async def add_source(self, target: str) -> AddedSource:
        if not self.settings.vpn_monitor_enabled:
            raise VpnMonitorError("VPN-монитор отключён в конфигурации.")
        async with self._sync_lock:
            client = await self.telegram.get_client()
            entity = await self._resolve_target(client, target)
            complaint_entity, redirected = await self._complaint_entity(client, entity)
            title_override = None
            if redirected:
                title_override = (
                    f"{self._entity_title(entity)} — {self._entity_title(complaint_entity)}"
                )
            source, created = self._register_entity(
                complaint_entity,
                discovered_by="manual",
                title_override=title_override,
                resolution_target=self._canonical_target(entity),
                source_kind="vpn",
            )
            self._dialog_cache[int(source["peer_id"])] = complaint_entity
        self.request_sync()
        return AddedSource(source, created, redirected)

    async def discover_sources(self) -> DiscoveryResult:
        if not self.settings.vpn_monitor_enabled:
            raise VpnMonitorError("VPN-монитор отключён в конфигурации.")
        scanned = 0
        candidates = 0
        created = 0
        existing = 0
        async with self._sync_lock:
            client = await self.telegram.get_client()
            try:
                async for dialog in client.iter_dialogs():
                    scanned += 1
                    entity = getattr(dialog, "entity", None)
                    if not isinstance(entity, (types.Chat, types.Channel)):
                        continue
                    fingerprint = " ".join(
                        part
                        for part in (
                            self._entity_title(entity),
                            getattr(entity, "username", None),
                        )
                        if part
                    )
                    title_match = VPN_DIALOG_PATTERN.search(fingerprint) is not None
                    context_hits = 0
                    if not title_match:
                        context_hits = await self._vpn_context_hits(client, entity)
                        if context_hits < 2:
                            continue
                    candidates += 1
                    try:
                        complaint_entity, redirected = await self._complaint_entity(client, entity)
                    except VpnMonitorError:
                        continue
                    title_override = None
                    if redirected:
                        title_override = (
                            f"{self._entity_title(entity)} — {self._entity_title(complaint_entity)}"
                        )
                    source, was_created = self._register_entity(
                        complaint_entity,
                        discovered_by="dialog_sync",
                        title_override=title_override,
                        resolution_target=self._canonical_target(entity),
                        source_kind=(
                            "vpn"
                            if title_match
                            or context_hits >= 4
                            or isinstance(entity, types.Channel)
                            and entity.broadcast
                            else "general"
                        ),
                    )
                    self._dialog_cache[int(source["peer_id"])] = complaint_entity
                    if was_created:
                        created += 1
                    else:
                        existing += 1
            except FloodWaitError as exc:
                wait_seconds = max(1, int(exc.seconds))
                self._blocked_until = time.monotonic() + wait_seconds
                raise VpnMonitorError(
                    f"Telegram попросил подождать {wait_seconds} с перед продолжением поиска."
                ) from exc
            except (OSError, RPCError) as exc:
                raise VpnMonitorError(
                    f"Telegram не отдал список чатов: {type(exc).__name__}."
                ) from exc
            self._last_dialog_refresh = time.monotonic()
            self._next_discovery_at = (
                time.monotonic() + self.settings.vpn_monitor_discovery_interval_seconds
            )
        self.request_sync()
        return DiscoveryResult(scanned, candidates, created, existing)

    async def sync_once(self) -> SyncResult:
        if not self.settings.vpn_monitor_enabled or self._suspended:
            return SyncResult(0, 0, 0)
        if time.monotonic() < self._blocked_until:
            return SyncResult(0, 0, 0)

        async with self._sync_lock:
            if self._suspended:
                return SyncResult(0, 0, 0)
            sources = self.database.list_vpn_sources(
                self.settings.owner_telegram_id,
                active_only=True,
            )
            if not sources:
                return SyncResult(0, 0, 0)
            client = await self.telegram.get_client()
            await self._refresh_dialog_cache(client)

            source_count = 0
            message_count = 0
            complaint_count = 0
            for source in sources:
                if self._stopping or self._suspended:
                    break
                try:
                    entity = await self._source_entity(client, source)
                    scanned, inserted = await self._sync_source(client, entity, source)
                    source_count += 1
                    message_count += scanned
                    complaint_count += inserted
                except FloodWaitError as exc:
                    wait_seconds = max(1, int(exc.seconds))
                    self._blocked_until = time.monotonic() + wait_seconds
                    self.database.record_vpn_source_failure(
                        int(source["id"]),
                        f"FLOOD_WAIT: Telegram попросил подождать {wait_seconds} с",
                    )
                    logger.warning("VPN monitor flood wait for %s seconds", wait_seconds)
                    break
                except asyncio.CancelledError:
                    raise
                except (OSError, RPCError, TypeError, ValueError, VpnMonitorError) as exc:
                    self.database.record_vpn_source_failure(
                        int(source["id"]), f"{type(exc).__name__}: {exc}"
                    )
                    logger.warning("VPN source %s failed: %s", source["id"], exc)
            return SyncResult(source_count, message_count, complaint_count)

    async def _loop(self) -> None:
        while not self._stopping:
            self._wake.clear()
            try:
                await self._auto_discover_if_due()
                await self.sync_once()
            except TelegramAuthorizationError:
                logger.debug("VPN monitor is waiting for Telegram authorization")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected VPN monitor cycle failure")

            if self._stopping:
                return
            timeout = self.settings.vpn_monitor_poll_seconds
            if self.settings.vpn_monitor_auto_discovery and self._next_discovery_at > 0:
                timeout = min(
                    timeout,
                    max(1.0, self._next_discovery_at - time.monotonic()),
                )
            flood_wait = self._blocked_until - time.monotonic()
            if flood_wait > 0:
                timeout = max(timeout, flood_wait)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=timeout)
            except TimeoutError:
                continue

    async def _auto_discover_if_due(self) -> None:
        if (
            not self.settings.vpn_monitor_auto_discovery
            or self._suspended
            or time.monotonic() < self._next_discovery_at
            or time.monotonic() < self._blocked_until
        ):
            return
        retry_seconds = min(
            300.0,
            self.settings.vpn_monitor_discovery_interval_seconds,
        )
        try:
            result = await self.discover_sources()
        except TelegramAuthorizationError:
            self._next_discovery_at = time.monotonic() + min(60.0, retry_seconds)
            raise
        except VpnMonitorError as exc:
            self._next_discovery_at = time.monotonic() + retry_seconds
            logger.warning("Automatic VPN source discovery failed: %s", exc)
            return
        logger.info(
            "Automatic VPN source discovery scanned=%s candidates=%s created=%s",
            result.dialogs_scanned,
            result.candidates,
            result.created,
        )

    async def _sync_source(
        self,
        client: TelegramClient,
        entity: Any,
        source: dict[str, Any],
    ) -> tuple[int, int]:
        last_message_id = int(source["last_message_id"])
        backfill_before_id = (
            int(source["backfill_before_id"])
            if source.get("backfill_before_id") is not None
            else None
        )
        backfill_complete = bool(source["backfill_complete"])
        cutoff = self._parse_timestamp(source.get("backfill_cutoff_at"))
        scanned = 0
        inserted = 0

        if last_message_id > 0:
            incremental_count = 0
            async for message in client.iter_messages(
                entity,
                limit=self.settings.vpn_monitor_batch_size,
                min_id=last_message_id,
                reverse=True,
                wait_time=self.settings.request_delay_seconds,
            ):
                incremental_count += 1
                scanned += 1
                last_message_id = max(last_message_id, int(message.id))
                if await self._process_message(message, source):
                    inserted += 1
            if incremental_count >= self.settings.vpn_monitor_batch_size:
                self.request_sync()

        if not backfill_complete:
            for _ in range(self.settings.vpn_monitor_max_batches_per_cycle):
                batch_count = 0
                oldest_id: int | None = None
                cutoff_reached = False
                async for message in client.iter_messages(
                    entity,
                    limit=self.settings.vpn_monitor_batch_size,
                    max_id=backfill_before_id or 0,
                    wait_time=self.settings.request_delay_seconds,
                ):
                    message_date = self._message_datetime(message)
                    if cutoff is not None and message_date is not None and message_date < cutoff:
                        cutoff_reached = True
                        break
                    message_id = int(message.id)
                    batch_count += 1
                    scanned += 1
                    oldest_id = message_id if oldest_id is None else min(oldest_id, message_id)
                    last_message_id = max(last_message_id, message_id)
                    if await self._process_message(message, source):
                        inserted += 1

                if (
                    cutoff_reached
                    or batch_count < self.settings.vpn_monitor_batch_size
                    or oldest_id is None
                    or oldest_id <= 1
                ):
                    backfill_complete = True
                    backfill_before_id = None
                    break
                backfill_before_id = oldest_id

            if not backfill_complete:
                self.request_sync()

        self.database.record_vpn_source_scan(
            int(source["id"]),
            last_message_id=last_message_id,
            backfill_before_id=backfill_before_id,
            backfill_complete=backfill_complete,
            messages_scanned=scanned,
        )
        return scanned, inserted

    async def _process_message(self, message: Any, source: dict[str, Any]) -> bool:
        text = str(getattr(message, "message", None) or "").strip()
        if not text or getattr(message, "fwd_from", None) is not None:
            return False
        if getattr(message, "via_bot_id", None) is not None:
            return False

        sender = getattr(message, "sender", None)
        if not isinstance(sender, types.User):
            with contextlib.suppress(OSError, RPCError, ValueError):
                sender = await message.get_sender()
        if not isinstance(sender, types.User) or sender.bot or sender.deleted:
            return False

        match = classify_vpn_complaint(
            text,
            vpn_context_assumed=source.get("source_kind") == "vpn",
        )
        reply_id = self._reply_to_message_id(message)
        if match is None and reply_id and is_complaint_agreement(text):
            reply_is_complaint = self.database.is_vpn_complaint(int(source["id"]), reply_id)
            if not reply_is_complaint and hasattr(message, "get_reply_message"):
                with contextlib.suppress(OSError, RPCError, ValueError):
                    parent = await message.get_reply_message()
                    parent_text = str(getattr(parent, "message", None) or "")
                    reply_is_complaint = (
                        classify_vpn_complaint(
                            parent_text,
                            vpn_context_assumed=source.get("source_kind") == "vpn",
                        )
                        is not None
                    )
            if reply_is_complaint:
                match = classify_vpn_complaint(
                    text,
                    vpn_context_assumed=source.get("source_kind") == "vpn",
                    reply_is_complaint=True,
                )
        if match is None:
            return False

        sent_at = self._message_datetime(message) or datetime.now(UTC)
        username = getattr(sender, "username", None)
        author_name = " ".join(
            part
            for part in (getattr(sender, "first_name", ""), getattr(sender, "last_name", ""))
            if part
        ).strip()
        complaint = VpnComplaint(
            owner_id=self.settings.owner_telegram_id,
            source_id=int(source["id"]),
            telegram_message_id=int(message.id),
            sent_at=sent_at.astimezone(UTC).isoformat(),
            text=text[:20_000],
            category=match.category,
            severity=match.severity,
            score=match.score,
            confidence=match.confidence,
            reasons=match.reasons,
            author_id=int(sender.id),
            author_username=str(username) if username else None,
            author_name=author_name or str(sender.id),
            author_premium=bool(getattr(sender, "premium", False)),
            message_url=self._message_url(source, int(message.id)),
            reply_to_message_id=reply_id,
        )
        return self.database.insert_vpn_complaint(complaint)

    async def _refresh_dialog_cache(self, client: TelegramClient) -> None:
        if self._dialog_cache and time.monotonic() - self._last_dialog_refresh < 900:
            return
        try:
            async for dialog in client.iter_dialogs():
                entity = getattr(dialog, "entity", None)
                if isinstance(entity, (types.Chat, types.Channel)):
                    self._dialog_cache[utils.get_peer_id(entity)] = entity
            self._last_dialog_refresh = time.monotonic()
        except (OSError, RPCError):
            if not self._dialog_cache:
                raise

    async def _vpn_context_hits(self, client: TelegramClient, entity: Any) -> int:
        hits = 0
        try:
            async for message in client.iter_messages(
                entity,
                limit=self.settings.vpn_monitor_discovery_message_limit,
                wait_time=self.settings.request_delay_seconds,
            ):
                text = str(getattr(message, "message", None) or "")
                if looks_like_vpn_context(text):
                    hits += 1
                    if hits >= 4:
                        break
        except FloodWaitError:
            raise
        except (OSError, RPCError, TypeError, ValueError):
            return 0
        return hits

    async def _source_entity(self, client: TelegramClient, source: dict[str, Any]) -> Any:
        peer_id = int(source["peer_id"])
        cached = self._dialog_cache.get(peer_id)
        if cached is not None:
            return cached
        target = str(source["target"])
        entity_input: str | int = int(target) if target.lstrip("-").isdigit() else target
        try:
            entity = await client.get_entity(entity_input)
        except (OSError, RPCError, TypeError, ValueError) as exc:
            raise VpnMonitorError("Источник недоступен подключённому Telegram-аккаунту.") from exc
        if not isinstance(entity, (types.Chat, types.Channel)):
            raise VpnMonitorError("Источник перестал быть чатом или каналом.")
        resolved: types.Chat | types.Channel = entity
        if utils.get_peer_id(entity) != peer_id:
            resolved, _ = await self._complaint_entity(client, entity)
            if utils.get_peer_id(resolved) != peer_id:
                raise VpnMonitorError("Связанное обсуждение канала изменилось.")
        self._dialog_cache[peer_id] = resolved
        return resolved

    async def _resolve_target(
        self,
        client: TelegramClient,
        target: str,
    ) -> types.Chat | types.Channel:
        entity_input: str | int = int(target) if target.lstrip("-").isdigit() else target
        try:
            entity = await client.get_entity(entity_input)
        except (OSError, RPCError, TypeError, ValueError) as exc:
            raise VpnMonitorError(
                "Не удалось открыть чат. Аккаунт должен уже иметь к нему доступ."
            ) from exc
        if not isinstance(entity, (types.Chat, types.Channel)):
            raise VpnMonitorError("Источник должен быть группой, супергруппой или каналом.")
        return entity

    async def _complaint_entity(
        self,
        client: TelegramClient,
        entity: types.Chat | types.Channel,
    ) -> tuple[types.Chat | types.Channel, bool]:
        if isinstance(entity, types.Chat):
            if entity.deactivated:
                raise VpnMonitorError("Чат деактивирован.")
            return entity, False
        if entity.megagroup:
            return entity, False
        if not entity.broadcast:
            raise VpnMonitorError("Поддерживаются только чаты и обсуждения каналов.")

        try:
            full = await client(functions.channels.GetFullChannelRequest(entity))
        except (OSError, RPCError) as exc:
            raise VpnMonitorError("Telegram не отдал связанное обсуждение канала.") from exc
        linked_id = getattr(full.full_chat, "linked_chat_id", None)
        if not linked_id:
            raise VpnMonitorError("Это канал без чата обсуждения: в нём негде искать жалобы.")
        for chat in full.chats:
            if getattr(chat, "id", None) == linked_id and isinstance(
                chat, (types.Chat, types.Channel)
            ):
                return chat, True
        try:
            linked = await client.get_entity(types.PeerChannel(linked_id))
        except (OSError, RPCError, ValueError) as exc:
            raise VpnMonitorError("Связанное обсуждение недоступно аккаунту.") from exc
        if not isinstance(linked, (types.Chat, types.Channel)):
            raise VpnMonitorError("Связанное обсуждение имеет неверный тип.")
        return linked, True

    def _register_entity(
        self,
        entity: types.Chat | types.Channel,
        *,
        discovered_by: str,
        title_override: str | None = None,
        resolution_target: str | None = None,
        source_kind: str = "vpn",
    ) -> tuple[dict[str, Any], bool]:
        peer_id = utils.get_peer_id(entity)
        username = getattr(entity, "username", None)
        target = resolution_target or self._canonical_target(entity)
        cutoff = None
        if self.settings.vpn_monitor_backfill_days:
            cutoff = (
                datetime.now(UTC) - timedelta(days=self.settings.vpn_monitor_backfill_days)
            ).isoformat()
        return self.database.upsert_vpn_source(
            owner_id=self.settings.owner_telegram_id,
            peer_id=peer_id,
            target=target,
            title=title_override or self._entity_title(entity),
            username=str(username) if username else None,
            source_kind=source_kind,
            discovered_by=discovered_by,
            backfill_cutoff_at=cutoff,
            reactivate=discovered_by == "manual",
        )

    @staticmethod
    def _canonical_target(entity: types.Chat | types.Channel) -> str:
        username = getattr(entity, "username", None)
        return f"@{username}" if username else str(utils.get_peer_id(entity))

    @staticmethod
    def _entity_title(entity: Any) -> str:
        title = getattr(entity, "title", None)
        return str(title or getattr(entity, "username", None) or getattr(entity, "id", "chat"))

    @staticmethod
    def _message_datetime(message: Any) -> datetime | None:
        value = getattr(message, "date", None)
        if not isinstance(value, datetime):
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _parse_timestamp(value: Any) -> datetime | None:
        if not value:
            return None
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)

    @staticmethod
    def _reply_to_message_id(message: Any) -> int | None:
        direct = getattr(message, "reply_to_msg_id", None)
        if direct:
            return int(direct)
        reply = getattr(message, "reply_to", None)
        nested = getattr(reply, "reply_to_msg_id", None)
        return int(nested) if nested else None

    @staticmethod
    def _message_url(source: dict[str, Any], message_id: int) -> str | None:
        username = source.get("username")
        if username:
            return f"https://t.me/{username}/{message_id}"
        peer_id = str(source.get("peer_id", ""))
        if peer_id.startswith("-100") and peer_id[4:].isdigit():
            return f"https://t.me/c/{peer_id[4:]}/{message_id}"
        return None
