"""Проверка Telegram Mini App initData и локального тестового доступа."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

from fastapi import HTTPException, Request

from notes_tracker.config import Settings


def telegram_user(init_data: str, bot_token: str, max_age: int = 3600) -> int:
    pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate auth fields")
    received_hash = data.pop("hash", "")
    key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calculated = hmac.new(key, "\n".join(f"{k}={v}" for k, v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received_hash):
        raise ValueError("Invalid auth hash")
    age = time.time() - int(data["auth_date"])
    if age < -30 or age > max_age:
        raise ValueError("Expired auth")
    user = json.loads(data["user"])
    if not isinstance(user["id"], int):
        raise ValueError("Invalid user")
    return user["id"]


async def require_user(request: Request) -> int:
    settings: Settings = request.app.state.settings
    authorization = request.headers.get("authorization", "")
    if authorization.startswith("Bearer ") and settings.dev_api_token and not settings.public_base_url:
        if request.client and request.client.host in {"127.0.0.1", "::1"}:
            if hmac.compare_digest(authorization[7:], settings.dev_api_token.get_secret_value()):
                return 0
    if not authorization.startswith("tma ") or settings.telegram_bot_token is None:
        raise HTTPException(401, "Открой приложение через Telegram.")
    try:
        user_id = telegram_user(authorization[4:], settings.telegram_bot_token.get_secret_value())
    except (ValueError, KeyError, TypeError, json.JSONDecodeError):
        raise HTTPException(401, "Сеанс Telegram истёк. Открой приложение заново.") from None
    if user_id not in settings.permitted_users:
        raise HTTPException(403, "Доступ этому аккаунту пока не настроен.")
    return user_id
