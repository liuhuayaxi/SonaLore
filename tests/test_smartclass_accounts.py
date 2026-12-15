from tests import isolation

import os
import asyncio
import json
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from sonalore_app import smartclass_service as service
from sonalore_app.smartclass import LoginRequired, SavedAccounts, SmartClassClient


class AccountSwitchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.client = SmartClassClient(self.root)
        self.addCleanup(self.client.close)
        for name, value in {
            'client': self.client, 'STATE_DIR': self.root, 'platform_lock': asyncio.Lock(),
            'status': {}, 'course_rows': {}, 'group_rows': {}, 'pending_cache': {},
            'imports': {}, 'job': None, 'catalog_job': None, 'queue_state': {'items': []},
        }.items():
            stack.enter_context(patch.object(service, name, value))
        # The old profile and queue exist before the multi-account update.
        (self.root / 'credentials.json').write_text(json.dumps({'username': 'A', 'password': 'old-secret'}))

        def authenticate(candidate, username, password):
            if password == 'invalid-secret':
                raise LoginRequired('登录失败')
            candidate.user = {'Name': username}
            candidate.http.cookies.set('session', username)
            return {'name': username}
        stack.enter_context(patch.object(SmartClassClient, '_authenticate', authenticate))

    async def test_switch_roundtrip_preserves_passwords_catalog_isolation_and_queue(self):
        service.queue_state['items'] = [{'state': 'paused', 'group': {'id': 'lesson', 'title': 'A lesson'}}]
        service.queue_state['paused'] = True
        service.course_rows['old'] = {}; service.group_rows['old'] = {}; service.pending_cache[3] = {}
        await service.connect('B', 'second-secret', True, replay_only=True)
        self.assertEqual(self.client.http.cookies.get('session'), 'B')
        self.assertEqual(self.client.username, 'B')
        self.assertEqual(service.queue_view()['items'], [])
        self.assertFalse(service.course_rows or service.group_rows or service.pending_cache)
        accounts = SavedAccounts(self.root)
        self.assertEqual(accounts.credentials(), ('B', 'second-secret'))
        self.assertEqual(accounts.credentials('A'), ('A', 'old-secret'))
        if os.name == 'posix':  # Windows has no POSIX permission bits
            self.assertEqual(accounts.path.stat().st_mode & 0o777, 0o600)
        view = await service.get_status()
        self.assertEqual([a['username'] for a in view['saved_accounts']], ['A', 'B'])
        self.assertNotIn('secret', json.dumps(view))
        await service.reconnect(service.ReconnectOptions(username='A', replay_only=True))
        await service.job
        self.assertEqual(SavedAccounts(self.root).preferred, 'A')
        self.assertEqual(self.client.http.cookies.get('session'), 'A')
        self.assertEqual(service.queue_view()['items'][0]['id'], 'lesson')
        self.assertTrue(service.queue_view()['paused'])

    async def test_failure_temporary_login_and_forget_never_restore_another_users_password(self):
        await service.connect('A', 'old-secret', True, replay_only=True)
        await service.connect('B', 'invalid-secret', True)
        self.assertEqual(self.client.username, 'A')
        self.assertEqual(service.status['state'], 'error')
        self.assertEqual(SavedAccounts(self.root).public(), [{'username': 'A', 'name': 'A'}])
        await service.connect('B', 'temporary-secret', False, replay_only=True)
        self.assertEqual(SavedAccounts(self.root).credentials(), ('A', 'old-secret'))
        with patch.object(self.client, 'request', return_value=Mock(text='expired')), patch.object(self.client, 'login') as login:
            with self.assertRaises(LoginRequired):
                self.client.ensure_login()
            login.assert_not_called()
        await service.forget_account(service.SavedAccountSelection(username='A'))
        self.assertFalse((await service.get_status())['credentials_saved'])
        with self.assertRaises(HTTPException):
            await service.reconnect(service.ReconnectOptions(username='A'))

    async def test_startup_login_with_preferred_account_allows_standby(self):
        import app
        with patch.multiple(service, load_courses=AsyncMock(), defaults=AsyncMock(),
                            stop_event=Mock(), queue_wakeup=asyncio.Event()):
            async with service.lifespan(Mock()):
                await service.job
                self.assertTrue(service.status['authenticated'])
                self.assertNotIn('temporary_course_login', app.standby_blockers())

    async def test_standby_does_not_discard_temporary_course_login(self):
        import app
        await service.connect('A', 'changed-secret', False, replay_only=True)
        self.assertIn('temporary_course_login', app.standby_blockers())
        await service.connect('B', 'temporary-secret', False, replay_only=True)
        self.assertIn('temporary_course_login', app.standby_blockers())
        await service.connect('A', 'old-secret', True, replay_only=True)
        self.assertNotIn('temporary_course_login', app.standby_blockers())
        await service.forget_account(service.SavedAccountSelection(username='A'))
        self.assertIn('temporary_course_login', app.standby_blockers())

    async def test_pending_scan_started_before_switch_cannot_overwrite_new_cache(self):
        service.status['identity'] = {'name': 'A'}
        service.course_rows['old'] = {}
        started, release = asyncio.Event(), asyncio.Event()
        async def slow_groups(_, provider_id):
            started.set(); await release.wait()
            return []
        with patch.object(service, 'PENDING_DELAY', 0), patch.object(service, 'load_course_groups', slow_groups):
            task = asyncio.create_task(service.pending())
            await started.wait()
            await service.connect('B', 'second-secret', True, replay_only=True)
            release.set()
            with self.assertRaises(HTTPException) as failure:
                await task
            self.assertEqual(failure.exception.status_code, 409)
            self.assertFalse(service.pending_cache)
