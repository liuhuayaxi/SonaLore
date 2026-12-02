"""The Markdown note is the only output: no per-note PDF export or page review."""
from tests import isolation  # noqa: F401

import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.routing import APIRoute

import app
from sonalore_app import fast_note, smartclass_service as service
from sonalore_app.ai_preferences import AIPreferences
from sonalore_app.ai_secrets import AISecretStore
from sonalore_app.note_legacy import LEGACY_NOTE_PDF_FIELDS, normalize_legacy_note_pdf
from sonalore_app.storage import RecordingRecord


class FastMarkdownNoteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.record = RecordingRecord(self.root / 'rec-fast', {'id': 'fast-1', 'title': '通信原理', 'category': '通信原理 C', 'status': 'completed'})
        self.record.upsert_segment({'id': 1, 'start': 0, 'end': 10, 'raw': '采样频率公式。'})
        self.writer = AsyncMock(return_value='## 采样定理\n\n$$f_s \\ge 2f_m$$')
        self.package = {'category': '通信原理 C', 'lesson_date': '2026-11-26', 'sources': [], 'relevant_pages': [], 'material_selection': {}}
        self.prepare = AsyncMock(return_value={'enabled': True, 'items': [{'level': 'familiarity', 'text': '了解'}]})
        for context in (
            patch('sonalore_app.course_files.CourseFiles.list', return_value=[]),
            patch('sonalore_app.batch_ai._yuketang_questions', AsyncMock(return_value=[])),
            patch.object(fast_note, 'collect', side_effect=lambda r, f, s: ((f / 'materials.json').write_text(json.dumps(self.package)), self.package)[1]),
            patch.object(fast_note.review_scope, 'prepare', self.prepare),
            patch.object(fast_note, 'request_ai_text', self.writer),
        ):
            context.start()
            self.addCleanup(context.stop)

    async def test_note_is_saved_without_pdf_or_review_markers(self):
        note = await fast_note.generate_fast(self.record, {})
        saved = json.loads(self.record.meta_path.read_text())
        self.assertEqual(saved['ai_note_summary'], note)
        self.assertFalse(LEGACY_NOTE_PDF_FIELDS & set(note))
        self.assertIn('采样定理', note['summary'])
        package = self.record.directory / note['review_package']
        self.assertTrue((package / 'note.md').is_file() and (package / 'images.json').is_file())
        self.assertFalse((package / 'pdf').exists() or (package / 'review-disabled.json').exists())
        task = json.loads((package / 'task.json').read_text())
        self.assertEqual((task['stage'], task['status']), ('完成（暂缺配图）', 'completed'))
        self.assertNotIn('pdf', task['timings'])
        self.assertEqual(self.record.ai_summary_path.read_text().strip(), note['summary'].strip())

    async def test_edited_body_keeps_a_proposal_without_pdf_fields(self):
        await fast_note.generate_fast(self.record, {})
        self.record.update_note_summary('# 人工修改的笔记')
        with self.assertRaises(fast_note.ProposalKept):
            await fast_note.generate_fast(self.record, {'_note_generation_id': 'second-round'})
        proposal = self.record.metadata['ai_note_proposal']
        self.assertEqual(set(proposal), {'task_id'})
        candidate = json.loads((self.record.directory / '.review-notes' / proposal['task_id'] / 'proposed-note.json').read_text())
        self.assertFalse(LEGACY_NOTE_PDF_FIELDS & set(candidate))
        self.assertEqual(self.record.metadata['ai_note_summary']['summary'], '# 人工修改的笔记')

    async def test_strict_scope_formula_gating_is_disabled_by_default_and_opt_in(self):
        prefs = AIPreferences(self.root / 's.json')
        secrets = AISecretStore(self.root / 'k.json')
        prefs.save({'function_providers': {'summary': {'transport': 'api', 'api_mode': 'chat_completions', 'base_url': 'https://gateway.invalid/v1', 'model': 'gemini-4-hydrogen-medium'}}}, secrets)
        self.assertFalse(prefs.task_config({'note_strict_scope_enabled': True})['note_strict_scope_enabled'])
        prefs.save({'function_providers': {}, 'note_strict_scope_enabled': True}, secrets)
        self.assertTrue(prefs.task_config()['note_strict_scope_enabled'])
        with self.assertRaises(ValueError):
            prefs.save({'function_providers': {}, 'note_strict_scope_enabled': 'yes'}, secrets)
        await fast_note.generate_fast(self.record, {})
        self.prepare.assert_not_awaited()
        self.assertIn('默认补全并写全', self.writer.await_args.kwargs['instructions'])
        await fast_note.generate_fast(self.record, {'_note_generation_id': 'strict-round', 'note_strict_scope_enabled': True})
        self.prepare.assert_awaited_once()


