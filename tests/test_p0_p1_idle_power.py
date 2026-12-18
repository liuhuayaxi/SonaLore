"""Regression tests for P0/P1 fixes and thorough idle power reduction."""
from tests import isolation  # noqa: F401

import copy
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sonalore_app import fast_note, note_prompts
from sonalore_app.drive_backup import DriveBackup, IDLE_BACKUP_WAKE_SECONDS
from sonalore_app.paths import _rewrite_paths
from sonalore_app.service_control import LOG_LIMIT
from sonalore_app.storage import RecordingRecord
from tests.test_drive_backup import FakeDrive


class PromptFingerprintTests(unittest.TestCase):
    def test_fingerprint_includes_provider_prompt_directories(self):
        with tempfile.TemporaryDirectory() as raw:
            provider_dir = Path(raw) / 'demo_provider' / 'prompts'
            provider_dir.mkdir(parents=True)
            sample = provider_dir / 'demo.md'
            sample.write_text('---\ncategories: 演示\n---\n版本一\n', encoding='utf-8')
            with patch.object(note_prompts, '_course_prompt_dirs', return_value=[provider_dir]):
                first = note_prompts.fingerprint()
                sample.write_text('---\ncategories: 演示\n---\n版本二\n', encoding='utf-8')
                second = note_prompts.fingerprint()
            self.assertNotEqual(first, second)


class FastNoteSafetyAndHeaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_fast_note_preserves_manual_transcripts_and_omits_hardcoded_course_header(self):
        with tempfile.TemporaryDirectory() as raw:
            record = RecordingRecord(Path(raw), {
                'id': 'safe-note', 'title': '光探测器课堂', 'category': '光电子学',
                'status': 'completed', 'started_at': '2026-11-02T09:50:00+08:00',
                'review_material_ids': ['slides'],
            })
            record.segments = [{'id': 1, 'start': 0, 'end': 20, 'raw': '原始语音', 'corrected': '旧版修正'}]
            record.save_all()
            # Simulate user manually editing exported transcript files.
            manual_corrected = '用户手工精校后的文本，绝对不能被写笔记覆盖。'
            manual_raw = '用户保留的原始转写文件。'
            record.corrected_transcript_path.write_text(manual_corrected, encoding='utf-8')
            record.raw_transcript_path.write_text(manual_raw, encoding='utf-8')

            package = {
                'category': '光电子学', 'lesson_date': '2026-11-02T09:50:00+08:00',
                'sources': [{'source_id': 'slides', 'name': '第六章 光探测器.pdf', 'sha256': 'original',
                             'pages': [{'page': 1, 'text': '第六章 光探测器'}]}],
                'relevant_pages': [{'source_id': 'slides', 'page': 1, 'score': 10}],
                'material_selection': {'files': [{'source_id': 'slides', 'chosen': True, 'mode': 'manual'}]},
            }

            def collect(_record, folder, _selection):
                (folder / 'materials.json').write_text(json.dumps(package), encoding='utf-8')
                return copy.deepcopy(package)

            with (
                patch('sonalore_app.course_files.CourseFiles.list', return_value=[
                    {'id': 'slides', 'name': '课件.pdf', 'sha256': 'original'}]),
                patch('sonalore_app.batch_ai._yuketang_questions', AsyncMock(return_value=[])),
                patch.object(fast_note, 'collect', Mock(side_effect=collect)),
                patch.object(fast_note.review_scope, 'prepare', AsyncMock(return_value={'enabled': False})),
                patch.object(fast_note, 'request_ai_text', AsyncMock(return_value='## 光吸收与探测\n\n核心机制说明。')),
                patch('sonalore_app.chapters._course_originals', side_effect=AssertionError('must reuse lesson package')),
            ):
                note = await fast_note.generate_fast(record, {})

            self.assertEqual(record.corrected_transcript_path.read_text(encoding='utf-8'), manual_corrected)
            self.assertEqual(record.raw_transcript_path.read_text(encoding='utf-8'), manual_raw)
            self.assertTrue(note['summary'].startswith('## 光吸收与探测'))
            self.assertNotIn('课程：光电子学　课次：', note['summary'])


class IdlePowerDriveBackupTests(unittest.IsolatedAsyncioTestCase):
    async def test_automatic_run_skips_remote_metadata_for_recently_verified_files(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            library = root / 'library'
            library.mkdir()
            (library / '讲义.pdf').write_bytes(b'%PDF-1.4 demo')
            settings = SimpleNamespace(storage_root=library)
            records = SimpleNamespace(list_records=lambda: [])
            notes = SimpleNamespace(notes=lambda: [])
            fake = FakeDrive()
            manager = DriveBackup(settings, records, notes, directory=root / 'private',
                                  transport=httpx.MockTransport(fake))
            self.addAsyncCleanup(manager.close)
            manager.state.update(
                client={'client_id': 'test.apps.googleusercontent.com', 'client_secret': 'secret'},
                tokens={'access_token': 'acc', 'refresh_token': 'ref', 'expires_at': time.time() + 3600},
                account_id='account1',
                accounts={'account1': {'files': {}, 'folders': {}}},
            )
            manager.state['options']['automatic'] = True
            manager.state['options']['interval_minutes'] = 10
            manager.save()

            # Initial manual run uploads and verifies.
            manager.start(automatic=False)
            await manager.task
            self.assertEqual(manager.public()['job']['uploaded'], 1)

            # Automatic run on unchanged files makes ZERO remote HTTP calls.
            fake.requests.clear()
            manager.start(automatic=True)
            await manager.task
            job = manager.public()['job']
            self.assertEqual((job['status'], job['skipped'], job['uploaded']), ('completed', 1, 0))
            self.assertEqual(fake.requests, [])

            # Cleanly completed automatic backup defers standby wake to >= IDLE_BACKUP_WAKE_SECONDS.
            wake_at = manager.standby_wake_at()
            self.assertIsNotNone(wake_at)
            self.assertGreaterEqual(wake_at - time.time(), IDLE_BACKUP_WAKE_SECONDS - 5)

            # Manual run still performs remote verification.
            fake.requests.clear()
            manager.start(automatic=False)
            await manager.task
            self.assertTrue(any(method == 'GET' and '/files/' in path for method, path in fake.requests))


class LogAndPathsTests(unittest.TestCase):
    def test_log_limit_is_20mb(self):
        self.assertEqual(LOG_LIMIT, 20 * 1024 * 1024)

    def test_rewrite_paths_ignores_missing_files_instead_of_failing(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            broken = root / 'missing.json'
            broken.symlink_to(root / 'does-not-exist.json')
            self.assertTrue(_rewrite_paths(root, '/old/path', '/new/path', set()))


if __name__ == '__main__':
    unittest.main()
