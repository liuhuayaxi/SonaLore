from tests import isolation  # noqa: F401

import asyncio
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from sonalore_app.course_file_routes import CourseFileAPI
from sonalore_app.courseware_auto import AutoSettings, CoursewareAuto, suggest_lessons

PDF = b'%PDF-1.4\n%%EOF\n'


def ago(days):
    return (datetime.now() - timedelta(days=days)).isoformat(timespec='seconds')


class Records:
    def __init__(self, records):
        self.records = records

    def list_records(self):
        return self.records


def record(ident, days, **meta):
    base = {'category': '课程', 'status': 'completed', 'started_at': ago(days), 'title': ident}
    return SimpleNamespace(id=ident, metadata={**base, **meta})


class AutoTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.settings = SimpleNamespace(storage_root=self.root / 'library', categories=['课程'], library_layout='shared-courses-v1')
        self.records = Records([])
        self.api = CourseFileAPI(self.settings, self.records, None, asyncio.Lock())
        self.api.auto.settings = AutoSettings(self.root / 'auto.json')
        self.started = []

        async def fake_start(category, asset_id, **kw):
            self.started.append(asset_id)
            return {'file': {}}
        self.api.start_conversion = fake_start
        service = FastAPI()
        service.include_router(self.api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test',
                                       headers={'X-SonaLore-Client': 'course-files', 'Origin': 'http://test'})
        self.addAsyncCleanup(self.client.aclose)
        env = patch.dict('os.environ', {'SONALORE_AUTO_CONVERT': '1'})
        env.start(); self.addCleanup(env.stop)
        local = patch.object(CoursewareAuto, 'local_provider', lambda self: True)
        local.start(); self.addCleanup(local.stop)

    async def upload(self, name='a.pdf', data=PDF):
        r = await self.client.post('/api/course-files/upload', data={'category': '课程', 'kind': '课件'}, files={'file': (name, data)})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()['file']['id']

    async def settle(self):
        if self.api.auto.worker:
            await self.api.auto.worker

    async def test_upload_starts_conversion_automatically(self):
        ident = await self.upload()
        await self.settle()
        self.assertEqual(self.started, [ident])

    async def test_busy_defers_until_idle(self):
        busy = [True]
        self.api.auto.busy, self.api.auto.interval = lambda: busy[0], 0.01
        ident = await self.upload()
        await asyncio.sleep(0.05)
        self.assertEqual(self.started, [])
        busy[0] = False
        await self.settle()
        self.assertEqual(self.started, [ident])

    async def test_toggle_and_env_kill_switch(self):
        r = await self.client.post('/api/course-files/auto-settings', json={'auto_convert_new_materials': False})
        self.assertFalse(r.json()['enabled'])
        await self.upload('b.pdf', PDF + b'b'); await self.settle()
        self.assertEqual(self.started, [])
        await self.client.post('/api/course-files/auto-settings', json={'auto_convert_new_materials': True})
        with patch.dict('os.environ', {'SONALORE_AUTO_CONVERT': '0'}):
            self.assertFalse((await self.client.get('/api/course-files/auto-settings')).json()['enabled'])
            await self.upload('c.pdf', PDF + b'c'); await self.settle()
        self.assertEqual(self.started, [])
        bad = await self.client.post('/api/course-files/auto-settings', json={'auto_convert_new_materials': 'x'})
        self.assertEqual(bad.status_code, 400)

    async def test_remote_provider_and_non_pdf_are_not_auto_started(self):
        with patch.object(CoursewareAuto, 'local_provider', lambda self: False):
            await self.upload(); await self.settle()
        await self.upload('n.txt', b'hello'); await self.settle()
        self.assertEqual(self.started, [])

    async def test_scan_queues_unconverted_pdfs_once(self):
        ident = await self.upload(); await self.settle()
        self.started.clear()
        await self.api.auto.scan(); await self.settle()
        self.assertEqual(self.started, [])  # already attempted this run
        self.api.auto.seen.clear()
        await self.api.auto.scan(); await self.settle()
        self.assertEqual(self.started, [ident])

    async def test_scan_leaves_older_unconverted_pdfs_alone(self):
        ident = await self.upload(); await self.settle()
        self.started.clear(); self.api.auto.seen.clear()
        listing = self.api.store.list
        aged = lambda days: (lambda category: [dict(item, created_at=ago(days)) for item in listing(category)])
        with patch.object(self.api.store, 'list', aged(30)):
            await self.api.auto.scan(); await self.settle()
        self.assertEqual(self.started, [])  # a textbook added weeks ago stays unconverted
        with patch.object(self.api.store, 'list', aged(1)):
            await self.api.auto.scan(); await self.settle()
        self.assertEqual(self.started, [ident])


class SuggestionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.item = {'id': 'm1', 'name': '第三章.pdf', 'conversion': {'status': 'completed', 'updated_at': ago(0)}}
        other = {'id': 'm0', 'name': '旧.pdf', 'conversion': {'status': 'none'}}
        self.store = SimpleNamespace(get=lambda c, i: (self.item, root), list=lambda c: [self.item, other])

    def lessons(self, records):
        return suggest_lessons(self.store, Records(records), '课程', 'm1')['lessons']

    def test_filters_by_age_usage_and_status(self):
        rows = self.lessons([
            record('new', 1),
            record('old', 20),
            record('used', 2, ai_note_summary={'summary': 'x', 'material_version': {'course_files': {'m1': 'h'}}}),
            record('pinned_same', 2, review_material_ids=['m1']),
            record('active', 1, status='active'),
            record('other', 1, category='别的'),
            record('busy', 1, summary_job={'status': 'running'}),
        ])
        self.assertEqual([r['id'] for r in rows], ['new'])
        self.assertEqual(rows[0]['proposed_material_ids'], ['m1'])

    def test_manual_pin_is_extended_not_replaced(self):
        rows = self.lessons([record('p', 1, review_material_ids=['m0', 'gone'], review_material_selection={'source': 'manual'})])
        self.assertTrue(rows[0]['pinned'])
        self.assertEqual(rows[0]['proposed_material_ids'], ['m0', 'm1'])

    def test_previously_used_materials_are_kept(self):
        rows = self.lessons([record('u', 1, ai_note_summary={'summary': 's', 'material_version': {'course_files': {'m0': 'h'}}})])
        self.assertEqual(rows[0]['proposed_material_ids'], ['m0', 'm1'])

    def test_empty_unless_recently_completed(self):
        self.item['conversion'] = {'status': 'running', 'updated_at': ago(0)}
        self.assertEqual(self.lessons([record('a', 1)]), [])
        self.item['conversion'] = {'status': 'completed', 'updated_at': ago(30)}
        self.assertEqual(self.lessons([record('a', 1)]), [])


if __name__ == '__main__':
    unittest.main()
