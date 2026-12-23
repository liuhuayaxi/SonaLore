from tests import isolation  # noqa: F401

import gzip
import hashlib
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sonalore_app import standby_state as standby


class StandbyStateTests(unittest.TestCase):
    def test_picker_and_oauth_requests_must_always_reach_application(self):
        for path in ['/api/library/choose-root','/api/pdf-ai/choose-files',
                     '/api/ideashell/oauth/callback','/api/recordings/a/download/audio',
                     '/api/recordings/a/playback','/api/library/events']:
            self.assertFalse(standby.cacheable(path),path)
        self.assertFalse(standby.refreshable('/api/ideashell/status'))
        self.assertFalse(standby.refreshable('/api/ai/classroom-chat/models'))
        self.assertFalse(standby.refreshable('/course/api/pending'))
        self.assertFalse(standby.refreshable('/course/api/lessons'))
        self.assertTrue(standby.refreshable('/api/recordings/a/summary-status'))

    def test_volatile_reads_use_real_idle_cache_and_expire_without_a_refresh(self):
        from sonalore_app.paths import PRIVATE_ROOT
        from sonalore_app.standby import cached_response

        cache = PRIVATE_ROOT / 'services/http-cache'
        for url in ['/api/ideashell/status', '/api/ai/classroom-chat/models', '/api/ai/%6dodels']:
            with self.subTest(url=url):
                with patch('time.time', return_value=1000):
                    for suffix in ['', '?refresh=true']:
                        self.assertTrue(standby.save_response(url + suffix, 200, [], b'{}'))
                with patch('time.time', return_value=1119):
                    self.assertIsNotNone(cached_response(cache, url))
                    self.assertIsNone(cached_response(cache, url + '?refresh=true'))
                for now in (999, 1120):
                    with patch('time.time', return_value=now):
                        self.assertIsNone(cached_response(cache, url))

    def test_compressed_body_and_sensitive_headers_are_safe_for_idle_reads(self):
        from sonalore_app.paths import PRIVATE_ROOT
        url='/api/library?synthetic=compressed'
        body=json.dumps({'title':'隔离测试'}).encode()
        self.assertTrue(standby.save_response(url,200,[('Content-Encoding','gzip'),
                        ('Set-Cookie','synthetic-secret'),('Content-Type','application/json')],gzip.compress(body)))
        key=hashlib.sha256(url.encode()).hexdigest()
        folder=PRIVATE_ROOT/'services/http-cache'
        self.assertEqual((folder/(key+'.body')).read_bytes(),body)
        entry=json.loads((folder/(key+'.json')).read_text())
        self.assertNotIn('synthetic-secret',json.dumps(entry))
        if os.name == 'posix':  # Windows has no POSIX permission bits
            self.assertEqual(folder.stat().st_mode&0o777,0o700)
        self.assertFalse(standby.save_response(url,200,[('Content-Encoding','gzip')],
                                              gzip.compress(b'x'*(2*1024*1024+1))))

    def test_wake_deadlines_survive_exec_instead_of_resetting_backup_timer(self):
        drive=SimpleNamespace(next_run=0)
        with patch.dict(os.environ,{'SONALORE_WAKE_DEADLINES':json.dumps({'drive':time.time()+17})}):
            standby.restore_deadlines(drive)
            self.assertGreater(drive.next_run-time.monotonic(),16)
            self.assertLess(drive.next_run-time.monotonic(),18)
            self.assertNotIn('SONALORE_WAKE_DEADLINES',os.environ)

    def test_old_publisher_ack_cannot_suspend_new_changes(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);mode=root/'mode.json';status=root/'companion.json'
            mode.write_text(json.dumps({'pid':42,'mode':'active','at':2}))
            self.assertFalse(standby.companion_ready(status,mode,42))
            value={'qwenPid':42,'qwenGeneration':1,'status':'waiting_for_change'}
            status.write_text(json.dumps(value))
            self.assertFalse(standby.companion_ready(status,mode,42))
            value['qwenGeneration']=2
            for state,ready in [('syncing',False),('retry_scheduled',False),
                                ('waiting_for_change',True),('retry_on_next_change',True)]:
                value['status']=state;status.write_text(json.dumps(value))
                self.assertEqual(standby.companion_ready(status,mode,42),ready)


class ConditionalReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_course_responses_expire_before_standby_consumes_the_request(self):
        from sonalore_app.paths import PRIVATE_ROOT
        from sonalore_app.standby import cached_response

        cache = PRIVATE_ROOT / 'services/http-cache'
        generated = '2026-12-08T12:00:00+08:00'
        start = datetime.fromisoformat(generated).timestamp()

        async def application(scope, receive, send):
            await send({'type': 'http.response.start', 'status': 200,
                        'headers': [(b'content-type', b'application/json')]})
            await send({'type': 'http.response.body', 'body': json.dumps({'generated_at': generated}).encode()})

        async def send(message):
            pass

        activity = standby.Activity(application)
        for url in ['/course/api/pending?days=3', '/course/api/lessons?course=demo']:
            for suffix in ['', '&refresh=true']:
                path, query = (url + suffix).split('?')
                with patch('time.time', return_value=start + 90):
                    await activity({'type': 'http', 'method': 'GET', 'path': path,
                                    'query_string': query.encode()}, None, send)
                self.assertIn(url + suffix, activity.urls)
            with patch('time.time', return_value=start + 100):
                self.assertIsNotNone(cached_response(cache, url))
                self.assertIsNone(cached_response(cache, url + '&refresh=true'))
            with patch('time.time', return_value=start + 120):
                self.assertEqual(cached_response(cache, url) is None, 'pending' in url)
            with patch('time.time', return_value=start + 210):
                self.assertIsNone(cached_response(cache, url))

        midnight = datetime.fromisoformat('2026-12-09T00:00:00+08:00').timestamp()
        with patch('time.time', return_value=midnight - 10):
            standby.save_response(url, 200, [], b'{}')
        with patch('time.time', return_value=midnight):
            self.assertIsNone(cached_response(cache, url))

    async def test_browser_304_from_prior_runtime_is_warmed_before_sleep(self):
        async def application(scope,receive,send):
            await send({'type':'http.response.start','status':304,'headers':[(b'etag',b'prior-version')]})
            await send({'type':'http.response.body','body':b''})
        activity=standby.Activity(application)
        messages=[]
        async def receive():return {'type':'http.request','body':b''}
        async def send(message):messages.append(message)
        await activity({'type':'http','method':'GET','path':'/api/library',
                        'raw_path':b'/api/library','query_string':b'ids=synthetic&include_settings=false',
                        'headers':[(b'if-none-match',b'prior-version')]},receive,send)
        self.assertIn('/api/library?ids=synthetic&include_settings=false',activity.urls)
        self.assertEqual(activity.active,0)
        self.assertEqual(messages[0]['status'],304)


class StandbyWatchTests(unittest.TestCase):
    def test_refresh_standby_watch_updates_stamps_and_drops_deleted_files(self):
        from sonalore_app.http_runtime import _refresh_standby_watch
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            keep = root / 'real.txt'
            gone = root / 'gone.txt'
            keep.write_text('v1')
            gone.write_text('bye')
            standby_file = root / 'standby.json'
            standby_file.write_text(json.dumps({
                'watch': [
                    [str(keep), [0, 0]],
                    [str(gone), [1, 1]],
                ]
            }))
            gone.unlink()
            keep.write_text('v2-updated')
            _refresh_standby_watch(standby_file)
            updated = json.loads(standby_file.read_text())
            self.assertEqual(len(updated['watch']), 1)
            self.assertEqual(updated['watch'][0][0], str(keep))
            st = os.stat(keep)
            self.assertEqual(updated['watch'][0][1], [st.st_ino, st.st_mtime_ns])

    def test_raw_fs_skips_virtual_json_documents_when_database_is_loaded(self):
        from sonalore_app import database
        from sonalore_app.http_runtime import _raw_fs
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            real_file = root / 'real.md'
            real_file.write_text('# real')
            virtual_file = root / 'app-settings.json'
            database.get_db().write_json(virtual_file, {'synthetic': True})
            _, raw_scandir, _, raw_is_file = _raw_fs()
            self.assertTrue(raw_is_file(real_file))
            self.assertFalse(raw_is_file(virtual_file))
            with raw_scandir(str(root)) as entries:
                names = {entry.name for entry in entries}
            self.assertIn('real.md', names)
            self.assertNotIn('app-settings.json', names)


class IdleServerWakeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_skips_stale_inherited_socket_instead_of_crashing(self):
        import asyncio
        import errno
        import socket
        from contextlib import ExitStack
        from unittest.mock import AsyncMock
        import uvicorn
        from sonalore_app.http_runtime import IdleServer

        async def app(scope, receive, send):
            pass

        with ExitStack() as sockets:
            def handoff():
                connection, client = socket.socketpair()
                sockets.enter_context(client)
                return connection.detach()

            stale_fd = handoff()
            wake_fd = handoff()
            event_fd = handoff()
            config = uvicorn.Config(app, host='127.0.0.1', port=0, interface='asgi3')
            server = IdleServer(config)
            server.enabled = True
            server.lifespan = SimpleNamespace(state={})
            attached = []

            async def fake_connect(protocol_factory, sock):
                attached.append(sock.fileno())
                if sock.fileno() == stale_fd:
                    raise OSError(errno.EINVAL, 'Invalid argument')
                sock.close()

            loop = asyncio.get_running_loop()
            with (
                patch.object(uvicorn.Server, 'startup', new=AsyncMock()),
                patch.object(loop, 'connect_accepted_socket', side_effect=fake_connect),
                patch.object(server, 'event_stream', new=AsyncMock()) as event_stream,
                patch.dict(os.environ, {
                    'SONALORE_IDLE_FDS': f'{stale_fd},{stale_fd}',
                    'SONALORE_ACCEPTED_FD': str(wake_fd),
                    'SONALORE_EVENT_FDS': f'invalid,{event_fd},{event_fd}',
                }),
            ):
                await server.startup()
                await asyncio.sleep(0)

            for stream in server.event_sockets:
                sockets.enter_context(stream)
            self.assertEqual(attached, [stale_fd, wake_fd])
            with self.assertRaises(OSError):
                os.fstat(stale_fd)
            self.assertEqual([stream.fileno() for stream in server.event_sockets], [event_fd])
            event_stream.assert_awaited_once_with(server.event_sockets[0])
