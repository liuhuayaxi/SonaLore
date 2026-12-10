from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

import httpx
from fastapi import FastAPI

from sonalore_app.local_reader import local_reader_router


class LocalReaderTests(IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        valid = {'id': 'saved-note', 'title': '平凹腔', 'category': '激光原理',
                 'status': 'completed', 'has_note': True, 'chapters': ['谐振腔'],
                 'started_at': '2026-12-02T08:00:00+08:00', 'updated_at': 'v1'}
        invalid = {**valid, 'id': 'unfinished-note', 'status': 'active'}
        self.metadata_file = root / 'session.json'
        self.metadata_file.write_text('{}')
        self.note = {
            'summary': r'# 腰斑 $\lambda$ 与曲率 [S1](#source-1)',
            'source_map': {'1': {'start': 12, 'end': 16, 'segment_ids': ['one']}},
            'private_token': 'never-return-this',
        }
        record = SimpleNamespace(directory=root, metadata={**valid, 'ai_note_summary': self.note},
                                 segments=[{'id': 'one', 'raw': '课堂原文样例'}])
        self.store = SimpleNamespace(
            iter_list_items=lambda: iter([invalid, valid]),
            paths={'saved-note': root},
            find=lambda ident: record if ident == 'saved-note' else None,
        )
        app = FastAPI()
        router, self.sidecar = local_reader_router(
            self.store, Path(__file__).resolve().parents[1] / 'sharingnotes_local', root,
            SimpleNamespace(folder=lambda course: root, list=lambda course: []),
            SimpleNamespace(categories=['激光原理'], storage_root=root),
        )
        app.include_router(router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost')
        self.addAsyncCleanup(self.client.aclose)
        self.addAsyncCleanup(self.sidecar.close)

    async def test_catalog_and_note_use_site_contract_and_keep_private_metadata_out(self):
        section = '/sharingnotes/data/'
        response = await self.client.get(section + 'catalog.json')
        self.assertEqual(response.status_code, 200)
        catalog = response.json()
        self.assertEqual(catalog['courses'], ['激光原理'])
        self.assertEqual(len(catalog['notes']), 1)
        entry = catalog['notes'][0]
        self.assertNotIn('markdown', entry)
        self.assertEqual((await self.client.get(section + 'catalog.json', headers={
            'If-None-Match': response.headers['ETag'],
        })).status_code, 304)
        response = await self.client.get(section + entry['file'])
        self.assertEqual(response.status_code, 200)
        note = response.json()
        self.assertEqual(note['markdown'], self.note['summary'])
        self.assertEqual(note['version'], entry['version'])
        self.assertEqual(note['sources'][0]['start'], 12)
        self.assertIn('cipher', note['sources'][0])
        self.assertNotIn('never-return-this', response.text)

    async def test_same_second_edit_updates_catalog_version(self):
        path = '/sharingnotes/data/catalog.json'
        first = (await self.client.get(path)).json()['notes'][0]
        self.note['summary'] += '\n\n修订后的正文'
        self.metadata_file.write_text('{"updated":true}')
        second = (await self.client.get(path)).json()['notes'][0]
        self.assertNotEqual(first['version'], second['version'])
        response = await self.client.get('/sharingnotes/data/' + second['file'])
        self.assertIn('修订后的正文', response.json()['markdown'])

    async def test_page_links_report_enabled_like_the_published_site(self):
        response = await self.client.get('/sharingnotes/data/page-links.json')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'enabled': True, 'notes': {}})

    async def test_shell_only_serves_local_reader_assets(self):
        response = await self.client.get('/sharingnotes/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('liquid.js', response.text)
        self.assertNotIn('login-dialog', response.text)
        self.assertNotIn('/admin/', response.text)
        for path in ('login', 'admin/', 'auth/login'):
            self.assertEqual((await self.client.get('/sharingnotes/' + path)).status_code, 404)
        self.assertEqual((await self.client.get('/sharingnotes/data/catalog.json', headers={'Host': 'untrusted.test'})).status_code, 403)
        self.assertEqual((await self.client.get('/sharingnotes/data/catalog.json', headers={'Sec-Fetch-Site': 'cross-site'})).status_code, 403)
        self.assertEqual((await self.client.put('/sharingnotes/api/credentials', headers={'Origin': 'http://untrusted.test'})).status_code, 403)
