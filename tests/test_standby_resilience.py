"""Saving power must never stop, stall or endlessly restart the service."""
from tests import isolation  # noqa: F401

import asyncio
import errno
import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import uvicorn

from sonalore_app import http_runtime, standby
from sonalore_app.http_runtime import IdleServer, TrackedExecutor
from sonalore_app.standby_state import Activity, next_wake


class LightHostTests(unittest.TestCase):
    def listener(self, *results):
        return SimpleNamespace(accept=Mock(side_effect=results))

    def test_connection_dropped_before_accept_does_not_stop_the_service(self):
        client = Mock()
        listener = self.listener(ConnectionAbortedError(), (client, None), BlockingIOError())
        self.assertEqual(list(standby.accept_clients(listener)), [client])
        client.setblocking.assert_called_once_with(False)

    def test_client_that_vanished_after_accept_is_closed_and_skipped(self):
        gone, client = Mock(), Mock()
        gone.setblocking.side_effect = OSError(errno.EINVAL, 'Invalid argument')
        listener = self.listener((gone, None), (client, None), BlockingIOError())
        self.assertEqual(list(standby.accept_clients(listener)), [client])
        gone.close.assert_called_once_with()

    def test_descriptor_shortage_restores_the_full_service(self):
        with self.assertRaises(standby.RestoreRuntime):
            list(standby.accept_clients(self.listener(OSError(errno.EMFILE, 'Too many open files'))))
        with patch.object(standby.time, 'sleep') as pause:
            self.assertEqual(list(standby.accept_clients(self.listener(OSError(errno.ENFILE, 'full')))), [])
        pause.assert_called_once()

    @unittest.skipUnless(importlib.util.find_spec('resource'), 'POSIX only')
    def test_refused_descriptor_limit_falls_back_instead_of_stopping(self):
        import resource
        tried = []

        def setrlimit(_, value):
            tried.append(value[0])
            if value[0] > 10240:
                raise ValueError('current limit exceeds maximum limit')

        with (patch.object(resource, 'getrlimit', return_value=(256, resource.RLIM_INFINITY)),
              patch.object(resource, 'setrlimit', side_effect=setrlimit)):
            standby.raise_descriptor_limit(90000)
        self.assertEqual(tried, [90000, 10240])

    def watch(self, paths, limit=4096):
        queue = Mock()
        constants = {name: 1 for name in ('KQ_FILTER_VNODE', 'KQ_EV_ADD', 'KQ_EV_CLEAR', 'KQ_NOTE_WRITE',
                                          'KQ_NOTE_RENAME', 'KQ_NOTE_DELETE')}
        with patch.object(standby, 'select', SimpleNamespace(kevent=Mock(), **constants)):
            watched, changed = standby.watch_files(queue, paths, limit)
        for descriptor in watched:
            os.close(descriptor)
        return len(watched), changed

    def test_unreadable_file_is_not_mistaken_for_a_change(self):
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'note.md'
            path.write_text('saved')
            stat = path.stat()
            entry = [str(path), [stat.st_ino, stat.st_mtime_ns]]
            self.assertEqual(self.watch([entry]), (1, False))
            self.assertEqual(self.watch([[str(path), [0, 0]]]), (1, True))
            self.assertEqual(self.watch([[str(path) + '.gone', [0, 0]]]), (0, True))
            # Waking for a file nobody may open would restart the service forever.
            with patch.object(standby.os, 'open', side_effect=PermissionError(errno.EPERM, 'denied')):
                self.assertEqual(self.watch([entry]), (0, False))
            self.assertEqual(self.watch([entry] * 10, limit=133), (5, False))

    def test_unwritable_status_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as raw:
            standby.mode(Path(raw) / 'missing' / 'mode.json', 'standby')
            standby.mode(Path(raw) / 'mode.json', 'standby')
            self.assertEqual(json.loads((Path(raw) / 'mode.json').read_text())['mode'], 'standby')


