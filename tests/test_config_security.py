from __future__ import annotations

from pathlib import Path

import pytest

from tg_parser_bot.config import ConfigurationError, Settings
from tg_parser_bot.security import SessionCipher, SessionDecryptionError

BOT_TOKEN = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghi"
API_HASH = "0123456789abcdef0123456789abcdef"


def test_settings_load_and_create_runtime_directories(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = SessionCipher.generate_key()
    values = {
        "BOT_TOKEN": BOT_TOKEN,
        "OWNER_TELEGRAM_ID": "42",
        "TELEGRAM_API_ID": "100500",
        "TELEGRAM_API_HASH": API_HASH,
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
    monkeypatch.setenv("BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "42")
    monkeypatch.setenv("TELEGRAM_API_ID", "100500")
    monkeypatch.setenv("TELEGRAM_API_HASH", API_HASH)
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


@pytest.mark.parametrize(
    ("name", "value", "match"),
    [
        ("BOT_TOKEN", "123:replace_me", "BOT_TOKEN"),
        ("TELEGRAM_API_HASH", "replace_me", "TELEGRAM_API_HASH"),
        ("LOG_LEVEL", "verbose", "LOG_LEVEL"),
        ("VPN_MONITOR_POLL_SECONDS", "1", "VPN_MONITOR_POLL_SECONDS"),
        (
            "VPN_MONITOR_DISCOVERY_INTERVAL_SECONDS",
            "299",
            "VPN_MONITOR_DISCOVERY_INTERVAL_SECONDS",
        ),
        (
            "VPN_MONITOR_DISCOVERY_MESSAGE_LIMIT",
            "201",
            "VPN_MONITOR_DISCOVERY_MESSAGE_LIMIT",
        ),
        ("VPN_MONITOR_BATCH_SIZE", "6000", "VPN_MONITOR_BATCH_SIZE"),
        ("REPORT_TIMEZONE", "Mars/Olympus", "REPORT_TIMEZONE"),
    ],
)
def test_settings_reject_placeholder_or_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
    match: str,
) -> None:
    monkeypatch.setenv("BOT_TOKEN", BOT_TOKEN)
    monkeypatch.setenv("OWNER_TELEGRAM_ID", "42")
    monkeypatch.setenv("TELEGRAM_API_ID", "100500")
    monkeypatch.setenv("TELEGRAM_API_HASH", API_HASH)
    monkeypatch.setenv("SESSION_ENCRYPTION_KEY", SessionCipher.generate_key())
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigurationError, match=match):
        Settings.from_env(None)
