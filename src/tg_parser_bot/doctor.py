from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from typing import Any

from tg_parser_bot.config import ConfigurationError, Settings
from tg_parser_bot.database import Database
from tg_parser_bot.security import SessionCipher


async def run_checks(*, online: bool) -> list[str]:
    settings = Settings.from_env()
    database = Database(settings.database_path)
    telegram: Any = None
    bot: Any = None
    results: list[str] = []
    try:
        database.initialize()
        database.healthcheck()
        results.append("SQLite: ok")
        database.vpn_monitor_summary(settings.owner_telegram_id)
        results.append("VPN monitor storage: ok")

        cipher = SessionCipher(settings.session_encryption_key)
        probe = "my-tg-soft-healthcheck"
        if cipher.decrypt(cipher.encrypt(probe)) != probe:
            raise RuntimeError("Fernet round-trip failed")
        results.append("Session encryption: ok")

        if online:
            from aiogram import Bot

            from tg_parser_bot.telegram_client import TelegramClientManager

            bot = Bot(settings.bot_token)
            me = await bot.get_me()
            results.append(f"Bot API: ok (@{me.username or me.id})")

            telegram = TelegramClientManager(settings, database, cipher)
            state = await telegram.status()
            results.append(
                "Telegram user session: connected"
                if state.authorized
                else "Telegram user session: not connected yet; use /connect"
            )
        return results
    finally:
        if telegram:
            with contextlib.suppress(Exception):
                await telegram.disconnect()
        if bot:
            with contextlib.suppress(Exception):
                await bot.session.close()
        database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate My-TG-Soft runtime configuration")
    parser.add_argument(
        "--online",
        action="store_true",
        help="also validate BOT_TOKEN and the saved Telegram user session over the network",
    )
    args = parser.parse_args()
    try:
        results = asyncio.run(run_checks(online=args.online))
    except (ConfigurationError, OSError, RuntimeError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    except Exception as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    for result in results:
        print(result)


if __name__ == "__main__":
    main()
