"""HTML formatting shared by replies and scheduled reminders."""

from datetime import date
from html import escape

from notes_tracker.domain.presentation import title_case

PRIORITY = {"high": ("🔴", "высокий"), "medium": ("🟡", "средний"), "low": ("🟢", "низкий")}
STATUS = {"todo": "К выполнению", "in_progress": "В работе", "done": "Выполнена"}


def formatted_record(record, number, project_name=None, today=None):
    task = record["kind"] == "task"
    title = title_case(record["title"]) if task else record["title"].strip()
    icon, priority = PRIORITY.get(record.get("priority"), PRIORITY["medium"])
    marker = "" if task else "📝 "
    if record.get("deleted_at"):
        marker = "🗑 "
    lines = [f"<b>{number}. {marker}{escape(title[:500])}</b>"]
    if project_name:
        lines.append(escape(project_name[:60]))
    if task:
        lines.append(STATUS.get(record.get("status"), ""))
        for key, label in (("planned_date", "Заняться"), ("deadline", "Крайний срок")):
            value = record.get(key)
            if value:
                day = date.fromisoformat(str(value))
                suffix = " · ⚠️ просрочено" if key == "deadline" and today and day < today and record.get("status") != "done" else ""
                lines.append(f"📅 {label}: {day:%d.%m.%Y}{suffix}")
        lines.append(f"{icon} Приоритет: {priority}")
    return "\n".join(lines)


def escaped_sections(value, limit=3500):
    sections, current = [], ""
    for char in value:
        encoded = escape(char)
        if len(current) + len(encoded) > limit:
            sections.append(current)
            current = ""
        current += encoded
    if current:
        sections.append(current)
    return sections
