"""Общие операции, используемые API, ботом и AI-планами."""

import unicodedata
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from notes_tracker.application.contracts import Action, Plan, RecordCreate, SearchFilter
from notes_tracker.domain.presentation import title_case
from notes_tracker.domain.entities import ClarificationRequired, Project, Record, UserError
from notes_tracker.infrastructure.models import (
    ProjectRow, RecordRow, RecordSourceRow, RequestRow, SourceRow, utcnow,
)
from notes_tracker.infrastructure.store import Store


def normalized_name(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).split()).casefold()


class Tracker:
    def __init__(self, store: Store):
        self.store = store

    async def _project(self, session, project_id=None, name=None, description="", parent_id=None):
        if project_id:
            project = await session.scalar(select(ProjectRow).where(ProjectRow.id == project_id).with_for_update())
            if not project:
                raise UserError("Проект не найден.")
            return project
        if not name:
            return None
        normalized = normalized_name(name)
        if not normalized:
            raise UserError("Укажи название проекта.")
        existing = await session.scalar(select(ProjectRow).where(ProjectRow.normalized_name == normalized))
        if existing:
            if parent_id is not None and existing.parent_id != parent_id:
                raise UserError("Проект с таким названием уже существует в другом разделе. Уточни название.")
            return existing
        # Вложенная транзакция сохраняет основной пакет при гонке создания проекта.
        try:
            async with session.begin_nested():
                project = ProjectRow(name=" ".join(name.split()), normalized_name=normalized, description=description, parent_id=parent_id)
                session.add(project)
                await session.flush()
            return project
        except IntegrityError:
            return await session.scalar(select(ProjectRow).where(ProjectRow.normalized_name == normalized))

    async def _target(self, session, action: Action, forced_id: UUID | None):
        record_id = action.record_id or forced_id
        if record_id:
            row = await session.scalar(select(RecordRow).where(RecordRow.id == record_id).with_for_update())
            if not row:
                raise UserError("Запись не найдена.")
            return row
        if action.filter is None:
            raise UserError("Уточни, какую запись нужно изменить.")
        filters = action.filter.model_copy(update={"limit": 11})
        if action.op == "restore_record":
            filters = filters.model_copy(update={"include_deleted": True, "status": "all"})
        rows = list(await session.scalars(self.store.search_statement(filters).with_for_update()))
        if not rows:
            raise UserError("Подходящих записей не нашёл.")
        if len(rows) > 1:
            raise ClarificationRequired(await self.store.records(session, rows[:10]))
        return rows[0]

    async def apply(self, plan: Plan, request_key: str, source_id: UUID | None = None,
                    forced_id: UUID | None = None, forced_action_index: int | None = None, chat_id: int | None = None) -> dict:
        if not request_key or len(request_key) > 200:
            raise UserError("Некорректный идентификатор запроса.")
        try:
            async with self.store.sessions() as session, session.begin():
                previous = await session.get(RequestRow, request_key)
                if previous:
                    return previous.result
                request = RequestRow(key=request_key)
                session.add(request)
                await session.flush()
                result = {"message": plan.message, "records": [], "projects": [], "deleted_ids": [], "operations": []}
                for index, action in enumerate(plan.actions):
                    try:
                        if action.op in {"create_reminder", "update_reminder", "update_reminder_settings", "list_reminders", "cancel_reminder"}:
                            if chat_id is None:
                                raise UserError("Управляй напоминаниями через личный чат с ботом.")
                            from notes_tracker.application.reminders import apply_reminder
                            result.setdefault("reminders", []).append(await apply_reminder(
                                session, action, chat_id, request_key + ":" + str(index)))
                            result["operations"].append(action.op)
                            continue
                        await self._apply_action(session, action, result, source_id,
                                                 forced_id if index == forced_action_index else None)
                    except ClarificationRequired as error:
                        error.action_index = index
                        raise
                    result["operations"].append(action.op)
                request.result = result
                await session.flush()
                return result
        except IntegrityError:
            async with self.store.sessions() as session:
                previous = await session.get(RequestRow, request_key)
                if previous:
                    return previous.result
            raise UserError("Такое название уже используется. Уточни изменение.") from None

    async def _apply_action(self, session, action, result, source_id, forced_id):
        if action.op == "create_project":
            if action.project is None:
                raise UserError("Не указаны данные проекта.")
            parent = await self._project(session, project_id=action.project.parent_id, name=action.project.parent_name)
            row = await self._project(session, name=action.project.name, description=action.project.description, parent_id=parent.id if parent else None)
            result["projects"].append(Project.model_validate(row).model_dump(mode="json"))
            return
        if action.op == "update_project":
            # Serialize hierarchy changes before checking ancestors to prevent concurrent cycles.
            await session.scalars(select(ProjectRow).order_by(ProjectRow.id).with_for_update())
            row = await self._project(session, project_id=action.project_id)
            if row is None or action.project_changes is None:
                raise UserError("Выбери проект для изменения.")
            changes = action.project_changes
            if changes.expected_version is not None and changes.expected_version != row.version:
                raise UserError("Проект уже изменён. Обнови список.")
            if {"parent_id", "parent_name"} & changes.model_fields_set:
                parent = await self._project(session, project_id=changes.parent_id, name=changes.parent_name)
                ancestor = parent
                while ancestor is not None:
                    if ancestor.id == row.id:
                        raise UserError("Проект нельзя вложить в себя или свой подпроект.")
                    ancestor = await session.get(ProjectRow, ancestor.parent_id) if ancestor.parent_id else None
                row.parent_id = parent.id if parent else None
            if changes.name is not None:
                row.name = " ".join(changes.name.split())
                row.normalized_name = normalized_name(row.name)
                if not row.normalized_name:
                    raise UserError("Название проекта не может быть пустым.")
            if changes.description is not None:
                row.description = changes.description
            row.version += 1
            await session.flush()
            result["projects"].append(Project.model_validate(row).model_dump(mode="json"))
            return
        if action.op == "list_records":
            filters = action.filter or SearchFilter()
            if action.project_name:
                project = await session.scalar(select(ProjectRow).where(ProjectRow.normalized_name == normalized_name(action.project_name)))
                if not project:
                    raise UserError("Такого проекта пока нет.")
                filters = filters.model_copy(update={"project_id": project.id})
            rows = list(await session.scalars(self.store.search_statement(filters)))
            result["records"].extend(r.model_dump(mode="json") for r in await self.store.records(session, rows))
            return
        if action.op == "create_record":
            if action.record is None:
                raise UserError("Не указаны данные записи.")
            data: RecordCreate = action.record
            if not data.title.strip():
                raise UserError("Заголовок не может быть пустым.")
            project = await self._project(session, project_id=data.project_id, name=data.project_name)
            task = data.kind == "task"
            row = RecordRow(
                kind=data.kind, title=title_case(data.title) if task else data.title.strip(), body=data.body,
                project_id=project.id if project else None,
                status=data.status if task else None, priority=data.priority if task else None,
                planned_date=data.planned_date if task else None, deadline=data.deadline if task else None,
            )
            session.add(row)
            await session.flush()
        else:
            row = await self._target(session, action, forced_id)
            if row.deleted_at and action.op != "restore_record":
                raise UserError("Запись удалена. Сначала восстанови её.")
            if action.op == "update_record":
                if action.changes is None:
                    raise UserError("Не указаны изменения.")
                changes = action.changes.model_dump(exclude_unset=True)
                expected = changes.pop("expected_version", None)
                if expected is not None and expected != row.version:
                    raise UserError("Запись уже изменена. Обнови список и повтори.")
                if "project_name" in changes or "project_id" in changes:
                    project = await self._project(session, project_id=changes.pop("project_id", None), name=changes.pop("project_name", None))
                    row.project_id = project.id if project else None
                if row.kind == "note" and set(changes) & {"status", "priority", "planned_date", "deadline"}:
                    raise UserError("Статус, приоритет и сроки относятся к задачам.")
                for field, value in changes.items():
                    if field == "title":
                        value = title_case(value) if row.kind == "task" else value.strip()
                        if not value:
                            raise UserError("Заголовок не может быть пустым.")
                    setattr(row, field, value)
            elif action.op == "delete_record":
                row.deleted_at = utcnow()
                result["deleted_ids"].append(str(row.id))
            elif action.op == "restore_record":
                row.deleted_at = None
            elif action.op == "attach_source":
                if action.source_id is None:
                    raise UserError("Выбери источник.")
                source_id = action.source_id
            elif action.op == "detach_source":
                if action.source_id is None:
                    raise UserError("Выбери источник.")
                await session.execute(delete(RecordSourceRow).where(
                    RecordSourceRow.record_id == row.id, RecordSourceRow.source_id == action.source_id,
                ))
            if action.op in {"update_record", "delete_record", "restore_record"}:
                row.version += 1
        if source_id and action.op in {"create_record", "attach_source"}:
            if not await session.get(SourceRow, source_id):
                raise UserError("Исходный материал не найден.")
            link = await session.get(RecordSourceRow, (row.id, source_id))
            if not link:
                session.add(RecordSourceRow(record_id=row.id, source_id=source_id))
        await session.flush()
        result["records"].append((await self.store.records(session, [row]))[0].model_dump(mode="json"))
