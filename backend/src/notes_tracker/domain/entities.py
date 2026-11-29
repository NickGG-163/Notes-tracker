"""Предметные типы, общие для интерфейсов и сценариев."""

from datetime import date, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RecordKind(StrEnum):
    TASK = "task"
    NOTE = "note"


class TaskStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    DONE = "done"


class Priority(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Project(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    description: str
    parent_id: UUID | None = None
    version: int


class Source(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    kind: str
    title: str
    url: str | None = None
    content: str
    filename: str | None = None
    has_file: bool = False


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    kind: RecordKind
    title: str
    body: str
    project_id: UUID | None
    status: TaskStatus | None
    priority: Priority | None
    planned_date: date | None
    deadline: date | None
    deleted_at: datetime | None
    version: int
    sources: list[Source] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_task_title(self):
        if self.kind == RecordKind.TASK:
            from notes_tracker.domain.presentation import title_case
            self.title = title_case(self.title)
        return self


class UserError(Exception):
    """Сообщение, которое можно безопасно показать пользователю."""


class ClarificationRequired(UserError):
    def __init__(self, candidates: list[Record]):
        super().__init__("Найдено несколько записей. Выбери нужную.")
        self.candidates = candidates
