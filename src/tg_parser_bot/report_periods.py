from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True, slots=True)
class ReportPeriod:
    key: str
    label: str
    start_at: datetime | None
    end_at: datetime


PRESET_PERIODS: dict[str, tuple[str, timedelta | None]] = {
    "24h": ("последние 24 часа", timedelta(hours=24)),
    "3d": ("последние 3 дня", timedelta(days=3)),
    "7d": ("последние 7 дней", timedelta(days=7)),
    "30d": ("последние 30 дней", timedelta(days=30)),
    "90d": ("последние 90 дней", timedelta(days=90)),
    "365d": ("последние 365 дней", timedelta(days=365)),
    "all": ("весь собранный период", None),
}


def preset_period(
    key: str,
    *,
    timezone_name: str,
    now: datetime | None = None,
) -> ReportPeriod:
    current = _as_utc(now or datetime.now(UTC))
    if key == "today":
        timezone = ZoneInfo(timezone_name)
        local_now = current.astimezone(timezone)
        local_start = datetime.combine(local_now.date(), time.min, timezone)
        return ReportPeriod("today", "сегодня", local_start.astimezone(UTC), current)
    try:
        label, delta = PRESET_PERIODS[key]
    except KeyError as exc:
        raise ValueError("Неизвестный период отчёта.") from exc
    return ReportPeriod(key, label, current - delta if delta else None, current)


def parse_custom_period(
    raw: str,
    *,
    timezone_name: str,
    now: datetime | None = None,
) -> ReportPeriod:
    value = raw.strip()
    match = re.fullmatch(
        r"(\d{2}[.]\d{2}[.]\d{4})\s*(?:-|\u2013|\u2014|по)\s*(\d{2}[.]\d{2}[.]\d{4})",
        value,
        flags=re.IGNORECASE,
    )
    if not match:
        raise ValueError("Формат: 01.08.2026 - 06.08.2026")
    try:
        start_date = datetime.strptime(match.group(1), "%d.%m.%Y").date()
        end_date = datetime.strptime(match.group(2), "%d.%m.%Y").date()
    except ValueError as exc:
        raise ValueError("Проверьте календарные даты в формате ДД.ММ.ГГГГ.") from exc
    if start_date > end_date:
        raise ValueError("Начало периода должно быть не позже конца.")
    if (end_date - start_date).days > 3_650:
        raise ValueError("Один отчёт может охватывать не более 10 лет.")

    timezone = ZoneInfo(timezone_name)
    start_local = datetime.combine(start_date, time.min, timezone)
    end_local = datetime.combine(end_date + timedelta(days=1), time.min, timezone)
    current = _as_utc(now or datetime.now(UTC))
    if start_local.astimezone(UTC) > current:
        raise ValueError("Период ещё не наступил.")
    end_utc = min(end_local.astimezone(UTC), current + timedelta(microseconds=1))
    label = f"{start_date:%d.%m.%Y}–{end_date:%d.%m.%Y}"
    return ReportPeriod("custom", label, start_local.astimezone(UTC), end_utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)
