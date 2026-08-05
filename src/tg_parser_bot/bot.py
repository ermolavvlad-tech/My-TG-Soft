from __future__ import annotations

import asyncio
import contextlib
import html
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlparse

from aiogram import Bot, Dispatcher, F, Router
from aiogram.dispatcher.middlewares.base import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    TelegramObject,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.exporter import Exporter, ExportFormat
from tg_parser_bot.models import Gender, JobStatus, ParseFilters, ParseMode, ParseOptions
from tg_parser_bot.parser import Progress
from tg_parser_bot.report_periods import ReportPeriod, parse_custom_period, preset_period
from tg_parser_bot.telegram_client import TelegramAuthorizationError, TelegramClientManager
from tg_parser_bot.vpn_monitor import VpnMonitor, VpnMonitorError
from tg_parser_bot.worker import JobManager, JobProgressCallback

BTN_CONNECT = "🔐 Подключить Telegram"
BTN_PARSE = "▶️ Новый парсинг"
BTN_JOBS = "📋 Задания"
BTN_FILTERS = "⚙️ Фильтры"
BTN_STATUS = "📊 Статус"
BTN_MONITOR = "📡 VPN-монитор"
BTN_HELP = "❓ Помощь"

FINAL_STAGES = {"completed", "failed", "cancelled", "interrupted"}


class AuthStates(StatesGroup):
    phone = State()
    code = State()
    password = State()


class ParseStates(StatesGroup):
    target = State()
    mode = State()
    message_limit = State()
    period = State()


class MonitorStates(StatesGroup):
    add_source = State()
    custom_period = State()


class OwnerOnlyMiddleware(BaseMiddleware):
    def __init__(self, owner_id: int) -> None:
        self.owner_id = owner_id

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        if user is None or user.id != self.owner_id:
            if isinstance(event, CallbackQuery):
                await event.answer("Доступ закрыт", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Бот доступен только владельцу.")
            return None
        if chat is not None and chat.type != ChatType.PRIVATE:
            if isinstance(event, CallbackQuery):
                await event.answer("Используйте бота только в личном чате.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Используйте бота только в личном чате.")
            return None
        return await handler(event, data)


def main_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_PARSE), KeyboardButton(text=BTN_JOBS)],
            [KeyboardButton(text=BTN_MONITOR), KeyboardButton(text=BTN_STATUS)],
            [KeyboardButton(text=BTN_FILTERS), KeyboardButton(text=BTN_CONNECT)],
            [KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие",
    )


def cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="flow:cancel")]]
    )


def parse_mode_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Гибрид ✅", callback_data="parse_mode:hybrid"),
                InlineKeyboardButton(text="По сообщениям", callback_data="parse_mode:messages"),
            ],
            [
                InlineKeyboardButton(
                    text="Список участников", callback_data="parse_mode:participants"
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="flow:cancel")],
        ]
    )


def limit_keyboard(default_limit: int, max_limit: int) -> InlineKeyboardMarkup:
    values = sorted(
        value
        for value in {1_000, 5_000, 10_000, 50_000, default_limit, max_limit}
        if value <= max_limit
    )
    builder = InlineKeyboardBuilder()
    for value in values:
        builder.button(text=f"{value:,}".replace(",", " "), callback_data=f"parse_limit:{value}")
    builder.button(text="❌ Отмена", callback_data="flow:cancel")
    builder.adjust(3, 2, 1)
    return builder.as_markup()


def days_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Вся история", callback_data="parse_days:0"),
                InlineKeyboardButton(text="7 дней", callback_data="parse_days:7"),
            ],
            [
                InlineKeyboardButton(text="30 дней", callback_data="parse_days:30"),
                InlineKeyboardButton(text="90 дней", callback_data="parse_days:90"),
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="flow:cancel")],
        ]
    )


def monitor_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔎 Найти VPN-чаты", callback_data="vpn_discover"),
                InlineKeyboardButton(text="➕ Добавить", callback_data="vpn_add"),
            ],
            [
                InlineKeyboardButton(text="📚 Источники", callback_data="vpn_sources"),
                InlineKeyboardButton(text="📄 Скачать TXT", callback_data="vpn_export_menu"),
            ],
            [InlineKeyboardButton(text="🔄 Сканировать сейчас", callback_data="vpn_sync")],
        ]
    )


def vpn_period_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Сегодня", callback_data="vpn_period:today"),
                InlineKeyboardButton(text="24 часа", callback_data="vpn_period:24h"),
                InlineKeyboardButton(text="3 дня", callback_data="vpn_period:3d"),
            ],
            [
                InlineKeyboardButton(text="7 дней", callback_data="vpn_period:7d"),
                InlineKeyboardButton(text="30 дней", callback_data="vpn_period:30d"),
                InlineKeyboardButton(text="90 дней", callback_data="vpn_period:90d"),
            ],
            [
                InlineKeyboardButton(text="365 дней", callback_data="vpn_period:365d"),
                InlineKeyboardButton(text="Всё собранное", callback_data="vpn_period:all"),
            ],
            [InlineKeyboardButton(text="🗓 Свой период", callback_data="vpn_period:custom")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="flow:cancel")],
        ]
    )


