from tests import isolation

import asyncio
import unittest
import json
import tempfile
import threading
import types
from pathlib import Path
from datetime import datetime
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from sonalore_app import smartclass_pending as rules_mod
from sonalore_app import smartclass_service as service

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=rules_mod.TZ)


def group(ident, name='光电子学', date='2026-11-28', start='08:00', stop='09:35', status='new', key='k1'):
    return {'id': ident, 'course_key': key, 'course_name': name, 'teacher': 't', 'date': date,
            'start': f'{date} {start}:00', 'stop': f'{date} {stop}:00', 'title': name, 'periods': ['1', '2'],
            'duration': 5000, 'import_status': status}


class RuleTests(unittest.TestCase):
    def split(self, groups, rules=None, local=(), days=3):
        return rules_mod.split_pending(groups, days, rules or rules_mod.clean_rules({}), set(local), NOW)

    def test_window_status_and_ended(self):
        items, hidden = self.split([group('a'), group('old', date='2026-11-20'), group('done', status='completed'),
                                    group('live', date='2026-11-29', start='11:00', stop='13:00'),
                                    group('today', date='2026-11-29', start='08:00', stop='09:35')])
        self.assertEqual([i['group_id'] for i in items], ['today', 'a'])
        self.assertEqual(hidden, [])

    def test_real_import_status_objects_are_read(self):
        # lesson_import_statuses returns objects, not bare strings.
        real = lambda state: {'state': state, 'label': '', 'detail': '', 'completed': 0, 'total': 2, 'periods': []}
        items, _ = self.split([group('a', status=real('new')), group('b', status=real('completed'))])
        self.assertEqual([i['group_id'] for i in items], ['a'])

    def test_alternating_week_rule(self):
        name = '微型计算机原理与接口技术'
        skipped = group('s', name, '2026-11-26', '15:35', '17:10')
        kept = group('k', name, '2026-11-19', '15:35', '17:10')
        items, hidden = self.split([skipped, kept], days=14)
        self.assertEqual([i['group_id'] for i in items], ['k'])
        self.assertEqual(hidden[0]['hidden_reason'], 'rule')

    def test_user_hides_and_local_recording(self):
        rules = rules_mod.clean_rules({'hidden_groups': ['a'], 'hidden_courses': ['k2']})
        items, hidden = self.split([group('a'), group('b', key='k2'), group('c', name='通信原理C（混合式）'), group('d')],
                                   rules, local=[(rules_mod.norm_name('通信原理 C'), '2026-11-28')])
        self.assertEqual([i['group_id'] for i in items], ['d'])
        self.assertEqual({h['group_id']: h['hidden_reason'] for h in hidden},
                         {'a': 'user_lesson', 'b': 'user_course', 'c': 'local_recording'})

    def test_exclusions_and_validation(self):
        rules = rules_mod.clean_rules({})
        self.assertTrue(rules_mod.course_excluded({'key': 'x', 'CourseName': '就业指导'}, rules))
        self.assertTrue(rules_mod.course_excluded({'key': 'replays:950b05c5fefb1407d701', 'CourseName': '物理光学'}, rules))
        with self.assertRaises(ValueError):
            rules_mod.clean_rules({'hidden_groups': 'x'})


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.saved = dict(service.queue_state)
        self.addCleanup(lambda: (service.queue_state.clear(), service.queue_state.update(self.saved)))

    def test_stale_pause_cleared_when_all_done(self):
        service.queue_state.update(items=[{'state': 'completed', 'group': {'id': 'a'}}], paused=True, paused_reason='user')
        service.settle_queue_pause()
        self.assertFalse(service.queue_state['paused'])
        self.assertNotIn('paused_reason', service.queue_state)

    def test_only_service_pause_auto_resumes(self):
        item = {'state': 'paused', 'group': {'id': 'a'}}
        service.queue_state.update(items=[item], paused=True, paused_reason='user')
        with patch.object(service, 'save_queue'):
            service.auto_resume_service_pause()
            self.assertTrue(service.queue_state['paused'])
            service.queue_state['paused_reason'] = 'service'
            service.auto_resume_service_pause()
        self.assertFalse(service.queue_state['paused'])
        self.assertEqual(item['state'], 'queued')

    def test_stop_records_reason(self):
        service.queue_state.update(items=[], paused=False)
        with patch.object(service, 'save_queue'), patch.object(service, 'save_imports'):
            asyncio.run(service.stop('service'))
        self.assertEqual(service.queue_state['paused_reason'], 'service')
        service.stop_event.clear()

    def test_service_stop_keeps_user_pause(self):
        item = {'state': 'paused', 'group': {'id': 'a'}}
        service.queue_state.update(items=[item], paused=True, paused_reason='user')
        with patch.object(service, 'save_queue'), patch.object(service, 'save_imports'):
            asyncio.run(service.stop('service'))
            self.assertEqual(service.queue_state['paused_reason'], 'user')
            service.auto_resume_service_pause()
        self.assertTrue(service.queue_state['paused'])
        self.assertEqual(item['state'], 'paused')
        # A later user pause still replaces a service pause.
        service.queue_state.update(paused_reason='service')
        with patch.object(service, 'save_queue'), patch.object(service, 'save_imports'):
            asyncio.run(service.stop('user'))
        self.assertEqual(service.queue_state['paused_reason'], 'user')
        service.stop_event.clear()


