import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('sonalore_cli', Path(__file__).resolve().parents[1] / 'scripts' / 'sonalore.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

PENDING = {'items': [{'group_id': 'g1', 'course_key': 'k', 'course_name': '激光原理', 'teacher': '甲', 'date': '2026-11-27',
                      'start': '2026-11-27 08:00:00', 'stop': '2026-11-27 09:35:00', 'title': 'T', 'periods': 2, 'duration': 5700}],
           'hidden': [{'group_id': 'g2', 'course_name': '习概', 'date': '2026-11-26', 'start': '2026-11-26 08:00:00',
                       'stop': '2026-11-26 09:35:00', 'hidden_reason': '排除课程'}]}


def run(argv, responses):
    calls = []
    def fake(method, path, body=None, **kw):
        calls.append((method, path, body))
        value = responses(method, path)
        if isinstance(value, Exception):
            raise value
        return value
    out = io.StringIO()
    with mock.patch.object(cli, 'http', fake), contextlib.redirect_stdout(out):
        try:
            code = cli.main(argv)
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), calls


class CliTests(unittest.TestCase):
    def test_load_session_fallback_uses_the_checkout_settings(self):
        with tempfile.TemporaryDirectory() as raw:
            checkout = Path(raw)
            (checkout / 'app-settings.json').write_text('{"storage_root": "course-library"}')
            lesson = checkout / 'course-library' / '课程' / '上课录音' / '课次'
            lesson.mkdir(parents=True)
            (lesson / 'session.json').write_text('{"id": "lesson-id"}')
            with mock.patch.object(cli, 'LIVE_ROOT', checkout), mock.patch.dict(cli.os.environ, {}, clear=True), \
                 mock.patch.object(cli, 'http', side_effect=cli.ApiError(404)):
                self.assertEqual(cli.load_session('lesson-id'), {'id': 'lesson-id'})

    def test_client_header_per_router(self):
        self.assertEqual(cli.client_header('/api/tasks/bulk-action'), 'task-center')
        self.assertEqual(cli.client_header('/course/api/import'), 'smartclass')
        self.assertEqual(cli.client_header('/api/library'), '')

    def test_pending_prints_items_and_hidden(self):
        code, out, _ = run(['pending'], lambda m, p: PENDING)
        self.assertEqual(code, 0)
        self.assertIn('待导入 1 节', out)
        self.assertIn('排除课程', out)

    def test_pending_404_message(self):
        code, out, _ = run(['pending'], lambda m, p: cli.ApiError(404))
        self.assertIn('/course/api/pending', str(code))

    def test_import_dry_run_does_not_post(self):
        _, out, calls = run(['import'], lambda m, p: PENDING)
        self.assertIn('dry-run', out)
        self.assertTrue(all(c[0] == 'GET' for c in calls))

    def test_import_yes_posts_ids(self):
        _, _, calls = run(['import', '--yes'], lambda m, p: PENDING if m == 'GET' else {'started': True})
        self.assertIn(('POST', '/course/api/import', {'ids': ['g1']}), calls)

    def test_resume_selects_failed_and_dry_run(self):
        snap = {'tasks': [{'id': 'a', 'type': 'summary', 'status': 'failed', 'actions': ['retry', 'cancel']},
                          {'id': 'b', 'type': 'upload', 'status': 'interrupted', 'actions': ['continue']},
                          {'id': 'c', 'type': 'summary', 'status': 'completed', 'actions': []}]}
        self.assertEqual([(t['id'], a) for t, a in cli.resumable(snap)], [('a', 'retry'), ('b', 'continue')])
        _, out, calls = run(['resume'], lambda m, p: snap)
        self.assertIn('dry-run', out)
        self.assertEqual({c[0] for c in calls}, {'GET'})
        _, _, calls = run(['resume', '--yes'], lambda m, p: snap if m == 'GET' else {'accepted': 1, 'requested': 1, 'results': []})
        self.assertIn(('POST', '/api/tasks/bulk-action', {'action': 'retry', 'items': [{'id': 'a'}]}), calls)

    def test_follow_waits_until_idle(self):
        busy = {'tasks': [{'type': 'summary', 'status': 'running', 'title': 'x', 'progress': 5}]}
        seq = iter([busy, busy, {'tasks': []}])
        with mock.patch.object(cli, 'SLEEP', lambda s: None):
            code, out, _ = run(['follow'], lambda m, p: next(seq))
        self.assertEqual(code, 0)
        self.assertIn('已结束', out)

    def test_push_dry_run_and_skip_unknown_operation(self):
        lib = {'records': [{'id': 'r1', 'ideashell_sync': {'status': 'local_changes'}},
                           {'id': 'r2', 'ideashell_sync': {'status': 'synced'}}], 'next_offset': None}
        _, out, calls = run(['push', '--local-changes'], lambda m, p: lib)
        self.assertIn('r1', out)
        self.assertNotIn('r2', out)
        self.assertTrue(all(c[0] == 'GET' for c in calls))
        sess = {'session': {'title': 't', 'ideashell_sync': {'status': 'local_changes', 'create_operation': {'status': 'unknown'}}}}
        with mock.patch.object(cli, 'http', lambda *a, **k: sess):
            self.assertIn('skip', cli.push_one('r1')[1])

    def test_push_preview_then_push_keeps_mode_without_audio(self):
        sess = {'session': {'title': 't', 'ideashell_sync': {'status': 'local_changes', 'content_mode': 'note_only', 'server_url': 'https://s'}}}
        def fake(method, path, body=None, **kw):
            if method == 'GET':
                return sess
            if path.endswith('/preview'):
                self.assertEqual((body['content_mode'], body['include_audio']), ('note_only', False))
                return {'digest': 'd', 'assets_digest': 'a'}
            self.assertEqual((body['preview_digest'], body['assets_digest']), ('d', 'a'))
            return {'synced': True}
        with mock.patch.object(cli, 'http', fake):
            self.assertEqual(cli.push_one('r1')[1], 'OK')

    def test_push_stops_on_unknown_operation_after_error(self):
        state = {'n': 0}
        def fake(method, path, body=None, **kw):
            if method == 'GET':
                op = 'unknown' if state['n'] else 'confirmed'
                return {'session': {'title': 't', 'ideashell_sync': {'status': 'local_changes', 'create_operation': {'status': op}}}}
            state['n'] += 1
            raise cli.ApiError(502, 'bad')
        with mock.patch.object(cli, 'http', fake):
            result = cli.push_one('r1', sleep=lambda s: None)
        self.assertTrue(result[1].startswith('stop'))
        self.assertEqual(state['n'], 1)

    def test_doctor_groups_errors_since_last_start(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / 'server.log'
            log.write_text('ERROR old failure 1\nINFO: Started server process [1]\nERROR boom 123\nERROR boom 456\nINFO ok\n')
            self.assertEqual(cli.server_log_errors(log), [('ERROR boom #', 2)])

    def test_add_audio_dry_run_and_payload(self):
        with tempfile.TemporaryDirectory() as d:
            audio = Path(d) / 'a.m4a'
            audio.write_bytes(b'xx')
            code, out, calls = run(['add-audio', str(audio), '--course', '激光原理', '--date', '2026-11-27', '--start', '08:00'], lambda m, p: {})
            self.assertEqual(calls, [])
            self.assertIn('2026-11-27T09:35:00+08:00', out)
            body, ctype = cli.multipart({'config_json': '{}'}, 'a.m4a', b'xx')
            self.assertIn(b'name="file"; filename="a.m4a"', body)
            self.assertIn('boundary=', ctype)

    def test_build_course_time_validation(self):
        with self.assertRaises(SystemExit):
            cli.build_course_time('2026-11-27', '10:00', '09:00')


if __name__ == '__main__':
    unittest.main()
