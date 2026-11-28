"""Локальный просмотр интерфейса с временными данными, без внешних сервисов."""

import asyncio
import os
import shutil
import tempfile
from contextlib import suppress
from datetime import date, timedelta
from pathlib import Path

import uvicorn
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from notes_tracker.application.contracts import Action, Plan, ProjectCreate, RecordCreate
from notes_tracker.application.tracker import Tracker
from notes_tracker.config import Settings
from notes_tracker.infrastructure.models import Base
from notes_tracker.infrastructure.store import Store
from notes_tracker.main import create_app

ROOT = Path(__file__).resolve().parents[1]
API_PORT = 18001
FRONTEND_PORT = 5173
DEMO_TOKEN = "local-preview-only"


async def main():
    local_nodes = sorted((ROOT / ".tools").glob("node-*/bin/node"))
    node = shutil.which("node") or (str(local_nodes[-1]) if local_nodes else None)
    vite = ROOT / "frontend/node_modules/vite/bin/vite.js"
    if node is None or not vite.exists():
        raise SystemExit("Для просмотра нужны Node.js и установленные зависимости frontend.")
    if os.environ.get("RENDER_EXTERNAL_URL"):
        raise SystemExit("Просмотр предназначен только для локального запуска.")

    with tempfile.TemporaryDirectory(prefix="notes-tracker-preview-") as directory:
        engine = create_async_engine("sqlite+aiosqlite:///" + str(Path(directory) / "preview.db"))
        frontend = None
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            store = Store(async_sessionmaker(engine, expire_on_commit=False))
            today = date.today()
            await Tracker(store).apply(Plan(actions=[
                Action(op="create_project", project=ProjectCreate(name="Ремонт квартиры", description="Задачи и идеи для уютного дома.")),
                Action(op="create_project", project=ProjectCreate(name="Обучение", description="Новые технологии и полезные материалы.")),
                Action(op="create_record", record=RecordCreate(kind="task", title="Позвонить электрику", body="Согласовать время визита и список материалов.", project_name="Ремонт квартиры", planned_date=today, priority="high")),
                Action(op="create_record", record=RecordCreate(kind="task", title="Изучить Docker Compose", body="Разобраться с сервисами, сетями и томами.", project_name="Обучение", planned_date=today)),
                Action(op="create_record", record=RecordCreate(kind="task", title="Заказать краску", project_name="Ремонт квартиры", deadline=today + timedelta(days=3))),
                Action(op="create_record", record=RecordCreate(kind="task", title="Записаться к стоматологу", priority="low")),
                Action(op="create_record", record=RecordCreate(kind="note", title="Идеи для рабочего места", body="Тёплый свет, большой стол и полка для книг.", project_name="Ремонт квартиры")),
            ]), "preview-seed")
            settings = Settings(
                _env_file=None, database_url=None, groq_api_key=None,
                telegram_bot_token=None, webhook_secret=None, public_base_url="",
                allowed_telegram_ids=[], owner_telegram_id=None, dev_api_token=DEMO_TOKEN,
            )
            app = create_app(settings, store=store, start_worker=False, migrate=False)
            environment = dict(os.environ, NOTES_DEV_API_URL=f"http://127.0.0.1:{API_PORT}")
            environment["PATH"] = str(Path(node).parent) + os.pathsep + environment.get("PATH", "")
            frontend = await asyncio.create_subprocess_exec(
                node, str(vite), "--host", "127.0.0.1", "--port", str(FRONTEND_PORT),
                "--strictPort", "--clearScreen", "false", cwd=ROOT / "frontend", env=environment,
            )
            print(f"Просмотр: http://127.0.0.1:{FRONTEND_PORT}/#dev={DEMO_TOKEN}", flush=True)
            print("Данные временные. Neon, Groq и Telegram не используются. Остановка: Ctrl+C.", flush=True)
            server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=API_PORT, log_level="warning"))
            server_task = asyncio.create_task(server.serve())
            frontend_task = asyncio.create_task(frontend.wait())
            try:
                await asyncio.wait([server_task, frontend_task], return_when=asyncio.FIRST_COMPLETED)
            finally:
                server.should_exit = True
                await server_task
                if frontend.returncode is None:
                    frontend.terminate()
                await frontend_task
        finally:
            if frontend and frontend.returncode is None:
                frontend.terminate()
                await frontend.wait()
            await engine.dispose()


if __name__ == "__main__":
    with suppress(KeyboardInterrupt):
        asyncio.run(main())
