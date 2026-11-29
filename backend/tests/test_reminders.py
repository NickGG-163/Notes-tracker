import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from notes_tracker.application.contracts import Action, Plan, RecordCreate, ReminderInput
from notes_tracker.application.reminders import tick
from notes_tracker.application.tracker import Tracker
from notes_tracker.config import Settings
from notes_tracker.infrastructure.models import Base, utcnow
from notes_tracker.infrastructure.store import Store


class ReminderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.engine = create_async_engine("sqlite+aiosqlite:///" + str(Path(self.directory.name) / "test.db"))
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.store = Store(async_sessionmaker(self.engine, expire_on_commit=False))
        self.tracker = Tracker(self.store)
        self.bot = SimpleNamespace(send_message=AsyncMock())
        self.settings = Settings(_env_file=None, allowed_telegram_ids=[123])
        self.now = utcnow() + timedelta(days=1)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.directory.cleanup()

    async def apply(self, *actions):
        return await self.tracker.apply(Plan(actions=list(actions)), str(uuid4()), chat_id=123)

    async def test_oneoff_completed_and_cancelled_records_are_skipped(self):
        result = await self.apply(Action(op="create_record", record=RecordCreate(kind="task", title="Тест")))
        record_id = result["records"][0]["id"]
        result = await self.apply(Action(op="create_reminder", reminder=ReminderInput(
            due_at=self.now, record_ids=[record_id])))
        reminder_id = result["reminders"][0]["id"]
        await self.apply(Action(op="cancel_reminder", reminder=ReminderInput(reminder_id=reminder_id)))
        await tick(self.store, self.bot, self.settings, self.now + timedelta(minutes=1))
        self.bot.send_message.assert_not_called()

    async def test_pause_and_resume_then_send_only_once(self):
        await self.apply(Action(op="update_reminder_settings", reminder=ReminderInput(
            daily_enabled=False, weekly_enabled=False, paused_until=self.now + timedelta(hours=1))))
        await self.apply(Action(op="create_reminder", reminder=ReminderInput(due_at=self.now, message="Проверить")))
        self.assertEqual(await tick(self.store, self.bot, self.settings, self.now), 0)
        await self.apply(Action(op="update_reminder_settings", reminder=ReminderInput(paused_until=None)))
        self.assertEqual(await tick(self.store, self.bot, self.settings, self.now), 1)
        self.assertEqual(await tick(self.store, self.bot, self.settings, self.now), 0)
        self.bot.send_message.assert_awaited_once()

    async def test_daily_weather_and_no_repeated_delivery(self):
        from zoneinfo import ZoneInfo
        moment = self.now.astimezone(ZoneInfo("Europe/Moscow")).replace(hour=9, minute=10)
        await self.apply(Action(op="create_record", record=RecordCreate(
            kind="task", title="Сегодня", planned_date=moment.date())))
        with patch("notes_tracker.application.reminders.weather_moscow", AsyncMock(return_value="Москва: +5 °C")):
            self.assertEqual(await tick(self.store, self.bot, self.settings, moment), 1)
            self.assertEqual(await tick(self.store, self.bot, self.settings, moment), 0)
        content = self.bot.send_message.call_args.args[1]
        self.assertIn("Доброе утро", content)
        self.assertIn("1. 🟡 Сегодня", content)
        self.assertIn("Москва: +5", content)
        self.assertIn("Заняться: " + moment.strftime("%d.%m.%Y"), content)

    async def test_scheduler_requires_secret(self):
        import httpx
        from notes_tracker.main import create_app
        app = create_app(self.settings, self.store, start_worker=False, migrate=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/internal/reminders/tick")
        self.assertEqual(response.status_code, 403)
