"""Runtime regressions with real receipts/WAV/processes and synthetic inference."""
from tests import isolation  # noqa: F401 -- private temporary application paths

import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, PropertyMock, patch

import httpx
import numpy as np

from sonalore_app.inference_providers import DEFAULTS
from sonalore_app.live_session import TranscriptionSession
from sonalore_app.model_runtime import ModelManager
from sonalore_app.remote_backlog import retry_once
from sonalore_app.remote_operations import ResultNeedsRepair, mark_local_fallback, operation_receipt_lock
from sonalore_app.storage import RecordingRecord


def synthetic_model_worker(model_path, requests, results, backend='mlx'):
    """Only the heavyweight MLX implementation is replaced; IPC is real."""
    results.put({'type': 'ready'})
    while True:
        value = requests.get()
        if value['type'] == 'stop':
            return
        results.put({'type': 'result', 'id': value['id'], 'text': 'synthetic transcript', 'language': 'Chinese'})


async def until(check, seconds=5):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(.01)


def recording(directory):
    value = RecordingRecord(Path(directory), {'id': '20261019-runtime-test', 'title': 'synthetic',
        'category': '未分类', 'kind': 'microphone', 'status': 'active', 'sample_count': 0,
        'sample_rate': 16000, 'next_segment_id': 1, 'audio_filename': 'recording.aac',
        'working_audio_filename': '.recording-recovery.wav'})
    value._create_empty_wav()
    value.save_all()
    return value


REMOTE_DEFAULTS = {**DEFAULTS, 'base_url': 'http://127.0.0.1:19876'}


class ConnectedIdleTests(unittest.IsolatedAsyncioTestCase):
    async def test_connected_idle_worker_exits_and_next_transcription_reloads(self):
        with tempfile.TemporaryDirectory() as raw:
            manager = ModelManager(Path(raw))
            manager.client_connected()
            self.assertEqual(manager.idle_release_seconds, 30)
            with patch('sonalore_app.model_runtime.model_worker_main', synthetic_model_worker), \
                 patch.object(ModelManager, 'idle_release_seconds', new_callable=PropertyMock, return_value=.05):
                try:
                    await manager.load(force_local=True, inference_config={'asr_provider': 'local'})
                    first = manager.worker
                    await until(lambda: manager.worker is None)
                    self.assertFalse(first.is_alive())
                    self.assertEqual(manager.status, 'idle')
                    self.assertEqual(manager.connected_clients, 1)
                    value = await manager.transcribe(np.zeros(1600), None, '', inference_config={'asr_provider': 'local'})
                    self.assertEqual(value[0], 'synthetic transcript')
                    second = manager.worker
                    self.assertNotEqual(first.pid, second.pid)
                    await until(lambda: manager.worker is None)
                    self.assertFalse(second.is_alive())
                finally:
                    await manager.close()

    async def test_queued_realtime_job_pins_worker_until_transcription_finishes(self):
        with tempfile.TemporaryDirectory() as raw:
            manager = ModelManager(Path(raw))
            manager.client_connected()
            with patch('sonalore_app.model_runtime.model_worker_main', synthetic_model_worker), \
                 patch.object(ModelManager, 'idle_release_seconds', new_callable=PropertyMock, return_value=.05):
                try:
                    await manager.load(force_local=True, inference_config={'asr_provider': 'local'})
                    worker = manager.worker
                    async with manager.scheduler.slot(0):
                        waiting = asyncio.create_task(manager.transcribe(np.zeros(1600), None, '', priority=0,
                            inference_config={'asr_provider': 'local'}))
                        await until(lambda: manager.active_jobs == 1)
                        await asyncio.sleep(.1)
                        self.assertIs(manager.worker, worker)
                        self.assertTrue(worker.is_alive())
                    self.assertEqual((await waiting)[0], 'synthetic transcript')
                    await until(lambda: manager.worker is None)
                finally:
                    await manager.close()

    async def test_repeated_warmup_restores_idle_timer(self):
        manager = ModelManager(Path('/unused'))
        manager.worker = SimpleNamespace(is_alive=lambda: True)
        manager.client_connected()
        manager._unload_worker = AsyncMock(side_effect=lambda: setattr(manager, 'worker', None))
        with patch.object(ModelManager, 'idle_release_seconds', new_callable=PropertyMock, return_value=.01):
            await manager.load(force_local=True, inference_config={'asr_provider': 'local'})
            await until(lambda: manager.worker is None)
        manager._unload_worker.assert_awaited_once()


class CrashCaptureTests(unittest.IsolatedAsyncioTestCase):


    async def test_preferred_backlog_is_replayed_from_same_durable_audio(self):
        with tempfile.TemporaryDirectory() as raw:
            record = recording(raw)
            record.append_audio(np.ones(16000, dtype=np.float32) * .2)
            snapshot = {'inference_settings': {**REMOTE_DEFAULTS, 'asr_provider': 'remote_preferred'},
                        '_remote_operation_dir': str(record.directory / 'obsolete-receipt')}
            record.metadata['pending_segments'] = {'1': {'id': 1, 'start': 0, 'end': 1, 'config_snapshot': snapshot}}
            store = SimpleNamespace(remote_backlog_ids=lambda: [record.id], find=lambda ident: record)
            manager = SimpleNamespace(transcribe=AsyncMock(return_value=('', 'Chinese', .1)))
            self.assertTrue(await retry_once(store, manager, {}, lambda ident: False))
            self.assertEqual(manager.transcribe.await_args.kwargs['inference_config']['asr_provider'], 'local')
            self.assertEqual(len(manager.transcribe.await_args.args[0]), 16000)
            self.assertEqual(record.metadata['pending_segments'], {})



if __name__ == '__main__':
    unittest.main()
