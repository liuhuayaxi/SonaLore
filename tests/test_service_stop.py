from tests import isolation

import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
from sonalore_app import service_control as control


class ProcessStopTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'posix', 'TERM/KILL process-group semantics are POSIX-specific')
    def test_unresponsive_server_and_detached_child_are_killed_without_http(self):
        with tempfile.TemporaryDirectory() as raw:
            # A real process with the launcher's command, token, and a worker
            # in another process group. Neither process cooperates with TERM.
            Path(raw, 'uvicorn.py').write_text('''
import os, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
worker = subprocess.Popen([sys.executable, '-u', '-c',
    'import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(os.getpid(), flush=True); time.sleep(60)'],
    stdout=subprocess.PIPE, text=True, start_new_session=True)
print(worker.stdout.readline().strip(), flush=True)
time.sleep(60)
''')
            token = 'synthetic-stop-instance'
            process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app:app', '--host',
                '127.0.0.1', '--port', str(control.PORT)], cwd=raw, env={**os.environ, 'SONALORE_INSTANCE': token},
                stdout=subprocess.PIPE, text=True, start_new_session=True)
            child = int(process.stdout.readline())
            try:
                private = Path(raw) / 'private'
                queue_path = private / 'smartclass' / 'queue.json'
                queue_path.parent.mkdir(parents=True)
                queue_path.write_text(json.dumps({'paused': False, 'items': [
                    {'state': 'running', 'group': {'id': 'A'}, 'options': {'model': 'saved'}},
                    {'state': 'completed', 'group': {'id': 'B'}}]}))
                snapshot = control.process_snapshot()
                saved = {'pid': process.pid, 'token': token, 'started': snapshot[process.pid]['started']}
                start = time.monotonic()
                with patch.object(control, 'request', side_effect=TimeoutError) as request, \
                        patch.object(control, 'PRIVATE_ROOT', private):
                    control.stop_services({'workbench': saved, 'courses': saved})
                self.assertLess(time.monotonic() - start, 4)
                request.assert_called_once_with('workbench', '/api/service/request-stop', 'POST', token, timeout=.5)
                self.assertEqual(process.wait(timeout=1), -signal.SIGKILL)
                current = control.process_snapshot()
                self.assertTrue(child not in current or current[child]['state'].startswith('Z'))
                queue = json.loads(queue_path.read_text())
                self.assertTrue(queue['paused'])
                self.assertEqual(queue['items'][0]['state'], 'paused')
                self.assertEqual(queue['items'][0]['options'], {'model': 'saved'})
                self.assertEqual(queue['items'][1]['state'], 'completed')
            finally:
                for pid in (process.pid, child):
                    try: os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError: pass
                process.wait(timeout=2)
                process.stdout.close()

    @unittest.skipUnless(os.name == 'posix', 'ps is used on macOS and Linux only')
    def test_service_in_a_chinese_folder_is_recognised_as_our_own(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw) / '智能课堂 资料'
            folder.mkdir()
            python = folder / 'python'
            python.symlink_to(sys.executable)
            (folder / 'uvicorn.py').write_text('import time; print("ready", flush=True); time.sleep(60)')
            process = subprocess.Popen([str(python), '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1',
                '--port', str(control.PORT)], cwd=folder, env={**os.environ, 'SONALORE_INSTANCE': 'synthetic-token'},
                stdout=subprocess.PIPE, text=True, start_new_session=True)
            try:
                self.assertEqual(process.stdout.readline().strip(), 'ready')
                snapshot = control.process_snapshot()
                self.assertTrue(control.owned_process({'pid': process.pid, 'token': 'synthetic-token'}, snapshot))
                with self.assertRaisesRegex(RuntimeError, '启动标识不匹配'):
                    control.owned_process({'pid': process.pid, 'token': 'other'}, snapshot)
            finally:
                process.kill()
                process.wait(timeout=2)
                process.stdout.close()

    def test_stale_pid_or_wrong_token_is_never_signalled(self):
        pid = os.getpid()
        snapshot = control.process_snapshot()
        with patch.object(control, 'process_snapshot', return_value=snapshot), patch.object(control.os, 'kill') as kill:
            with self.assertRaisesRegex(RuntimeError, '路径不匹配'):
                control.stop_services({'workbench': {'pid': pid, 'token': 'wrong'}})
            with self.assertRaisesRegex(RuntimeError, '标识已变化'):
                control.stop_services({'workbench': {'pid': pid, 'token': 'wrong', 'started': 'old'}})
            kill.assert_not_called()

    def test_journal_keeps_user_pause_reason(self):
        with tempfile.TemporaryDirectory() as raw:
            private = Path(raw)
            queue_path = private / 'smartclass' / 'queue.json'
            queue_path.parent.mkdir(parents=True)
            for before, reason in (({'paused': True, 'paused_reason': 'user'}, 'user'),
                                   ({'paused': False}, 'service')):
                queue_path.write_text(json.dumps({**before, 'items': [{'state': 'queued', 'group': {'id': 'A'}}]}))
                saved = {'pid': 4242, 'token': 't'}
                with patch.object(control, 'PRIVATE_ROOT', private), \
                        patch.object(control, 'process_snapshot', return_value={}), \
                        patch.object(control, 'owned_process', return_value=True), \
                        patch.object(control, 'request', side_effect=TimeoutError), \
                        patch.object(control, 'terminate_processes', return_value=False):
                    control.stop_services({'workbench': saved})
                queue = json.loads(queue_path.read_text())
                self.assertTrue(queue['paused'])
                self.assertEqual(queue['paused_reason'], reason)
                self.assertEqual(queue['items'][0]['state'], 'paused')

    def test_windows_process_already_exiting_is_not_an_error(self):
        snapshot = {7: {'parent': 1, 'started': 'a', 'state': 'S', 'command': ''}}
        snapshots = iter([snapshot, snapshot, {}])
        with patch.object(control, 'WINDOWS', True), \
                patch.object(control, 'request_console_break', return_value=False), \
                patch.object(control, 'process_snapshot', side_effect=lambda: next(snapshots, {})), \
                patch.object(control.os, 'kill', side_effect=PermissionError(13, 'Access is denied')):
            self.assertFalse(control.terminate_processes({7}, dict(snapshot), grace_seconds=1))

        winerror_87 = OSError(22, 'The parameter is incorrect')
        winerror_87.winerror = 87
        snapshots = iter([snapshot, snapshot, {}])
        with patch.object(control, 'WINDOWS', True), \
                patch.object(control, 'request_console_break', return_value=False), \
                patch.object(control, 'process_snapshot', side_effect=lambda: next(snapshots, {})), \
                patch.object(control.os, 'kill', side_effect=winerror_87):
            self.assertFalse(control.terminate_processes({7}, dict(snapshot), grace_seconds=1))

    def test_explicit_start_epoch_after_stop_is_not_cancelled_by_parent_process_time(self):
        with tempfile.TemporaryDirectory() as raw:
            run = Path(raw) / 'services'
            run.mkdir(parents=True)
            control._record_stop_request(run)
            after_stop = time.time() + 0.05
            with patch.dict(os.environ, {'SONALORE_START_EPOCH': str(after_stop)}), \
                    patch.object(control, 'WINDOWS', True), \
                    patch.object(control.time, 'time', return_value=after_stop + 0.01):
                epoch = control._launch_epoch()
            self.assertGreaterEqual(epoch, after_stop)
            self.assertFalse(control._stop_requested_since(run, epoch))

    def test_missing_process_is_already_stopped(self):
        with patch.object(control, 'process_snapshot', return_value={}), patch.object(control.os, 'kill') as kill:
            control.stop_services({'workbench': {'pid': 12345, 'token': 'old'}})
            kill.assert_not_called()

    def test_stop_cancels_prelaunch_and_inflight_start_without_orphan_processes(self):
        with tempfile.TemporaryDirectory() as raw:
            private = Path(raw) / 'private'
            run = private / 'services'
            run.mkdir(parents=True)
            epoch = time.time() - 1.0
            with patch.object(control, 'PRIVATE_ROOT', private), \
                    patch.dict(os.environ, {'SONALORE_START_EPOCH': str(epoch)}), \
                    patch.object(sys, 'argv', ['service_control', 'stop']):
                control.main()
            with patch.object(control, 'PRIVATE_ROOT', private), \
                    patch.dict(os.environ, {'SONALORE_START_EPOCH': str(epoch)}), \
                    patch.object(sys, 'argv', ['service_control', 'start']), \
                    patch.object(control.subprocess, 'Popen') as popen:
                with self.assertRaises(control.StartupCancelled):
                    control.main()
                popen.assert_not_called()

            # In-flight start: stop arrives while health check is polling.
            (run / 'stop.json').unlink(missing_ok=True)
            fresh_epoch = time.time()
            fake_proc = unittest.mock.MagicMock(pid=8888, poll=lambda: None)
            stopped_instances = []
            health_calls = 0

            def fake_health(_name):
                nonlocal health_calls
                health_calls += 1
                if health_calls >= 3:
                    control._record_stop_request(run)
                return None

            with patch.object(control, 'PRIVATE_ROOT', private), \
                    patch.object(control, 'ROOT', Path(raw)), \
                    patch.object(control.sys, 'platform', 'win32'), \
                    patch.dict(os.environ, {'SONALORE_START_EPOCH': str(fresh_epoch)}), \
                    patch.object(sys, 'argv', ['service_control', 'start']), \
                    patch.object(control, 'cleanup_legacy_course_listener'), \
                    patch.object(control, 'health', side_effect=fake_health), \
                    patch.object(control.subprocess, 'Popen', return_value=fake_proc), \
                    patch.object(control, 'process_snapshot', return_value={8888: {'parent': 1, 'state': 'S', 'started': '1.0'}}), \
                    patch.object(control, 'stop_services', side_effect=lambda inst, **kw: stopped_instances.append(inst)):
                with self.assertRaises(control.StartupCancelled):
                    control.main()
            self.assertEqual(len(stopped_instances), 1)
            self.assertEqual(stopped_instances[0]['workbench']['pid'], 8888)
            self.assertFalse((run / 'instances.json').exists())

    def test_windows_venv_launcher_parent_is_terminated_with_server_child(self):
        snapshot = {
            100: {'parent': 1, 'started': '10.0', 'state': 'S'},
            200: {'parent': 100, 'started': '10.1', 'state': 'S'},
        }
        saved = {'pid': 200, 'launcher_pid': 100, 'launcher_started': '10.0', 'token': 'tok', 'started': '10.1'}
        with patch.object(control, 'process_snapshot', return_value=snapshot), \
                patch.object(control, 'owned_process', return_value=True), \
                patch.object(control, 'request', side_effect=TimeoutError), \
                patch.object(control, 'terminate_processes', return_value=False) as terminate:
            control.stop_services({'workbench': saved, 'courses': saved})
        self.assertEqual(terminate.call_args.args[0], {100, 200})


class RequestStopTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_work_does_not_veto_exit_and_queue_is_persisted(self):
        import app
        service = app.smartclass_service
        queue = {'paused': False, 'items': [{'group': {'id': 'A'}, 'state': 'running'}]}
        with patch.dict(os.environ, {'SONALORE_INSTANCE': 'test-stop'}), \
                patch.object(app.model_manager, 'active_jobs', 1), \
                patch.object(app, 'service_draining', False), \
                patch.object(app.library_watch, 'draining', False), \
                patch.object(service, 'service_draining', False), \
                patch.object(service, 'queue_state', queue), \
                patch.object(service, 'save_queue') as save, patch.object(service, 'save_imports'):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url=control.BASE_URL) as client:
                denied = await client.post('/api/service/request-stop')
                self.assertEqual(denied.status_code, 403)
                response = await client.post('/api/service/request-stop', headers={'X-SonaLore-Control': 'test-stop'})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(app.service_draining)
            self.assertTrue(service.service_draining)
            self.assertTrue(queue['paused'])
            self.assertEqual(queue['items'][0]['state'], 'paused')
            save.assert_called_once()
        service.stop_event.clear()