class MissedDeadlineTests(unittest.TestCase):
    def test_deadline_the_service_cannot_settle_waits_longer_each_time(self):
        now, missed, waits = 1000, {}, []
        for _ in range(9):
            wake_at, missed = next_wake({'push:a': 990}, missed, now)
            waits.append(wake_at - now)
        self.assertEqual(waits, [30, 60, 120, 240, 480, 960, 1920, 3600, 3600])

    def test_stuck_deadline_never_delays_another_one_and_resets_after_progress(self):
        self.assertEqual(next_wake({'stuck': 1, 'next': 1010}, {'stuck': 1920}, 1000), (1010, {'stuck': 3600}))
        self.assertEqual(next_wake({'stuck': 2000}, {'stuck': 3600}, 1000), (2000, {}))
        self.assertEqual(next_wake({}, {'stuck': 3600}, 1000), (None, {}))


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        async def application(scope, receive, send):
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'application/json')]})
            await send({'type': 'http.response.body', 'body': b'{}'})
        self.activity = Activity(application)
        self.sent = []

    async def request(self, path, method='GET', **scope):
        async def send(message):
            self.sent.append(message)
        await self.activity({'type': 'http', 'method': method, 'path': path, **scope}, None, send)

    async def test_only_requests_the_light_host_cannot_answer_keep_the_service_awake(self):
        for path in ['/api/library', '/api/health', '/static/app.js', '/api/library/events']:
            await self.request(path)
            self.assertEqual(self.activity.last_visit, float('-inf'), path)
        for path, method in [('/api/recordings/first-visit', 'GET'), ('/sharingnotes/data/catalog.json', 'GET'),
                             ('/api/recordings/first-visit/note', 'POST')]:
            self.activity.last_visit = float('-inf')
            await self.request(path, method)
            self.assertGreater(self.activity.last_visit, 0, path)
        self.activity.last_visit = float('-inf')
        await self.request('/api/recordings/first-visit')  # saved by now
        self.assertEqual(self.activity.last_visit, float('-inf'))

    async def test_request_during_the_handover_is_sent_to_the_light_host(self):
        self.activity.draining = self.activity.hibernating = True
        self.activity.released.clear()
        await asyncio.wait_for(self.request('/api/notes', 'POST', raw_path=b'/api/notes', query_string=b'a=1'), 1)
        self.assertEqual(self.sent[0]['status'], 307)  # keeps the method and body
        headers = dict(self.sent[0]['headers'])
        self.assertEqual((headers[b'location'], headers[b'connection']), (b'/api/notes?a=1', b'close'))
        self.sent.clear()
        await self.request('//foreign.invalid/a')
        self.assertEqual(dict(self.sent[0]['headers'])[b'location'], b'/foreign.invalid/a')


class IdleServerResilienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.server = IdleServer(uvicorn.Config('synthetic:app', port=1))
        self.server.enabled = self.server.started = True
        self.server.activity = Activity(None)
        self.server.activity.last_action = float('-inf')

    async def test_unfinished_thread_blocks_standby_even_after_its_task_was_cancelled(self):
        release = threading.Event()
        self.server.executor = TrackedExecutor()
        self.server.server_state.connections = set()
        asyncio.get_running_loop().set_default_executor(self.server.executor)
        with patch.object(self.server, 'owner', return_value=SimpleNamespace(can_enter_standby=lambda: True)):
            self.assertTrue(self.server.can_standby())
            task = asyncio.create_task(asyncio.to_thread(release.wait, 5))
            await asyncio.sleep(.02)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertFalse(self.server.can_standby())
            release.set()
            for _ in range(100):
                if self.server.can_standby():
                    break
                await asyncio.sleep(.01)
            self.assertTrue(self.server.can_standby())

    async def test_waiting_request_ends_the_preparation_at_once(self):
        cancelled = asyncio.Event()

        async def slow():
            try:
                await asyncio.sleep(30)
            finally:
                cancelled.set()

        started = time.monotonic()
        asyncio.get_running_loop().call_later(.02, self.server.activity.interruption.set)
        self.assertIsNone(await self.server.uninterrupted(slow()))
        self.assertTrue(cancelled.is_set())
        self.assertLess(time.monotonic() - started, 5)
        self.server.activity.interruption.clear()
        self.assertEqual(await self.server.uninterrupted(asyncio.sleep(0, ['/api/health'])), ['/api/health'])

    async def test_slow_page_loses_its_saved_copy_instead_of_blocking_standby(self):
        async def get(_, url, **kwargs):
            if 'slow' in url:
                raise httpx.ReadTimeout('synthetic')
            return httpx.Response(200, json={})

        self.server.activity.urls = {'/api/recordings/slow-one', '/api/notes'}
        with tempfile.TemporaryDirectory() as raw, patch.object(httpx.AsyncClient, 'get', get):
            entries = await self.server.warm_cache(['/api/health', '/api/recordings/slow-one', '/api/notes'], Path(raw))
        self.assertEqual(entries, ['/api/health', '/api/notes'])
        self.assertEqual(self.server.activity.urls, {'/api/notes'})

    async def test_failed_standby_check_keeps_serving_and_waits_before_trying_again(self):
        self.server.on_tick = AsyncMock(side_effect=[False, False, False, True])
        with patch.object(self.server, 'can_standby', side_effect=RuntimeError('synthetic')) as check, \
                self.assertLogs('uvicorn.error', 'ERROR'):
            task = asyncio.create_task(self.server.main_loop())
            await asyncio.sleep(.05)
            self.assertFalse(task.done())
            self.server._exit_event.set()  # run the remaining ticks without their one second pause
            await asyncio.wait_for(task, 3)
        check.assert_called_once_with()

    def test_opening_pages_keeps_the_service_awake_longer_than_background_work(self):
        activity, now = self.server.activity, time.monotonic()
        self.assertFalse(self.server.standby_delayed(5))
        activity.last_action = now - 4
        self.assertTrue(self.server.standby_delayed(5))
        activity.last_action = now - 6
        self.assertFalse(self.server.standby_delayed(5))
        activity.last_visit = now - 50
        self.assertTrue(self.server.standby_delayed(5))
        activity.last_visit = now - 5 * http_runtime.VISIT_FACTOR - 1
        self.assertFalse(self.server.standby_delayed(5))


