"""Reminder commands and scheduled delivery in the user's timezone."""

from html import escape
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

import asyncio
import logging

import httpx
from sqlalchemy import or_, select, text
from sqlalchemy.exc import IntegrityError

from notes_tracker.domain.entities import UserError
from notes_tracker.infrastructure.models import (
    ConversationRow, RecordRow, ReminderRow, ReminderSettingsRow, utcnow,
)


async def settings_row(session, chat_id):
    row = await session.get(ReminderSettingsRow, chat_id, with_for_update=True)
    if row is None:
        try:
            async with session.begin_nested():
                row = ReminderSettingsRow(chat_id=chat_id)
                session.add(row)
                await session.flush()
        except IntegrityError:
            row = await session.get(ReminderSettingsRow, chat_id, with_for_update=True)
    return row


def aware(value):
    if value.tzinfo is None:
        raise UserError("Укажи время напоминания с часовым поясом.")
    return value.astimezone(timezone.utc)


async def apply_reminder(session, action, chat_id, request_key):
    prefs = await settings_row(session, chat_id)
    data = action.reminder
    if action.op == "create_reminder":
        if data is None or data.due_at is None:
            raise UserError("Уточни дату и время напоминания.")
        due = aware(data.due_at)
        if due <= utcnow():
            raise UserError("Время напоминания должно быть в будущем.")
        for record_id in data.record_ids:
            if await session.get(RecordRow, record_id) is None:
                raise UserError("Задача для напоминания не найдена.")
        row = ReminderRow(chat_id=chat_id, request_key=request_key, due_at=due,
                          record_ids=[str(value) for value in data.record_ids], message=data.message)
        session.add(row)
        await session.flush()
        return {"text": "Напоминание запланировано.", "id": str(row.id), "due_at": due.isoformat()}
    if action.op == "update_reminder_settings":
        if data is None:
            raise UserError("Уточни настройки напоминаний.")
        for key in ("daily_time", "weekly_time", "daily_enabled", "weekly_enabled", "paused_until"):
            if key in data.model_fields_set:
                value = getattr(data, key)
                if key != "paused_until" and value is None:
                    raise UserError("Время и переключатели напоминаний нельзя очистить.")
                setattr(prefs, key, aware(value) if key == "paused_until" and value else value)
        return {"text": "Настройки напоминаний обновлены."}
    if action.op in {"cancel_reminder", "update_reminder"}:
        row = await session.get(ReminderRow, data.reminder_id if data else None, with_for_update=True) if data and data.reminder_id else None
        if row is None or row.chat_id != chat_id:
            raise UserError("Уточни, какое напоминание отменить.")
        if action.op == "cancel_reminder":
            row.cancelled = True
            return {"text": "Напоминание отменено."}
        if row.sent_at is not None or row.cancelled:
            raise UserError("Это напоминание уже отправлено или отменено. Создай новое.")
        if data.due_at is None or aware(data.due_at) <= utcnow():
            raise UserError("Укажи новое время в будущем.")
        row.due_at = aware(data.due_at)
        return {"text": "Напоминание перенесено.", "due_at": row.due_at.isoformat()}
    rows = await session.scalars(select(ReminderRow).where(
        ReminderRow.chat_id == chat_id).order_by(ReminderRow.due_at.desc()).limit(20))
    return {
        "text": "Твои напоминания",
        "daily_time": prefs.daily_time if prefs.daily_enabled else None,
        "weekly_time": prefs.weekly_time if prefs.weekly_enabled else None,
        "paused_until": prefs.paused_until.isoformat() if prefs.paused_until else None,
        "scheduled": [{"id": str(r.id), "due_at": r.due_at.isoformat(), "message": r.message, "sent_at": r.sent_at.isoformat() if r.sent_at else None,
                       "cancelled": r.cancelled} for r in rows],
    }


