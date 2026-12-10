from tests import isolation  # noqa: F401
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sonalore_app import paths
from sonalore_app.environment import adopt_legacy_environment
from sonalore_app.paths import migrate_legacy_private_root


class PrivateRootMigrationTests(unittest.TestCase):
    def test_new_environment_takes_precedence_over_legacy_aliases(self):
        env = {'QWEN_ASR_PRIVATE_DIR': '/old', 'SONALORE_PRIVATE_DIR': '/new',
               'QWEN_ASR_MODEL_PATH': '/model', 'QWENASR_URL': 'http://localhost:8765'}
        adopt_legacy_environment(env)
        self.assertEqual(env['SONALORE_PRIVATE_DIR'], '/new')
        self.assertEqual(env['SONALORE_MODEL_PATH'], '/model')
        self.assertEqual(env['SONALORE_URL'], 'http://localhost:8765')

    def test_moves_once_without_overwriting_and_sets_junk_aside(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy, target = Path(tmp, 'legacy'), Path(tmp, 'local-data')
            (legacy / 'yuketang').mkdir(parents=True)
            (legacy / 'yuketang' / 'bank.json').write_text('{}')
            (legacy / 'ai-settings.json').write_text('old')
            (legacy / 'jobs.json').write_text(json.dumps({'path': f'{legacy}/uploads/a.wav'}))
            (legacy / 'diagnostics').mkdir()
            target.mkdir()
            (target / 'ai-settings.json').write_text('new')
            moved = migrate_legacy_private_root(legacy, target)
            self.assertEqual(moved, ['jobs.json', 'yuketang'])
            self.assertTrue(json.loads((target / 'jobs.json').read_text())['path'].startswith(str(target)))
            self.assertEqual((target / 'ai-settings.json').read_text(), 'new')
            self.assertTrue((target / '.legacy-junk' / 'diagnostics').is_dir())
            self.assertTrue((legacy / 'ai-settings.json').exists(), 'conflicting entries stay for review')
            (legacy / 'ai-settings.json').unlink()
            self.assertEqual(migrate_legacy_private_root(legacy, target), [])
            self.assertFalse(legacy.exists())

    def test_restart_rewrites_paths_even_after_every_file_was_moved(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy, target = Path(tmp, 'legacy'), Path(tmp, 'local-data')
            source = legacy / 'uploads' / 'lecture.aac'
            source.parent.mkdir(parents=True)
            source.write_bytes(b'recoverable audio')
            (source.parent / 'jobs.json').write_text(json.dumps([
                {'status': 'interrupted', 'source_path': str(source)}]))
            with patch.object(paths, '_rewrite_paths', side_effect=OSError('process interrupted')):
                with self.assertRaisesRegex(OSError, 'process interrupted'):
                    migrate_legacy_private_root(legacy, target)
            self.assertFalse(source.exists())
            legacy.rmdir()
            journal = target / paths._MIGRATION
            self.assertEqual(json.loads(journal.read_text())['phase'], 'rewriting')
            self.assertEqual(migrate_legacy_private_root(legacy, target), [])
            job = json.loads((target / 'uploads/jobs.json').read_text())[0]
            self.assertEqual(Path(job['source_path']).read_bytes(), b'recoverable audio')
            self.assertEqual(json.loads(journal.read_text())['phase'], 'complete')

    def test_unreadable_task_source_leaves_migration_retryable(self):
        with tempfile.TemporaryDirectory() as tmp:
            legacy, target = Path(tmp, 'legacy'), Path(tmp, 'local-data')
            folder = target / 'uploads'
            folder.mkdir(parents=True)
            (folder / 'jobs.json').write_text(json.dumps([
                {'status': 'interrupted', 'source_path': str(legacy / 'uploads/lecture.aac')},
                {'status': 'completed', 'source_path': str(legacy / 'uploads/already-cleaned.aac')},
            ]))
            # Simulates a migration from a release that did not write a journal.
            with self.assertLogs('root', level='WARNING'):
                migrate_legacy_private_root(legacy, target)
            journal = target / paths._MIGRATION
            self.assertEqual(json.loads(journal.read_text())['phase'], 'rewriting')
            (folder / 'lecture.aac').write_bytes(b'available again')
            migrate_legacy_private_root(legacy, target)
            self.assertEqual(json.loads(journal.read_text())['phase'], 'complete')


if __name__ == '__main__':
    unittest.main()
