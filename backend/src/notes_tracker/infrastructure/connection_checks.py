"""Проверки доступа к внешним сервисам без изменения пользовательских данных."""

from aiogram import Bot
from groq import AsyncGroq
from sqlalchemy import text

from notes_tracker.infrastructure.database import create_database_engine


async def check_database(database_url: str) -> None:
    engine = create_database_engine(database_url)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    finally:
        await engine.dispose()


async def check_groq(api_key: str) -> None:
    async with AsyncGroq(api_key=api_key, timeout=10, max_retries=0) as client:
        await client.models.list()


async def check_telegram(bot_token: str) -> None:
    async with Bot(token=bot_token) as bot:
        await bot.get_me(request_timeout=10)