async def weather_moscow():
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.get("https://api.open-meteo.com/v1/forecast", params={
                "latitude": 55.75, "longitude": 37.62, "timezone": "Europe/Moscow",
                "forecast_days": 1, "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            })
            response.raise_for_status()
            day = response.json()["daily"]
            return (f"Погода в Москве: от {day['temperature_2m_min'][0]} до {day['temperature_2m_max'][0]} °C, "
                    f"вероятность осадков {day['precipitation_probability_max'][0]}%.\n"
                    "Источник — Open-Meteo: https://open-meteo.com/")
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return "Прогноз погоды сейчас недоступен."


async def send_records(session, bot, chat_id, heading, rows, footer=""):
    from notes_tracker.interfaces.formatting import formatted_record
    from notes_tracker.infrastructure.models import ProjectRow
    projects = {r.id: r.name for r in await session.scalars(select(ProjectRow))}
    parts = [escape(heading)]
    parts += [formatted_record({
        "title": r.title, "kind": r.kind, "priority": r.priority, "status": r.status,
        "planned_date": r.planned_date, "deadline": r.deadline,
    }, i, projects.get(r.project_id, "Входящие")) for i, r in enumerate(rows, 1)]
    if footer:
        parts.append(escape(footer))
    chunks, current = [], ""
    for part in parts:
        # Titles are limited to 500 chars, so a single item always fits.
        if len(current) + len(part) + 2 > 4000:
            chunks.append(current)
            current = ""
        current += ("\n\n" if current else "") + part
    if current:
        chunks.append(current)
    for chunk in chunks:
        await bot.send_message(chat_id, chunk, parse_mode="HTML")
    conversation = await session.get(ConversationRow, chat_id)
    if conversation is None:
        conversation = ConversationRow(chat_id=chat_id)
        session.add(conversation)
    conversation.last_record_ids = [str(r.id) for r in rows]


async def tick(store, bot, settings, now=None):
    """Called by either an external scheduler or a server timer."""
    now = now or utcnow()
    local = now.astimezone(ZoneInfo(settings.timezone))
    sent = 0
    for chat_id in sorted(settings.permitted_users):
        async with store.sessions() as session, session.begin():
            # A separate transaction per account keeps completed deliveries durable.
            if session.bind.dialect.name == "postgresql":
                acquired = await session.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"),
                                                {"key": 781203493 + chat_id})
                if not acquired:
                    continue
            prefs = await settings_row(session, chat_id)
            paused = prefs.paused_until
            if paused and paused.replace(tzinfo=timezone.utc) > now:
                continue
            base = select(RecordRow).where(RecordRow.kind == "task",
                RecordRow.deleted_at.is_(None), RecordRow.status != "done")
            if prefs.daily_enabled and prefs.daily_sent != local.date() and local.strftime("%H:%M") >= prefs.daily_time:
                rows = list(await session.scalars(base.where(or_(
                    RecordRow.planned_date == local.date(), RecordRow.deadline <= local.date()
                )).order_by(RecordRow.deadline, RecordRow.created_at)))
                if rows:
                    today = [r for r in rows if r.deadline is None or r.deadline >= local.date()]
                    overdue = [r for r in rows if r.deadline and r.deadline < local.date()]
                    ordered = today + overdue
                    heading = f"Доброе утро! Сегодня {local:%d.%m}.\nНа сегодня — {len(today)}, просрочено — {len(overdue)}."
                    await send_records(session, bot, chat_id, heading, ordered,
                                       await weather_moscow() + "\n\nХорошего дня! Если планы изменились, помогу их скорректировать.")
                    sent += 1
                prefs.daily_sent = local.date()
            if prefs.weekly_enabled and local.weekday() == 0 and prefs.weekly_sent != local.date() and local.strftime("%H:%M") >= prefs.weekly_time:
                rows = list(await session.scalars(base.where(
                    RecordRow.planned_date.is_(None), RecordRow.deadline.is_(None),
                    RecordRow.updated_at <= now - timedelta(days=7)).order_by(RecordRow.updated_at)))
                if rows:
                    await send_records(session, bot, chat_id,
                        "Давай вернёмся к отложенным делам. Эти задачи без дат не менялись минимум неделю.",
                        rows, "Можно назначить дату, завершить или удалить задачу по номеру.")
                    sent += 1
                prefs.weekly_sent = local.date()
            reminders = list(await session.scalars(select(ReminderRow).where(
                ReminderRow.chat_id == chat_id, ReminderRow.sent_at.is_(None),
                ReminderRow.cancelled.is_(False), ReminderRow.due_at <= now
            ).order_by(ReminderRow.due_at).with_for_update()))
            for reminder in reminders:
                rows = list(await session.scalars(base.where(RecordRow.id.in_(
                    [UUID(value) for value in reminder.record_ids])))) if reminder.record_ids else []
                if rows or not reminder.record_ids:
                    await send_records(session, bot, chat_id,
                        "Напоминаю: " + (reminder.message or "ты просил вернуться к этим задачам."), rows)
                    sent += 1
                reminder.sent_at = now
    return sent


async def run_reminders(store, bot, settings):
    """Local timer complements external wakeups while the service is running."""
    while True:
        try:
            await tick(store, bot, settings)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logging.getLogger(__name__).warning("Reminder timer failed: %s", type(error).__name__)
        await asyncio.sleep(60)
