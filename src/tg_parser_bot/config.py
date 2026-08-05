from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet
from dotenv import load_dotenv


class ConfigurationError(ValueError):
    """Raised when mandatory runtime configuration is missing or invalid."""


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigurationError(f"Environment variable {name} is required")
    return value


def validate_bot_token(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"\d{5,16}:[A-Za-z0-9_-]{20,}", value):
        raise ConfigurationError(
            "BOT_TOKEN has an invalid format; copy the complete token from @BotFather"
        )
    return value


def validate_telegram_api_hash(value: str) -> str:
    value = value.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", value):
        raise ConfigurationError(
            "TELEGRAM_API_HASH must contain 32 hexadecimal characters from my.telegram.org/apps"
        )
    return value


def _positive_int(name: str, default: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None and default is not None:
        return default
    try:
        value = int(raw or "")
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ConfigurationError(f"{name} must be positive")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be an integer") from exc
    if value < 0:
        raise ConfigurationError(f"{name} cannot be negative")
    return value


def _positive_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ConfigurationError(f"{name} must be a number") from exc
    if value < 0:
        raise ConfigurationError(f"{name} cannot be negative")
    return value


def _boolean(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false")


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    owner_telegram_id: int
    telegram_api_id: int
    telegram_api_hash: str
    session_encryption_key: str
    database_path: Path
    export_dir: Path
    default_message_limit: int = 5_000
    max_message_limit: int = 100_000
    max_users_per_job: int = 10_000
    request_delay_seconds: float = 0.2
    gender_inference_enabled: bool = True
    vpn_monitor_enabled: bool = True
    vpn_monitor_poll_seconds: float = 30.0
    vpn_monitor_auto_discovery: bool = True
    vpn_monitor_discovery_interval_seconds: float = 21_600.0
    vpn_monitor_discovery_message_limit: int = 50
    vpn_monitor_backfill_days: int = 365
    vpn_monitor_batch_size: int = 1_000
    vpn_monitor_max_batches_per_cycle: int = 3
    report_timezone: str = "Europe/Moscow"
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> Settings:
        if env_file:
            load_dotenv(env_file)

        encryption_key = _required("SESSION_ENCRYPTION_KEY")
        try:
            Fernet(encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise ConfigurationError(
                "SESSION_ENCRYPTION_KEY must be a valid Fernet key; "
                "run: python -m tg_parser_bot.keygen"
            ) from exc

        default_limit = _positive_int("DEFAULT_MESSAGE_LIMIT", 5_000)
        max_limit = _positive_int("MAX_MESSAGE_LIMIT", 100_000)
        if default_limit > max_limit:
            raise ConfigurationError("DEFAULT_MESSAGE_LIMIT cannot exceed MAX_MESSAGE_LIMIT")

        log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigurationError(
                "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL"
            )

        monitor_poll = _positive_float("VPN_MONITOR_POLL_SECONDS", 30.0)
        if monitor_poll < 5:
            raise ConfigurationError("VPN_MONITOR_POLL_SECONDS must be at least 5")
        discovery_interval = _positive_float("VPN_MONITOR_DISCOVERY_INTERVAL_SECONDS", 21_600.0)
        if discovery_interval < 300:
            raise ConfigurationError("VPN_MONITOR_DISCOVERY_INTERVAL_SECONDS must be at least 300")
        discovery_message_limit = _positive_int("VPN_MONITOR_DISCOVERY_MESSAGE_LIMIT", 50)
        if discovery_message_limit > 200:
            raise ConfigurationError("VPN_MONITOR_DISCOVERY_MESSAGE_LIMIT cannot exceed 200")
        monitor_batch = _positive_int("VPN_MONITOR_BATCH_SIZE", 1_000)
        if monitor_batch > 5_000:
            raise ConfigurationError("VPN_MONITOR_BATCH_SIZE cannot exceed 5000")
        report_timezone = os.getenv("REPORT_TIMEZONE", "Europe/Moscow").strip()
        try:
            ZoneInfo(report_timezone)
        except ZoneInfoNotFoundError as exc:
            raise ConfigurationError("REPORT_TIMEZONE must be a valid IANA timezone") from exc

        settings = cls(
            bot_token=validate_bot_token(_required("BOT_TOKEN")),
            owner_telegram_id=_positive_int("OWNER_TELEGRAM_ID"),
            telegram_api_id=_positive_int("TELEGRAM_API_ID"),
            telegram_api_hash=validate_telegram_api_hash(_required("TELEGRAM_API_HASH")),
            session_encryption_key=encryption_key,
            database_path=Path(os.getenv("DATABASE_PATH", "data/tg_parser.sqlite3")),
            export_dir=Path(os.getenv("EXPORT_DIR", "data/exports")),
            default_message_limit=default_limit,
            max_message_limit=max_limit,
            max_users_per_job=_positive_int("MAX_USERS_PER_JOB", 10_000),
            request_delay_seconds=_positive_float("REQUEST_DELAY_SECONDS", 0.2),
            gender_inference_enabled=_boolean("GENDER_INFERENCE_ENABLED", True),
            vpn_monitor_enabled=_boolean("VPN_MONITOR_ENABLED", True),
            vpn_monitor_poll_seconds=monitor_poll,
            vpn_monitor_auto_discovery=_boolean("VPN_MONITOR_AUTO_DISCOVERY", True),
            vpn_monitor_discovery_interval_seconds=discovery_interval,
            vpn_monitor_discovery_message_limit=discovery_message_limit,
            vpn_monitor_backfill_days=_nonnegative_int("VPN_MONITOR_BACKFILL_DAYS", 365),
            vpn_monitor_batch_size=monitor_batch,
            vpn_monitor_max_batches_per_cycle=_positive_int("VPN_MONITOR_MAX_BATCHES_PER_CYCLE", 3),
            report_timezone=report_timezone,
            log_level=log_level,
        )
        settings.database_path.parent.mkdir(parents=True, exist_ok=True)
        settings.export_dir.mkdir(parents=True, exist_ok=True)
        return settings