class RemovedPdfSurfaceTests(unittest.TestCase):
    def test_pdf_review_route_is_gone_and_markdown_download_remains(self):
        routes = {(route.path, method) for route in app.app.routes if isinstance(route, APIRoute) for method in route.methods}
        self.assertNotIn(('/api/recordings/{session_id}/review-pdf', 'POST'), routes)
        self.assertIn(('/api/recordings/{session_id}/download/{kind}', 'GET'), routes)
        self.assertIn(('/api/recordings/{session_id}/note-proposal/adopt', 'POST'), routes)
        self.assertFalse(hasattr(app, 'upgrade_library_note_pdf'))

    def test_summary_task_has_no_review_switches_or_findings(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(root, ignore_errors=True))
        record = SimpleNamespace(id='r1', directory=root, meta_path=root / 'session.json', segments=[],
            metadata={'title': 't', 'category': 'c', 'summary_job': {'status': 'running'},
                      'ai_note_summary_draft': {'phase': '编写笔记'}})
        store = SimpleNamespace(list_records=lambda: [record])
        saved = {'note_review_enabled': True, 'note_ai_latex_enabled': True}
        with patch.object(app, 'recording_store', store), patch.object(app.ai_preferences, 'read', return_value=saved):
            task = next(t for t in app._build_compact_ai_tasks() if t['type'] == 'summary')
        self.assertFalse({key for key in task if key.startswith(('note_review', 'note_ai_latex', 'review_'))})

    def test_saved_record_shape_has_no_pdf_fields(self):
        with tempfile.TemporaryDirectory() as raw:
            record = RecordingRecord(Path(raw), {'id': 'shape', 'status': 'completed',
                'ai_note_summary': {'summary': '正文', 'abstract': '摘要', 'pdf_ready': True, 'review_warning': '旧提示'}})
            record.save_metadata()
            loaded = RecordingRecord.load(record.directory)
            item = loaded.list_item()
            self.assertEqual(item['ai_note_summary'], {'abstract': '摘要'})
            self.assertEqual(item['downloads']['ai_summary'], '/api/recordings/shape/download/ai-summary')
            self.assertFalse(LEGACY_NOTE_PDF_FIELDS & set(loaded.public()['ai_note_summary']))

    def test_manual_edit_drops_stale_pdf_markers_and_keeps_the_figure_package(self):
        with tempfile.TemporaryDirectory() as raw:
            record = RecordingRecord(Path(raw), {'id': 'edit', 'status': 'completed', 'ideashell_sync': {'note_id': 'n1', 'status': 'synced'},
                'ai_note_summary': {'summary': '旧正文', 'review_package': '.review-notes/' + 'a' * 24, 'pdf_ready': True, 'pdf_sha256': 'x'}})
            item = record.update_note_summary('新正文')
            self.assertFalse(LEGACY_NOTE_PDF_FIELDS & set(item))
            self.assertEqual(item['review_package'], '.review-notes/' + 'a' * 24)
            self.assertEqual(record.metadata['ideashell_sync']['status'], 'local_changes')


class LegacyNormalizationTests(unittest.TestCase):
    def test_only_a_saved_body_completes_a_job_stopped_at_the_pdf_stage(self):
        metadata = {'summary_job': {'status': 'failed', 'resume_stage': 'pdf', 'error': '导出失败'}}
        self.assertTrue(normalize_legacy_note_pdf(metadata))
        self.assertEqual(metadata['summary_job'], {'status': 'failed', 'resume_stage': '', 'error': '导出失败'})
        metadata = {'summary_job': {'status': 'completed_with_errors', 'resume_stage': 'abstract', 'error': '短摘要失败'},
                    'ai_note_summary': {'summary': '正文'}}
        self.assertFalse(normalize_legacy_note_pdf(metadata))  # the abstract retry path is untouched
        self.assertEqual(metadata['summary_job']['status'], 'completed_with_errors')


class SmartClassPhaseTests(unittest.TestCase):
    def test_import_phases_have_no_note_review_and_weights_sum_to_100(self):
        self.assertEqual(sum(service.PHASE_WEIGHTS.values()), 100)
        self.assertNotIn('review', service.PHASE_WEIGHTS)
        entry = {'id': 'A'}
        service.begin_import_progress(entry, {'ai_correction': True, 'vga_extract': True, 'generate_summary': True})
        self.assertNotIn('review', entry['phases'])
        self.assertEqual(set(entry['phases']), set(service.PHASE_WEIGHTS))
        service.complete_import_progress(entry)
        self.assertEqual(entry['progress'], 100)

    def test_receipt_saved_with_the_old_review_phase_still_updates(self):
        entry = {'id': 'B', 'phases': {'summary': {'label': '课堂笔记', 'percent': 0, 'state': 'pending'},
                                       'review': {'label': '笔记逐页审查', 'percent': 0, 'state': 'pending'}}}
        service.update_import_phase(entry, 'summary', 50, '进行中')
        self.assertEqual(entry['progress'], 50.0)


if __name__ == '__main__':
    unittest.main()