class StandbyWorkTests(unittest.TestCase):
    """What the application reports as work, and when it asks to be woken."""

    def pushes(self, status, due, stalled=()):
        import app
        items = [{'id': 'one', 'status': status, 'next_attempt': due}]
        queue = SimpleNamespace(items=items, stalled=set(stalled))
        with patch.object(app, 'ideashell_auto_push', queue):
            return 'ideashell_push' in app.standby_blockers(), 'push:one' in app.standby_context()['deadlines']

    def test_due_retry_is_finished_before_standby_instead_of_waking_it_again(self):
        self.assertEqual(self.pushes('waiting_retry', time.time() - 5), (True, True))
        self.assertEqual(self.pushes('waiting_retry', time.time() + 60), (False, True))
        # The recording is not finished, so neither time nor a restart helps.
        self.assertEqual(self.pushes('waiting_retry', time.time() - 5, ['one']), (False, False))
        self.assertEqual(self.pushes('queued', time.time() - 5, ['one']), (False, False))

    def test_only_resumable_backlog_sets_a_wake_deadline(self):
        import app
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            (folder / 'session.json').write_text(json.dumps({'id': 'rec', 'pending_segments': {'1': {}, '2': {}}}))
            for resumable, expected in ([], []), (['rec'], ['remote-backlog:2']):
                store = SimpleNamespace(remote_backlog_ids=lambda: resumable, recording_directories=lambda: [folder])
                with patch.object(app, 'recording_store', store):
                    context = app.standby_context()
                self.assertEqual([key for key in context['deadlines'] if key.startswith('remote-backlog')], expected)
                self.assertEqual(list(context['missed_deadlines']), expected)

    def test_publisher_reports_queued_and_running_work_but_not_a_backoff(self):
        from sonalore_app.sharingnotes_publish import AutoPublisher
        publisher = AutoPublisher(None)
        self.assertFalse(publisher.busy)
        publisher.publisher = SimpleNamespace(state=SimpleNamespace(marks={}))
        publisher.task = SimpleNamespace(done=lambda: False)
        self.assertFalse(publisher.busy)
        publisher.publisher.state.marks['rec'] = 'token'
        self.assertTrue(publisher.busy)
        publisher.backing_off = True
        self.assertFalse(publisher.busy)
        publisher.running = True
        self.assertTrue(publisher.busy)


class StalledPushTests(unittest.IsolatedAsyncioTestCase):
    async def test_push_of_an_unfinished_recording_is_marked_until_it_completes(self):
        from sonalore_app.ideashell_auto_push import AutoPushQueue
        with tempfile.TemporaryDirectory() as raw:
            record = SimpleNamespace(id='rec', save_metadata=Mock(), metadata={
                'status': 'interrupted', 'ai_note_summary': {'summary': 'text'}})
            deliver = AsyncMock(return_value={'synced': True})
            queue = AutoPushQueue(Path(raw) / 'queue.json', lambda _: record, lambda _: False, deliver)
            queue.enqueue(record, 'generation')
            await queue.process(queue.items[0])
            self.assertEqual(queue.stalled, {queue.items[0]['id']})
            deliver.assert_not_awaited()
            record.metadata['status'] = 'completed'
            await queue.process(queue.items[0])
            self.assertEqual((queue.stalled, queue.items[0]['status']), (set(), 'completed'))


if __name__ == '__main__':
    unittest.main()
