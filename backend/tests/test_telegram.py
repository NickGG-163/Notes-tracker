"""Полные потоки бота с настоящей БД и подменёнными внешними API."""

import tempfile
import unittest
import asyncio
import hashlib
import hmac
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4
from urllib.parse import urlencode

import httpx

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from notes_tracker.application.contracts import Action, Plan, RecordCreate, RecordPatch, SearchFilter
from notes_tracker.application.tracker import Tracker
from notes_tracker.config import Settings
from notes_tracker.domain.entities import UserError
from notes_tracker.infrastructure.ai import RetryLater, scope_material_plan
from notes_tracker.infrastructure.jobs import Jobs
from notes_tracker.infrastructure.models import Base, JobRow, SourceRow, utcnow
from notes_tracker.infrastructure.store import Store
from notes_tracker.interfaces.telegram import TelegramProcessor
from notes_tracker.main import create_app
from notes_tracker.run_bot import poll_updates
from aiogram.types import Update
from sqlalchemy.exc import OperationalError


class FakeBot:
    def __init__(self):
        self.messages = []
        self.downloads = 0

    async def send_message(self, chat_id, text, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=1000 + len(self.messages))

    async def download(self, file_id, destination):
        self.downloads += 1
        destination.write("Встреча: изучить Docker и настроить ремонт.".encode())


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.engine = create_async_engine("sqlite+aiosqlite:///" + str(Path(self.directory.name) / "test.db"))
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.store = Store(self.sessions)
        self.jobs = Jobs(self.sessions)
        self.bot = FakeBot()
        self.settings = Settings(_env_file=None, allowed_telegram_ids=[123, 456], groq_api_key="fake-test-key")
        self.processor = TelegramProcessor(self.settings, self.store, self.jobs, self.bot)
        self.update_id = 0

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.directory.cleanup()

    async def enqueue(self, user=123, **fields):
        self.update_id += 1
        message = {"message_id": self.update_id, "date": int(utcnow().timestamp()),
                   "chat": {"id": user, "type": "private"},
                   "from": {"id": user, "is_bot": False, "first_name": "Test"}, **fields}
        await self.jobs.enqueue({"update_id": self.update_id, "message": message})
        return await self.jobs.claim()

    def ai(self, plan):
        mock = SimpleNamespace(plan=AsyncMock(return_value=plan),
                               transcribe=AsyncMock(return_value="Создай задачу проверить бота"),
                               close=AsyncMock())
        return mock, patch("notes_tracker.interfaces.telegram.GroqAI", return_value=mock)

    async def test_combined_report_and_numbered_context(self):
        plan = Plan(actions=[Action(op="create_record", record=RecordCreate(kind="task", title=title))
                             for title in ["Первая", "Вторая"]])
        ai, replacement = self.ai(plan)
        with replacement:
            job = await self.enqueue(text="Создай две задачи")
            await self.processor.process(job)
            await self.jobs.finish(job["id"])
        self.assertEqual(len(self.bot.messages), 1)
        self.assertIn("1. 🟡 Первая", self.bot.messages[0]["text"])
        self.assertIn("2. 🟡 Вторая", self.bot.messages[0]["text"])
        self.assertIsNone(self.bot.messages[0].get("reply_markup"))
        ai, replacement = self.ai(Plan(actions=[Action(op="list_records")]))
        with replacement:
            for _ in range(2):
                job = await self.enqueue(text="Покажи задачи")
                await self.processor.process(job)
                await self.jobs.finish(job["id"])
        self.assertEqual(len(self.bot.messages), 3)
        context = ai.plan.call_args.args[1]
        self.assertEqual([r["number"] for r in context["numbered_records"]], [1, 2])

    async def test_two_accounts_share_records_and_unknown_account_is_denied(self):
        ai, replacement = self.ai(Plan(actions=[Action(op="create_record", record=RecordCreate(kind="task", title="Общая задача"))]))
        with replacement:
            for user in [123, 456, 789]:
                job = await self.enqueue(user, text="Создай задачу")
                await self.processor.process(job)
                await self.jobs.finish(job["id"])
        self.assertEqual(ai.plan.await_count, 2)
        self.assertEqual(len(await self.store.list_records(SearchFilter())), 2)
        self.assertEqual({m["chat_id"] for m in self.bot.messages}, {123, 456})
        self.assertTrue(any("Готово" in m["text"] for m in self.bot.messages))

    async def test_voice_is_transcribed_and_saved(self):
        ai, replacement = self.ai(Plan(actions=[Action(op="create_record", record=RecordCreate(kind="task", title="Проверить бота"))]))
        with replacement:
            job = await self.enqueue(voice={"file_id": "voice-id", "file_unique_id": "voice-unique", "duration": 2})
            await self.processor.process(job)
        self.assertEqual(ai.transcribe.await_count, 1)
        self.assertEqual(ai.plan.call_args.args[0], "Создай задачу проверить бота")
        self.assertEqual((await self.store.list_records(SearchFilter()))[0].title, "Проверить бота")

    async def test_multiple_signed_telegram_accounts_share_api(self):
        token = "123456:fake-test-token-which-is-not-a-secret"
        settings = Settings(_env_file=None, allowed_telegram_ids=[123, 456], telegram_bot_token=token)
        app = create_app(settings, store=self.store, start_worker=False, migrate=False)

        def headers(user):
            data = {"auth_date": str(int(utcnow().timestamp())), "user": json.dumps({"id": user})}
            key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
            data["hash"] = hmac.new(key, "\n".join(f"{k}={v}" for k, v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
            return {"Authorization": "tma " + urlencode(data)}

        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                created = await client.post("/api/records", headers=headers(123), json={"kind": "note", "title": "Общая заметка"})
                self.assertEqual(created.status_code, 200, created.text)
                records = await client.get("/api/records", headers=headers(456))
                self.assertEqual(records.json()[0]["title"], "Общая заметка")
                self.assertEqual((await client.get("/api/records", headers=headers(789))).status_code, 403)

    async def test_document_followup_creates_multiple_projects_with_source(self):
        first = await self.enqueue(document={"file_id": "file-id", "file_unique_id": "file-unique", "file_name": "meeting.txt"})
        await self.processor.process(first)
        await self.jobs.finish(first["id"])
        self.assertIn("Материал сохранён", self.bot.messages[0]["text"])
        plan = Plan(actions=[
            Action(op="create_record", record=RecordCreate(kind="task", title="Изучить Docker", project_name="Обучение")),
            Action(op="create_record", record=RecordCreate(kind="task", title="Позвонить электрику", project_name="Ремонт")),
        ])
        ai, replacement = self.ai(plan)
        ai.plan.side_effect = [Plan(message="Нужен материал"), plan]
        with replacement, patch("notes_tracker.interfaces.telegram.asyncio.sleep", new=AsyncMock()):
            second = await self.enqueue(text="Выдели задачи из файла по проектам")
            await self.processor.process(second)
        records = await self.store.list_records(SearchFilter())
        self.assertEqual(len(records), 2)
        self.assertEqual(len(await self.store.list_projects()), 2)
        self.assertEqual({r.sources[0].filename for r in records}, {"meeting.txt"})
        self.assertEqual(self.bot.downloads, 1)
        self.assertIn("Docker", ai.plan.call_args.args[2])

    async def test_rate_limit_resumes_without_reupload_or_repeating_intent(self):
        plan = Plan(actions=[Action(op="create_record", record=RecordCreate(kind="note", title="Итоги встречи"))])
        ai, replacement = self.ai(plan)
        ai.plan.side_effect = [Plan(message="Нужен файл"), RetryLater(5), plan]
        with replacement:
            job = await self.enqueue(caption="Сохрани итоги", document={"file_id": "file-id", "file_unique_id": "unique", "file_name": "meeting.txt"})
            with self.assertRaises(RetryLater):
                await self.processor.process(job)
            await self.jobs.retry(job["id"], 0, "RetryLater")
            resumed = await self.jobs.claim()
            self.assertIn("material_intent", resumed["progress"])
            await self.processor.process(resumed)
        self.assertEqual(ai.plan.await_count, 3)
        self.assertEqual(self.bot.downloads, 1)
        self.assertEqual(len(await self.store.list_records(SearchFilter())), 1)

    async def test_ambiguous_edit_callback_and_duplicate_selection(self):
        tracker = Tracker(self.store)
        for title in ["Позвонить электрику", "Позвонить сантехнику"]:
            await tracker.apply(Plan(actions=[Action(op="create_record", record=RecordCreate(kind="task", title=title))]), str(uuid4()))
        ai, replacement = self.ai(Plan(actions=[Action(op="update_record", filter=SearchFilter(query="Позвонить"), changes=RecordPatch(priority="high"))]))
        with replacement:
            job = await self.enqueue(text="Повысь приоритет звонка")
            await self.processor.process(job)
            await self.jobs.finish(job["id"])
        keyboard = self.bot.messages[-1]["reply_markup"]
        callback_data = keyboard.inline_keyboard[0][0].callback_data
        self.assertLessEqual(len(callback_data.encode()), 64)
        for _ in range(2):
            self.update_id += 1
            await self.jobs.enqueue({"update_id": self.update_id, "callback_query": {
                "id": str(self.update_id), "from": {"id": 123, "first_name": "Test", "is_bot": False},
                "chat_instance": "test", "data": callback_data,
                "message": {"message_id": 9000, "date": int(utcnow().timestamp()), "chat": {"id": 123, "type": "private"}},
            }})
            callback_job = await self.jobs.claim()
            await self.processor.process(callback_job)
            await self.jobs.finish(callback_job["id"])
        records = await self.store.list_records(SearchFilter())
        self.assertEqual(sum(r.priority == "high" for r in records), 1)
        self.assertEqual(sorted(r.version for r in records), [1, 2])

    async def test_queue_recovers_expired_job_and_keeps_progress(self):
        job = await self.enqueue(text="Тест")
        await self.jobs.save_progress(job["id"], {"plans": [{"actions": []}]})
        async with self.sessions() as session, session.begin():
            await session.execute(update(JobRow).where(JobRow.id == job["id"]).values(lease_until=utcnow()-timedelta(seconds=1)))
        recovered = await Jobs(self.sessions).claim()
        self.assertEqual(recovered["id"], job["id"])
        self.assertEqual(recovered["progress"]["plans"], [{"actions": []}])
        await self.jobs.finish(recovered["id"])
        self.assertIsNone(await self.jobs.delay_until_next())

    async def test_polling_start_reaches_queue_and_replies_with_id(self):
        update = Update.model_validate({"update_id": 90, "message": {
            "message_id": 90, "date": int(utcnow().timestamp()), "text": "/start",
            "chat": {"id": 789, "type": "private"},
            "from": {"id": 789, "is_bot": False, "first_name": "Test"},
        }})
        polling_bot = SimpleNamespace(get_updates=AsyncMock(side_effect=[[update], asyncio.CancelledError()]))
        wakeup = asyncio.Event()
        with self.assertRaises(asyncio.CancelledError):
            await poll_updates(polling_bot, self.jobs, wakeup)
        self.assertTrue(wakeup.is_set())
        self.assertEqual(polling_bot.get_updates.call_args.kwargs["offset"], 91)
        job = await self.jobs.claim()
        await self.processor.process(job)
        self.assertIn("Твой Telegram ID: 789", self.bot.messages[-1]["text"])

    async def test_polling_retries_storage_before_acknowledging_update(self):
        update = Update.model_validate({"update_id": 91})
        polling_bot = SimpleNamespace(get_updates=AsyncMock(side_effect=[[update], asyncio.CancelledError()]))
        jobs = SimpleNamespace(enqueue=AsyncMock(side_effect=[OperationalError("test", {}, Exception()), None]))
        with patch("notes_tracker.run_bot.asyncio.sleep", new=AsyncMock()):
            with self.assertRaises(asyncio.CancelledError):
                await poll_updates(polling_bot, jobs, asyncio.Event())
        self.assertEqual(jobs.enqueue.await_count, 2)
        self.assertEqual(polling_bot.get_updates.call_args.kwargs["offset"], 92)


class MaterialScopeTests(unittest.TestCase):
    def test_material_cannot_authorize_deletion(self):
        intent = Plan(actions=[Action(op="create_record", record=RecordCreate(kind="note", title="Итоги"))])
        with self.assertRaises(UserError):
            scope_material_plan(Plan(actions=[Action(op="delete_record", record_id=uuid4())]), intent)

    def test_user_can_target_existing_record_without_reply(self):
        trusted = uuid4()
        intent = Plan(actions=[Action(op="update_record", record_id=trusted, changes=RecordPatch(body="По файлу"))])
        plan = Plan(actions=[Action(op="update_record", record_id=uuid4(), changes=RecordPatch(body="Новые итоги"))])
        result = scope_material_plan(plan, intent)
        self.assertEqual(result.actions[0].record_id, trusted)
        self.assertEqual(result.actions[0].changes.body, "Новые итоги")
