"""Точка запуска явной проверки настроенных подключений."""

import asyncio
from collections.abc import Awaitable, Callable

from pydantic import SecretStr, ValidationError

from notes_tracker.config import Settings
from notes_tracker.infrastructure.connection_checks import (
    check_database,
    check_groq,
    check_telegram,
)


async def check_connections(settings: Settings) -> bool:
    checks: list[tuple[str, SecretStr | None, Callable[[str], Awaitable[None]]]] = [
        ("Neon", settings.database_url, check_database),
        ("Groq", settings.groq_api_key, check_groq),
        ("Telegram", settings.telegram_bot_token, check_telegram),
    ]
    all_connected = True
    for name, credential, check in checks:
        if credential is None:
            print(f"{name}: не настроено")
            all_connected = False
            continue
        try:
            await asyncio.wait_for(check(credential.get_secret_value()), timeout=15)
        except Exception as error:
            # Сообщения SDK могут содержать URL или ключи, поэтому выводим только тип.
            print(f"{name}: ошибка подключения ({type(error).__name__})")
            all_connected = False
        else:
            print(f"{name}: подключение работает")
    return all_connected


def main() -> None:
    try:
        settings = Settings()
    except ValidationError:
        print("Настройки некорректны. Проверьте backend/.env.")
        raise SystemExit(1) from None
    raise SystemExit(0 if asyncio.run(check_connections(settings)) else 1)


if __name__ == "__main__":
    main()
