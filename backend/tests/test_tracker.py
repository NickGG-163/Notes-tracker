import hashlib
import hmac
import json
import tempfile
import time
import unittest
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
from alembic import command
from alembic.config import Config
from docx import Document
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from notes_tracker.application.contracts import Action, Plan, RecordCreate, RecordPatch, SearchFilter
from notes_tracker.application.tracker import Tracker
from notes_tracker.config import BACKEND_DIRECTORY, Settings
from notes_tracker.domain.entities import ClarificationRequired, UserError
from notes_tracker.infrastructure.files import document_chunks, extract_text
from notes_tracker.infrastructure.models import Base, JobRow, SourceRow
from notes_tracker.infrastructure.store import Store
from notes_tracker.interfaces.auth import telegram_user
from notes_tracker.main import create_app


class TrackerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.engine = create_async_engine('sqlite+aiosqlite:///' + str(Path(self.directory.name) / 'test.db'))
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.store = Store(self.sessions)
        self.tracker = Tracker(self.store)

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.directory.cleanup()

    async def create(self, **kwargs):
        record = RecordCreate(kind='task', title='Задача', **kwargs)
        result = await self.tracker.apply(Plan(actions=[Action(op='create_record', record=record)]), str(uuid4()))
        return result['records'][0]

    async def test_project_hierarchy_filters_and_cycle(self):
        from notes_tracker.application.contracts import ProjectCreate, ProjectPatch
        async def apply(action):
            return await self.tracker.apply(Plan(actions=[action]), str(uuid4()))
        root = (await apply(Action(op="create_project", project=ProjectCreate(name="Работа"))))["projects"][0]
        child = (await apply(Action(op="create_project", project=ProjectCreate(name="Клиент", parent_id=root["id"]))))["projects"][0]
        record = await self.create(project_id=child["id"])
        found = await self.store.list_records(SearchFilter(project_id=root["id"]))
        self.assertEqual([str(r.id) for r in found], [record["id"]])
        self.assertEqual(await self.store.list_records(SearchFilter(project_id=root["id"], include_subprojects=False)), [])
        with self.assertRaises(UserError):
            await apply(Action(op="update_project", project_id=root["id"], project_changes=ProjectPatch(parent_id=child["id"])))
        await apply(Action(op="update_project", project_id=child["id"], project_changes=ProjectPatch(parent_id=None)))
        self.assertEqual(await self.store.list_records(SearchFilter(project_id=root["id"])), [])

    async def test_task_title_capitalization_preserves_rest(self):
        record = await self.create()
        result = await self.tracker.apply(Plan(actions=[Action(
            op="update_record", record_id=record["id"], changes=RecordPatch(title="  изучить PostgreSQL API"))]), str(uuid4()))
        self.assertEqual(result["records"][0]["title"], "Изучить PostgreSQL API")

    async def test_idempotency_and_optional_project(self):
        plan = Plan(actions=[Action(op='create_record', record=RecordCreate(kind='task', title='Тест'))])
        first = await self.tracker.apply(plan, 'one-request')
        again = await self.tracker.apply(plan, 'one-request')
        self.assertEqual(first, again)
        records = await self.store.list_records(SearchFilter(inbox=True))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].priority, 'medium')

    async def test_dates_status_and_range(self):
        planned = await self.create(planned_date=date(2026, 12, 1))
        deadline = await self.create(deadline=date(2026, 12, 1))
        await self.create(planned_date=date(2026, 11, 1), deadline=date(2027, 1, 1))
        completed = await self.create(deadline=date(2026, 12, 1), status='done')
        records = await self.store.list_records(SearchFilter(day=date(2026, 12, 1)))
        self.assertEqual({str(r.id) for r in records}, {planned['id'], deadline['id']})
        ranged = await self.store.list_records(SearchFilter(date_from=date(2026, 12, 1), date_to=date(2026, 12, 2)))
        self.assertEqual(len(ranged), 2)
        all_records = await self.store.list_records(SearchFilter(status='all', day=date(2026, 12, 1)))
        self.assertEqual(len(all_records), 3)

    async def test_project_deduplication_clear_and_version(self):
        one = await self.create(project_name='  Обучение  ')
        two = await self.create(project_name='обучение')
        self.assertEqual(one['project_id'], two['project_id'])
        self.assertEqual(len(await self.store.list_projects()), 1)
        await self.tracker.apply(Plan(actions=[Action(op='update_record', record_id=one['id'],
            changes=RecordPatch(project_id=None, planned_date=None, expected_version=1))]), 'patch')
        with self.assertRaises(UserError):
            await self.tracker.apply(Plan(actions=[Action(op='update_record', record_id=one['id'],
                changes=RecordPatch(title='Устаревшая правка', expected_version=1))]), 'stale')
        records = await self.store.list_records(SearchFilter(inbox=True))
        self.assertEqual(len(records), 1)

    async def test_delete_restore_keeps_sources(self):
        async with self.sessions() as session, session.begin():
            source = SourceRow(kind='file', title='Встреча', content='Важный текст')
            session.add(source)
            await session.flush()
            source_id = source.id
        result = await self.tracker.apply(Plan(actions=[Action(op='create_record',
            record=RecordCreate(kind='note', title='Итоги'))]), 'note', source_id=source_id)
        record_id = result['records'][0]['id']
        await self.tracker.apply(Plan(actions=[Action(op='delete_record', record_id=record_id)]), 'delete')
        self.assertEqual(await self.store.list_records(SearchFilter()), [])
        await self.tracker.apply(Plan(actions=[Action(op='restore_record', record_id=record_id)]), 'restore')
        restored = (await self.store.list_records(SearchFilter()))[0]
        self.assertEqual(restored.sources[0].id, source_id)

    async def test_atomic_batch_and_clarification(self):
        with self.assertRaises(UserError):
            await self.tracker.apply(Plan(actions=[
                Action(op='create_record', record=RecordCreate(kind='task', title='Не сохранять', project_name='Новый')),
                Action(op='delete_record', record_id=uuid4()),
            ]), 'rollback')
        self.assertEqual(await self.store.list_projects(), [])
        self.assertEqual(await self.store.list_records(SearchFilter()), [])
        first, second = await self.create(), await self.create()
        plan = Plan(actions=[Action(op='delete_record', filter=SearchFilter(query='Задача'))])
        with self.assertRaises(ClarificationRequired):
            await self.tracker.apply(plan, 'ambiguous')
        self.assertEqual(len(await self.store.list_records(SearchFilter())), 2)
        await self.tracker.apply(plan, 'ambiguous', forced_id=UUID(first['id']), forced_action_index=0)
        self.assertEqual([str(r.id) for r in await self.store.list_records(SearchFilter())], [second['id']])

    async def test_http_auth_crud_and_webhook_dedup(self):
        settings = Settings(_env_file=None, dev_api_token='test-only-token', webhook_secret='test-webhook')
        app = create_app(settings, self.store, start_worker=False)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app, client=('127.0.0.1', 5000))
            async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
                self.assertEqual((await client.get('/api/records')).status_code, 401)
                headers = {'Authorization': 'Bearer test-only-token', 'Idempotency-Key': 'stable-key'}
                data = {'kind': 'task', 'title': 'Через API'}
                one = await client.post('/api/records', headers=headers, json=data)
                self.assertEqual(one.status_code, 200, one.text)
                two = await client.post('/api/records', headers=headers, json=data)
                self.assertEqual(one.json(), two.json())
                records = await client.get('/api/records', headers=headers)
                self.assertEqual(len(records.json()), 1)
                self.assertEqual((await client.post('/telegram/webhook', json={'update_id': 1})).status_code, 403)
                webhook_headers = {'X-Telegram-Bot-Api-Secret-Token': 'test-webhook'}
                for _ in range(2):
                    self.assertEqual((await client.post('/telegram/webhook', headers=webhook_headers, json={'update_id': 1})).status_code, 200)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(select(func.count()).select_from(JobRow)), 1)


