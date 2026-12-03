"""Independent-audit acceptance at provider, task and HTTP boundaries.

Only temporary data, ASGI requests and mocked compute/transport are used.
"""
from tests import isolation
import asyncio
import copy
import io
import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
import numpy as np
from fastapi import FastAPI
from sonalore_app import inference_providers as providers
from sonalore_app import remote_operations as operations
from sonalore_app.pdf_jobs import PDFJobs
from sonalore_app.upload_jobs import UploadJobs
from sonalore_app.model_runtime import ModelManager
from sonalore_app.task_center import task_center_router
from sonalore_app.mineru_settings import normalize_mineru_settings


REMOTE_DEFAULTS = {**providers.DEFAULTS, 'base_url': 'http://127.0.0.1:19876'}


class LocalIndependence(unittest.IsolatedAsyncioTestCase):

    def test_local_document_ignores_bad_remote_url_token_and_missing_node(self):
        local = Mock(return_value={'ok': True})
        result = providers.parse_document('/missing', '/unused', local,
            config={'mineru_provider': 'remote_only', 'base_url': 'bad', 'token_file': '/missing'})
        self.assertEqual(local.call_count, 1)
        self.assertEqual(result['provider'], 'local')

    async def test_local_asr_ignores_remote_settings_and_calls_original_runner(self):
        manager = ModelManager.__new__(ModelManager)
        manager._transcribe_local = AsyncMock(return_value=('local', 'Chinese', .1))
        with patch.object(providers.inference_settings, 'read', side_effect=AssertionError('settings read')):
            result = await manager.transcribe(np.zeros(10), None, '',
                inference_config={'asr_provider': 'remote_only', 'base_url': 'bad'})
        self.assertEqual(result[0], 'local')
        manager._transcribe_local.assert_awaited_once()

    async def test_legacy_batch_without_snapshot_is_pinned_local(self):
        import app
        with tempfile.TemporaryDirectory() as raw:
            source = Path(raw) / 'legacy.wav'
            source.write_bytes(b'synthetic')
            record = SimpleNamespace(
                metadata={}, id='legacy-local-test', segments=[], audio_path=source,
                save_all=Mock(), save_metadata=Mock(), public=Mock(),
                upsert_segment=lambda value: record.segments.append(value),
                complete=lambda: record.metadata.update(status='completed'),
            )
            record.public.return_value = {'id': record.id, 'segments': record.segments}
            with patch.object(app.model_manager, 'load', new=AsyncMock()), \
                 patch.object(app, 'decode_audio_file', return_value=np.zeros(16000, dtype=np.float32)), \
                 patch.object(providers.inference_settings, 'for_task', side_effect=AssertionError('global settings read')), \
                 patch.object(app, 'vad_split_ranges', return_value=[(0, 16000)]), \
                 patch.object(app.model_manager, 'transcribe', new=AsyncMock(return_value=('legacy', 'Chinese', .01))):
                events = [json.loads(value) async for value in app.batch_transcription_stream(
                    None, 'legacy.wav', {}, existing_record=record
                )]
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(record.metadata['inference_settings']['asr_provider'], 'local')

    async def test_force_local_load_does_not_read_provider_configuration(self):
        manager = ModelManager(Path('/unused/model'))
        manager.worker = Mock(is_alive=Mock(return_value=True))
        try:
            with patch.object(providers.inference_settings, 'read', side_effect=AssertionError('settings read')):
                await manager.load(force_local=True)
            self.assertIsNotNone(manager.unload_task)
        finally:
            manager.cancel_unload()

    def test_legacy_local_missing_snapshot_does_not_use_current_remote_mode(self):
        with patch.object(providers.inference_settings, 'read', side_effect=AssertionError('settings read')):
            self.assertEqual(operations.saved_config()['asr_provider'], 'local')
        self.assertEqual(operations.saved_config(remote_reference=True)['asr_provider'], 'local')






class TaskBoundaryTests(unittest.IsolatedAsyncioTestCase):


    async def test_upload_create_preserves_existing_attempt_and_all_parameters(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw); source=root/'a.wav'; source.write_bytes(b'audio')
            jobs=UploadJobs(None,lambda ident:None,copy.deepcopy,lambda config:None)
            jobs.root=root; jobs.path=root/'jobs.json'; jobs.jobs.clear()
            with patch.object(jobs,'schedule'):
                job=jobs.create(source,'a.wav',{'language':'Chinese','asr_params':{'max_tokens':4096},
                    'inference_settings':{**REMOTE_DEFAULTS,'asr_provider':'remote_only'}})
                before=copy.deepcopy(job['config'])
                record=SimpleNamespace(id=job['recording_id'],metadata={'batch_options':before})
                again=jobs.create(None,'a.wav',{'language':'English'},record)
                self.assertEqual(again['config'],before)
                await jobs.action(job['id'],'cancel')
                self.assertFalse((Path(before['_remote_operation_dir'])/'receipt.cancel.json').exists())



class HttpAcceptanceTests(unittest.IsolatedAsyncioTestCase):

    async def test_retired_inference_endpoints_are_unavailable(self):
        import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='http://test') as client:
            self.assertEqual((await client.get('/api/health')).json()['asr_provider'], 'local')
            self.assertEqual((await client.get('/api/inference/settings')).status_code, 404)

if __name__=='__main__':unittest.main()
