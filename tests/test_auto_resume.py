import tests.isolation  # noqa: F401
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from qwen_asr_app import auto_resume
from qwen_asr_app.auto_resume import AutoResume, eligible


def task(ident, status='interrupted', type='summary', family='ai', error_kind='service_restart', actions=('continue', 'retry')):
    return {'id': ident, 'type': type, 'family': family, 'status': status, 'error_kind': error_kind, 'actions': list(actions)}


class Harness:
    def __init__(self, tasks, fail=None):
        self.tasks, self.calls, self.fail = tasks, [], fail or {}
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / 'ledger.json'

    def snapshot(self):
        return {'tasks': self.tasks}

    async def perform(self, payload, tasks):
        if payload['id'] in self.fail:
            raise self.fail[payload['id']]
        self.calls.append((payload['id'], payload['action']))

    def make(self, busy=lambda: False):
        return AutoResume(self.snapshot, self.perform, busy, path=self.path, delay=0, gap=0, recheck=0)


class AutoResumeTests(unittest.IsolatedAsyncioTestCase):
    def test_eligibility_excludes_user_and_real_failures(self):
        self.assertTrue(eligible(task('a')))
        self.assertFalse(eligible(task('a', status='paused')))
        self.assertFalse(eligible(task('a', status='cancelled')))
        self.assertFalse(eligible(task('a', status='failed')))
        self.assertFalse(eligible(task('a', error_kind='provider_quota')))
        self.assertFalse(eligible(task('a', type='course_queue', family='asr')))
        self.assertTrue(eligible(task('u', type='upload', family='asr', error_kind='')))
        self.assertFalse(eligible(task('a', actions=('retry',))))

    async def test_resumes_once_and_prunes(self):
        h = Harness([task('summary:1'), task('refinement:2', status='paused'), task('upload:3', type='upload', family='asr', error_kind='')])
        runner = h.make()
        self.assertFalse(await runner.once())
        self.assertEqual([c[0] for c in h.calls], ['summary:1', 'upload:3'])
        self.assertEqual(await runner.once(), False)
        self.assertEqual(len(h.calls), 2)
        self.assertEqual(set(h.make().ledger()), {'summary:1', 'upload:3'})
        h.tasks[0]['status'] = 'completed'
        await h.make().once()
        self.assertEqual(set(h.make().ledger()), {'upload:3'})

    async def test_busy_defers_and_conflict_retries(self):
        h = Harness([task('summary:1')], fail={'summary:1': HTTPException(409, 'busy')})
        self.assertTrue(await h.make(busy=lambda: True).once())
        self.assertEqual(h.calls, [])
        self.assertTrue(await h.make().once())
        self.assertNotIn('summary:1', h.make().ledger())
        h.fail.clear()
        self.assertFalse(await h.make().once())
        self.assertEqual(h.calls, [('summary:1', 'continue')])

    async def test_failure_is_not_repeated(self):
        h = Harness([task('summary:1')], fail={'summary:1': HTTPException(400, 'x')})
        self.assertFalse(await h.make().once())
        h.fail.clear()
        await h.make().once()
        self.assertEqual(h.calls, [])

    async def test_kill_switch(self):
        h = Harness([task('summary:1')])
        with mock.patch.dict(os.environ, {'QWEN_ASR_AUTO_RESUME': '0'}):
            await h.make().run()
        self.assertEqual(h.calls, [])


if __name__ == '__main__':
    unittest.main()