def vpn_sources_keyboard(
    sources: list[dict[str, Any]],
    *,
    page: int = 0,
    total: int | None = None,
    page_size: int = 20,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for source in sources[:30]:
        state = "✅" if source["active"] else "⏸"
        title = str(source["title"])
        if len(title) > 34:
            title = f"{title[:31]}…"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{state} {title}",
                    callback_data=f"vpn_source:{source['id']}:toggle:{page}",
                )
            ]
        )
    total = len(sources) if total is None else total
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(
            InlineKeyboardButton(text="⬅️ Назад", callback_data=f"vpn_sources:{page - 1}")
        )
    if (page + 1) * page_size < total:
        navigation.append(
            InlineKeyboardButton(text="Дальше ➡️", callback_data=f"vpn_sources:{page + 1}")
        )
    if navigation:
        rows.append(navigation)
    rows.append([InlineKeyboardButton(text="⬅️ К монитору", callback_data="vpn_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def job_keyboard(job_id: str, *, running: bool = False) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="📄 CSV", callback_data=f"export:{job_id}:csv"),
            InlineKeyboardButton(text="📊 XLSX", callback_data=f"export:{job_id}:xlsx"),
        ]
    ]
    if running:
        rows.append([InlineKeyboardButton(text="⏹ Отменить", callback_data=f"cancel:{job_id}")])
    else:
        rows.append([InlineKeyboardButton(text="🔁 Повторить", callback_data=f"resume:{job_id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _tri_state(value: bool | None) -> str:
    if value is True:
        return "да"
    if value is False:
        return "нет"
    return "любой"


def _gender_label(value: Gender | None) -> str:
    return {
        None: "любой",
        Gender.MALE: "мужской",
        Gender.FEMALE: "женский",
        Gender.UNKNOWN: "не определён",
    }[value]


def filters_text(filters: ParseFilters) -> str:
    return (
        "<b>Фильтры результата</b>\n\n"
        f"⭐ Premium: <b>{_tri_state(filters.premium)}</b>\n"
        f"📝 Есть описание: <b>{_tri_state(filters.has_bio)}</b>\n"
        f"👤 Пол: <b>{_gender_label(filters.gender)}</b>\n"
        f"🖼 Минимум фото: <b>{filters.min_photos}</b>\n\n"
        "Пол в Telegram отсутствует: показывается только оценка по имени с уверенностью."
    )


def filters_keyboard(filters: ParseFilters) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"⭐ Premium: {_tri_state(filters.premium)}",
                    callback_data="filter:premium",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"📝 Описание: {_tri_state(filters.has_bio)}",
                    callback_data="filter:bio",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"👤 Пол: {_gender_label(filters.gender)}",
                    callback_data="filter:gender",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🖼 Мин. фото: {filters.min_photos}",
                    callback_data="filter:photos",
                )
            ],
            [InlineKeyboardButton(text="✅ Готово", callback_data="filter:done")],
        ]
    )


def _cycle(value: bool | None) -> bool | None:
    if value is None:
        return True
    if value is True:
        return False
    return None


def _cycle_gender(value: Gender | None) -> Gender | None:
    sequence: tuple[Gender | None, ...] = (
        None,
        Gender.MALE,
        Gender.FEMALE,
        Gender.UNKNOWN,
    )
    return sequence[(sequence.index(value) + 1) % len(sequence)]


def _cycle_photos(value: int) -> int:
    sequence = (0, 1, 2, 3, 5, 10)
    try:
        index = sequence.index(value)
    except ValueError:
        return 0
    return sequence[(index + 1) % len(sequence)]


def normalize_target(raw: str) -> str:
    value = raw.strip()
    if not value or len(value) > 250 or any(character.isspace() for character in value):
        raise ValueError("Нужен @username, t.me-ссылка или Telegram chat ID без пробелов.")

    if re.fullmatch(r"-\d{5,20}", value):
        return value
    if value.startswith("@"):
        username = value[1:]
        if re.fullmatch(r"[A-Za-z0-9_]{4,32}", username):
            return f"@{username}"
        raise ValueError("Некорректный Telegram username.")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", value):
        return f"@{value}"

    candidate = value if "://" in value else f"https://{value}"
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in {
        "t.me",
        "www.t.me",
        "telegram.me",
        "www.telegram.me",
    }:
        raise ValueError("Поддерживаются только @username и ссылки t.me/telegram.me.")
    parts = [part for part in parsed.path.split("/") if part]
    if not parts:
        raise ValueError("В ссылке отсутствует имя чата или канала.")
    if parts[0] == "s" and len(parts) >= 2:
        parts = parts[1:]
    if parts[0] == "c" and len(parts) >= 2 and parts[1].isdigit():
        return f"-100{parts[1]}"
    if parts[0] == "joinchat" and len(parts) < 2:
        raise ValueError("В invite-ссылке отсутствует hash.")
    if parts[0].startswith("+"):
        return f"https://t.me/{parts[0]}"
    if parts[0] == "joinchat":
        return f"https://t.me/{'/'.join(parts[:2])}"
    username = parts[0].lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{4,32}", username):
        raise ValueError("В ссылке указан некорректный Telegram username.")
    return f"@{username}"


def job_text(job: dict[str, Any]) -> str:
    title = job.get("target_title") or job.get("target_input") or "target"
    error = f"\n⚠️ {html.escape(str(job['error'])[:400])}" if job.get("error") else ""
    return (
        f"<b>Задание <code>{job['id']}</code></b>\n"
        f"Цель: <b>{html.escape(str(title))}</b>\n"
        f"Статус: <b>{job['status']}</b> / {job.get('progress_stage', '')}\n"
        f"Найдено: <b>{job.get('discovered', 0)}</b>\n"
        f"Обработано: <b>{job.get('processed', 0)}</b>\n"
        f"Подошло под фильтры: <b>{job.get('matched', 0)}</b>{error}"
    )


