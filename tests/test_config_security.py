from __future__ import annotations

from pathlib import Path

import pytest

from tg_parser_bot.config import ConfigurationError, Settings
from tg_parser_bot.security import SessionCipher, SessionDecryptionError


def test_settings_load_and_create_runtime_directories(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = SessionCipher.generate_key()
    values = {
        "BOT_TOKEN": "123:token",
        "OWNER_TELEGRAM_ID": "42",
        "TELEGRAM_API_ID": "100500",
        "TELEGRAM_API_HASH": "hash",
        "SESSION_ENCRYPTION_KEY": key,
        "DATABASE_PATH": str(tmp_path / "db" / "app.sqlite3"),
        "EXPORT_DIR": str(tmp_path / "exports"),
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)

    settings = Settings.from_env(None)

    assert settings.owner_telegram_id == 42
    assert settings.database_path.parent.is_dir()
    assert settings.export_dir.is_dir()


def test_settings_reject_invalid_encryption_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:token")
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "42")
    monkeypatch.setenv("TELEGRAM_API_ID", "100500")
    monkeypatch.setenv("TELEGRAM_API_HASH", "hash")
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", "invalid")

    with pytest.raises(ConfigurationError, match="Fernet"):
        Settings.from_env(None)


def test_session_cipher_round_trip_and_wrong_key() -> None:
    first = SessionCipher(SessionCipher.generate_key())
    second = SessionCipher(SessionCipher.generate_key())
    token = first.encrypt("telegram-session-secret")

    assert first.decrypt(token) == "telegram-session-secret"
    with pytest.raises(SessionDecryptionError):
        second.decrypt(token)
