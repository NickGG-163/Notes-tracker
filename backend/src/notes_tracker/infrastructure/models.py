"""Таблицы PostgreSQL. Все таблицы проекта используют префикс nt_."""

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class ProjectRow(Base):
    __tablename__ = "nt_projects"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(160))
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("nt_projects.id"), index=True)
    normalized_name: Mapped[str] = mapped_column(String(160), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RecordRow(Base):
    __tablename__ = "nt_records"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16), index=True)
    title: Mapped[str] = mapped_column(String(500))
    body: Mapped[str] = mapped_column(Text, default="")
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("nt_projects.id"), index=True)
    status: Mapped[str | None] = mapped_column(String(24), index=True)
    priority: Mapped[str | None] = mapped_column(String(16))
    planned_date: Mapped[date | None] = mapped_column(index=True)
    deadline: Mapped[date | None] = mapped_column(index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    version: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SourceRow(Base):
    __tablename__ = "nt_sources"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, default="")
    filename: Mapped[str | None] = mapped_column(String(500))
    telegram_file_id: Mapped[str | None] = mapped_column(Text)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RecordSourceRow(Base):
    __tablename__ = "nt_record_sources"
    record_id: Mapped[UUID] = mapped_column(ForeignKey("nt_records.id", ondelete="CASCADE"), primary_key=True)
    source_id: Mapped[UUID] = mapped_column(ForeignKey("nt_sources.id"), primary_key=True)


class RequestRow(Base):
    __tablename__ = "nt_requests"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JobRow(Base):
    __tablename__ = "nt_jobs"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    update_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    payload: Mapped[dict] = mapped_column(JSON)
    progress: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict | None] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    __table_args__ = (Index("nt_jobs_ready", "state", "available_at"),)


class ConversationRow(Base):
    __tablename__ = "nt_conversations"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    pending_source_id: Mapped[UUID | None] = mapped_column(ForeignKey("nt_sources.id"))
    last_record_ids: Mapped[list] = mapped_column(JSON, default=list)


class TelegramReferenceRow(Base):
    __tablename__ = "nt_telegram_references"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    record_id: Mapped[UUID] = mapped_column(ForeignKey("nt_records.id"))


class ReminderSettingsRow(Base):
    __tablename__ = "nt_reminder_settings"
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    daily_time: Mapped[str] = mapped_column(String(5), default="09:00")
    weekly_time: Mapped[str] = mapped_column(String(5), default="18:00")
    daily_enabled: Mapped[bool] = mapped_column(default=True)
    weekly_enabled: Mapped[bool] = mapped_column(default=True)
    paused_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    daily_sent: Mapped[date | None] = mapped_column()
    weekly_sent: Mapped[date | None] = mapped_column()


class ReminderRow(Base):
    __tablename__ = "nt_reminders"
    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    request_key: Mapped[str] = mapped_column(String(220), unique=True)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    record_ids: Mapped[list] = mapped_column(JSON, default=list)
    message: Mapped[str] = mapped_column(Text, default="")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled: Mapped[bool] = mapped_column(default=False)
