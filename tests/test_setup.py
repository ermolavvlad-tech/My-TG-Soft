from __future__ import annotations

import stat
from pathlib import Path

import pytest

from tg_parser_bot.config import Settings
from tg_parser_bot.setup import SetupValues, write_env


def test_setup_writes_valid_private_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (
        "BOT_TOKEN",
        "OWNER_TELEGRAM_ID",
        "TELEGRAM_API_ID",
        "TELEGRAM_API_HASH",
        "SESSION_ENCRYPTION_KEY",
        "DATABASE_PATH",
        "EXPORT_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    path = tmp_path / ".env"
    values = SetupValues(
        bot_token="123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi",
        owner_telegram_id=42,
        telegram_api_id=100500,
        telegram_api_hash="0123456789abcdef0123456789abcdef",
    )

    write_env(path, values)
    settings = Settings.from_env(path)

    assert settings.owner_telegram_id == 42
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert "replace_me" not in path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_env(path, values)
