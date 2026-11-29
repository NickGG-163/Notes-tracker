"""Приём Telegram-материалов, общение и выполнение планов через общие сценарии."""

import asyncio
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo
from base64 import urlsafe_b64decode, urlsafe_b64encode
from io import BytesIO
from uuid import UUID

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update, WebAppInfo
from sqlalchemy import select

from notes_tracker.application.contracts import Action, Plan, RecordPatch, SearchFilter
from notes_tracker.application.tracker import Tracker
from notes_tracker.domain.entities import ClarificationRequired, UserError
from notes_tracker.infrastructure.ai import GroqAI, RetryLater, scope_material_plan
from notes_tracker.infrastructure.files import document_chunks, extract_text
from notes_tracker.infrastructure.models import (
    ConversationRow, SourceRow, TelegramReferenceRow,
)

from notes_tracker.interfaces.formatting import escaped_sections, formatted_record

logger = logging.getLogger(__name__)
STATUS = {"todo": "К выполнению", "in_progress": "В работе", "done": "Выполнена"}
PRIORITY = {"high": "высокий", "medium": "средний", "low": "низкий"}


def card(record: dict, project_names: dict) -> str:
    lines = [record["title"], "Проект: " + project_names.get(record.get("project_id"), "Входящие")]
    if record["kind"] == "task":
        lines.append(STATUS.get(record["status"], "") + " · Приоритет: " + PRIORITY.get(record["priority"], "средний"))
        if record.get("planned_date"):
            lines.append("Заняться: " + record["planned_date"])
        if record.get("deadline"):
            lines.append("Крайний срок: " + record["deadline"])
    if record.get("body"):
        lines.append(record["body"][:2200])
    for source in record.get("sources", []):
        lines.append("Источник: " + source["title"] + ("\n" + source["url"] if source.get("url") else ""))
    return "\n".join(lines)[:3900]


