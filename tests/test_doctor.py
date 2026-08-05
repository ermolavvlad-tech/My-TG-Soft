from __future__ import annotations

from pathlib import Path

import pytest

from tg_parser_bot.doctor import run_checks
from tg_parser_bot.security import SessionCipher


@pytest.mark.asyncio
async def test_offline_doctor_validates_runtime(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    values = {
        "BOT_TOKEN": "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        "OWNER_TELEGRAM_ID": "42",
        "TELEGRAM_API_ID": "100500",
        "TELEGRAM_API_HASH": "0123456789abcdef0123456789abcdef",
        "SESSION_ENCRYPTION_KEY": SessionCipher.generate_key(),
        "DATABASE_PATH": str(tmp_path / "data" / "app.sqlite3"),
        "EXPORT_DIR": str(tmp_path / "exports"),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    assert await run_checks(online=False) == [
        "SQLite: ok",
        "VPN monitor storage: ok",
        "Session encryption: ok",
    ]
