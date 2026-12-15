from tests import isolation  # noqa: F401

import os
import asyncio
import hashlib
import io
import json
import subprocess
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException
from PIL import Image

import app
from sonalore_app import restore
from sonalore_app.library_backup import BackupManager, BackupSource, backup_router, backup_sources, build_backup
from sonalore_app.storage import RecordingRecord


class BackupContentsTests(unittest.TestCase):
    def test_all_data_secrets_empty_folders_and_hashes_without_runtime_weights(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            library = root / '资料库'
            note = library / '物理光学/AI生成笔记/复习.pdf'
            note.parent.mkdir(parents=True)
            note.write_bytes(b'%PDF-test')
            (library / '物理光学/上课录音/空课次').mkdir(parents=True)
            private = root / 'private'
            private.mkdir()
            secret = private / 'ai-provider-secrets.json'
            secret.write_text('{"api_key":"synthetic-key"}')
            (private / 'runtimes').mkdir()
            (private / 'runtimes/large-model').write_bytes(b'do not export')
            settings_path = root / 'app-settings.json'
            settings_path.write_text('{"storage_root":"synthetic"}')
            (root / '.env').write_text('AI_API_KEY=synthetic-env-key')
            outside = root / 'external.m4a'
            outside.write_bytes(b'recording')
            legacy = root / 'legacy'
            legacy.mkdir()
            (legacy / 'obsolete.wav').write_bytes(b'old task')
            settings = SimpleNamespace(storage_root=library, known_roots=[str(root)], categories=['物理光学'])
            recordings = SimpleNamespace(list_records=lambda: [SimpleNamespace(directory=outside)])
            notes = SimpleNamespace(notes=lambda: [{'path': str(note)}])
            with patch('sonalore_app.library_backup.PRIVATE_ROOT', private), \
                 patch('sonalore_app.library_backup.ROOT', root), \
                 patch('sonalore_app.library_backup.SETTINGS_PATH', settings_path), \
                 patch('sonalore_app.library_backup.LEGACY_RECORDINGS_DIR', legacy), \
                 patch('sonalore_app.inference_providers.inference_settings.read', return_value={}):
                sources = backup_sources(settings, recordings, notes)
            destination = root / 'backup.zip'
            result = build_backup(sources, destination, lambda **kw: None)
            with zipfile.ZipFile(destination) as archive:
                self.assertIsNone(archive.testzip())
                names = archive.namelist()
                self.assertIn('资料库/物理光学/上课录音/空课次/', names)
                self.assertEqual(archive.read('配置/private/ai-provider-secrets.json'), secret.read_bytes())
                self.assertIn(b'synthetic-env-key', archive.read('配置/.env'))
                self.assertFalse(any('large-model' in name for name in names))
                self.assertFalse(any('obsolete.wav' in name for name in names))
                self.assertEqual(sum(name.endswith('复习.pdf') for name in names), 1)
                manifest = json.loads(archive.read('备份清单.json'))
                self.assertTrue(manifest['contains_secrets'])
                self.assertEqual(result['file_count'], len(manifest['files']))
                for item in manifest['files']:
                    self.assertEqual(item['sha256'], hashlib.sha256(archive.read(item['path'])).hexdigest())
            if os.name == 'posix':  # Windows has no POSIX permission bits
                self.assertEqual(destination.stat().st_mode & 0o777, 0o600)

    def test_changed_source_never_produces_a_successful_zip(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / '资料'
            source.mkdir()
            item = source / 'notes.txt'
            item.write_bytes(b'original')
            def update(**values):
                if values.get('status') == 'verifying':
                    item.write_bytes(b'changed after packing')
            destination = root / 'backup.zip'
            with self.assertRaisesRegex(ValueError, '发生变化'):
                build_backup([BackupSource(source, '资料库')], destination, update)
            self.assertFalse(destination.exists())
            self.assertFalse(destination.with_suffix('.partial').exists())

    def test_links_are_reported_before_packing_without_following_them(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / '资料'
            source.mkdir()
            try:
                (source / 'outside').symlink_to(root / 'missing-target')
                (source / 'loop').symlink_to(source, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, 'winerror', None) == 1314:
                    self.skipTest('Windows 未授予创建符号链接的权限')
                raise
            destination = root / 'backup.zip'
            with self.assertRaisesRegex(ValueError, '符号链接') as caught:
                build_backup([BackupSource(source, '资料库')], destination, lambda **kw: self.fail('开始打包'))
            self.assertIn('资料库/outside', str(caught.exception))
            self.assertIn('资料库/loop', str(caught.exception))
            self.assertFalse(destination.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows 目录联接')
    def test_windows_junction_is_rejected_before_descending(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / '资料库'
            source.mkdir()
            junction = source / '联接'
            subprocess.run(['cmd.exe', '/c', 'mklink', '/J', str(junction), str(root)],
                           check=True, capture_output=True)
            try:
                with self.assertRaisesRegex(ValueError, '资料库/联接'):
                    build_backup([BackupSource(source, '资料库')], root / 'backup.zip', lambda **kw: None)
            finally:
                junction.rmdir()

    def test_portable_names_checked_before_packing_on_every_platform(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / 'file.pdf'
            source.write_bytes(b'course')
            invalid = ['第一讲:光学.pdf', 'CON.txt', '目录./文件', '讲义.PDF']
            names = ['讲义.pdf', *invalid]
            sources = [BackupSource(source, '资料库/' + name) for name in names]
            with self.assertRaises(ValueError) as caught:
                build_backup(sources, root / 'backup.zip', lambda **kw: self.fail('开始打包'))
            for name in invalid:
                self.assertIn(name, str(caught.exception))

    def test_limits_include_manifest_and_only_rebased_json_is_size_limited(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / 'library'
            source.mkdir()
            (source / 'dataset.json').write_bytes(b'[1, 2]')
            sources = [BackupSource(source, '资料库')]
            destination = root / 'backup.zip'
            with patch.object(restore, 'MAX_ENTRIES', 3), self.assertRaisesRegex(ValueError, '数量超'):
                build_backup(sources, destination, lambda **kw: self.fail('开始打包'))
            with patch.object(restore, 'MAX_DOCUMENT', 4):
                build_backup(sources, destination, lambda **kw: None)
                (source / 'session.json').write_bytes(b'{"id":1}')
                with self.assertRaisesRegex(ValueError, 'session.json'):
                    build_backup(sources, destination, lambda **kw: None)
                self.assertEqual(restore.inspect_zip(destination)['files'], 1)

    def test_restore_validation_failure_preserves_previous_zip(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / '第一讲.pdf'
            source.write_bytes(b'original')
            sources = [BackupSource(source, '资料库/第一讲.pdf')]
            destination = root / 'backup.zip'
            build_backup(sources, destination, lambda **kw: None)
            source.write_bytes(b'new')
            with patch.object(restore, 'MAX_MANIFEST', 1), self.assertRaisesRegex(ValueError, '清单过大'):
                build_backup(sources, destination, lambda **kw: None)
            self.assertFalse(destination.with_suffix('.partial').exists())
            self.assertEqual(restore.inspect_zip(destination)['bytes'], len(b'original'))


class BackupAPITests(unittest.IsolatedAsyncioTestCase):
    async def test_downloaded_zip_restores_legacy_note_and_its_figure(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            library = root / 'library'
            relative = Path('物理光学/上课录音/2026-09-23 10-00-00')
            folder = library / relative
            folder.mkdir(parents=True)
            record = RecordingRecord(folder, {'id': 'backup-history', 'title': '课堂', 'category': '物理光学',
                                              'status': 'completed'})
            task_id = 'a' * 24
            asset = 'fig-' + 'b' * 16 + '.png'
            asset_path = Path('.review-notes') / task_id / 'assets' / asset
            png = io.BytesIO()
            Image.new('RGB', (4, 4), 'navy').save(png, format='PNG')
            figure = png.getvalue()
            (folder / asset_path).parent.mkdir(parents=True)
            (folder / asset_path).write_bytes(figure)
            old = {'summary': f'# 旧版图示\n\n![配图]({asset})', 'review_package': f'.review-notes/{task_id}',
                   'source_map': {'1': {'start': 12}}}
            record.update_note_summary('新版笔记')
            # A ZIP created today must preserve snapshots written before the ID change.
            ident = hashlib.sha256(old['summary'].encode()).hexdigest()
            history = folder / '.note-history' / f'{ident}.json'
            history.parent.mkdir()
            history.write_text(json.dumps(old, ensure_ascii=False))
            manager = BackupManager()
            service = FastAPI()
            service.include_router(backup_router(manager, lambda: [BackupSource(library, '资料库')], lambda: None))
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    response = await client.post('/api/library/backup', headers={'X-SonaLore-Client': 'library-backup'})
                    self.assertEqual(response.status_code, 202)
                    await manager.task
                    self.assertEqual(manager.public()['status'], 'completed')
                    download = await client.get(manager.public()['download_url'])
                    self.assertEqual(download.status_code, 200)
                extracted = root / 'extracted'
                extracted.mkdir()
                with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
                    archive.extractall(extracted)
                restored_folder = extracted / '资料库' / relative
                self.assertEqual((restored_folder / asset_path).read_bytes(), figure)
                with patch.object(app.recording_store, 'find', side_effect=lambda _: RecordingRecord.load(restored_folder)):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='http://test') as client:
                        url = f'/api/recordings/{record.id}'
                        listed = await client.get(url + '/versions')
                        self.assertEqual([row['id'] for row in listed.json()['versions']], [ident])
                        detail = await client.get(url + f'/versions/{ident}')
                        self.assertEqual(detail.json()['version'], old)
                        result = await client.post(url + f'/versions/{ident}/restore',
                                                   json={'expected_summary': '新版笔记',
                                                         'expected_version_id': detail.json()['current_version_id']})
                        self.assertEqual(result.status_code, 200, result.text)
                        self.assertEqual(result.json()['summary']['source_map'], old['source_map'])
                        self.assertEqual((restored_folder / record.ai_summary_path.name).read_text(), old['summary'] + '\n')
                        image = await client.get(url + f'/note-assets/{task_id}/{asset}')
                        self.assertEqual(image.status_code, 200)
                        self.assertEqual(image.content, figure)
                        with Image.open(io.BytesIO(image.content)) as decoded:
                            self.assertEqual(decoded.getpixel((0, 0)), (0, 0, 128))
                self.assertEqual(record.ai_summary_path.read_text(), '新版笔记\n')
            finally:
                await manager.close()

    async def test_progress_download_busy_failure_cleanup_and_guard(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            (root / 'data.txt').write_text('saved content')
            manager = BackupManager()
            service = FastAPI()
            def idle():
                if manager.busy:
                    raise HTTPException(409, 'busy')
            service.include_router(backup_router(manager, lambda: [BackupSource(root / 'data.txt', '资料库/data.txt')], idle))
            entered, release = threading.Event(), threading.Event()
            original = build_backup
            def blocked(*args, **kwargs):
                entered.set()
                release.wait(5)
                return original(*args, **kwargs)
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    self.assertEqual((await client.post('/api/library/backup')).status_code, 403)
                    with patch('sonalore_app.library_backup.build_backup', side_effect=blocked):
                        started = await client.post('/api/library/backup', headers={'X-SonaLore-Client':'library-backup'})
                        self.assertEqual(started.status_code, 202)
                        ident = started.json()['backup']['id']
                        self.assertNotIn('path', started.json()['backup'])
                        await asyncio.to_thread(entered.wait, 5)
                        self.assertTrue(manager.busy)
                        self.assertEqual((await client.get(f'/api/library/backup/{ident}/download')).status_code, 409)
                        self.assertEqual((await client.post('/api/library/backup', headers={'X-SonaLore-Client':'library-backup'})).status_code, 409)
                        release.set()
                        await manager.task
                    done = (await client.get('/api/library/backup')).json()['backup']
                    self.assertEqual(done['status'], 'completed')
                    self.assertEqual(done['percent'], 100)
                    download = await client.get(done['download_url'])
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(download.headers['cache-control'], 'no-store')
                    self.assertEqual(manager.downloads, 0)
                    self.assertEqual(manager.public()['status'], 'released')
                    self.assertFalse(Path(manager.job['path']).exists())
                    self.assertEqual((await client.get(done['download_url'])).status_code, 404)
                    old_directory = manager.directory
                    with patch('sonalore_app.library_backup.build_backup', side_effect=OSError('disk failed')):
                        await client.post('/api/library/backup', headers={'X-SonaLore-Client':'library-backup'})
                        await manager.task
                    self.assertFalse(old_directory.exists())
                    self.assertEqual(manager.public()['status'], 'failed')
                    self.assertFalse(manager.busy)
                    self.assertEqual((await client.get(f'/api/library/backup/{ident}')).status_code, 404)
            finally:
                release.set()
                await manager.close()
            self.assertFalse(manager.directory.exists())

    async def test_real_service_rejects_mutations_and_live_clients_during_backup(self):
        with patch.object(app.backup_manager, 'busy', True):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='http://test') as client:
                response = await client.put('/api/notes/settings', json={'prompt_template':'do not save'})
                self.assertEqual(response.status_code, 409)
                self.assertEqual((await client.get('/api/library/backup')).status_code, 200)
            with self.assertRaises(HTTPException):
                app.require_backup_idle()
        with patch.object(app.model_manager, 'connected_clients', 1):
            with self.assertRaises(HTTPException):
                app.require_backup_idle()
        with patch.object(app, 'service_mutations', 2):
            with self.assertRaises(HTTPException):
                app.require_backup_idle()
