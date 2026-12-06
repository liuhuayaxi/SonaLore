from tests import isolation
import asyncio
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import httpx
import numpy as np
import soundfile as sf
from fastapi import FastAPI
from sonalore_app.ai_secrets import AISecretStore
from sonalore_app import ai
from sonalore_app.storage import RecordingRecord, RecordingStore
from sonalore_app.note_history import versions, version_id
from sonalore_app.note_routes import note_router
from sonalore_app.playback_cache import PlaybackCache
from sonalore_app.upload_jobs import UploadJobs
from sonalore_app.library_search import LibrarySearch
from sonalore_app.audio import decode_audio_file, convert_audio_to_aac, make_playback_audio


def fixture(root, ident='upgrade-record-0001'):
    folder = root / ident
    folder.mkdir()
    record = RecordingRecord(folder, {'id':ident, 'kind':'upload', 'status':'completed', 'title':'课堂',
        'category':'通信原理','sample_count':32000, 'started_at':'2026-09-23T10:00:00+08:00'})
    record.save_all()
    return record


def annotate_transcripts(record):
    annotations = b'\r\n' + '人工批注：这里补充了原文'.encode()
    record.transcript_path.write_bytes(record.transcript_path.read_bytes() + annotations)
    return {path: path.read_bytes() for path in (record.transcript_path, record.raw_transcript_path,
                                                record.corrected_transcript_path, record.transcript_json_path)}


class CredentialTests(unittest.TestCase):
    def test_bound_key_never_follows_url_change(self):
        with tempfile.TemporaryDirectory() as raw:
            store=AISecretStore(Path(raw)/'keys.json')
            store.update({'correction': {'api_key':'dummy', 'base_url':'https://a.invalid/v1/chat/completions'}})
            self.assertEqual(store.get('correction','https://a.invalid/v1'), 'dummy')
            self.assertEqual(store.get('correction','https://b.invalid/v1'), '')
            self.assertEqual(store.get('summary','https://a.invalid/v1'), '')

    def test_legacy_unbound_key_is_not_sent_and_env_has_endpoint_scope(self):
        with tempfile.TemporaryDirectory() as raw:
            store=AISecretStore(Path(raw)/'keys.json')
            store.update({'summary':'legacy'})
            self.assertEqual(store.get('summary','https://b.invalid/v1'),'')
            with patch.object(ai, 'ai_secret_store', store), patch.dict(os.environ, {'AI_API_KEY':'env-dummy','AI_BASE_URL':'https://a.invalid/v1'}):
                base,key=ai.provider_credentials({'ai':{'summary_provider':{'base_url':'https://b.invalid/v1'}}},'summary')
                self.assertEqual(key,'')
                self.assertEqual(ai.provider_credentials({'ai':{'summary_provider':{'base_url':'https://a.invalid/v1'}}},'summary')[1],'env-dummy')

    def test_environment_endpoint_cannot_borrow_top_level_key(self):
        with patch.dict(os.environ, {'AI_REVIEW_BASE_URL': 'https://review.invalid/v1'}):
            provider = ai.provider_for_mode({'base_url': 'https://original.invalid/v1', 'api_key': 'dummy'}, 'review')
            self.assertFalse(provider['api_key'])


class UpgradeAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_scopes_transcript_reads_and_reuses_the_index(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            records = [fixture(root, f'course-{n:03d}') for n in range(40)]
            for n, record in enumerate(records):
                if n >= 2:
                    record.metadata['category'] = '物理'
                if n == 1:
                    record.metadata['started_at'] = '2026-09-24T10:00:00+08:00'
                record.upsert_segment({'id': 1, 'start': 10, 'end': 11, 'raw': '旧版采样定理'})
            store = RecordingStore.__new__(RecordingStore)
            store._metadata_paths = lambda: list(root.glob('*/session.json'))
            service = FastAPI()
            service.include_router(note_router(store, lambda fn: fn))
            params = {'q': '采样', 'category': '通信原理', 'date': '2026-09-23', 'limit': 1}
            selected = records[0]
            with patch.object(RecordingRecord, 'load', wraps=RecordingRecord.load) as load, \
                 patch.object(RecordingRecord, 'read_metadata', wraps=RecordingRecord.read_metadata) as metadata, \
                 patch.object(RecordingRecord, 'read_segments', wraps=RecordingRecord.read_segments) as segments:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    first = await client.get('/api/library/search', params=params)
                    self.assertEqual(first.status_code, 200)
                    self.assertEqual(first.json()['total'], 1)
                    self.assertEqual(first.json()['matches'][0]['recording_id'], selected.id)
                    segments.assert_called_once_with(selected.directory)
                    metadata.reset_mock()
                    segments.reset_mock()
                    repeat = await client.get('/api/library/search', params=params)
                    self.assertEqual(repeat.json(), first.json())
                    metadata.assert_not_called()
                    segments.assert_not_called()
                    selected.upsert_segment({'id': 1, 'raw': '新版采样定理'})
                    changed = await client.get('/api/library/search', params=params)
                    self.assertIn('新版采样定理', changed.json()['matches'][0]['snippet'])
                    segments.assert_called_once_with(selected.directory)
                load.assert_not_called()

    async def test_total_account_concurrency_spans_models_and_features(self):
        current=peak=0
        async def worker(**kwargs):
            nonlocal current,peak
            current+=1;peak=max(peak,current)
            await asyncio.sleep(.01)
            current-=1
            return 'ok'
        provider={'base_url':'https://cap-test.invalid/v1','model':'demo','concurrency':8,'api_key':'dummy'}
        config={'ai':{'summary_provider':provider,'correction_provider':{**provider,'model':'other'}}}
        with patch.dict(os.environ, {'SONALORE_AI_TOTAL_CONCURRENCY':'2'}), patch.object(ai,'_request_ai_text_unlimited',worker):
            await asyncio.gather(*(ai.request_ai_text(instructions='',payload={},config=config,mode=mode,max_output_tokens=128) for mode in ['summary']*4+['correction']*4))
        self.assertEqual(peak,2)

    async def test_cancel_user_intent_is_distinct_from_shutdown(self):
        import app
        with tempfile.TemporaryDirectory() as raw:
            record=fixture(Path(raw)); started=asyncio.Event()
            store=SimpleNamespace(find=lambda ident:record)
            async def runner():
                started.set(); await asyncio.Event().wait()
            with patch.object(app,'recording_store',store):
                app._start_aux_ai_job(record,'refinement',runner)
                task=app.background_ai_tasks['refinement:'+record.id]
                await started.wait()
                await app.ai_task_action({'recording_id':record.id,'type':'refinement','action':'cancel'})
                await asyncio.gather(task,return_exceptions=True)
                self.assertEqual(record.metadata['ai_jobs']['refinement']['status'],'cancelled')
                started.clear()
                app._start_aux_ai_job(record,'refinement',runner)
                task=app.background_ai_tasks['refinement:'+record.id]
                await started.wait();task.cancel();await asyncio.gather(task,return_exceptions=True)
                self.assertEqual(record.metadata['ai_jobs']['refinement']['status'],'interrupted')

    async def test_autosave_leaves_annotated_transcripts_byte_for_byte(self):
        import app
        with tempfile.TemporaryDirectory() as raw:
            record = fixture(Path(raw))
            record.update_note_summary('自动保存前')
            original = annotate_transcripts(record)
            with patch.object(app.recording_store, 'find', side_effect=lambda _: RecordingRecord.load(record.directory)):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app), base_url='http://test') as client:
                    response = await client.put(f'/api/recordings/{record.id}/summary',
                                                json={'summary': '自动保存后', 'expected_summary': '自动保存前'})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(record.ai_summary_path.read_text(), '自动保存后\n')
            self.assertEqual({path: path.read_bytes() for path in original}, original)

    async def test_note_version_restore_leaves_annotated_transcripts_byte_for_byte(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);record=fixture(root)
            record.update_note_summary('原始笔记：采样定理')
            record.update_note_summary('人工修订：带宽')
            original = annotate_transcripts(record)
            old=versions(record)[0]['id']
            store=SimpleNamespace(find=lambda ident:RecordingRecord.load(record.directory),list_records=lambda:[record])
            service=FastAPI();service.include_router(note_router(store,lambda fn:fn))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service),base_url='http://test') as client:
                diff=await client.get(f'/api/recordings/{record.id}/versions/{old}')
                self.assertIn('-原始笔记',diff.json()['diff'])
                conflict=await client.post(f'/api/recordings/{record.id}/versions/{old}/restore',json={'expected_summary':'stale'})
                self.assertEqual(conflict.status_code,409)
                restored=await client.post(f'/api/recordings/{record.id}/versions/{old}/restore',json={'expected_summary':'人工修订：带宽'})
                self.assertEqual(restored.status_code,200)
                self.assertEqual(len(versions(record)),2)
                self.assertEqual(record.ai_summary_path.read_text(), '原始笔记：采样定理\n')
                self.assertEqual({path: path.read_bytes() for path in original}, original)

    async def test_same_markdown_preserves_and_restores_distinct_figures_and_sources(self):
        with tempfile.TemporaryDirectory() as raw:
            record = fixture(Path(raw))
            first = {'summary': '# 相同正文', 'review_package': '.review-notes/a',
                     'source_map': {'1': {'start': 10}}}
            second = {**first, 'review_package': '.review-notes/b'}
            third = {**second, 'source_map': {'1': {'start': 12}}}
            for note in (first, second, third):
                record.metadata['ai_note_summary'] = note
                record.save_note()
            ident = version_id(first)
            self.assertEqual({row['id'] for row in versions(record)}, {ident, version_id(second)})
            service = FastAPI()
            service.include_router(note_router(SimpleNamespace(find=lambda _: RecordingRecord.load(record.directory)), lambda fn:fn))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                url = f'/api/recordings/{record.id}/versions/{ident}'
                detail = (await client.get(url)).json()
                self.assertTrue(detail['can_restore'])
                self.assertEqual(detail['diff'], '')
                payload = {'expected_summary': third['summary'], 'expected_version_id': version_id(second)}
                self.assertEqual((await client.post(url + '/restore', json=payload)).status_code, 409)
                payload['expected_version_id'] = detail['current_version_id']
                response = await client.post(url + '/restore', json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                for key, value in first.items():
                    self.assertEqual(response.json()['summary'][key], value)
                self.assertFalse((await client.get(url)).json()['can_restore'])
                self.assertIn(version_id(third), {row['id'] for row in versions(record)})

    async def test_concurrent_aac_ranges_share_conversion_until_change_or_idle(self):
        with tempfile.TemporaryDirectory() as raw:
            record = fixture(Path(raw))
            aac = record.directory / 'recording.aac'
            wav = record.directory / 'recording.wav'
            sf.write(wav, np.zeros(32000, dtype=np.float32), 16000)
            convert_audio_to_aac(wav, aac)
            record.metadata['audio_filename'] = aac.name
            record.save_metadata()
            outputs = []
            def convert(source, output):
                outputs.append(output)
                make_playback_audio(source, output)
            cache = PlaybackCache(convert)
            store = SimpleNamespace(find=lambda _: RecordingRecord.load(record.directory))
            service = FastAPI()
            with patch('sonalore_app.note_routes.PlaybackCache', return_value=cache):
                service.include_router(note_router(store, lambda fn: fn))
            async with service.router.lifespan_context(service):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    url = f'/api/recordings/{record.id}/playback'
                    async def request(start):
                        response = await client.get(url, headers={'Range': f'bytes={start}-{start + 63}'})
                        self.assertEqual(response.status_code, 206, response.text)
                        self.assertEqual(len(response.content), 64)
                        self.assertEqual(response.headers['cache-control'], 'no-store')
                        self.assertTrue(response.headers['content-range'].startswith(f'bytes {start}-{start + 63}/'))
                    await asyncio.gather(request(0), request(64), request(128))
                    await request(192)
                    self.assertEqual(len(outputs), 1)
                    self.assertTrue(outputs[0].is_file())
                    sf.write(wav, np.sin(np.arange(16000)*.03).astype(np.float32)*.1, 16000)
                    convert_audio_to_aac(wav, aac)
                    cache.idle_seconds = .01
                    await request(0)
                    self.assertEqual(len(outputs), 2)
                    self.assertFalse(outputs[0].exists())
                    await asyncio.sleep(.04)
                    self.assertFalse(outputs[1].exists())
                    await request(0)
                    self.assertEqual(len(outputs), 3)
            self.assertFalse(outputs[-1].exists())

    async def test_http_rejects_untrusted_host_and_origin(self):
        import app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app.app),base_url='http://127.0.0.1:8765') as client:
            for headers in ({'Host':'untrusted.invalid'}, {'Origin':'https://untrusted.invalid'}, {'Sec-Fetch-Site':'cross-site'}):
                result=await client.post('/api/ai/secrets',headers=headers,json={})
                self.assertEqual(result.status_code,403)
            self.assertEqual((await client.get('/api/config')).status_code,200)

    async def test_upload_survives_subscriber_close_and_recovers_restart(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);record=fixture(root);record.metadata['status']='interrupted';started=asyncio.Event();release=asyncio.Event()
            async def runner(source,name,config,**kwargs):
                yield json.dumps({'type':'accepted','session':record.public()}).encode()
                started.set();await release.wait()
                yield json.dumps({'type':'complete','session':record.public(),'progress':100}).encode()
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT',root):
                jobs=UploadJobs(runner,lambda ident:record,lambda config:{},lambda config:None)
                source=root/'input.wav';source.write_bytes(b'input')
                job=jobs.create(source,'input.wav',{})
                await started.wait()
                stream=jobs.stream(job['id']);await anext(stream);await stream.aclose()
                self.assertFalse(jobs.tasks[job['id']].done())
                reloaded=UploadJobs(runner,lambda ident:record,lambda config:{},lambda config:None)
                self.assertEqual(reloaded.jobs[job['id']]['status'],'interrupted')
                self.assertTrue(Path(job['source_path']).exists())
                release.set();await jobs.tasks[job['id']];await asyncio.sleep(0)
                self.assertEqual(job['status'],'completed')
                self.assertFalse(Path(job['source_path']).exists())

    async def test_queued_upload_cancel_does_not_discard_source(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw)
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT',root):
                jobs=UploadJobs(None,lambda ident:None,lambda c:c,lambda c:None)
                await jobs.lock.acquire()
                source=root/'source.wav';source.write_bytes(b'input')
                job=jobs.create(source,'source.wav',{})
                await jobs.action(job['id'],'cancel')
                await asyncio.gather(jobs.tasks[job['id']],return_exceptions=True);await asyncio.sleep(0)
                self.assertEqual(job['status'],'cancelled')
                self.assertTrue(Path(job['source_path']).exists())
                jobs.lock.release()

    async def test_upload_recovers_archive_saved_before_job_acknowledgement(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            record = fixture(root, 'upload-before-ack-0001')
            record.metadata['status'] = 'interrupted'
            seen = []
            async def runner(source, name, config, **kwargs):
                seen.append(kwargs['existing_record'])
                yield json.dumps({'type': 'complete', 'progress': 100, 'session': record.public()}).encode()
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT', root):
                jobs = UploadJobs(runner, lambda ident: record if ident == record.id else None, lambda c: c, lambda c: None)
                source = root / 'source.wav'; source.write_bytes(b'input')
                job = {'id': 'before-ack', 'filename': 'source.wav', 'status': 'interrupted',
                       'recording_id': '', 'source_path': str(source), 'progress': 0,
                       'config': {'_upload_recording_id': record.id}, 'stage': '', 'error': ''}
                jobs.jobs[job['id']] = job
                await jobs.action(job['id'], 'continue')
                await jobs.tasks[job['id']]
                self.assertEqual(seen, [record])
                self.assertEqual(job['recording_id'], record.id)

    async def test_library_resume_reuses_task_and_respects_busy_record(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw); record = fixture(root)
            record.metadata['status'] = 'interrupted'
            async def runner(*args, **kwargs):
                await asyncio.Event().wait()
                yield b'{}'
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT', root):
                guard = unittest.mock.Mock()
                jobs = UploadJobs(runner, lambda ident: record, lambda c: c, lambda c: None, guard)
                first = jobs.create(None, 'audio.wav', {}, record)
                await jobs.action(first['id'], 'pause')
                await asyncio.gather(jobs.tasks[first['id']], return_exceptions=True)
                await asyncio.sleep(0)
                second = jobs.create(None, 'audio.wav', {}, record)
                self.assertIs(first, second)
                self.assertEqual(len(jobs.jobs), 1)
                await jobs.action(first['id'], 'cancel')
                await asyncio.gather(jobs.tasks[first['id']], return_exceptions=True)
                await asyncio.sleep(0)
                guard.side_effect = ValueError('录音正在生成笔记')
                with self.assertRaisesRegex(ValueError, '生成笔记'):
                    await jobs.action(first['id'], 'continue')

    async def test_invalid_upload_does_not_load_model(self):
        import app
        from sonalore_app.upload_routes import upload_router
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT', root), patch.object(app.model_manager, 'load', new=AsyncMock()) as load:
                jobs = UploadJobs(app.batch_transcription_stream, lambda ident: None, app.redacted_batch_config, lambda c: None)
                service = FastAPI()
                service.include_router(upload_router(jobs, None, lambda ident: None))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    response = await client.post('/api/upload-jobs?background=true', files={'file': ('broken.wav', b'not audio')})
                    self.assertEqual(response.status_code, 202)
                    ident = response.json()['id']
                    await jobs.tasks[ident]
                    status = await client.get('/api/upload-jobs/' + ident)
                    self.assertEqual(status.json()['status'], 'failed')
                    self.assertTrue(Path(jobs.jobs[ident]['source_path']).exists())
                load.assert_not_awaited()

    async def test_real_upload_pipeline_with_mock_asr(self):
        import app
        from sonalore_app.upload_routes import upload_router
        import io
        wav = io.BytesIO()
        sf.write(wav, np.zeros(16000, dtype=np.float32), 16000, format='WAV')
        with tempfile.TemporaryDirectory() as raw:
            with patch('sonalore_app.upload_jobs.PRIVATE_ROOT', Path(raw)), \
                 patch.object(app.model_manager, 'load', new=AsyncMock()), \
                 patch.object(app.model_manager, 'transcribe', new=AsyncMock(return_value=('课堂测试内容', 'Chinese', .01))):
                jobs = UploadJobs(app.batch_transcription_stream, app.recording_store.find, app.redacted_batch_config, lambda c: None)
                service = FastAPI()
                service.include_router(upload_router(jobs, app.recording_store, lambda ident: None))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service), base_url='http://test') as client:
                    response = await client.post('/api/upload-jobs?background=true', files={'file': ('class.wav', wav.getvalue())})
                    ident = response.json()['id']
                    await jobs.tasks[ident]; await asyncio.sleep(0)
                    self.assertEqual(jobs.jobs[ident]['status'], 'completed', jobs.jobs[ident].get('error'))
                    events = await client.get('/api/upload-jobs/' + ident + '/events')
                    result = json.loads(events.text.strip())
                    self.assertEqual(result['session']['segments'][0]['raw'], '课堂测试内容')
                    self.assertEqual(result['session']['id'], 'upload-' + ident)