def progress_text(job_id: str, snapshot: Progress) -> str:
    stage = {
        "queued": "в очереди",
        "resolving": "открываю цель",
        "participants": "читаю список участников",
        "messages": "сканирую авторов сообщений",
        "message_author": "сканирую сообщения",
        "linked_discussion": "сканирую комментарии",
        "enriching": "читаю профили",
        "flood_wait": "жду по лимиту Telegram",
        "warning": "продолжаю с ограничением",
        "completed": "завершено ✅",
        "failed": "ошибка ❌",
        "cancelled": "отменено",
        "interrupted": "прервано",
    }.get(snapshot.stage, snapshot.stage)
    detail = f"\n{html.escape(snapshot.detail[:500])}" if snapshot.detail else ""
    return (
        f"<b>Парсинг <code>{job_id}</code></b>\n"
        f"Этап: <b>{stage}</b>\n"
        f"Найдено: <b>{snapshot.discovered}</b>\n"
        f"Обработано: <b>{snapshot.processed}</b>\n"
        f"Подошло: <b>{snapshot.matched}</b>{detail}"
    )


def vpn_monitor_text(status: dict[str, Any]) -> str:
    active = int(status.get("active_sources") or 0)
    total = int(status.get("total_sources") or 0)
    complete = int(status.get("backfill_complete_sources") or 0)
    errors = int(status.get("error_sources") or 0)
    last_success = status.get("last_success_at") or "ещё нет"
    flood_wait = int(status.get("flood_wait_seconds") or 0)
    wait_line = f"\n⏳ FLOOD_WAIT: <b>{flood_wait} с</b>" if flood_wait else ""
    discovery_line = (
        "Автопоиск новых чатов: <b>включён</b>\n"
        if status.get("auto_discovery")
        else "Автопоиск новых чатов: <b>выключен</b>\n"
    )
    return (
        "<b>📡 VPN-монитор</b>\n\n"
        f"Источники: <b>{active}</b> активных / {total} всего\n"
        f"История дособрана: <b>{complete}/{active}</b>\n"
        f"Источники с ошибкой: <b>{errors}</b>\n"
        f"Просмотрено сообщений: <b>{int(status.get('messages_scanned') or 0)}</b>\n"
        f"Жалоб: <b>{int(status.get('complaints_24h') or 0)}</b> за 24ч / "
        f"<b>{int(status.get('complaints_7d') or 0)}</b> за 7д / "
        f"<b>{int(status.get('complaints_30d') or 0)}</b> за 30д / "
        f"<b>{int(status.get('total_complaints') or 0)}</b> всего\n"
        f"{discovery_line}"
        f"Последний успешный сбор: <code>{html.escape(str(last_success))}</code>"
        f"{wait_line}\n\n"
        "Покрытие = чаты, доступные подключённому аккаунту и добавленные в монитор. "
        "Telegram не даёт глобальную ленту всех чужих чатов."
    )


async def safe_delete(message: Message) -> None:
    with contextlib.suppress(TelegramBadRequest):
        await message.delete()


