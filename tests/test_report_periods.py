from __future__ import annotations

from datetime import UTC, datetime

import pytest

from tg_parser_bot.report_periods import parse_custom_period, preset_period


def test_presets_and_moscow_today_boundaries() -> None:
    now = datetime(2026, 8, 6, 12, 0, tzinfo=UTC)

    rolling = preset_period("7d", timezone_name="Europe/Moscow", now=now)
    today = preset_period("today", timezone_name="Europe/Moscow", now=now)

    assert rolling.start_at == datetime(2026, 7, 30, 12, 0, tzinfo=UTC)
    assert today.start_at == datetime(2026, 8, 5, 21, 0, tzinfo=UTC)
    assert today.end_at == now


def test_custom_period_is_inclusive_in_configured_timezone() -> None:
    now = datetime(2026, 8, 7, 12, 0, tzinfo=UTC)

    period = parse_custom_period(
        "01.08.2026 - 06.08.2026",
        timezone_name="Europe/Moscow",
        now=now,
    )

    assert period.start_at == datetime(2026, 7, 31, 21, 0, tzinfo=UTC)
    assert period.end_at == datetime(2026, 8, 6, 21, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    "value",
    ["06.08.2026 - 01.08.2026", "2026-08-01", "40.08.2026 - 41.08.2026"],
)
def test_custom_period_rejects_invalid_ranges(value: str) -> None:
    with pytest.raises(ValueError):
        parse_custom_period(value, timezone_name="Europe/Moscow")
