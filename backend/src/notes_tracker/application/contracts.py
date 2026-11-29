"""Проверяемые входные данные API и AI-планов."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from notes_tracker.domain.entities import Priority, RecordKind, TaskStatus


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(InputModel):
    parent_id: UUID | None = None
    parent_name: str | None = Field(default=None, min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=5000)


class ProjectPatch(InputModel):
    parent_id: UUID | None = None
    parent_name: str | None = Field(default=None, min_length=1, max_length=160)
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=5000)
    expected_version: int | None = None


class RecordCreate(InputModel):
    kind: RecordKind
    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=100_000)
    project_id: UUID | None = None
    project_name: str | None = Field(default=None, max_length=160)
    status: TaskStatus = TaskStatus.TODO
    priority: Priority = Priority.MEDIUM
    planned_date: date | None = None
    deadline: date | None = None


class RecordPatch(InputModel):
    title: str | None = Field(default=None, min_length=1, max_length=500)
    body: str | None = Field(default=None, max_length=100_000)
    project_id: UUID | None = None
    project_name: str | None = Field(default=None, max_length=160)
    status: TaskStatus | None = None
    priority: Priority | None = None
    planned_date: date | None = None
    deadline: date | None = None
    expected_version: int | None = None

    @model_validator(mode="after")
    def required_fields_not_null(self):
        for name in ["title", "body", "status", "priority"]:
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"Поле {name} нельзя очистить")
        return self


class SearchFilter(InputModel):
    kind: RecordKind | None = None
    project_id: UUID | None = None
    include_subprojects: bool = True
    inbox: bool = False
    query: str = Field(default="", max_length=500)
    status: TaskStatus | Literal["unfinished", "all"] = "unfinished"
    priority: Priority | None = None
    day: date | None = None
    date_from: date | None = None
    date_to: date | None = None
    include_deleted: bool = False
    limit: int = Field(default=50, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=100_000)


class ReminderInput(InputModel):
    due_at: datetime | None = None
    record_ids: list[UUID] = Field(default_factory=list, max_length=100)
    message: str = Field(default="", max_length=1000)
    daily_time: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    weekly_time: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    daily_enabled: bool | None = None
    weekly_enabled: bool | None = None
    paused_until: datetime | None = None
    reminder_id: UUID | None = None


class Action(InputModel):
    reminder: ReminderInput | None = None
    op: Literal[
        "create_reminder", "update_reminder", "update_reminder_settings", "list_reminders", "cancel_reminder",
        "create_project", "update_project", "create_record", "update_record",
        "delete_record", "restore_record", "list_records", "attach_source", "detach_source",
    ]
    project: ProjectCreate | None = None
    project_changes: ProjectPatch | None = None
    project_id: UUID | None = None
    project_name: str | None = None
    record: RecordCreate | None = None
    changes: RecordPatch | None = None
    record_id: UUID | None = None
    filter: SearchFilter | None = None
    source_id: UUID | None = None


class Plan(InputModel):
    actions: list[Action] = Field(default_factory=list, max_length=100)
    message: str = Field(default="", max_length=2000)
