"""Provider HTTP boundaries retain retry semantics."""
from tests import isolation  # noqa: F401

import asyncio
import json
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import app
from sonalore_app.agy_materials import MaterialSessionError
from tests.test_live_recovery import live_record, store_for


class WrappedProviderErrorTests(unittest.IsolatedAsyncioTestCase):
    def record(self, path):
        record = live_record(Path(path))
        record.metadata.update(status='completed')
        record.segments = [{'id': 1, 'start': 0, 'end': 1, 'raw': '课堂内容', 'corrected': '课堂内容'}]
        record.save_all()
        return record

    async def test_real_summary_route_keeps_material_transport_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            problem = MaterialSessionError('AGY 资料会话连接中断；既有成果保留',
                                           kind='network_transport', retriable=True)
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'build_note_summary', new=AsyncMock(side_effect=problem)):
                with self.assertRaises(HTTPException) as caught:
                    await app.generate_library_summary(record.id, {'config': {}})
            self.assertEqual(caught.exception.status_code, 502)
            self.assertIs(caught.exception.__cause__, problem)
            self.assertEqual(app._error_kind(caught.exception), 'network_transport')

    async def test_server_owned_job_retries_wrapped_transport_and_clears_current_error(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            attempts = 0
            async def generate(*args):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    try:
                        raise MaterialSessionError('AGY 资料会话连接中断', kind='network_transport', retriable=True)
                    except MaterialSessionError as cause:
                        raise HTTPException(502, str(cause)) from cause
                return {'summary': {'summary': '完成的笔记'}}
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', side_effect=generate), \
                 patch.object(app, '_automatic_retry_delay', return_value=0):
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 2)
            self.assertEqual(attempts, 2)
            saved = json.loads(record.meta_path.read_text())['summary_job']
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['error'], '')

    async def test_wrapped_rejected_credentials_do_not_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            async def generate(*args):
                try:
                    raise MaterialSessionError('登录状态不可用', kind='provider_auth', retriable=False)
                except MaterialSessionError as cause:
                    raise HTTPException(502, str(cause)) from cause
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', new=AsyncMock(side_effect=generate)) as request:
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 2)
            self.assertEqual(request.await_count, 1)
            saved = json.loads(record.meta_path.read_text())['summary_job']
            self.assertEqual(saved['status'], 'failed')
            self.assertEqual(saved['error_kind'], 'provider_auth')

    def test_saved_redacted_material_network_messages_remain_classified(self):
        self.assertEqual(app._task_error_kind('AGY 资料会话连接中断；未完成视觉审查'), 'network_transport')
        self.assertEqual(app._task_error_kind('AGY 资料会话响应超时'), 'network_read_timeout')
        self.assertNotIn(app._task_error_kind('AGY 资料会话登录状态不可用'), app.AUTO_RETRY_KINDS)
        self.assertEqual(app._task_error_kind('AGY CLI 请求失败：Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF'), 'network_transport')

    async def test_exact_native_interruption_retries_summary_and_keeps_checkpoints(self):
        from sonalore_app.agy_cli import _decode_output
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            checkpoint = {'phase': '识别本节新内容', 'parts': {'0': '已保存第一批'}, 'total_parts': 2}
            record.metadata['ai_note_summary_draft'] = checkpoint.copy()
            record.save_metadata()
            attempts = 0
            async def generate(*args):
                nonlocal attempts
                attempts += 1
                self.assertEqual(record.metadata['ai_note_summary_draft'], checkpoint)
                self.assertEqual(json.loads(record.meta_path.read_text())['summary_job'].get('error_kind', ''), '')
                if attempts == 1:
                    try:
                        _decode_output(json.dumps({'event': 'result', 'result': {'status': 'FAILED', 'error': 'interrupted'}}), '')
                    except RuntimeError as cause:
                        raise HTTPException(502, str(cause)) from cause
                return {'summary': {'summary': '完成'}}
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', side_effect=generate), \
                 patch.object(app, '_automatic_retry_delay', return_value=0):
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 2)
            self.assertEqual(attempts, 2)
            saved = json.loads(record.meta_path.read_text())['summary_job']
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['error_kind'], '')
            self.assertEqual(app._task_error_kind('AGY CLI 请求失败：interrupted'), 'network_transport')

    async def test_persistent_interruption_has_finite_retry_budget(self):
        from sonalore_app.ai import AIRequestError
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', new=AsyncMock(side_effect=AIRequestError('interrupted', kind='network_transport'))) as generate, \
                 patch.object(app, 'MAX_AUTOMATIC_RETRIES', 2), \
                 patch.object(app, '_automatic_retry_delay', return_value=0):
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 2)
            self.assertEqual(generate.await_count, 3)
            self.assertEqual(json.loads(record.meta_path.read_text())['summary_job']['status'], 'failed')

    def test_old_oauth_eof_auth_label_is_reclassified_without_changing_history(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            record.metadata['summary_job'] = {'status':'failed','error_kind':'provider_auth',
                'error':'AGY CLI 请求失败：Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF'}
            record.save_metadata()
            before = record.meta_path.read_bytes()
            with patch.object(app, 'recording_store', store_for(record)):
                task = next(t for t in app.compact_ai_tasks() if t['type']=='summary')
            self.assertEqual(task['error_kind'],'network_transport')
            self.assertEqual(record.meta_path.read_bytes(), before)

    def test_unauthorized_agy_tool_has_a_stable_non_transport_category(self):
        self.assertEqual(
            app._task_error_kind('AGY 文本会话尝试调用未授权工具：read_file'),
            'material_tool_violation',
        )

    def test_job_stopped_at_removed_pdf_stage_is_completed_and_keeps_files(self):
        """Old records paused for PDF export/review are complete Markdown notes now."""
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            package = record.directory / '.review-notes' / ('a' * 24)
            report_path = package / 'pdf' / 'candidate' / 'review.json'
            report_path.parent.mkdir(parents=True)
            report_path.write_text(json.dumps({'status': 'needs_revision', 'pdf_sha256': 'reviewed-pdf',
                'issues': [{'page': 2, 'severity': 'blocking', 'problem': '公式符号错误'}]}))
            (package / 'task.json').write_text(json.dumps({'id': 'a' * 24, 'review_report': 'pdf/candidate/review.json'}))
            record.metadata['summary_job'] = {'status': 'completed_with_errors', 'resume_stage': 'pdf',
                'error': '候选笔记已保存，独立审查仍有待处理项'}
            record.metadata['ai_note_summary'] = {'summary': '候选正文', 'pdf_ready': False, 'pdf_sha256': 'reviewed-pdf',
                'review_warning': '正文已修改，PDF 与独立审查需要重新生成', 'review_package': '.review-notes/' + ('a' * 24)}
            record.save_metadata()
            before = report_path.read_bytes()
            with patch.object(app, 'recording_store', store_for(record)):
                self.assertFalse([item for item in app.compact_ai_tasks() if item['type'] == 'summary'])
                status = asyncio.run(app.summary_status(record.id))
                loaded = app.recording_store.find(record.id)
            self.assertEqual((status['status'], status['error']), ('completed', ''))
            self.assertFalse({'review_status', 'pdf_ready', 'review_issues'} & set(status))
            self.assertEqual(loaded.metadata['summary_job']['resume_stage'], '')
            self.assertEqual(loaded.metadata['ai_note_summary'], {'summary': '候选正文', 'review_package': '.review-notes/' + ('a' * 24)})
            self.assertEqual(loaded.list_item()['summary_job']['status'], 'completed')
            self.assertEqual(report_path.read_bytes(), before)  # user files on disk are never deleted

    def test_removed_review_failure_wording_is_not_a_special_error_kind(self):
        self.assertEqual(app._task_error_kind('独立审查未通过：存在必须修订的问题'), 'upstream')

    async def test_transient_abstract_failure_retries_only_abstract_and_preserves_note(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            note = record.directory / 'saved-note.md'
            note.write_text('已经完成的完整笔记')
            before = note.read_bytes()
            full_result = {'summary': {'summary':'已经完成的完整笔记',
                'abstract_error':'AGY CLI 请求失败：Eligibility check failed: Get "https://www.googleapis.com/oauth2/v2/userinfo": EOF'}}
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', new=AsyncMock(return_value=full_result)) as full, \
                 patch.object(app, 'generate_library_summary_abstract', new=AsyncMock(return_value={'summary':{'summary':'已经完成的完整笔记'}})) as abstract, \
                 patch.object(app, '_automatic_retry_delay', return_value=0):
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 2)
            full.assert_awaited_once()
            abstract.assert_awaited_once()
            self.assertEqual(note.read_bytes(), before)
            self.assertEqual(json.loads(record.meta_path.read_text())['summary_job']['status'],'completed')

    def test_pending_scientific_review_is_not_reported_as_failed_correction(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            record.segments[0]['correction_review'] = {'status': 'pending', 'risks': ['number']}
            record.save_all()
            with patch.object(app, 'recording_store', store_for(record)):
                task = next(x for x in app.compact_ai_tasks() if x['type'] == 'refinement')
            self.assertEqual(task['status'], 'pending')
            self.assertEqual(task['attention_kind'], 'auto_review')
            self.assertEqual(task['review_required_blocks'], 1)
            self.assertEqual(task['unprocessed_blocks'], 0)
            self.assertEqual(task['label'], 'AI 自动复核')
            self.assertEqual(task['error'], '')
            self.assertIn('AI 自动复核', task['phase'])
            self.assertIn('continue',task['actions'])

    async def test_full_workflow_outlives_small_operation_deadline_and_keeps_prior_error(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            record.metadata['summary_job'] = {'status': 'failed', 'error': '旧连接中断'}
            record.save_metadata()
            async def generate_library_summary(*args, **kwargs):
                await asyncio.sleep(.03)
                return {'summary': {'summary': '完成'}}
            guarded = app.recording_operation(generate_library_summary)
            with patch.object(app, 'recording_store', store_for(record)), \
                 patch.object(app.ai_preferences, 'task_config', return_value={}), \
                 patch.object(app, 'generate_library_summary', guarded), \
                 patch.object(app, 'SUMMARY_SMALL_OPERATION_TIMEOUT_SECONDS', .005), \
                 patch.object(app, 'SUMMARY_WORKFLOW_TIMEOUT_SECONDS', .2):
                app.start_summary_job(record, {'config': {}})
                await asyncio.wait_for(app.background_summary_tasks[record.id], 1)
            saved = json.loads(record.meta_path.read_text())['summary_job']
            self.assertEqual(saved['status'], 'completed')
            self.assertEqual(saved['previous_error'], '旧连接中断')
            self.assertEqual(saved['error'], '')
            self.assertNotIn(record.id, app.summary_jobs)
            self.assertNotIn(record.id, app.record_operations)

    async def test_full_workflow_still_has_finite_timeout_and_drains_owner(self):
        stopped = asyncio.Event()
        async def generate_library_summary(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()
        guarded = app.recording_operation(generate_library_summary)
        with patch.object(app, 'SUMMARY_WORKFLOW_TIMEOUT_SECONDS', .01):
            with self.assertRaises(HTTPException) as caught:
                await guarded('bounded-workflow')
        self.assertEqual(caught.exception.status_code, 504)
        self.assertTrue(stopped.is_set())
        self.assertNotIn('bounded-workflow', app.summary_jobs)
        self.assertNotIn('bounded-workflow', app.record_operations)

    def test_legacy_pdf_stage_names_get_no_page_or_batch_counts(self):
        """Drafts saved during the removed LaTeX/review stages only show their phase."""
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(directory)
            ident = 'b' * 24
            folder = record.directory / '.review-notes' / ident
            (folder / 'latex').mkdir(parents=True)
            (folder / 'note.md').write_text('正文')
            (folder / 'task.json').write_text(json.dumps({'id': ident, 'review_total_pages': 38, 'reviewed_pages': 6,
                                                         'pdf_sha256': 'c' * 64}))
            (folder / 'latex' / 'batch-progress.json').write_text(json.dumps({'total_batches': 9, 'completed_batches': 2,
                'binding': {'markdown_sha256': hashlib.sha256(b'\xe6\xad\xa3\xe6\x96\x87').hexdigest()}}))
            for phase in ('独立审查', 'LaTeX 排版'):
                draft = {'phase': phase, 'parts': {'1': '旧写作批次'}, 'total_parts': 1, 'review_task': ident}
                self.assertEqual(app._summary_phase_progress(record, draft),
                                 {'phase': phase, 'completed_parts': 0, 'total_parts': 0})
            draft = {'phase': '识别本节新内容', 'parts': {'1': '已保存知识清单'}, 'total_parts': 4, 'review_task': ident}
            self.assertEqual(app._summary_phase_progress(record, draft),
                             {'phase': '识别本节新内容', 'completed_parts': 1, 'total_parts': 4})
