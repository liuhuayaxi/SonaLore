from tests import isolation
import asyncio
import logging
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import app
from qwen_asr_app import ideashell_edit_push
from qwen_asr_app.ideashell_auto_push import AutoPushQueue, PermanentPushError
from qwen_asr_app.storage import RecordingRecord

LINKED = {'note_id': 'a' * 32, 'note_ids': ['a' * 32], 'status': 'local_changes', 'server_url': 'https://mcp.ideashell.cn/mcp'}


class QuietQueueTests(unittest.IsolatedAsyncioTestCase):
    """A user's edits become one durable push after they stop editing."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.record = SimpleNamespace(id='edited-class', metadata={
            'status': 'completed', 'ai_note_summary': {'summary': '改过的正文'}, 'ideashell_sync': dict(LINKED)},
            save_metadata=lambda: None)
        self.deliver = AsyncMock(return_value={'synced': True})
        self.busy = False
        self.queue = AutoPushQueue(Path(self.temp.name) / 'queue.json', lambda _: self.record,
                                   lambda _: self.busy, self.deliver)

    async def test_burst_of_edits_is_one_item_whose_deadline_moves(self):
        first = self.queue.schedule_edit(self.record, 100)
        due = first['next_attempt']
        second = self.queue.schedule_edit(self.record, 200)
        self.assertIs(first, second)
        self.assertEqual(len(self.queue.items), 1)
        self.assertGreater(second['next_attempt'], due + 50)
        receipt = self.record.metadata['ideashell_auto_push']
        self.assertEqual((receipt['kind'], receipt['status'], receipt['quiet_seconds']), ('edit', 'queued', 200))
        self.assertEqual(receipt['due_at'], second['next_attempt'])
        self.deliver.assert_not_awaited()

    async def test_pending_edit_survives_restart_with_its_deadline(self):
        item = self.queue.schedule_edit(self.record, 1800)
        recovered = AutoPushQueue(self.queue.path, lambda _: self.record, lambda _: False, self.deliver)
        self.assertEqual(recovered.pending_edit(self.record.id)['next_attempt'], item['next_attempt'])
        self.assertEqual(recovered.items[0]['kind'], 'edit')

    async def test_quiet_period_elapses_then_note_is_pushed_once(self):
        self.queue.schedule_edit(self.record, 3600)
        await self.queue.start()
        self.addAsyncCleanup(self.queue.close)
        await asyncio.sleep(0.05)
        self.deliver.assert_not_awaited()  # still inside the quiet period
        self.queue.items[0]['next_attempt'] = time.time() - 1
        self.queue.wake.set()
        for _ in range(50):
            if self.deliver.await_count:
                break
            await asyncio.sleep(0.02)
        self.deliver.assert_awaited_once()
        self.assertTrue(self.deliver.await_args.args[1].startswith('edit-'))
        self.assertEqual(self.queue.items[0]['status'], 'completed')

    async def test_due_pushes_are_spaced_apart(self):
        other = SimpleNamespace(id='second-class', metadata={
            'status': 'completed', 'ai_note_summary': {'summary': '另一节'}, 'ideashell_sync': dict(LINKED)},
            save_metadata=lambda: None)
        records = {self.record.id: self.record, other.id: other}
        self.queue.find = records.get
        self.queue.spacing = 0.4
        self.queue.schedule_edit(self.record, 0)
        self.queue.schedule_edit(other, 0)
        await self.queue.start()
        self.addAsyncCleanup(self.queue.close)
        for _ in range(100):
            if self.deliver.await_count:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.1)
        self.assertEqual(self.deliver.await_count, 1)  # the second waits for the spacing
        for _ in range(100):
            if self.deliver.await_count == 2:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(self.deliver.await_count, 2)

    async def test_already_synced_note_completes_without_pushing(self):
        item = self.queue.schedule_edit(self.record, 0)
        self.record.metadata['ideashell_sync']['status'] = 'synced'  # pushed by hand meanwhile
        await self.queue.process(item)
        self.deliver.assert_not_awaited()
        self.assertEqual(item['status'], 'completed')

    async def test_busy_or_unfinished_recording_waits(self):
        item = self.queue.schedule_edit(self.record, 0)
        self.busy = True
        await self.queue.process(item)
        self.busy = False
        self.record.metadata['status'] = 'processing'
        await self.queue.process(item)
        self.deliver.assert_not_awaited()
        self.assertEqual((item['status'], item['attempts']), ('queued', 0))

    async def test_manual_push_cancels_pending_edit(self):
        item = self.queue.schedule_edit(self.record, 1800)
        self.assertEqual(self.queue.cancel_edits(self.record), 1)
        self.assertEqual(item['status'], 'cancelled')
        self.assertEqual(self.record.metadata['ideashell_auto_push']['status'], 'cancelled')
        self.assertIsNone(self.queue.pending_edit(self.record.id))

    async def test_turning_the_preference_off_cancels_at_fire_time(self):
        item = self.queue.schedule_edit(self.record, 0)
        self.queue.edit_enabled = lambda: False
        await self.queue.process(item)
        self.deliver.assert_not_awaited()
        self.assertEqual(item['status'], 'cancelled')

    async def test_new_edit_after_a_finished_one_keeps_only_the_latest_receipt(self):
        item = self.queue.schedule_edit(self.record, 0)
        await self.queue.process(item)
        self.queue.schedule_edit(self.record, 1800)
        self.assertEqual([i['status'] for i in self.queue.items], ['queued'])

    async def test_permanent_content_error_fails_on_first_attempt(self):
        self.deliver.side_effect = PermanentPushError('这条录音没有可以推送的转写内容')
        item = self.queue.schedule_edit(self.record, 0)
        await self.queue.process(item)
        self.assertEqual((item['status'], item['attempts']), ('failed', 1))

    async def test_rate_limit_or_server_error_backs_off_and_retries(self):
        self.deliver.side_effect = HTTPException(502, 'IdeaShell 推送失败：Server returned an error response')
        item = self.queue.schedule_edit(self.record, 0)
        await self.queue.process(item)
        self.assertEqual(item['status'], 'waiting_retry')
        self.assertAlmostEqual(item['next_attempt'], time.time() + 30, delta=5)
        for wait in (120, 600, None):
            await self.queue.process(item)
            if wait:
                self.assertAlmostEqual(item['next_attempt'], time.time() + wait, delta=5)
        self.assertEqual((item['status'], item['attempts']), ('failed', 4))


class QuietStandbyTests(unittest.TestCase):
    def test_pending_quiet_push_sets_a_wake_deadline_without_blocking_standby(self):
        due = time.time() + 1800
        queue = SimpleNamespace(items=[{'id': 'quiet', 'kind': 'edit', 'status': 'queued', 'next_attempt': due}])
        with patch.object(app, 'ideashell_auto_push', queue):
            self.assertEqual(app.standby_context()['deadlines']['push:quiet'], due)
            self.assertNotIn('ideashell_push', app.standby_blockers())


class EditSitesTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.queue = AutoPushQueue(Path(self.temp.name) / 'queue.json', lambda _: None, lambda _: False, AsyncMock())
        for target in (patch.object(ideashell_edit_push, '_queue', self.queue), patch.object(app, 'ideashell_auto_push', self.queue)):
            target.start()
            self.addCleanup(target.stop)
        self.record = RecordingRecord(Path(self.temp.name), {
            'id': 'edit-sites', 'status': 'completed', 'title': '合成课堂', 'category': '合成课程',
            'ai_note_summary': {'summary': '原正文'}, 'ideashell_sync': {**LINKED, 'status': 'synced'}})
        self.record.segments = [{'id': 1, 'raw': '合成逐字稿', 'start': 0, 'end': 1}]
        self.record.save_all()

    async def test_body_save_schedules_quiet_push(self):
        with patch.object(app.recording_store, 'find', return_value=self.record), \
             patch.dict('os.environ', {'QWEN_ASR_EDIT_AUTOPUSH_QUIET_SECONDS': '600'}):
            result = await app.save_recording_summary(self.record.id, {'summary': '新正文'})
        item = self.queue.pending_edit(self.record.id)
        self.assertAlmostEqual(item['next_attempt'], time.time() + 600, delta=5)
        self.assertEqual(result['session']['ideashell_auto_push']['kind'], 'edit')

    async def test_unlinked_note_or_disabled_preference_schedules_nothing(self):
        self.record.metadata.pop('ideashell_sync')
        with patch.object(app.recording_store, 'find', return_value=self.record):
            await app.save_recording_summary(self.record.id, {'summary': '新正文'})
        self.assertEqual(self.queue.items, [])
        self.record.metadata['ideashell_sync'] = dict(LINKED)
        with patch.object(ideashell_edit_push, 'enabled', return_value=False):
            ideashell_edit_push.note_edited(self.record)
        self.assertEqual(self.queue.items, [])

    async def test_rename_and_chapter_save_schedule_but_a_no_op_save_does_not(self):
        def update(_ident, title, category):
            self.record.relocate(self.record.directory, title, category)
            return self.record
        with patch.object(app.recording_store, 'find', return_value=self.record), \
             patch.object(app.recording_store, 'update', side_effect=update):
            await app.update_recording(self.record.id, {'title': '合成课堂', 'category': '合成课程'})
            self.assertEqual(self.record.metadata['ideashell_sync']['status'], 'synced')
            self.assertEqual(self.queue.items, [])
            await app.update_recording(self.record.id, {'title': '改名后的课堂', 'category': '合成课程'})
            self.assertIsNotNone(self.queue.pending_edit(self.record.id))
            self.queue.cancel_edits(self.record)
            self.record.metadata['ideashell_sync']['status'] = 'synced'
            await app.update_recording(self.record.id, {'chapters': '第一章 绪论'})
        self.assertEqual(self.record.metadata['ideashell_sync']['status'], 'local_changes')
        self.assertIsNotNone(self.queue.pending_edit(self.record.id))

    async def test_course_move_schedules_only_the_moved_notes(self):
        import contextlib
        other = RecordingRecord(Path(self.temp.name), {
            'id': 'already-there', 'status': 'completed', 'title': '另一节', 'category': '新课程',
            'ai_note_summary': {'summary': '正文'}, 'ideashell_sync': dict(LINKED)})
        before = [SimpleNamespace(id=self.record.id, metadata={'category': '合成课程', 'status': 'completed'}),
                  SimpleNamespace(id=other.id, metadata={'category': '新课程', 'status': 'completed'})]

        def change(_settings, _store, _category, name):
            self.record.metadata['category'] = name
            self.record.metadata['ideashell_sync']['status'] = 'local_changes'
            return {}
        library = SimpleNamespace(transaction=contextlib.nullcontext, reclassify=lambda *_: None)
        with patch.object(app, 'review_library', library), patch.object(app, 'change_category', side_effect=change), \
             patch.object(app.recording_store, 'list_records', return_value=before), \
             patch.object(app.recording_store, 'find', side_effect=lambda ident: {self.record.id: self.record, other.id: other}[ident]), \
             patch.object(app.yuketang_service.store, 'rename_category'):
            app.change_library_category('合成课程', '新课程')
        self.assertIsNotNone(self.queue.pending_edit(self.record.id))
        self.assertIsNone(self.queue.pending_edit(other.id))

    async def test_ideashell_pull_never_schedules_and_clears_a_pending_push(self):
        self.record.metadata['ideashell_sync']['status'] = 'local_changes'
        self.queue.schedule_edit(self.record, 1800)
        connection = SimpleNamespace(server_url=LINKED['server_url'],
                                     call_tool=AsyncMock(return_value={'text': '远端正文'}))
        with patch.object(app.recording_store, 'find', return_value=self.record), \
             patch.object(app.ideashell_manager, 'connection', return_value=connection):
            await app.pull_recording_summary_from_ideashell(self.record.id, {})
        self.assertEqual(self.record.metadata['ideashell_sync']['status'], 'synced')
        self.assertIsNone(self.queue.pending_edit(self.record.id))
        self.assertEqual(self.record.metadata['ideashell_auto_push']['status'], 'cancelled')

    async def test_restoring_an_older_version_schedules_quiet_push(self):
        import httpx
        from fastapi import FastAPI
        from qwen_asr_app.note_history import versions
        from qwen_asr_app.note_routes import note_router
        self.record.update_note_summary('人工修订')
        self.queue.cancel_edits(self.record)
        old = versions(self.record)[0]['id']
        store = SimpleNamespace(find=lambda _: self.record)
        service = FastAPI()
        service.include_router(note_router(store, lambda fn: fn))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
            response = await client.post(f'/api/recordings/{self.record.id}/versions/{old}/restore',
                                         json={'expected_summary': '人工修订'})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNotNone(self.queue.pending_edit(self.record.id))

    async def test_preference_round_trip_and_off_cancels_pending(self):
        self.record.metadata['ideashell_sync']['status'] = 'local_changes'
        self.queue.find = lambda _: self.record
        self.queue.schedule_edit(self.record, 1800)
        router = ideashell_edit_push.edit_push_router(self.queue)
        put = next(r.endpoint for r in router.routes if 'PUT' in r.methods)
        with patch.object(ideashell_edit_push, 'PREFERENCES', Path(self.temp.name) / 'prefs.json'):
            self.assertTrue(ideashell_edit_push.enabled())  # default on
            self.assertFalse((await put({'enabled': False}))['enabled'])
            self.assertFalse(self.queue.edit_enabled())
            self.assertIsNone(self.queue.pending_edit(self.record.id))
            with self.assertRaises(HTTPException):
                await put({'enabled': 'yes'})
            self.assertTrue((await put({'enabled': True}))['enabled'])
        self.assertEqual(ideashell_edit_push.public()['quiet_seconds'], 1800)


class AutoPushContentTests(unittest.IsolatedAsyncioTestCase):
    async def deliver(self, segments, sync=None, preview=None, payload=False):
        record = SimpleNamespace(id='content-mode', segments=segments, metadata={
            'ai_note_summary': {'summary': '正文'}, 'ideashell_sync': {'server_url': LINKED['server_url'], **(sync or {})}})
        push = AsyncMock(return_value={'synced': True})
        with patch.object(app.recording_store, 'find', return_value=record), \
             patch.object(app, 'preview_ideashell_push', preview or AsyncMock(return_value={'digest': 'd', 'assets_digest': 'a'})), \
             patch.object(app, 'push_recording_summary_to_ideashell', push):
            await app.auto_push_generated_note(record.id, 'g')
        return push.await_args.args[1] if payload else push.await_args.args[1]['content_mode']

    async def test_note_pushed_with_audio_keeps_its_audio(self):
        segments = [{'id': 1, 'raw': '原文', 'start': 0, 'end': 1}]
        preview = AsyncMock(return_value={'digest': 'd', 'assets_digest': 'a', 'audio_parts': [{'sha256': 's1'}, {'sha256': 's2'}]})
        sent = await self.deliver(segments, {**LINKED, 'audio_sha256': ['s1', 's2']}, preview, payload=True)
        self.assertTrue(preview.await_args.args[1]['include_audio'])
        self.assertEqual((sent['include_audio'], sent['reuse_confirmed_audio'], sent['audio_sha256s']), (True, True, ['s1', 's2']))
        sent = await self.deliver(segments, dict(LINKED), payload=True)  # pushed without audio stays without
        self.assertEqual((sent['include_audio'], sent['audio_sha256s']), (False, []))

    async def test_missing_audio_never_replaces_a_note_that_had_audio(self):
        preview = AsyncMock(return_value={'digest': 'd', 'assets_digest': 'a', 'audio_parts': [], 'audio_error': '录音底稿不存在'})
        with self.assertRaises(RuntimeError) as ctx:
            await self.deliver([], {**LINKED, 'audio_sha256': 's1'}, preview)
        self.assertNotIsInstance(ctx.exception, PermanentPushError)

    async def test_file_read_error_is_retried_not_permanent(self):
        def unreadable():
            try:
                raise PermissionError('图片暂时无法读取')
            except OSError as exc:
                raise HTTPException(400, str(exc)) from exc
        preview = AsyncMock(side_effect=lambda *_: unreadable())
        with self.assertRaises(HTTPException) as ctx:
            await self.deliver([], preview=preview)
        self.assertNotIsInstance(ctx.exception, PermanentPushError)

    async def test_courseware_only_note_pushes_summary(self):
        self.assertEqual(await self.deliver([]), 'summary')

    async def test_transcript_note_pushes_combined(self):
        self.assertEqual(await self.deliver([{'id': 1, 'raw': '原文', 'start': 0, 'end': 1}]), 'combined')

    async def test_last_successful_mode_is_reused(self):
        segments = [{'id': 1, 'raw': '原文', 'start': 0, 'end': 1}]
        self.assertEqual(await self.deliver(segments, {'content_mode': 'summary'}), 'summary')

    async def test_rejected_content_is_a_permanent_error(self):
        preview = AsyncMock(side_effect=HTTPException(400, '这条录音没有可以推送的转写内容'))
        with self.assertRaises(PermanentPushError):
            await self.deliver([], {'content_mode': 'combined'}, preview)
        preview = AsyncMock(side_effect=HTTPException(409, '正在处理'))
        with self.assertRaises(HTTPException):
            await self.deliver([], preview=preview)


class RetireAfterSuccessTests(unittest.IsolatedAsyncioTestCase):
    """IdeaShell 429s after the new note is created and moved must not fail the push."""

    async def push(self, record, refuse_listing):
        calls = []

        async def remote(name, args):
            calls.append((name, args))
            if name == 'note_create':
                return {'note_id': ('b' if record.metadata['ideashell_sync']['note_id'] == 'a' * 32 else 'c') * 32}
            if name == 'folder_notes':
                if refuse_listing:
                    raise RuntimeError('Server returned an error response')
                return {'notes': [{'note_id': 'a' * 32}, {'note_id': 'b' * 32}]}
            return {}

        async def folder(_connection, name):
            return 't' * 32 if name == app.IDEASHELL_TRASH_FOLDER else 'f' * 32
        connection = SimpleNamespace(server_url='https://synthetic.invalid', call_tool=remote,
                                     list_tools=AsyncMock(return_value={'note_create': {}, 'note_update': {}, 'folder_notes': {}}))
        with patch.object(app.recording_store, 'find', side_effect=lambda _: record), \
             patch.object(app, 'ideashell_recording_audio_parts', AsyncMock(return_value=[])), \
             patch.object(app.ideashell_manager, 'connection', return_value=connection), \
             patch.object(app, 'ensure_ideashell_course_folder', side_effect=folder):
            return await app.push_recording_summary_to_ideashell(record.id, {}), calls

    async def test_refused_retire_listing_still_reports_success_and_retries_later(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = RecordingRecord(Path(tmp), {'id': 'retire-later', 'title': '合成笔记', 'category': '合成课程',
                'status': 'completed', 'started_at': '2026-10-13T08:00:00+08:00', 'ai_note_summary': {'summary': '合成笔记'},
                'ideashell_sync': {'note_id': 'a' * 32, 'note_ids': ['a' * 32], 'status': 'local_changes',
                                   'server_url': 'https://synthetic.invalid'}})
            record.segments = [{'id': 1, 'start': 0, 'end': 1, 'raw': '合成逐字稿'}]
            record.save_all()
            result, _ = await self.push(record, refuse_listing=True)
            sync = record.metadata['ideashell_sync']
            self.assertTrue(result['synced'])
            self.assertEqual((sync['status'], sync['note_id']), ('synced', 'b' * 32))
            self.assertEqual(sync['retire_pending'], ['a' * 32])
            self.assertIn('Server returned an error response', sync['retire_error'])
            sync['status'] = 'local_changes'
            result, calls = await self.push(record, refuse_listing=False)
            self.assertEqual(sorted(result['retired_note_ids']), ['a' * 32, 'b' * 32])
            self.assertNotIn('retire_pending', record.metadata['ideashell_sync'])
            self.assertNotIn('retire_error', record.metadata['ideashell_sync'])


class CourseMoveRepushTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_version_in_previous_course_folder_is_retired_and_stale_audio_cleared(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = RecordingRecord(Path(tmp), {'id': 'moved-course', 'title': '合成笔记', 'category': '新课程',
                'status': 'completed', 'started_at': '2026-10-13T08:00:00+08:00', 'ai_note_summary': {'summary': '合成笔记'},
                'ideashell_sync': {'note_id': 'a' * 32, 'note_ids': ['a' * 32], 'status': 'local_changes',
                                   'server_url': 'https://synthetic.invalid', 'folder_id': 'o' * 32,
                                   'audio_sha256': 's' * 64, 'audio_filename': '合成.aac', 'audio_bytes': 10}})
            record.segments = [{'id': 1, 'start': 0, 'end': 1, 'raw': '合成逐字稿'}]
            record.save_all()
            calls = []

            async def remote(name, args):
                calls.append((name, args))
                if name == 'note_create':
                    return {'note_id': 'b' * 32}
                if name == 'folder_notes':  # the old version is still in the old course folder
                    return {'notes': [{'note_id': 'a' * 32}] if args['folder_id'] == 'o' * 32 else []}
                return {}

            async def folder(_connection, name):
                return 't' * 32 if name == app.IDEASHELL_TRASH_FOLDER else 'n' * 32
            connection = SimpleNamespace(server_url='https://synthetic.invalid', call_tool=remote,
                                         list_tools=AsyncMock(return_value={'note_create': {}, 'note_update': {}, 'folder_notes': {}}))
            with patch.object(app.recording_store, 'find', side_effect=lambda _: record), \
                 patch.object(app, 'ideashell_recording_audio_parts', AsyncMock(return_value=[])), \
                 patch.object(app.ideashell_manager, 'connection', return_value=connection), \
                 patch.object(app, 'ensure_ideashell_course_folder', side_effect=folder):
                result = await app.push_recording_summary_to_ideashell(record.id, {'include_audio': False})
            sync = record.metadata['ideashell_sync']
            self.assertEqual(result['retired_note_ids'], ['a' * 32])
            self.assertIn(('note_move', {'note_ids': ['a' * 32], 'folder_id': 't' * 32}), calls)
            self.assertEqual((sync['note_id'], sync['folder_id']), ('b' * 32, 'n' * 32))
            self.assertNotIn('audio_sha256', sync)  # the new note has no recording
            self.assertNotIn('retire_folder_ids', sync)


class SessionCloseTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_error_after_a_successful_call_is_ignored(self):
        from qwen_asr_app.ideashell_sync import IDEASHELL_SERVERS, IdeaShellConnection

        class Stack:
            async def aclose(self):
                raise RuntimeError('Session termination failed: 429')
        session = SimpleNamespace(call_tool=AsyncMock(return_value=SimpleNamespace(
            isError=False, structuredContent={'note_id': 'b' * 32}, content=[])))
        connection = IdeaShellConnection(IDEASHELL_SERVERS['china'])
        connection.connected = True
        with patch.object(connection, '_client_session', AsyncMock(return_value=(session, Stack()))):
            self.assertEqual(await connection.call_tool('note_move', {}), {'note_id': 'b' * 32})

    def test_termination_warning_is_logged_once(self):
        from qwen_asr_app.ideashell_sync import _SessionCloseNoise
        noise = _SessionCloseNoise()
        make = lambda: logging.LogRecord('mcp.client.streamable_http', logging.WARNING, '', 0,
                                         'Session termination failed: %s', (429,), None)
        first, second = make(), make()
        self.assertTrue(noise.filter(first))
        self.assertIn('不影响已完成的调用', first.getMessage())
        self.assertFalse(noise.filter(second))
        self.assertTrue(noise.filter(logging.LogRecord('mcp', logging.WARNING, '', 0, 'other', (), None)))


if __name__ == '__main__':
    unittest.main()
