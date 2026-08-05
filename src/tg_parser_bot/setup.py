from __future__ import annotations

import argparse
import getpass
import os
from dataclasses import dataclass
from pathlib import Path

from tg_parser_bot.config import validate_bot_token, validate_telegram_api_hash
from tg_parser_bot.security import SessionCipher


@dataclass(frozen=True, slots=True)
class SetupValues:
    bot_token: str
    owner_telegram_id: int
    telegram_api_id: int
    telegram_api_hash: str


def _positive_integer(raw: str, label: str) -> int:
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{label} должен быть целым числом") from exc
    if value <= 0:
        raise ValueError(f"{label} должен быть положительным")
    return value


def collect_values() -> SetupValues:
    print("Секретные значения не отображаются и не выводятся после сохранения.")
    bot_token = validate_bot_token(getpass.getpass("BOT_TOKEN от @BotFather: "))
    owner_id = _positive_integer(input("Ваш числовой Telegram ID: "), "Telegram ID")
    api_id = _positive_integer(input("TELEGRAM_API_ID с my.telegram.org/apps: "), "API ID")
    api_hash = validate_telegram_api_hash(
        getpass.getpass("TELEGRAM_API_HASH с my.telegram.org/apps: ")
    )
    return SetupValues(bot_token, owner_id, api_id, api_hash)


def render_env(values: SetupValues) -> str:
    return (
        f"BOT_TOKEN={values.bot_token}\n"
        f"OWNER_TELEGRAM_ID={values.owner_telegram_id}\n"
        f"TELEGRAM_API_ID={values.telegram_api_id}\n"
        f"TELEGRAM_API_HASH={values.telegram_api_hash}\n"
        f"SESSION_ENCRYPTION_KEY={SessionCipher.generate_key()}\n"
        "DATABASE_PATH=data/tg_parser.sqlite3\n"
        "EXPORT_DIR=data/exports\n"
        "DEFAULT_MESSAGE_LIMIT=5000\n"
        "MAX_MESSAGE_LIMIT=100000\n"
        "MAX_USERS_PER_JOB=10000\n"
        "REQUEST_DELAY_SECONDS=0.20\n"
        "GENDER_INFERENCE_ENABLED=true\n"
        "VPN_MONITOR_ENABLED=true\n"
        "VPN_MONITOR_POLL_SECONDS=30\n"
        "VPN_MONITOR_AUTO_DISCOVERY=true\n"
        "VPN_MONITOR_DISCOVERY_INTERVAL_SECONDS=21600\n"
        "VPN_MONITOR_DISCOVERY_MESSAGE_LIMIT=50\n"
        "VPN_MONITOR_BACKFILL_DAYS=365\n"
        "VPN_MONITOR_BATCH_SIZE=1000\n"
        "VPN_MONITOR_MAX_BATCHES_PER_CYCLE=3\n"
        "REPORT_TIMEZONE=Europe/Moscow\n"
        "LOG_LEVEL=INFO\n"
    )


def write_env(path: Path, values: SetupValues, *, force: bool = False) -> None:
    path = path.resolve()
    if path.exists() and not force:
        raise FileExistsError(f"{path} уже существует; используйте --force для замены")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(render_env(values))
        temporary.replace(path)
        path.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a validated My-TG-Soft .env file")
    parser.add_argument("--path", type=Path, default=Path(".env"))
    parser.add_argument("--force", action="store_true", help="replace an existing file")
    args = parser.parse_args()
    try:
        values = collect_values()
        write_env(args.path, values, force=args.force)
    except (FileExistsError, ValueError) as exc:
        raise SystemExit(f"Setup error: {exc}") from exc
    print(f"Готово: {args.path.resolve()}")
    print("Проверьте настройки: python -m tg_parser_bot.doctor --online")


if __name__ == "__main__":
    main()