def create_dispatcher(
    settings: Settings,
    database: Database,
    telegram: TelegramClientManager,
    jobs: JobManager,
    exporter: Exporter,
    vpn_monitor: VpnMonitor | None = None,
) -> Dispatcher:
    router = Router(name="owner-ui")
    middleware = OwnerOnlyMiddleware(settings.owner_telegram_id)
    router.message.outer_middleware(middleware)
    router.callback_query.outer_middleware(middleware)
    last_progress_update: dict[str, float] = {}

    async def show_status(message: Message) -> None:
        try:
            state = await telegram.status()
        except Exception as exc:
            await message.answer(f"❌ Не удалось проверить Telegram: {html.escape(str(exc))}")
            return
        active = jobs.active_job_id or "нет"
        if state.authorized:
            auth = f"✅ {html.escape(state.display_name or '')}"
            if state.phone:
                auth += f" (+{html.escape(state.phone.lstrip('+'))})"
        else:
            auth = "❌ не подключён"
        monitor_status = (
            vpn_monitor.status()
            if vpn_monitor
            else database.vpn_monitor_summary(settings.owner_telegram_id)
        )
        await message.answer(
            f"<b>Статус My-TG-Soft</b>\n\nTelegram-аккаунт: {auth}\n"
            f"Активное задание: <code>{active}</code>\n"
            f"VPN-источников: <b>{int(monitor_status.get('active_sources') or 0)}</b>\n"
            f"Жалоб за 24ч: <b>{int(monitor_status.get('complaints_24h') or 0)}</b>",
            reply_markup=main_keyboard(),
        )

    def progress_callback(bot: Bot, chat_id: int, message_id: int) -> JobProgressCallback:
        async def update(job_id: str, snapshot: Progress) -> None:
            now = time.monotonic()
            last = last_progress_update.get(job_id, 0.0)
            if snapshot.stage not in FINAL_STAGES | {"warning", "flood_wait"} and now - last < 3:
                return
            last_progress_update[job_id] = now
            running = snapshot.stage not in FINAL_STAGES
            keyboard = job_keyboard(job_id, running=running)
            try:
                await bot.edit_message_text(
                    progress_text(job_id, snapshot),
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=keyboard,
                )
            except TelegramRetryAfter:
                return
            except TelegramBadRequest as exc:
                if "message is not modified" not in str(exc).lower():
                    raise
            finally:
                if snapshot.stage in FINAL_STAGES:
                    last_progress_update.pop(job_id, None)

        return update

    async def start_export(message: Message, job_id: str, file_format: ExportFormat) -> None:
        job = database.get_job(job_id, settings.owner_telegram_id)
        if not job:
            await message.answer("Задание не найдено.")
            return
        try:
            result = exporter.export(job_id, file_format)
            partial = job["status"] != JobStatus.COMPLETED.value
            status_note = "\n⚠️ Частичный результат" if partial else ""
            await message.answer_document(
                FSInputFile(result.path),
                caption=(
                    f"✅ <b>{result.rows}</b> контактов по фильтрам{status_note}\n"
                    f"Задание: <code>{job_id}</code>"
                ),
            )
        except Exception as exc:
            await message.answer(f"❌ Ошибка экспорта: {html.escape(str(exc))}")

    async def send_vpn_export(message: Message, period: ReportPeriod) -> None:
        notice = await message.answer("⏳ Готовлю TXT со всеми жалобами…")
        try:
            result = await asyncio.to_thread(
                exporter.export_vpn_complaints,
                settings.owner_telegram_id,
                period,
            )
            coverage = (
                vpn_monitor.status()
                if vpn_monitor
                else database.vpn_monitor_summary(settings.owner_telegram_id)
            )
            active_sources = int(coverage.get("active_sources") or 0)
            complete_sources = int(coverage.get("backfill_complete_sources") or 0)
            coverage_note = (
                "\n⚠️ История ещё дособирается: "
                f"{complete_sources}/{active_sources} источников готовы."
                if complete_sources < active_sources
                else ""
            )
            await notice.edit_text(
                f"✅ Найдено <b>{result.rows}</b> жалоб. "
                f"Файлов: <b>{len(result.paths)}</b>.{coverage_note}"
            )
            for index, path in enumerate(result.paths, 1):
                part = f"\nЧасть {index}/{len(result.paths)}" if len(result.paths) > 1 else ""
                await message.answer_document(
                    FSInputFile(path),
                    caption=(
                        f"📄 <b>{result.rows}</b> недовольных сообщений\n"
                        f"Период: <b>{html.escape(period.label)}</b>{part}"
                    ),
                )
        except Exception as exc:
            await notice.edit_text(f"❌ Ошибка TXT-экспорта: {html.escape(str(exc))}")

    async def show_monitor_menu(message: Message, *, edit: bool = False) -> None:
        if vpn_monitor is None:
            text = "❌ VPN-монитор не подключён к этому запуску."
            if edit:
                await message.edit_text(text)
            else:
                await message.answer(text)
            return
        text = vpn_monitor_text(vpn_monitor.status())
        if edit:
            await message.edit_text(text, reply_markup=monitor_keyboard())
        else:
            await message.answer(text, reply_markup=monitor_keyboard())

    async def show_vpn_sources(message: Message, page: int) -> None:
        page_size = 20
        total = int(database.vpn_monitor_summary(settings.owner_telegram_id)["total_sources"])
        last_page = max(0, (total - 1) // page_size)
        page = min(max(0, page), last_page)
        sources = database.list_vpn_sources(
            settings.owner_telegram_id,
            limit=page_size,
            offset=page * page_size,
        )
        if not sources:
            await message.edit_text(
                "Источников пока нет. Запустите автопоиск или добавьте чат вручную.",
                reply_markup=monitor_keyboard(),
            )
            return
        lines = [
            f"<b>VPN-источники</b> — страница {page + 1}/{last_page + 1}",
            "Нажатие включает или приостанавливает источник.",
            "",
        ]
        for source in sources:
            active = "✅" if source["active"] else "⏸"
            history = "готова" if source["backfill_complete"] else "досбор"
            error = " ⚠️" if source.get("last_error") else ""
            lines.append(
                f"{active} <b>{html.escape(str(source['title']))}</b> — {history}{error}, "
                f"жалоб: {int(source['complaints_found'])}"
            )
        await message.edit_text(
            "\n".join(lines),
            reply_markup=vpn_sources_keyboard(
                sources,
                page=page,
                total=total,
                page_size=page_size,
            ),
        )

    async def queue_job(message: Message, state: FSMContext, days: int | None) -> str | None:
        data = await state.get_data()
        required = {"target", "mode", "message_limit"}
        if not required.issubset(data):
            await state.clear()
            await message.answer("Эта кнопка устарела. Начните новый парсинг: /parse")
            return None
        filters = database.get_filters(settings.owner_telegram_id)
        options = ParseOptions(
            target=str(data["target"]),
            mode=ParseMode(str(data["mode"])),
            message_limit=int(data["message_limit"]),
            days=days,
            max_users=settings.max_users_per_job,
            include_linked_discussion=True,
            filters=filters,
        )
        await state.clear()
        placeholder = await message.answer("⏳ Создаю задание…")
        if message.bot is None:
            raise RuntimeError("Bot context is unavailable")
        callback = progress_callback(message.bot, message.chat.id, placeholder.message_id)
        try:
            job_id = await jobs.submit(settings.owner_telegram_id, options, callback)
        except RuntimeError as exc:
            await placeholder.edit_text(f"❌ {html.escape(str(exc))}")
            return None
        await placeholder.edit_text(
            progress_text(job_id, Progress("queued", 0, 0, 0, options.target)),
            reply_markup=job_keyboard(job_id, running=True),
        )
        return job_id

    @router.message(CommandStart())
    async def command_start(message: Message, state: FSMContext) -> None:
        await state.clear()
        await message.answer(
            "<b>My-TG-Soft</b> — парсер и VPN-монитор.\n\n"
            "1. Подключите свой Telegram-аккаунт.\n"
            "2. Для контактов запустите парсинг.\n"
            "3. Для жалоб откройте «📡 VPN-монитор» и добавьте источники.\n\n"
            "Бот видит только те данные, которые Telegram отдаёт вашему аккаунту.",
            reply_markup=main_keyboard(),
        )

    @router.message(Command("help"))
    @router.message(F.text == BTN_HELP)
    async def command_help(message: Message) -> None:
        await message.answer(
            "<b>Команды</b>\n"
            "/connect — подключить Telegram-аккаунт\n"
            "/parse — новое задание\n"
            "/filters — Premium, bio, фото, пол\n"
            "/monitor — жалобы на VPN и TXT-отчёты\n"
            "/jobs — последние задания\n"
            "/export [id] [csv|xlsx] — скачать результат\n"
            "/cancel [id] — отменить\n"
            "/resume &lt;id&gt; — повторить/дополнить\n"
            "/logout — отключить Telegram-аккаунт\n"
            "/status — состояние\n\n"
            "<b>Режимы</b>\n"
            "• Гибрид: участники + авторы сообщений (рекомендуется).\n"
            "• Сообщения: помогает при скрытом списке.\n"
            "• Участники: быстро, но Telegram может не дать доступ."
        )

    @router.message(Command("status"))
    @router.message(F.text == BTN_STATUS)
    async def command_status(message: Message) -> None:
        await show_status(message)

    @router.message(Command("monitor"))
    @router.message(F.text == BTN_MONITOR)
    async def command_monitor(message: Message, state: FSMContext) -> None:
        await state.clear()
        await show_monitor_menu(message)

    @router.callback_query(F.data == "vpn_menu")
    async def callback_vpn_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if isinstance(callback.message, Message):
            await show_monitor_menu(callback.message, edit=True)
        await callback.answer()

    @router.callback_query(F.data == "vpn_discover")
    async def callback_vpn_discover(callback: CallbackQuery) -> None:
        if vpn_monitor is None:
            await callback.answer("Монитор недоступен", show_alert=True)
            return
        await callback.answer("Ищу VPN-чаты…")
        if isinstance(callback.message, Message):
            await callback.message.edit_text("⏳ Читаю список диалогов Telegram…")
        try:
            result = await vpn_monitor.discover_sources()
        except (VpnMonitorError, TelegramAuthorizationError) as exc:
            if isinstance(callback.message, Message):
                await callback.message.edit_text(
                    f"❌ {html.escape(str(exc))}", reply_markup=monitor_keyboard()
                )
            return
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "✅ <b>Синхронизация завершена</b>\n\n"
                f"Диалогов проверено: <b>{result.dialogs_scanned}</b>\n"
                f"VPN-кандидатов: <b>{result.candidates}</b>\n"
                f"Новых источников: <b>{result.created}</b>\n"
                f"Уже были добавлены: <b>{result.already_registered}</b>\n\n"
                "Автопоиск проверяет название и недавние сообщения. В общих чатах жалоба "
                "считается VPN-жалобой только при явном VPN/протокольном контексте.",
                reply_markup=monitor_keyboard(),
            )

    @router.callback_query(F.data == "vpn_add")
    async def callback_vpn_add(callback: CallbackQuery, state: FSMContext) -> None:
        if vpn_monitor is None:
            await callback.answer("Монитор недоступен", show_alert=True)
            return
        await state.set_state(MonitorStates.add_source)
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "Отправьте <b>@username</b>, t.me-ссылку или ID VPN-чата.\n\n"
                "Если дать канал, бот сам возьмёт его связанное обсуждение. "
                "Аккаунт уже должен иметь доступ.",
                reply_markup=cancel_keyboard(),
            )
        await callback.answer()

    @router.message(MonitorStates.add_source)
    async def monitor_add_source(message: Message, state: FSMContext) -> None:
        if vpn_monitor is None:
            await state.clear()
            await message.answer("❌ Монитор недоступен.")
            return
        try:
            target = normalize_target(message.text or "")
            result = await vpn_monitor.add_source(target)
        except (ValueError, VpnMonitorError, TelegramAuthorizationError) as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await state.clear()
        note = "добавлен" if result.created else "уже был добавлен и включён"
        discussion = "\n💬 Взято связанное обсуждение." if result.redirected_to_discussion else ""
        await message.answer(
            f"✅ Источник <b>{html.escape(str(result.source['title']))}</b> {note}."
            f"{discussion}\nСбор и досбор истории запущены.",
            reply_markup=monitor_keyboard(),
        )

    @router.callback_query(F.data.startswith("vpn_sources"))
    async def callback_vpn_sources(callback: CallbackQuery) -> None:
        if not isinstance(callback.message, Message):
            await callback.answer()
            return
        parts = (callback.data or "").split(":", 1)
        page = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else 0
        await show_vpn_sources(callback.message, page)
        await callback.answer()

    @router.callback_query(F.data.startswith("vpn_source:"))
    async def callback_vpn_source(callback: CallbackQuery) -> None:
        parts = (callback.data or "").split(":")
        if (
            len(parts) not in {3, 4}
            or parts[2] != "toggle"
            or not parts[1].isdigit()
            or len(parts) == 4
            and not parts[3].isdigit()
        ):
            await callback.answer("Неверная кнопка", show_alert=True)
            return
        source_id = int(parts[1])
        source = database.get_vpn_source(source_id, settings.owner_telegram_id)
        if source is None:
            await callback.answer("Источник не найден", show_alert=True)
            return
        active = not bool(source["active"])
        page = int(parts[3]) if len(parts) == 4 else 0
        database.set_vpn_source_active(source_id, settings.owner_telegram_id, active)
        if active and vpn_monitor:
            vpn_monitor.request_sync()
        await callback.answer("Источник включён" if active else "Источник приостановлен")
        if isinstance(callback.message, Message):
            await show_vpn_sources(callback.message, page)

    @router.callback_query(F.data == "vpn_sync")
    async def callback_vpn_sync(callback: CallbackQuery) -> None:
        if vpn_monitor is None:
            await callback.answer("Монитор недоступен", show_alert=True)
            return
        vpn_monitor.request_sync()
        await callback.answer("Сканирование запущено")

    @router.callback_query(F.data == "vpn_export_menu")
    async def callback_vpn_export_menu(callback: CallbackQuery, state: FSMContext) -> None:
        await state.clear()
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "За какой период скачать все недовольные сообщения?",
                reply_markup=vpn_period_keyboard(),
            )
        await callback.answer()

    @router.callback_query(F.data.startswith("vpn_period:"))
    async def callback_vpn_period(callback: CallbackQuery, state: FSMContext) -> None:
        key = (callback.data or "").split(":", 1)[1]
        if key == "custom":
            await state.set_state(MonitorStates.custom_period)
            if isinstance(callback.message, Message):
                await callback.message.edit_text(
                    "Введите даты включительно:\n<code>01.08.2026 - 06.08.2026</code>",
                    reply_markup=cancel_keyboard(),
                )
            await callback.answer()
            return
        try:
            period = preset_period(key, timezone_name=settings.report_timezone)
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await state.clear()
        if isinstance(callback.message, Message):
            await callback.answer("Готовлю TXT…")
            await send_vpn_export(callback.message, period)
        else:
            await callback.answer()

    @router.message(MonitorStates.custom_period)
    async def monitor_custom_period(message: Message, state: FSMContext) -> None:
        try:
            period = parse_custom_period(message.text or "", timezone_name=settings.report_timezone)
        except ValueError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await state.clear()
        await send_vpn_export(message, period)

    @router.message(Command("connect"))
    @router.message(F.text == BTN_CONNECT)
    async def command_connect(message: Message, state: FSMContext) -> None:
        try:
            current = await telegram.status()
        except TelegramAuthorizationError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        if current.authorized:
            await message.answer(
                f"✅ Уже подключён: <b>{html.escape(current.display_name or '')}</b>\n"
                "Для смены аккаунта используйте /logout."
            )
            return
        await state.set_state(AuthStates.phone)
        await message.answer(
            "Отправьте номер Telegram в международном формате, "
            "например <code>+79991234567</code>.\n"
            "Сообщение будет сразу удалено из чата.",
            reply_markup=cancel_keyboard(),
        )

    @router.message(AuthStates.phone)
    async def auth_phone(message: Message, state: FSMContext) -> None:
        raw = (message.text or "").strip()
        await safe_delete(message)
        digits = re.sub(r"\D", "", raw)
        if not 10 <= len(digits) <= 15:
            await message.answer("Неверный номер. Пример: <code>+79991234567</code>.")
            return
        phone = f"+{digits}"
        notice = await message.answer("⏳ Запрашиваю код…")
        try:
            await telegram.send_code(phone)
        except TelegramAuthorizationError as exc:
            await notice.edit_text(f"❌ {html.escape(str(exc))}")
            return
        await state.update_data(phone=phone)
        await state.set_state(AuthStates.code)
        await notice.edit_text(
            "Код отправлен Telegram. Введите его цифрами.\nСообщение с кодом будет удалено.",
            reply_markup=cancel_keyboard(),
        )

    @router.message(AuthStates.code)
    async def auth_code(message: Message, state: FSMContext) -> None:
        code = re.sub(r"\D", "", message.text or "")
        await safe_delete(message)
        if not 4 <= len(code) <= 8:
            await message.answer("Код должен состоять из цифр.")
            return
        try:
            result = await telegram.sign_in_code(code)
        except TelegramAuthorizationError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        if result == "password_required":
            await state.set_state(AuthStates.password)
            await message.answer(
                "🔐 На аккаунте включена 2FA. Отправьте облачный пароль; он будет сразу удалён.",
                reply_markup=cancel_keyboard(),
            )
            return
        await state.clear()
        if vpn_monitor:
            vpn_monitor.request_discovery()
        await message.answer("✅ Telegram-аккаунт подключён.", reply_markup=main_keyboard())

    @router.message(AuthStates.password)
    async def auth_password(message: Message, state: FSMContext) -> None:
        password = message.text or ""
        await safe_delete(message)
        if not password:
            await message.answer("Пароль не может быть пустым.")
            return
        try:
            await telegram.sign_in_password(password)
        except TelegramAuthorizationError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        await state.clear()
        if vpn_monitor:
            vpn_monitor.request_discovery()
        await message.answer("✅ Telegram-аккаунт подключён.", reply_markup=main_keyboard())

    @router.message(Command("logout"))
    async def command_logout(message: Message) -> None:
        if database.has_unfinished_jobs(settings.owner_telegram_id):
            await message.answer(
                "Сначала отмените активные и ожидающие задания через /jobs, "
                "затем повторите /logout."
            )
            return
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="Да, отключить", callback_data="logout:confirm"),
                    InlineKeyboardButton(text="Отмена", callback_data="logout:cancel"),
                ]
            ]
        )
        await message.answer(
            "Отключить Telegram-аккаунт и удалить зашифрованную сессию?",
            reply_markup=keyboard,
        )

    @router.callback_query(F.data.startswith("logout:"))
    async def callback_logout(callback: CallbackQuery) -> None:
        if callback.data == "logout:confirm":
            if database.has_unfinished_jobs(settings.owner_telegram_id):
                await callback.answer(
                    "Сначала отмените активные задания через /jobs.", show_alert=True
                )
                return
            if vpn_monitor:
                await vpn_monitor.shutdown()
            try:
                await telegram.log_out()
            except TelegramAuthorizationError as exc:
                await callback.answer(str(exc), show_alert=True)
                return
            finally:
                if vpn_monitor:
                    await vpn_monitor.start()
            if isinstance(callback.message, Message):
                await callback.message.edit_text("✅ Telegram-аккаунт отключён.")
        elif isinstance(callback.message, Message):
            await callback.message.edit_text("Отменено.")
        await callback.answer()

    @router.message(Command("filters"))
    @router.message(F.text == BTN_FILTERS)
    async def command_filters(message: Message) -> None:
        filters = database.get_filters(settings.owner_telegram_id)
        await message.answer(filters_text(filters), reply_markup=filters_keyboard(filters))

    @router.callback_query(F.data.startswith("filter:"))
    async def callback_filter(callback: CallbackQuery) -> None:
        action = (callback.data or "").split(":", 1)[1]
        if action not in {"premium", "bio", "gender", "photos", "done"}:
            await callback.answer("Неизвестный фильтр", show_alert=True)
            return
        filters = database.get_filters(settings.owner_telegram_id)
        if action == "done":
            if isinstance(callback.message, Message):
                await callback.message.edit_text(filters_text(filters) + "\n\n✅ Сохранено.")
            await callback.answer()
            return
        filters = ParseFilters(
            premium=_cycle(filters.premium) if action == "premium" else filters.premium,
            has_bio=_cycle(filters.has_bio) if action == "bio" else filters.has_bio,
            gender=_cycle_gender(filters.gender) if action == "gender" else filters.gender,
            min_photos=_cycle_photos(filters.min_photos)
            if action == "photos"
            else filters.min_photos,
        )
        database.set_filters(settings.owner_telegram_id, filters)
        if isinstance(callback.message, Message):
            with contextlib.suppress(TelegramBadRequest):
                await callback.message.edit_text(
                    filters_text(filters), reply_markup=filters_keyboard(filters)
                )
        await callback.answer("Сохранено")

    @router.message(Command("parse"))
    @router.message(F.text == BTN_PARSE)
    async def command_parse(message: Message, state: FSMContext) -> None:
        try:
            authorized = (await telegram.status()).authorized
        except TelegramAuthorizationError as exc:
            await message.answer(f"❌ {html.escape(str(exc))}")
            return
        if not authorized:
            await message.answer("Сначала подключите Telegram-аккаунт: /connect")
            return
        await state.set_state(ParseStates.target)
        await message.answer(
            "Отправьте <code>@username</code> или <code>https://t.me/...</code> группы/канала.\n"
            "Для закрытой группы аккаунт должен уже быть её участником.",
            reply_markup=cancel_keyboard(),
        )

    @router.message(ParseStates.target)
    async def parse_target(message: Message, state: FSMContext) -> None:
        try:
            target = normalize_target(message.text or "")
        except ValueError as exc:
            await message.answer(html.escape(str(exc)))
            return
        await state.update_data(target=target)
        await state.set_state(ParseStates.mode)
        await message.answer(
            "Выберите режим. <b>Гибрид</b> даёт максимальное покрытие.",
            reply_markup=parse_mode_keyboard(),
        )

    @router.callback_query(ParseStates.mode, F.data.startswith("parse_mode:"))
    async def callback_parse_mode(callback: CallbackQuery, state: FSMContext) -> None:
        mode = (callback.data or "").split(":", 1)[1]
        if mode not in {item.value for item in ParseMode}:
            await callback.answer("Неверный режим", show_alert=True)
            return
        await state.update_data(mode=mode)
        if mode == ParseMode.PARTICIPANTS.value:
            await state.update_data(message_limit=settings.default_message_limit)
            if isinstance(callback.message, Message):
                job_id = await queue_job(callback.message, state, None)
                await callback.answer("Задание создано" if job_id else "Не удалось создать")
            else:
                await callback.answer()
            return
        await state.set_state(ParseStates.message_limit)
        if isinstance(callback.message, Message):
            await callback.message.edit_text(
                "Сколько сообщений просмотреть? Можно ввести своё число.",
                reply_markup=limit_keyboard(
                    settings.default_message_limit, settings.max_message_limit
                ),
            )
        await callback.answer()

    async def accept_limit(value: int, message: Message, state: FSMContext) -> None:
        if not 1 <= value <= settings.max_message_limit:
            await message.answer(
                f"Число должно быть от 1 до {settings.max_message_limit:,}.".replace(",", " ")
            )
            return
        await state.update_data(message_limit=value)
        await state.set_state(ParseStates.period)
        await message.answer("За какой период?", reply_markup=days_keyboard())

    @router.message(ParseStates.message_limit)
    async def parse_limit_text(message: Message, state: FSMContext) -> None:
        raw = re.sub(r"[\s_]", "", message.text or "")
        if not raw.isdigit():
            await message.answer("Введите целое число.")
            return
        await accept_limit(int(raw), message, state)

    @router.callback_query(ParseStates.message_limit, F.data.startswith("parse_limit:"))
    async def callback_parse_limit(callback: CallbackQuery, state: FSMContext) -> None:
        try:
            value = int((callback.data or "").split(":", 1)[1])
        except ValueError:
            await callback.answer("Некорректный лимит", show_alert=True)
            return
        if not 1 <= value <= settings.max_message_limit:
            await callback.answer(
                f"Допустимо от 1 до {settings.max_message_limit}", show_alert=True
            )
            return
        await state.update_data(message_limit=value)
        await state.set_state(ParseStates.period)
        if isinstance(callback.message, Message):
            await callback.message.edit_text("За какой период?", reply_markup=days_keyboard())
        await callback.answer()

    @router.callback_query(ParseStates.period, F.data.startswith("parse_days:"))
    async def callback_parse_days(callback: CallbackQuery, state: FSMContext) -> None:
        try:
            days_value = int((callback.data or "").split(":", 1)[1])
        except ValueError:
            await callback.answer("Некорректный период", show_alert=True)
            return
        if days_value not in {0, 7, 30, 90}:
            await callback.answer("Некорректный период", show_alert=True)
            return
        if not isinstance(callback.message, Message):
            await callback.answer()
            return
        job_id = await queue_job(callback.message, state, days_value or None)
        await callback.answer("Задание создано" if job_id else "Не удалось создать")

    @router.callback_query(F.data.startswith("parse_"))
    async def callback_stale_parse(callback: CallbackQuery) -> None:
        await callback.answer("Кнопка устарела. Начните заново: /parse", show_alert=True)

    @router.callback_query(F.data.startswith("vpn_"))
    async def callback_stale_vpn(callback: CallbackQuery) -> None:
        await callback.answer("Кнопка устарела. Откройте монитор: /monitor", show_alert=True)

    @router.callback_query(F.data == "flow:cancel")
    async def callback_flow_cancel(callback: CallbackQuery, state: FSMContext) -> None:
        await telegram.cancel_authorization()
        await state.clear()
        if isinstance(callback.message, Message):
            await callback.message.edit_text("Операция отменена.")
        await callback.answer()

    @router.message(Command("jobs"))
    @router.message(F.text == BTN_JOBS)
    async def command_jobs(message: Message) -> None:
        items = database.list_jobs(settings.owner_telegram_id, 10)
        if not items:
            await message.answer("Заданий пока нет.")
            return
        for item in items:
            running = item["status"] in {JobStatus.QUEUED.value, JobStatus.RUNNING.value}
            await message.answer(
                job_text(item), reply_markup=job_keyboard(item["id"], running=running)
            )

    @router.message(Command("export"))
    async def command_export(message: Message) -> None:
        parts = (message.text or "").split()
        job_id: str | None = None
        file_format: ExportFormat = "csv"
        if len(parts) >= 2:
            job_id = parts[1]
        if len(parts) >= 3 and parts[2].lower() in {"csv", "xlsx"}:
            file_format = parts[2].lower()  # type: ignore[assignment]
        if job_id is None:
            latest = database.latest_exportable_job(settings.owner_telegram_id)
            job_id = str(latest["id"]) if latest else None
        if not job_id:
            await message.answer("Нет заданий для экспорта.")
            return
        await start_export(message, job_id, file_format)

    @router.callback_query(F.data.startswith("export:"))
    async def callback_export(callback: CallbackQuery) -> None:
        _, job_id, raw_format = (callback.data or "").split(":", 2)
        if isinstance(callback.message, Message):
            await callback.answer("Готовлю файл…")
            await start_export(callback.message, job_id, raw_format)  # type: ignore[arg-type]
        else:
            await callback.answer()

    @router.message(Command("cancel"))
    async def command_cancel(message: Message) -> None:
        parts = (message.text or "").split()
        job_id = parts[1] if len(parts) > 1 else jobs.active_job_id
        if not job_id or not await jobs.cancel(job_id, settings.owner_telegram_id):
            await message.answer("Нет активного задания с таким ID.")
            return
        await message.answer(f"⏹ Отменяю <code>{job_id}</code>…")

    @router.callback_query(F.data.startswith("cancel:"))
    async def callback_cancel(callback: CallbackQuery) -> None:
        job_id = (callback.data or "").split(":", 1)[1]
        cancelled = await jobs.cancel(job_id, settings.owner_telegram_id)
        await callback.answer(
            "Отменяю…" if cancelled else "Задание уже неактивно", show_alert=not cancelled
        )

    async def resume_job(message: Message, job_id: str) -> None:
        placeholder = await message.answer(f"⏳ Возобновляю <code>{job_id}</code>…")
        if message.bot is None:
            raise RuntimeError("Bot context is unavailable")
        callback = progress_callback(message.bot, message.chat.id, placeholder.message_id)
        try:
            await jobs.resume(job_id, settings.owner_telegram_id, callback)
        except (KeyError, ValueError, RuntimeError) as exc:
            await placeholder.edit_text(f"❌ {html.escape(str(exc))}")
            return
        await placeholder.edit_text(
            progress_text(job_id, Progress("queued", 0, 0, 0, "повторный запуск")),
            reply_markup=job_keyboard(job_id, running=True),
        )

    @router.message(Command("resume"))
    async def command_resume(message: Message) -> None:
        parts = (message.text or "").split()
        if len(parts) < 2:
            await message.answer("Укажите ID: <code>/resume abc123</code>")
            return
        await resume_job(message, parts[1])

    @router.callback_query(F.data.startswith("resume:"))
    async def callback_resume(callback: CallbackQuery) -> None:
        job_id = (callback.data or "").split(":", 1)[1]
        if isinstance(callback.message, Message):
            await callback.answer()
            await resume_job(callback.message, job_id)
        else:
            await callback.answer()

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)
    return dispatcher


async def configure_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="connect", description="Подключить Telegram-аккаунт"),
            BotCommand(command="parse", description="Новый парсинг"),
            BotCommand(command="filters", description="Фильтры результата"),
            BotCommand(command="monitor", description="VPN-жалобы и TXT-отчёты"),
            BotCommand(command="jobs", description="Задания"),
            BotCommand(command="export", description="Скачать CSV/XLSX"),
            BotCommand(command="cancel", description="Отменить задание"),
            BotCommand(command="resume", description="Повторить задание"),
            BotCommand(command="logout", description="Отключить Telegram-аккаунт"),
            BotCommand(command="status", description="Статус"),
            BotCommand(command="help", description="Помощь"),
        ]
    )
