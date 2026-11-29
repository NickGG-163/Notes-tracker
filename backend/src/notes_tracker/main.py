"""Сборка приложения, API Mini App и Telegram webhook."""

import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager, suppress

from aiogram import Bot
from aiogram.types import MenuButtonWebApp, Update, WebAppInfo
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import async_sessionmaker

from notes_tracker.config import Settings
from notes_tracker.domain.entities import ClarificationRequired, UserError
from notes_tracker.infrastructure.database import create_database_engine
from notes_tracker.infrastructure.jobs import Jobs
from notes_tracker.infrastructure.store import Store
from notes_tracker.interfaces.api import router as api_router
from notes_tracker.interfaces.health import router as health_router
from notes_tracker.interfaces.telegram import TelegramProcessor, run_worker

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, store: Store | None = None,
               start_worker: bool = True, migrate: bool = True) -> FastAPI:
    settings = settings or Settings()
    if not settings.public_base_url:
        settings.public_base_url = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")

    @asynccontextmanager
    async def lifespan(app):
        engine = None
        worker = None
        reminder_worker = None
        try:
            if app.state.store is None and settings.database_url:
                if migrate:
                    from notes_tracker.migrate import upgrade
                    await asyncio.to_thread(upgrade)
                engine = create_database_engine(settings.database_url.get_secret_value())
                app.state.store = Store(async_sessionmaker(engine, expire_on_commit=False))
            if app.state.store is not None:
                app.state.jobs = Jobs(app.state.store.sessions)
            if settings.telegram_bot_token:
                app.state.bot = Bot(token=settings.telegram_bot_token.get_secret_value())
                if settings.public_base_url.startswith("https://") and settings.webhook_secret:
                    await app.state.bot.set_webhook(
                        url=settings.public_base_url + "/telegram/webhook",
                        secret_token=settings.webhook_secret.get_secret_value(),
                        allowed_updates=["message", "callback_query"],
                        drop_pending_updates=False,
                    )
                    await app.state.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                        text="Открыть список", web_app=WebAppInfo(url=settings.public_base_url)))
                if app.state.jobs is not None and start_worker:
                    processor = TelegramProcessor(settings, app.state.store, app.state.jobs, app.state.bot)
                    worker = asyncio.create_task(run_worker(processor, app.state.jobs, app.state.wakeup))
                    from notes_tracker.application.reminders import run_reminders
                    reminder_worker = asyncio.create_task(run_reminders(app.state.store, app.state.bot, settings))
            yield
        finally:
            if reminder_worker:
                reminder_worker.cancel()
                with suppress(asyncio.CancelledError):
                    await reminder_worker
            if worker:
                worker.cancel()
                with suppress(asyncio.CancelledError):
                    await worker
            if app.state.bot:
                await app.state.bot.session.close()
            if engine:
                await engine.dispose()

    app = FastAPI(title="Проект по заметкам", version="0.1.0", lifespan=lifespan)
    app.state.settings, app.state.store = settings, store
    app.state.bot, app.state.jobs = None, None
    app.state.wakeup = asyncio.Event()
    app.include_router(health_router)
    app.include_router(api_router)

    @app.exception_handler(UserError)
    async def user_error(request, error):
        data = {"detail": str(error)}
        if isinstance(error, ClarificationRequired):
            data["candidates"] = [r.model_dump(mode="json") for r in error.candidates]
        return JSONResponse(data, status_code=409)

    @app.exception_handler(Exception)
    async def unexpected_error(request, error):
        logger.warning("Request failed: %s", type(error).__name__)
        return JSONResponse({"detail": "Не удалось выполнить действие. Повтори позже."}, status_code=500)

    @app.post("/internal/reminders/tick")
    async def reminders_tick(request: Request):
        secret = settings.scheduler_secret
        received = request.headers.get("authorization", "")
        if secret is None or not hmac.compare_digest("Bearer " + secret.get_secret_value(), received):
            raise HTTPException(403, "Scheduler access denied")
        if app.state.store is None or app.state.bot is None:
            raise HTTPException(503, "Reminders not configured")
        from notes_tracker.application.reminders import tick
        return {"sent": await tick(app.state.store, app.state.bot, settings)}

    @app.post("/telegram/webhook")
    async def webhook(request: Request, background_tasks: BackgroundTasks):
        secret = settings.webhook_secret
        received = request.headers.get("x-telegram-bot-api-secret-token", "")
        if secret is None or not hmac.compare_digest(secret.get_secret_value(), received):
            raise HTTPException(403, "Webhook access denied")
        if app.state.jobs is None:
            raise HTTPException(503, "Database not configured")
        raw = await request.body()
        if len(raw) > 2_000_000:
            raise HTTPException(413, "Update too large")
        try:
            update = Update.model_validate_json(raw)
        except ValueError:
            raise HTTPException(400, "Invalid Telegram update") from None
        await app.state.jobs.enqueue(json.loads(raw))
        app.state.wakeup.set()
        if update.callback_query and app.state.bot:
            async def acknowledge():
                try:
                    await app.state.bot.answer_callback_query(update.callback_query.id)
                except Exception:
                    pass
            background_tasks.add_task(acknowledge)
        return {"ok": True}

    if settings.frontend_directory.is_dir():
        app.mount("/", StaticFiles(directory=settings.frontend_directory, html=True), name="mini-app")
    return app


app = create_app()