class EndpointTests(unittest.TestCase):
    def test_import_reloads_course_when_groups_missing(self):
        service.group_rows.clear()
        service.course_rows['k1'] = {'key': 'k1', 'CourseName': 'x'}
        self.addCleanup(service.course_rows.pop, 'k1', None)
        async def load(course, provider_id):
            service.group_rows['g1'] = group('g1')
        with patch.object(service, 'load_course_groups', side_effect=load) as loader, \
                patch.dict(service.status, {'identity': {'name': 'n'}}), patch.object(service, 'job', None):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(service.start_import(service.Selection(ids=['zzz'], course='k1')))
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertEqual(loader.call_count, 1)
        service.group_rows.clear()

    def test_restart_before_submit_keeps_an_account_bound_retryable_task(self):
        from sonalore_app import course_tasks
        lesson = group('lesson-a')
        lesson['videos'] = [{'NewID': 'source-video'}]
        with tempfile.TemporaryDirectory() as root, \
                patch.object(service, 'STATE_DIR', Path(root)/'smartclass'), \
                patch.object(course_tasks, 'PRIVATE_ROOT', Path(root)), \
                patch.object(service, 'imports', {}), patch.object(service, 'group_rows', {}), \
                patch.object(service, 'course_rows', {}), patch.object(service, 'job', None), \
                patch.object(service.client, 'username', 'account-a'), \
                patch.object(service, 'queue_state', {'owner':'account-a', 'items':[], 'paused':False}), \
                patch.dict(service.status, {'state':'connecting', 'identity':None}):
            service.remember_selections('k1', [lesson])
            request = service.Selection(ids=['lesson-a'], course='k1', account='account-a')
            result = asyncio.run(service.start_import(request))
            self.assertTrue(result['deferred'])
            asyncio.run(service.start_import(request))
            saved = json.loads((service.STATE_DIR/'queue.json').read_text())
            self.assertEqual(len(saved['items']), 1)
            task, = course_tasks.course_tasks()
            self.assertIn('retry', task['actions'])
            self.assertEqual(task['course_items'][0]['title'], lesson['title'])
            with self.assertRaises(HTTPException):
                asyncio.run(service.start_import(service.Selection(ids=['lesson-a'], course='k1', account='account-b')))
            with patch.object(service, 'queue_state', saved), patch.object(service, 'load_courses', AsyncMock()), \
                    patch.object(service, 'load_course_groups', AsyncMock(return_value=[lesson])), \
                    patch.object(service, 'import_group', AsyncMock()) as process, \
                    patch.object(service, 'import_completed_hooks', []), \
                    patch.object(service, 'stop_event', threading.Event()), \
                    patch.object(service, 'queue_wakeup', asyncio.Event()):
                asyncio.run(service.run_queue())
            process.assert_awaited_once()
            self.assertEqual(process.await_args.args[0]['videos'], lesson['videos'])
            self.assertEqual(course_tasks.course_tasks(), [])

    def test_pending_requires_login(self):
        with patch.dict(service.status, {'identity': None}):
            with self.assertRaises(HTTPException) as ctx:
                asyncio.run(service.pending(3))
        self.assertEqual(ctx.exception.status_code, 400)

    def test_bilibili_resolve_isolated_from_njupt_courses_and_pending(self):
        class _FakeBiliProvider:
            provider_id = 'bilibili'
            short_label = 'B站'
            kind = 'url_input'
            capabilities = {'supports_pending': False}

            def resolve_query(self, query, *, category=''):
                return [{
                    'id': 'bili-g1',
                    'course_key': 'bilibili:BV1xx',
                    'course_name': category or 'B站课程',
                    'title': 'P1 导论',
                    'teacher': 'UP',
                    'provider_id': 'bilibili',
                    'videos': [{'NewID': 'BV1xx_p1', 'NodeName': 'P1'}],
                }]

        njupt_course = {'key': 'njupt-k1', 'CourseName': '信号与系统', 'CourseID': '1', 'TeacherID': '2', 'ClassID': '3', 'provider_id': 'njupt_smartclass'}
        fake_store = types.SimpleNamespace(list_records=lambda: [])
        orig_get_provider = service.get_provider
        with patch.object(service.app.state, 'recording_store', fake_store, create=True), \
             patch.object(service, 'course_rows', {'njupt-k1': njupt_course}), \
             patch.object(service, 'provider_courses', {}), \
             patch.object(service, 'provider_groups', {}), \
             patch.object(service, 'group_rows', {}), \
             patch.object(service, 'pending_cache', {}), \
             patch.object(service, 'get_provider', side_effect=lambda pid: _FakeBiliProvider() if pid == 'bilibili' else orig_get_provider(pid)), \
             patch.dict(service.status, {'identity': {'name': 'n'}, 'account_revision': 1}), \
             patch.object(service, 'load_course_groups', AsyncMock(return_value=[])) as loader:
            resolved = asyncio.run(service.resolve_provider_url(service.ResolveUrlRequest(provider_id='bilibili', query='BV1xx')))
            self.assertEqual(len(resolved['groups']), 1)
            self.assertNotIn('bilibili:BV1xx', service.course_rows)
            self.assertIn('bili-g1', service.provider_groups.get('bilibili', {}))
            res = asyncio.run(service.pending(3, refresh=True))
            self.assertIn('items', res)
            loader.assert_awaited_once_with('njupt-k1', 'njupt_smartclass')

    def test_generic_catalog_provider_courses_and_lessons_without_njupt_client(self):
        class _FakeCatalogProvider:
            provider_id = 'demo_uni'
            short_label = '示范大学'
            kind = 'catalog'
            capabilities = {'supports_pending': False}

            def ensure_session(self):
                return {'name': 'demo'}

            def list_courses(self, term=None):
                return [{'key': 'demo:c1', 'course_name': '离散数学', 'teacher': '王老师', 'video_total': 1}]

            def list_lessons(self, course_key):
                return [{'id': 'demo-l1', 'course_key': course_key, 'title': '第一讲', 'videos': [{'NewID': 'v1', 'NodeName': '1'}]}]

        fake_store = types.SimpleNamespace(list_records=lambda: [])
        with patch.object(service.app.state, 'recording_store', fake_store, create=True), \
             patch.object(service, 'provider_courses', {}), \
             patch.object(service, 'provider_groups', {}), \
             patch.object(service, 'group_rows', {}), \
             patch.object(service, 'get_provider', side_effect=lambda pid: _FakeCatalogProvider() if pid == 'demo_uni' else None), \
             patch.object(service.client, 'videos', side_effect=AssertionError('NJUPT client should not be called')):
            asyncio.run(service.load_courses(provider_id='demo_uni'))
            self.assertEqual(service.provider_courses['demo_uni']['demo:c1']['CourseName'], '离散数学')
            lessons_res = asyncio.run(service.lessons('demo:c1', provider_id='demo_uni'))
            self.assertEqual(len(lessons_res['groups']), 1)
            self.assertEqual(lessons_res['groups'][0]['id'], 'demo-l1')

    def test_slides_only_completed_lesson_can_upgrade_to_full_asr(self):
        lesson = group('lesson-upgrade')
        lesson['videos'] = [{'NewID': 'v-up'}]
        qstate = {
            'owner': 'acc',
            'paused': False,
            'items': [{
                'group': lesson,
                'state': 'completed',
                'options': {'import_mode': 'slides_only'},
            }],
        }
        imp = {
            'lesson-upgrade': {
                'id': 'lesson-upgrade',
                'state': 'completed',
                'import_mode': 'slides_only',
                'vga': {'status': 'completed'},
            }
        }
        with patch.object(service, 'queue_state', qstate), \
             patch.object(service, 'imports', imp), \
             patch.object(service, 'group_rows', {'lesson-upgrade': lesson}), \
             patch.object(service, 'course_rows', {}), \
             patch.object(service, 'save_queue'), \
             patch.object(service, 'save_imports'), \
             patch.object(service, 'job', None), \
             patch.dict(service.status, {'identity': None, 'state': 'idle'}):
            res = asyncio.run(service.start_import(service.Selection(ids=['lesson-upgrade'], import_mode='audio_asr_plus_vga')))
        self.assertEqual(res['added'], ['lesson-upgrade'])
        self.assertEqual(qstate['items'][0]['options']['import_mode'], 'audio_asr_plus_vga')


if __name__ == '__main__':
    unittest.main()