class TelegramProcessor:
    def __init__(self, settings, store, jobs, bot: Bot):
        self.settings, self.store, self.jobs, self.bot = settings, store, jobs, bot
        self.tracker = Tracker(store)

    async def _download(self, file_id: str, size: int | None, filename: str) -> bytes:
        if size and size > self.settings.max_file_bytes:
            raise UserError("В первой версии принимаются файлы до 10 МБ.")
        destination = BytesIO()
        await self.bot.download(file_id, destination=destination)
        data = destination.getvalue()
        if len(data) > self.settings.max_file_bytes:
            raise UserError("Файл превышает допустимый размер 10 МБ.")
        return data

    async def _source(self, message: Message):
        async with self.store.sessions() as session, session.begin():
            existing = await session.scalar(select(SourceRow).where(
                SourceRow.telegram_chat_id == message.chat.id,
                SourceRow.telegram_message_id == message.message_id,
            ))
            if existing:
                return existing.id
        if message.document:
            filename = message.document.file_name or "document"
            data = await self._download(message.document.file_id, message.document.file_size, filename)
            content = await asyncio.to_thread(extract_text, filename, data, self.settings.max_document_chars)
            source = SourceRow(kind="file", title=filename[:500], filename=filename,
                telegram_file_id=message.document.file_id, content=content)
        else:
            content = message.text or message.caption or ""
            if not content:
                raise UserError("В посте нет текста. Пришли текст или поддерживаемый файл.")
            origin = message.forward_origin
            url = None
            if origin and origin.type == "channel":
                username = origin.chat.username
                prefix = username or "c/" + str(abs(origin.chat.id))[3:]
                url = f"https://t.me/{prefix}/{origin.message_id}"
            source = SourceRow(kind="post", title=content.splitlines()[0][:160], url=url,
                               content=content[:self.settings.max_document_chars])
        source.telegram_chat_id, source.telegram_message_id = message.chat.id, message.message_id
        async with self.store.sessions() as session, session.begin():
            session.add(source)
            await session.flush()
            conversation = await session.get(ConversationRow, message.chat.id)
            if conversation is None:
                conversation = ConversationRow(chat_id=message.chat.id)
                session.add(conversation)
            conversation.pending_source_id = source.id
            return source.id

    async def process(self, job: dict):
        update = Update.model_validate(job["payload"])
        callback = update.callback_query
        message = callback.message if callback else update.message
        user = callback.from_user if callback else message.from_user if message else None
        if message is None or user is None:
            return
        if message.chat.type != "private":
            return
        if user.id not in self.settings.permitted_users:
            if getattr(message, "text", None) == "/start":
                await self.bot.send_message(message.chat.id,
                    f"Твой Telegram ID: {user.id}. Доступ к данным пока не настроен для этого аккаунта.")
            return
        progress = dict(job["progress"] or {})
        if job["result"]:
            await self._deliver(job, job["result"], message.chat.id, progress)
            return
        if callback:
            result = await self._callback(job, callback.data or "", message.chat.id)
        elif message.text == "/start":
            keyboard = self._open_button()
            await self.bot.send_message(message.chat.id,
                "Привет! Пришли задачу, заметку, голосовое, пост или готовый файл. "
                "Например: «Покажи задачи на завтра».", reply_markup=keyboard)
            return
        else:
            result = await self._message(job, message, progress)
            if result is None:
                return
        await self.jobs.save_result(job["id"], result)
        await self._deliver(job, result, message.chat.id, progress)

    def _open_button(self):
        url = self.settings.public_base_url
        if url.startswith("https://"):
            return InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="Открыть список", web_app=WebAppInfo(url=url)),
            ]])
        return None

    async def _message(self, job, message, progress):
        source_id = UUID(progress["source_id"]) if progress.get("source_id") else None
        if message.document or message.forward_origin:
            source_id = source_id or await self._source(message)
            progress["source_id"] = str(source_id)
            await self.jobs.save_progress(job["id"], progress)
            instruction = message.caption if message.document else None
            if not instruction:
                await self.bot.send_message(message.chat.id,
                    "Материал сохранён. Ответь на него текстом или голосом, что нужно сделать.")
                return None
        else:
            instruction = message.text or ""
        if message.voice:
            instruction = progress.get("transcript", "")
            if not instruction:
                data = await self._download(message.voice.file_id, message.voice.file_size, "voice.ogg")
                ai = GroqAI(self.settings)
                try:
                    instruction = await ai.transcribe(data, "voice.ogg")
                finally:
                    await ai.close()
                progress["transcript"] = instruction
                await self.jobs.save_progress(job["id"], progress)
        if not instruction.strip():
            raise UserError("Пришли текст, голосовое сообщение или готовый файл.")
        async with self.store.sessions() as session:
            conversation = await session.get(ConversationRow, message.chat.id)
            reference = None
            if message.reply_to_message:
                original = message.reply_to_message.message_id
                reference = await session.get(TelegramReferenceRow, (message.chat.id, original))
                source = await session.scalar(select(SourceRow).where(
                    SourceRow.telegram_chat_id == message.chat.id, SourceRow.telegram_message_id == original,
                ))
                if source:
                    source_id = source.id
            elif source_id is None and conversation:
                source_id = conversation.pending_source_id
            previous_ids = conversation.last_record_ids if conversation else []
            reference_id = str(reference.record_id) if reference else None
        from notes_tracker.application.reminders import apply_reminder
        async with self.store.sessions() as session, session.begin():
            reminder_context = await apply_reminder(session, Action(op="list_reminders"),
                                                    message.chat.id, "context")
        projects = await self.store.list_projects()
        recent = await self.store.list_records(SearchFilter(status="all", limit=15))
        context = {
            "reminders": reminder_context,
            "projects": [{"id": str(p.id), "name": p.name, "description": p.description[:120], "parent_id": str(p.parent_id) if p.parent_id else None} for p in projects[:30]],
            "recent_records": [{"id": str(r.id), "title": r.title, "kind": r.kind, "project_id": str(r.project_id) if r.project_id else None} for r in recent],
            "numbered_records": [{"number": i + 1, "record_id": value} for i, value in enumerate(previous_ids)],
            "previous_list_ids": previous_ids, "reference_record_id": reference_id,
        }
        source = await self.store.get_source(source_id) if source_id else None
        chunks = list(document_chunks(source.content, self.settings.ai_chunk_chars)) if source else [None]
        plans = list(progress.get("plans", []))
        ai = GroqAI(self.settings)
        try:
            intent = None
            if source:
                if "material_intent" not in progress:
                    intent = await ai.plan(instruction, {**context, "intent_only": True})
                    progress["material_intent"] = intent.model_dump(mode="json", exclude_unset=True)
                    await self.jobs.save_progress(job["id"], progress)
                else:
                    intent = Plan.model_validate(progress["material_intent"])
            for chunk in chunks[len(plans):]:
                plan = await ai.plan(instruction, context, chunk)
                if intent is not None:
                    plan = scope_material_plan(plan, intent)
                plans.append(plan.model_dump(mode="json", exclude_unset=True))
                progress["plans"] = plans
                await self.jobs.save_progress(job["id"], progress)
        finally:
            await ai.close()
        actions, seen = [], set()
        for raw in plans:
            for action in Plan.model_validate(raw).actions:
                signature = json.dumps(action.model_dump(mode="json", exclude_unset=True), sort_keys=True, ensure_ascii=False)
                if signature not in seen:
                    seen.add(signature)
                    actions.append(action)
        if len(actions) > 100:
            raise UserError("Получилось больше 100 действий. Раздели материал на несколько запросов.")
        plan = Plan(actions=actions, message=plans[-1].get("message", "") if plans else "")
        try:
            result = await self.tracker.apply(plan, f"telegram:{job['id']}", source_id=source_id, chat_id=message.chat.id)
        except ClarificationRequired as error:
            return {"clarification": [r.model_dump(mode="json") for r in error.candidates],
                    "pending_plan": plan.model_dump(mode="json", exclude_unset=True),
                    "pending_index": error.action_index,
                    "source_id": str(source_id) if source_id else None}
        async with self.store.sessions() as session, session.begin():
            conversation = await session.get(ConversationRow, message.chat.id)
            if conversation is None:
                conversation = ConversationRow(chat_id=message.chat.id)
                session.add(conversation)
            conversation.pending_source_id = None
            if result["records"] or "list_records" in result.get("operations", []):
                conversation.last_record_ids = list(dict.fromkeys(r["id"] for r in result["records"]))
        return result

    async def _callback(self, job, data, chat_id=None):
        try:
            parts = data.split(":")
            if parts[0] == "c":
                original = await self.jobs.get(UUID(bytes=urlsafe_b64decode(parts[1] + "==")))
                if original is None or not original.result or "pending_plan" not in original.result:
                    raise UserError("Этот выбор уже недоступен. Повтори запрос.")
                chosen = UUID(parts[2])
                if str(chosen) not in {r["id"] for r in original.result["clarification"]}:
                    raise UserError("Запись отсутствует среди предложенных вариантов.")
                source_id = original.result.get("source_id")
                return await self.tracker.apply(Plan.model_validate(original.result["pending_plan"]),
                    f"telegram:{original.id}", source_id=UUID(source_id) if source_id else None,
                    forced_id=chosen, forced_action_index=original.result.get("pending_index", 0), chat_id=chat_id)
            record_id = UUID(parts[1])
            operations = {"delete": Action(op="delete_record", record_id=record_id),
                          "undo": Action(op="restore_record", record_id=record_id),
                          "done": Action(op="update_record", record_id=record_id, changes=RecordPatch(status="done")),
                          "reopen": Action(op="update_record", record_id=record_id, changes=RecordPatch(status="todo"))}
            return await self.tracker.apply(Plan(actions=[operations[parts[0]]]), f"telegram:{job['id']}")
        except (ValueError, IndexError, KeyError):
            raise UserError("Не удалось разобрать действие кнопки.") from None

    async def _deliver(self, job, result, chat_id, progress):
        if "clarification" in result:
            keyboard = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=r["title"][:55], callback_data="c:" + urlsafe_b64encode(job["id"].bytes).decode().rstrip("=") + ":" + UUID(r["id"]).hex)
            ] for r in result["clarification"]])
            await self.bot.send_message(chat_id, "Найдено несколько записей. Какую изменить?", reply_markup=keyboard)
            return
        projects = {str(p.id): p.name for p in await self.store.list_projects()}
        records = list({r["id"]: r for r in result.get("records", [])}.values())
        ops = result.get("operations", [])
        if not ops:
            summary = result.get("message") or "Уточни, что нужно сделать."
        elif all(op == "list_records" for op in ops):
            summary = f"Вот список — записей: {len(records)}." if records else "Подходящих задач и заметок нет."
        else:
            summary = f"Готово. Обработано записей: {len(records)}." if records else "Готово."
            if result.get("projects"):
                summary += "\nПроекты: " + ", ".join(p["name"] for p in result["projects"])
        sections = escaped_sections(summary)
        for reminder in result.get("reminders", []):
            lines = [reminder["text"]]
            if reminder.get("due_at"):
                when = datetime.fromisoformat(reminder["due_at"]).astimezone(ZoneInfo(self.settings.timezone))
                lines.append(when.strftime("%d.%m.%Y в %H:%M") + " · " + self.settings.timezone)
            if "daily_time" in reminder:
                lines.append("Ежедневная сводка: " + (reminder["daily_time"] or "выключена"))
                lines.append("Недельный обзор по понедельникам: " + (reminder["weekly_time"] or "выключен"))
                if reminder.get("paused_until"):
                    lines.append("Пауза до: " + reminder["paused_until"])
                for item in reminder.get("scheduled", []):
                    status = "Отменено" if item.get("cancelled") else ("Отправлено " + item["sent_at"] if item.get("sent_at") else "Ожидает отправки")
                    lines.append(item["due_at"] + " · " + (item["message"] or "Задачи") + " · " + status + " · ID " + item["id"])
            sections.extend(escaped_sections("\n".join(lines)))
        for index, record in enumerate(records, 1):
            sections.append(formatted_record(record, index, projects.get(record.get("project_id"), "Входящие"),
                                             datetime.now(ZoneInfo(self.settings.timezone)).date()))
        # Keep HTML elements intact when splitting at Telegram's message limit.
        chunks = []
        current = ""
        for section in sections:
            if len(current) + len(section) + 2 > 4000 and current:
                chunks.append(current)
                current = ""
            current += ("\n\n" if current else "") + section
        if current:
            chunks.append(current)
        for index, text in enumerate(chunks):
            if index < progress.get("report_chunks_sent", 0):
                continue
            sent = await self.bot.send_message(chat_id, text, parse_mode="HTML")
            if len(records) == 1:
                async with self.store.sessions() as session, session.begin():
                    session.add(TelegramReferenceRow(chat_id=chat_id, message_id=sent.message_id,
                                                    record_id=UUID(records[0]["id"])))
            progress["report_chunks_sent"] = index + 1
            await self.jobs.save_progress(job["id"], progress)
        progress["summary_sent"] = True


