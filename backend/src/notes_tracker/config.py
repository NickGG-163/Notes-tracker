"""Настройки из окружения и .env в корне проекта или backend."""

import hashlib
import re
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIRECTORY = Path(__file__).resolve().parents[2]
PROJECT_DIRECTORY = BACKEND_DIRECTORY.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NOTES_",
        env_file=(PROJECT_DIRECTORY / ".env", BACKEND_DIRECTORY / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    database_url: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    telegram_bot_token: SecretStr | None = None
    owner_telegram_id: int | None = None
    allowed_telegram_ids: list[int] = Field(default_factory=list)
    timezone: str = "Europe/Moscow"
    groq_text_model: str = "openai/gpt-oss-20b"
    groq_speech_model: str = "whisper-large-v3-turbo"
    public_base_url: str = ""
    webhook_secret: SecretStr | None = None
    scheduler_secret: SecretStr | None = None
    dev_api_token: SecretStr | None = None
    max_file_bytes: int = Field(default=10 * 1024 * 1024, ge=1, le=20 * 1024 * 1024)
    max_document_chars: int = Field(default=200_000, ge=1)
    ai_chunk_chars: int = Field(default=4500, ge=1000, le=20_000)
    frontend_directory: Path = PROJECT_DIRECTORY / "frontend" / "dist"

    @property
    def permitted_users(self) -> set[int]:
        users = set(self.allowed_telegram_ids)
        if self.owner_telegram_id is not None:
            users.add(self.owner_telegram_id)
        return users

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError:
            raise ValueError("Неизвестный часовой пояс") from None
        return value

    @field_validator(
        "database_url", "groq_api_key", "telegram_bot_token", "webhook_secret",
        "dev_api_token", "scheduler_secret", mode="before"
    )
    @classmethod
    def empty_value_is_unconfigured(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("webhook_secret")
    @classmethod
    def telegram_compatible_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", raw):
            return value
        return SecretStr(hashlib.sha256(raw.encode()).hexdigest())
