"""Локальный запуск Telegram-бота через polling с той же устойчивой очередью."""

import asyncio
import logging

from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError
from sqlalchemy.exc import SQLAlchemyError

from notes_tracker.config import Settings
from notes_tracker.main import create_app

logger = logging.getLogger(__name__)


async def poll_updates(bot, jobs, wakeup):
    """Подтверждаем обновление Telegram только после сохранения в очереди."""
    offset = None
    while True:
        try:
            updates = await bot.get_updates(offset=offset, timeout=30,
                                            allowed_updates=["message", "callback_query"])
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
            continue
        except (TelegramNetworkError, TelegramServerError) as error:
            logger.warning("Polling temporarily unavailable: %s", type(error).__name__)
            await asyncio.sleep(5)
            continue
        for update in updates:
            while True:
                try:
                    await jobs.enqueue(update.model_dump(mode="json", exclude_none=True, exclude_unset=True))
                    break
                except SQLAlchemyError as error:
                    logger.warning("Update storage temporarily unavailable: %s", type(error).__name__)
                    await asyncio.sleep(5)
            wakeup.set()
            offset = update.update_id + 1
            if update.callback_query:
                try:
                    await bot.answer_callback_query(update.callback_query.id)
                except TelegramAPIError:
                    pass


async def run():
    settings = Settings()
    if not settings.database_url or not settings.telegram_bot_token:
        raise RuntimeError("Настрой NOTES_DATABASE_URL и NOTES_TELEGRAM_BOT_TOKEN")
    settings.public_base_url = ""
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        bot = app.state.bot
        webhook = await bot.get_webhook_info()
        if webhook.url:
            raise RuntimeError("У бота уже настроен webhook. Для polling сначала отключи его в конфигурации развёртывания.")
        await poll_updates(bot, app.state.jobs, app.state.wakeup)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