async def run_worker(processor: TelegramProcessor, jobs, wakeup: asyncio.Event):
    while True:
        try:
            wakeup.clear()
            job = await jobs.claim()
            if job is None:
                delay = await jobs.delay_until_next()
                try:
                    await asyncio.wait_for(wakeup.wait(), timeout=delay)
                except TimeoutError:
                    pass
                continue
            try:
                await processor.process(job)
                await jobs.finish(job["id"])
            except (RetryLater, TelegramRetryAfter) as error:
                seconds = error.seconds if isinstance(error, RetryLater) else error.retry_after
                if job["attempts"] >= 8:
                    await send_failure(processor, job, "Сервис долго недоступен. Повтори запрос позже.")
                    await jobs.finish(job["id"])
                else:
                    await jobs.retry(job["id"], seconds, type(error).__name__)
            except UserError as error:
                await send_failure(processor, job, str(error))
                await jobs.finish(job["id"])
            except Exception as error:
                logger.warning("Telegram job failed: %s", type(error).__name__)
                if job["attempts"] >= 8:
                    await send_failure(processor, job, "Не удалось выполнить запрос. Повтори его позже.")
                    await jobs.finish(job["id"])
                else:
                    await jobs.retry(job["id"], 30, type(error).__name__)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Worker iteration failed: %s", type(error).__name__)
            await asyncio.sleep(5)


async def send_failure(processor, job, text):
    update = job["payload"]
    message = update.get("message") or (update.get("callback_query") or {}).get("message")
    if message:
        await processor.bot.send_message(message["chat"]["id"], text[:4000])