class AuthAndFilesTests(unittest.TestCase):
    def signed(self, age=0, signature=True):
        data = {'auth_date': str(int(time.time())-age), 'user': json.dumps({'id': 123})}
        if signature:
            data['signature'] = 'example-ed25519-signature'
        key = hmac.new(b'WebAppData', b'test-bot-token', hashlib.sha256).digest()
        data['hash'] = hmac.new(key, '\n'.join(f'{k}={v}' for k,v in sorted(data.items())).encode(), hashlib.sha256).hexdigest()
        return urlencode(data)

    def test_telegram_signature_and_expiry(self):
        self.assertEqual(telegram_user(self.signed(), 'test-bot-token'), 123)
        with self.assertRaises(ValueError):
            telegram_user(self.signed(age=7200), 'test-bot-token')
        with self.assertRaises(ValueError):
            telegram_user(self.signed() + '&auth_date=0', 'test-bot-token')
        with self.assertRaises(ValueError):
            telegram_user(self.signed(), 'wrong-token')

    def test_txt_docx_and_complete_chunking(self):
        self.assertEqual(extract_text('note.md', 'Привет'.encode()), 'Привет')
        document = Document()
        document.add_paragraph('Изучить Docker')
        table = document.add_table(rows=1, cols=1)
        table.cell(0,0).text = 'Проект Обучение'
        output = BytesIO(); document.save(output)
        text = extract_text('meeting.docx', output.getvalue())
        self.assertIn('Изучить Docker', text)
        self.assertIn('Проект Обучение', text)
        with self.assertRaises(UserError):
            extract_text('unsupported.exe', b'hello')
        text = '\n'.join(f'Строка {i}' for i in range(1000))
        chunks = list(document_chunks(text, 700))
        self.assertTrue(all(f'Строка {i}' in '\n'.join(chunks) for i in range(1000)))

    def test_migration_upgrade_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = create_engine('sqlite:///' + str(Path(directory)/'migration.db'))
            with engine.connect() as connection:
                config = Config(str(BACKEND_DIRECTORY/'alembic.ini'))
                config.attributes['connection'] = connection
                command.upgrade(config, 'head')
                command.upgrade(config, 'head')
                from sqlalchemy import inspect
                self.assertIn('nt_conversations', inspect(connection).get_table_names())
                self.assertEqual(len(inspect(connection).get_table_names()), 11)
            engine.dispose()


if __name__ == '__main__':
    unittest.main()
