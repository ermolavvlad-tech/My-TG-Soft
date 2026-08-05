from __future__ import annotations

import asyncio
import logging

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError

from tg_parser_bot.bot import configure_commands, create_dispatcher
from tg_parser_bot.config import ConfigurationError, Settings
from tg_parser_bot.database import Database
from tg_parser_bot.exporter import Exporter
from tg_parser_bot.security import SessionCipher
from tg_parser_bot.telegram_client import TelegramClientManager
from tg_parser_bot.vpn_monitor import VpnMonitor
from tg_parser_bot.worker import JobManager

logger = logging.getLogger(__name__)


class StartupError(RuntimeError):
    """Raised when configured external services cannot start."""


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
    monitor = VpnMonitor(settings, database, telegram)
    exporter = Exporter(
        database,
        settings.export_dir,
        timezone_name=settings.report_timezone,
    )
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = create_dispatcher(settings, database, telegram, jobs, exporter, monitor)

    jobs_started = False
    monitor_started = False
    try:
        await jobs.start()
        jobs_started = True
        try:
            me = await bot.get_me()
            await bot.delete_webhook(drop_pending_updates=False)
            await configure_commands(bot)
        except (OSError, TelegramAPIError) as exc:
            raise StartupError(
                "Bot API is unavailable or BOT_TOKEN is invalid; "
                "check the token from @BotFather and internet access"
            ) from exc
        logger.info("Bot @%s passed startup validation", me.username or me.id)
        await monitor.start()
        monitor_started = True
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        if monitor_started:
            try:
                await monitor.shutdown()
            except Exception:
                logger.exception("Failed to shut down the VPN monitor cleanly")
        if jobs_started:
            try:
                await jobs.shutdown()
            except Exception:
                logger.exception("Failed to shut down the job manager cleanly")
        try:
            await telegram.disconnect()
        except Exception:
            logger.exception("Failed to disconnect the Telegram user client cleanly")
        try:
            database.close()
        except Exception:
            logger.exception("Failed to close SQLite cleanly")
        try:
            await bot.session.close()
        except Exception:
            logger.exception("Failed to close the Bot API session cleanly")


def main() -> None:
    try:
        asyncio.run(run())
    except (ConfigurationError, StartupError) as exc:
        raise SystemExit(f"Startup error: {exc}") from exc


if __name__ == "__main__":
    main()
