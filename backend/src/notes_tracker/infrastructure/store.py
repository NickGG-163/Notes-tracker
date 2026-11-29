"""Хранилище записей и атомарных пакетов изменений."""

from collections import defaultdict
from uuid import UUID

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from notes_tracker.application.contracts import SearchFilter
from notes_tracker.domain.entities import Project, Record, Source
from notes_tracker.infrastructure.models import (
    ProjectRow, RecordRow, RecordSourceRow, SourceRow,
)


class Store:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]):
        self.sessions = sessions

    @staticmethod
    async def records(session: AsyncSession, rows: list[RecordRow]) -> list[Record]:
        if not rows:
            return []
        attached = defaultdict(list)
        sources = await session.execute(
            select(RecordSourceRow.record_id, SourceRow)
            .join(SourceRow, SourceRow.id == RecordSourceRow.source_id)
            .where(RecordSourceRow.record_id.in_([r.id for r in rows]))
        )
        for record_id, source in sources:
            attached[record_id].append(Store.source(source, include_content=False))
        return [Record.model_validate({
            **{name: getattr(row, name) for name in Record.model_fields if name != "sources"},
            "sources": attached[row.id],
        }) for row in rows]

    @staticmethod
    def source(row: SourceRow, include_content: bool = True) -> Source:
        return Source.model_validate({
            "id": row.id, "kind": row.kind, "title": row.title, "url": row.url,
            "content": row.content if include_content else "", "filename": row.filename,
            "has_file": bool(row.telegram_file_id),
        })

    @staticmethod
    def search_statement(filters: SearchFilter):
        statement = select(RecordRow)
        if not filters.include_deleted:
            statement = statement.where(RecordRow.deleted_at.is_(None))
        if filters.kind:
            statement = statement.where(RecordRow.kind == filters.kind)
        if filters.inbox:
            statement = statement.where(RecordRow.project_id.is_(None))
        elif filters.project_id:
            if filters.include_subprojects:
                descendants = select(ProjectRow.id).where(ProjectRow.id == filters.project_id).cte("descendants", recursive=True)
                descendants = descendants.union_all(select(ProjectRow.id).join(descendants, ProjectRow.parent_id == descendants.c.id))
                statement = statement.where(RecordRow.project_id.in_(select(descendants.c.id)))
            else:
                statement = statement.where(RecordRow.project_id == filters.project_id)
        if filters.status == "unfinished":
            statement = statement.where(or_(RecordRow.status != "done", RecordRow.kind == "note"))
        elif filters.status != "all":
            statement = statement.where(RecordRow.status == filters.status)
        if filters.priority:
            statement = statement.where(RecordRow.priority == filters.priority)
        if filters.query.strip():
            pattern = "%" + filters.query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            statement = statement.where(or_(
                RecordRow.title.ilike(pattern, escape="\\"),
                RecordRow.body.ilike(pattern, escape="\\"),
            ))
        if filters.day:
            statement = statement.where(or_(RecordRow.planned_date == filters.day, RecordRow.deadline == filters.day))
        if filters.date_from or filters.date_to:
            date_conditions = []
            for column in [RecordRow.planned_date, RecordRow.deadline]:
                condition = column.is_not(None)
                if filters.date_from:
                    condition &= column >= filters.date_from
                if filters.date_to:
                    condition &= column <= filters.date_to
                date_conditions.append(condition)
            statement = statement.where(or_(*date_conditions))
        return statement.order_by(
            case((RecordRow.priority == "high", 0), (RecordRow.priority == "medium", 1), else_=2),
            RecordRow.created_at.desc(), RecordRow.id,
        ).limit(filters.limit).offset(filters.offset)

    async def list_records(self, filters: SearchFilter) -> list[Record]:
        async with self.sessions() as session:
            rows = list(await session.scalars(self.search_statement(filters)))
            return await self.records(session, rows)

    async def list_projects(self) -> list[Project]:
        async with self.sessions() as session:
            rows = await session.scalars(select(ProjectRow).order_by(ProjectRow.name))
            return [Project.model_validate(row) for row in rows]

    async def get_source(self, source_id: UUID) -> Source | None:
        async with self.sessions() as session:
            row = await session.get(SourceRow, source_id)
            return self.source(row) if row else None
