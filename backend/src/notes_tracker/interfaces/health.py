"""Проверка доступности серверной программы."""

from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    """Проверяет HTTP-приложение независимо от внешних сервисов."""
    return {"status": "ok"}
