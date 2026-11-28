"""HTTP API Mini App. Все изменения используют общие сценарии."""

import asyncio
from io import BytesIO
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import Field, HttpUrl

from notes_tracker.application.contracts import (
    Action, InputModel, Plan, ProjectCreate, ProjectPatch, RecordCreate, RecordPatch, SearchFilter,
)
from notes_tracker.application.tracker import Tracker
from notes_tracker.infrastructure.files import extract_text
from notes_tracker.infrastructure.models import SourceRow
from notes_tracker.interfaces.auth import require_user

router = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


def store(request: Request):
    if request.app.state.store is None:
        raise HTTPException(503, "База данных пока не настроена.")
    return request.app.state.store


async def apply(request: Request, action: Action, key: str | None):
    return await Tracker(store(request)).apply(Plan(actions=[action]), "api:" + (key or str(uuid4())))


@router.get("/settings")
async def user_settings(request: Request):
    return {"timezone": request.app.state.settings.timezone}


@router.get("/projects")
async def projects(request: Request):
    return await store(request).list_projects()


@router.post("/projects")
async def create_project(request: Request, body: ProjectCreate, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="create_project", project=body), idempotency_key)


@router.patch("/projects/{project_id}")
async def update_project(project_id: UUID, request: Request, body: ProjectPatch, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="update_project", project_id=project_id, project_changes=body), idempotency_key)


@router.get("/records")
async def records(request: Request, filters: SearchFilter = Depends()):
    return await store(request).list_records(filters)


@router.post("/records")
async def create_record(request: Request, body: RecordCreate, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="create_record", record=body), idempotency_key)


@router.patch("/records/{record_id}")
async def update_record(record_id: UUID, request: Request, body: RecordPatch, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="update_record", record_id=record_id, changes=body), idempotency_key)


@router.delete("/records/{record_id}")
async def delete_record(record_id: UUID, request: Request, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="delete_record", record_id=record_id), idempotency_key)


@router.post("/records/{record_id}/restore")
async def restore_record(record_id: UUID, request: Request, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="restore_record", record_id=record_id), idempotency_key)


@router.get("/sources/{source_id}")
async def get_source(source_id: UUID, request: Request):
    source = await store(request).get_source(source_id)
    if source is None:
        raise HTTPException(404, "Источник не найден.")
    return source


class LinkSource(InputModel):
    title: str = Field(min_length=1, max_length=500)
    url: HttpUrl
    content: str = Field(default="", max_length=100_000)


@router.post("/sources/link")
async def create_link(request: Request, body: LinkSource):
    async with store(request).sessions() as session, session.begin():
        row = SourceRow(kind="link", title=body.title, url=str(body.url), content=body.content)
        session.add(row)
        await session.flush()
        return store(request).source(row)


@router.post("/sources/file")
async def upload_source(request: Request, file: UploadFile = File()):
    settings = request.app.state.settings
    data = await file.read(settings.max_file_bytes + 1)
    if len(data) > settings.max_file_bytes:
        raise HTTPException(413, "Файл должен быть не больше 10 МБ.")
    filename = file.filename or "document"
    content = await asyncio.to_thread(extract_text, filename, data, settings.max_document_chars)
    async with store(request).sessions() as session, session.begin():
        row = SourceRow(kind="file", title=filename[:500], filename=filename, content=content)
        session.add(row)
        await session.flush()
        return store(request).source(row)


@router.post("/records/{record_id}/sources/{source_id}")
async def attach_source(record_id: UUID, source_id: UUID, request: Request, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="attach_source", record_id=record_id, source_id=source_id), idempotency_key)


@router.delete("/records/{record_id}/sources/{source_id}")
async def detach_source(record_id: UUID, source_id: UUID, request: Request, idempotency_key: str | None = Header(default=None)):
    return await apply(request, Action(op="detach_source", record_id=record_id, source_id=source_id), idempotency_key)


@router.get("/sources/{source_id}/file")
async def download_file(source_id: UUID, request: Request):
    async with store(request).sessions() as session:
        row = await session.get(SourceRow, source_id)
        if not row or not row.telegram_file_id:
            raise HTTPException(404, "Оригинальный файл доступен только для материалов из Telegram.")
        file_id, filename = row.telegram_file_id, row.filename or "document"
    if request.app.state.bot is None:
        raise HTTPException(503, "Telegram пока не настроен.")
    destination = BytesIO()
    await request.app.state.bot.download(file_id, destination=destination)
    return Response(destination.getvalue(), media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename),
    })
