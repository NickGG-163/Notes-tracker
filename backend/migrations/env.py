"""Миграции получают строку подключения из настроек, а не из файла ini."""

import asyncio

from alembic import context
from sqlalchemy import text

from notes_tracker.config import Settings
from notes_tracker.infrastructure.database import create_database_engine
from notes_tracker.infrastructure.models import Base


def apply(connection):
    context.configure(connection=connection, target_metadata=Base.metadata,
                      version_table="nt_alembic_version", compare_type=True)
    with context.begin_transaction():
        if connection.dialect.name == "postgresql":
            # Транзакционная блокировка работает и через pooled-подключение Neon.
            connection.execute(text("SELECT pg_advisory_xact_lock(781203492)"))
        context.run_migrations()


async def online():
    settings = Settings()
    if settings.database_url is None:
        raise RuntimeError("NOTES_DATABASE_URL is not configured")
    engine = create_database_engine(settings.database_url.get_secret_value())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(apply)
    finally:
        await engine.dispose()


connection = context.config.attributes.get("connection")
if connection is not None:
    apply(connection)
else:
    asyncio.run(online())