class SearchAudioTests(unittest.TestCase):
    def test_search_tracks_note_changes_and_deleted_recordings(self):
        with tempfile.TemporaryDirectory() as raw:
            record=fixture(Path(raw))
            index=LibrarySearch(SimpleNamespace(recording_directories=lambda: [
                path.parent for path in Path(raw).glob('*/session.json')]))
            record.upsert_segment({'id':1,'start':1,'end':2,'raw':'奈奎斯特采样定理'})
            result=index.search('采样')
            self.assertEqual(result['matches'][0]['start'],1)
            record.update_note_summary('傅里叶变换')
            self.assertEqual(index.search('傅里叶')['total'],1)
            record.meta_path.unlink()
            self.assertEqual(index.search('傅里叶')['total'],0)
            self.assertFalse(index.cache)

    def test_decode_is_disk_backed_and_aac_is_seekable(self):
        import av
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);wav=root/'a.wav'
            sf.write(wav,np.sin(np.arange(16000)*.03).astype(np.float32)*.1,16000)
            decoded=decode_audio_file(wav)
            self.assertIsInstance(decoded,np.memmap)
            self.assertEqual(len(decoded),16000)
            aac=root/'a.aac';convert_audio_to_aac(wav,aac)
            m4a=root/'a.m4a';make_playback_audio(aac,m4a)
            with av.open(str(m4a)) as container:
                self.assertGreater(container.duration,0)
                container.seek(500000)
                self.assertTrue(next(container.decode(audio=0)).samples)
