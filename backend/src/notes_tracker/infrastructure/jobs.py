"""Очередь Telegram-обновлений в PostgreSQL с восстановлением после перезапуска."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError

from notes_tracker.infrastructure.models import JobRow, utcnow


class Jobs:
    def __init__(self, sessions):
        self.sessions = sessions

    async def enqueue(self, payload: dict) -> None:
        try:
            async with self.sessions() as session, session.begin():
                session.add(JobRow(update_id=payload["update_id"], payload=payload))
        except IntegrityError:
            # Telegram повторяет доставку одного update_id.
            return

    async def claim(self):
        now = utcnow()
        async with self.sessions() as session, session.begin():
            job = await session.scalar(select(JobRow).where(or_(
                (JobRow.state == "pending") & (JobRow.available_at <= now),
                (JobRow.state == "running") & (JobRow.lease_until <= now),
            )).order_by(JobRow.created_at).with_for_update(skip_locked=True).limit(1))
            if job is None:
                return None
            job.state = "running"
            job.lease_until = now + timedelta(minutes=3)
            job.attempts += 1
            await session.flush()
            return {"id": job.id, "payload": job.payload, "progress": job.progress,
                    "result": job.result, "attempts": job.attempts}

    async def delay_until_next(self) -> float | None:
        async with self.sessions() as session:
            rows = (await session.execute(select(JobRow.state, JobRow.available_at, JobRow.lease_until)
                .where(JobRow.state.in_(["pending", "running"])))).all()
        dates = [available if state == "pending" else lease for state, available, lease in rows]
        if not dates:
            return None
        seconds = min((value.replace(tzinfo=utcnow().tzinfo) - utcnow()).total_seconds() for value in dates if value)
        return max(0.2, seconds)

    async def save_progress(self, job_id: UUID, progress: dict):
        async with self.sessions() as session, session.begin():
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(
                progress=dict(progress), lease_until=utcnow() + timedelta(minutes=3), attempts=0,
            ))

    async def save_result(self, job_id: UUID, result: dict):
        async with self.sessions() as session, session.begin():
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(result=result))

    async def finish(self, job_id: UUID):
        async with self.sessions() as session, session.begin():
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(state="done", lease_until=None))

    async def retry(self, job_id: UUID, seconds: int, error_name: str):
        async with self.sessions() as session, session.begin():
            await session.execute(update(JobRow).where(JobRow.id == job_id).values(
                state="pending", available_at=utcnow() + timedelta(seconds=seconds),
                lease_until=None, last_error=error_name,
            ))

    async def get(self, job_id: UUID):
        async with self.sessions() as session:
            return await session.get(JobRow, job_id)
