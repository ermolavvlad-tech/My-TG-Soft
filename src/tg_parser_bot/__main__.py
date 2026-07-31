from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from tg_parser_bot.bot import configure_commands, create_dispatcher
from tg_parser_bot.config import ConfigurationError, Settings
from tg_parser_bot.database import Database
from tg_parser_bot.exporter import Exporter
from tg_parser_bot.security import SessionCipher
from tg_parser_bot.telegram_client import TelegramClientManager
from tg_parser_bot.worker import JobManager


async def run() -> None:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    database = Database(settings.database_path)
    database.initialize()
    cipher = SessionCipher(settings.session_encryption_key)
    telegram = TelegramClientManager(settings, database, cipher)
    jobs = JobManager(settings, database, telegram)
    exporter = Exporter(database, settings.export_dir)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = create_dispatcher(settings, database, telegram, jobs, exporter)

    await jobs.start()
    try:
        await configure_commands(bot)
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        await jobs.shutdown()
        await telegram.disconnect()
        database.close()
        await bot.session.close()


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigurationError as exc:
        raise SystemExit(f"Configuration error: {exc}") from exc


if __name__ == "__main__":
    main()
