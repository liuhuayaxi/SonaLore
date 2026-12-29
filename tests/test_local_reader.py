import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from sonalore_app import homework
from sonalore_app.local_reader import LocalLibrary, local_reader_router
from sonalore_app.section_pages import headings
from sonalore_app.sharingnotes_export import export_note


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
            settings := SimpleNamespace(categories=['激光原理'], storage_root=root),
        )
        self.settings = settings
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

    async def test_homework_and_papers_are_the_bytes_that_go_online(self):
        figure = b'\x89PNG\r\n\x1a\nfigure'
        upload = self.settings.storage_root / 'figure.png'
        upload.write_bytes(figure)
        name = hashlib.sha256(figure).hexdigest()
        question = {'course': '激光原理', 'chapter': '第1章', 'number': '1.1', 'statement': '题', 'solution': '解'}
        homework.save(self.settings, [
            {**question, 'id': 'a' * 32, 'publish': True, 'attachments': [{'sha256': name, 'name': '图', 'role': 'solution'}]},
            {**question, 'id': 'b' * 32, 'attachments': []},
            {**question, 'id': 'c' * 32, 'publish': True, 'bank': 'past-papers', 'attachments': []},
        ], {name: (upload, 'png')})
        for bank, ident in (('homework-bank', 'a' * 32), ('past-papers', 'c' * 32)):
            response = await self.client.get(f'/sharingnotes/{bank}/catalog.json')
            self.assertEqual(response.content, homework.published(self.settings, bank)[0])
            self.assertEqual([row['id'] for row in response.json()['questions']], [ident], 'a draft is not shown')
            again = await self.client.get(f'/sharingnotes/{bank}/catalog.json', headers={'If-None-Match': response.headers['ETag']})
            self.assertEqual(again.status_code, 304)
        image = await self.client.get(f'/sharingnotes/homework-bank/figures/{name}.png')
        self.assertEqual((image.content, image.headers['content-type']), (figure, 'image/png'))
        for path in ('homework-bank/question.json', f'past-papers/figures/{name}.png', 'homework-bank/../../session.json'):
            self.assertEqual((await self.client.get('/sharingnotes/' + path)).status_code, 404, path)

    async def test_chapters_and_version_match_the_publisher_for_legacy_metadata(self):
        record = self.store.find('saved-note')
        for labels, separator, expected in [
            (['第6章', '第7章'], ' · ', ['第6章', '第7章']),
            ([f'第{i}章' for i in range(1, 10)], '；', []),
        ]:
            with self.subTest(labels=labels):
                raw = separator.join(labels)
                record.metadata.update(chapter=raw, chapters=labels)
                self.metadata_file.write_text(raw)
                entry = (await self.client.get('/sharingnotes/data/catalog.json')).json()['notes'][0]
                published = export_note({**record.metadata, 'segments': record.segments,
                                         'chapter': '；'.join(expected), 'chapters': expected})
                self.assertEqual(entry, published['catalogEntry'])
                self.assertEqual(record.metadata['chapter'], raw)
                self.assertEqual(record.metadata['chapters'], labels)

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

    def test_unchanged_sections_and_cached_pages_match_publisher_after_edits(self):
        root = self.metadata_file.parent
        old = '# 笔记\n\n## 第一节\n保留\n\n## 第二节\n修订前'
        self.note['summary'] = old.replace('修订前', '修订后')
        digest = 'b' * 64
        material = {'id': 'deck', 'sha256': digest, 'title': '课件'}
        library = LocalLibrary(self.store, None, SimpleNamespace(categories=['激光原理']), root)
        library.courseware.links_dir = root
        library.courseware.local_pages = root / 'pages'
        library.courseware.enabled = lambda: True
        library.courseware._materials = lambda course: ({'one': (material, root / 'deck.pdf')}, {})
        (root / 'saved-note.json').write_text(json.dumps({
            'note_body_sha': 'old', 'mapping_version': 'v1',
            'sections': [{'index': h['index'], 'heading': h['text'], 'content_sha': h['content_sha'],
                          'status': 'verified', 'targets': [{'viewer_sha256': digest, 'page_start': 1,
                                                            'page_end': 1, 'viewer_page_start': 1}]}
                         for h in headings(old)[1:]],
        }))
        folder = root / 'courseware' / 'pages' / digest
        folder.mkdir(parents=True)
        (folder / 'manifest.json').write_text(json.dumps({'version': 2, 'pdf_sha256': digest, 'pages': 1}))
        (folder / '1.webp').touch()
        with patch('sonalore_app.local_reader.PUBLISH_STATE', root):
            self.assertFalse(library.resources()[0]['pdfs'][0]['pageImages'])
            (folder / 't1.webp').touch()
            resources, links = library.resources()
        self.assertTrue(resources['pdfs'][0]['pageImages'])
        self.assertEqual(library.pages[digest], folder)
        entry = library.catalog['notes'][0]
        sections = links['notes'][entry['id']]['sections']
        self.assertEqual([section['heading'] for section in sections], ['第一节'])
        self.assertEqual(resources['noteMaterials'][entry['id']], ['deck'])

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
