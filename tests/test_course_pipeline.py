from tests import isolation

import asyncio
import json
import threading
import time
import unittest
import tempfile
from pathlib import Path
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace
import httpx

from fastapi import HTTPException

from sonalore_app import smartclass_service as service
from sonalore_app.smartclass import SmartClassError

reconcile_imports = service.reconcile_imports


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(.005)


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_workbench_poll_recovers_from_idle_connection_close(self):
        calls = []
        state = {'id': 'saved', 'directory': '/unused', 'next_index': 1,
                 'status': 'processing', 'download_complete': True, 'download_seconds': 100,
                 'asr_seconds': 0, 'corrected_segments': 0, 'segments': 0, 'ai_errors': 0}

        class Workbench(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def reply(self, payload, status=200):
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.last_reply = time.monotonic()
                self.wfile.write(data)

            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length', 0)))
                calls.append(self.path)
                self.reply(state)

            def do_GET(self):
                calls.append(self.path)
                if self.path.endswith('/broken'):
                    self.close_connection = True
                elif self.path.endswith('/unavailable'):
                    self.reply({}, 503)
                elif not hasattr(self, 'last_reply'):
                    self.reply({**state, 'status': 'completed', 'asr_seconds': 100})
                elif calls.count(self.path) > 1 and time.monotonic() - self.last_reply >= 1:
                    # Close the idle connection as the next poll arrives, before
                    # sending headers. A timer alone might close it before reuse.
                    self.close_connection = True
                else:
                    self.reply(state)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Workbench)
        thread = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.enterContext(isolation.allow_test_server(server))
        self.enterContext(patch.object(service, 'WORKBENCH', f'http://127.0.0.1:{server.server_port}'))
        self.enterContext(patch.object(service.client, 'audio_sources', return_value=[]))
        entry = {'id': 'A'}
        service.begin_import_progress(entry, {})
        # Force reuse even with the production client's shorter idle lifetime.
        async with httpx.AsyncClient(trust_env=False, limits=httpx.Limits(keepalive_expiry=30)) as local:
            async with asyncio.timeout(15):
                result = await service.import_stream(local, {**self.groups['A'], 'duration': 100}, {}, entry)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(entry['phases']['asr']['state'], 'completed')
            self.assertEqual(calls, ['/api/course-streams'] + ['/api/course-streams/saved'] * 3)

            with self.assertRaises(httpx.TransportError):
                await service.poll_course_stream(local, 'broken')
            self.assertEqual(calls.count('/api/course-streams/broken'), 4)
            with self.assertRaises(httpx.HTTPStatusError):
                await service.poll_course_stream(local, 'unavailable')
            self.assertEqual(calls.count('/api/course-streams/unavailable'), 1)

    async def test_vga_pause_keeps_queue_resumable_without_fallback(self):
        with tempfile.TemporaryDirectory() as raw:
            record = SimpleNamespace(metadata={}, save_metadata=Mock())
            complete = {'id': 'lesson', 'directory': raw}
            item = {'group': self.groups['A'], 'options': {'vga_extract': True}, 'state': 'queued'}
            service.queue_state['items'] = [item]
            async def extract(*args):
                service.stop_event.set()
                service.queue_state['paused'] = True
                raise SmartClassError('stopped')
            async def run(group, options):
                await service.import_vga(group, complete, '测试', service.imports.setdefault('A', {}))
            with patch.object(service.app.state, 'recording_store', SimpleNamespace(find=lambda _: record), create=True), \
                 patch.object(service.client, 'vga_sources', return_value=[{}]), \
                 patch.object(service, 'extract_courseware', AsyncMock(side_effect=extract)) as extractor, \
                 patch.object(service, 'import_group', run):
                await service.run_queue()
                self.assertEqual(item['state'], 'paused')
                self.assertNotIn('warnings', service.imports['A'])
                self.assertNotIn('vga', service.imports['A'])
                self.assertFalse((Path(raw) / '课程来源.json').exists())
                service.stop_event.clear()
                service.queue_state['paused'] = False
                item['state'] = 'queued'
                extractor.side_effect = None
                extractor.return_value = 'asset'
                await service.run_queue()
                self.assertEqual(item['state'], 'completed')
                self.assertEqual(record.metadata['review_material_ids'], ['asset'])
                self.assertEqual(extractor.await_count, 2)

    async def test_vga_binding_merges_fresh_metadata_and_survives_late_correction_save(self):
        for active in (False, True):
            with self.subTest(active=active), tempfile.TemporaryDirectory() as raw:
                stale = SimpleNamespace(metadata={'correction': 'running'})
                fresh = SimpleNamespace(metadata={'correction': 'completed'}, save_metadata=Mock())
                store = SimpleNamespace(find=Mock(side_effect=[stale, fresh]))
                stream = SimpleNamespace(record=fresh, task=SimpleNamespace(done=lambda: False))
                manager = SimpleNamespace(jobs={'lesson': stream} if active else {})
                entry = {'warnings': ['VGA 提取不可用，已回退到本地资料库课件', '其他警告']}
                with patch.object(service.app.state, 'recording_store', store, create=True), \
                     patch.object(service.app.state, 'course_stream_manager', manager, create=True), \
                     patch.object(service.client, 'vga_sources', return_value=[{}]), \
                     patch.object(service, 'extract_courseware', AsyncMock(return_value='asset')):
                    await service.import_vga({'id': 'A'}, {'id': 'lesson', 'directory': raw}, '测试', entry)
                self.assertEqual(fresh.metadata, {'correction': 'completed', 'review_material_ids': ['asset']})
                self.assertEqual(entry['warnings'], ['其他警告'])
                self.assertNotIn('review_material_ids', stale.metadata)
                if active:
                    manager.jobs['lesson'].record.metadata['correction'] = 'verified'
                    manager.jobs['lesson'].record.save_metadata()
                    self.assertEqual(manager.jobs['lesson'].record.metadata['review_material_ids'], ['asset'])

    async def test_vga_decodes_each_segment_and_uses_the_existing_transcript(self):
        from sonalore_app import smartclass_vga
        from tests.test_vga_slides import synthetic_video
        from sonalore_app.course_files import CourseFiles
        from contextlib import contextmanager
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / 'source.mp4'
            synthetic_video(source, codec='libx264')
            @contextmanager
            def media(*args):
                with source.open('rb') as handle:
                    yield handle
            sources = [{'url': 'https://njuptvod7.smartclass.cn/VGA.mp4', 'duration': 13.5}] * 2
            with patch.object(smartclass_vga, 'parallel_media', media):
                slides = smartclass_vga.extract_replay_slides(sources, threading.Event())
                count = len(slides) // 2
                self.assertGreater(count, 0)
                self.assertEqual(len(slides), count * 2)
                self.assertEqual([s.index for s in slides], list(range(1, len(slides) + 1)))
                for first, second in zip(slides[:count], slides[count:]):
                    self.assertAlmostEqual(second.start_sec - first.start_sec, 13.5)
                    self.assertAlmostEqual(second.end_sec - first.end_sec, 13.5)
                record = SimpleNamespace(directory=root, metadata={'title': '课堂/一'}, segments=[{'start': 0, 'end': 1, 'raw': '重点'}])
                def emphasis(result, video, **kwargs):
                    self.assertEqual(json.loads(kwargs['transcript'].read_text())['segments'], record.segments)
                    return result
                settings = SimpleNamespace(storage_root=root, categories=['课程'], library_layout='legacy')
                with patch('sonalore_app.vga_emphasis.apply_emphasis', AsyncMock(side_effect=emphasis)), \
                     patch('sonalore_app.storage.app_settings', settings):
                    asset = await smartclass_vga.extract_courseware(sources, record, '课程', threading.Event())
                    item, pdf = CourseFiles(settings).file('课程', asset)
                    self.assertEqual(pdf.name, '课堂-一(VGA课件).pdf')
                    self.assertEqual(item['kind'], '课件')
                    with self.assertRaises(smartclass_vga.CoursewareArchiveError):
                        await smartclass_vga.extract_courseware(sources, record, '不存在', threading.Event())
                self.assertFalse(list(root.glob('.smartclass-vga-*')))

    async def test_vga_option_persists_and_snapshots(self):
        with tempfile.TemporaryDirectory() as raw, patch.object(service, 'STATE_DIR', Path(raw)):
            await service.set_options(SimpleNamespace(json=AsyncMock(return_value={'vga_extract': True})))
            self.assertTrue(json.loads((Path(raw) / 'options.json').read_text())['vga_extract'])
            with patch.object(service, 'run_queue', AsyncMock()):
                await service.start_import(service.Selection(ids=['A']))
                await service.job
            service.options['vga_extract'] = False
            self.assertTrue(service.queue_state['items'][0]['options']['vga_extract'])
            with self.assertRaises(HTTPException):
                await service.set_options(SimpleNamespace(json=AsyncMock(return_value={'vga_extract': 'true'})))

    async def test_vga_binding_precedes_notes_and_resume_reuses_asset(self):
        from sonalore_app.course_files import CourseFiles

        for enabled, failure in ((True, False), (True, True), (False, False)):
            with self.subTest(enabled=enabled, failure=failure), tempfile.TemporaryDirectory() as raw:
                service.imports.clear()  # Each subtest has its own empty recording library.
                group = {'id': 'A', 'title': 'A', 'videos': [{'NewID': 'A'}], 'course_name': '测试',
                         'duration': 600, 'start': '2026-10-15 13:45', 'stop': '2026-10-15 15:20', 'periods': []}
                record = SimpleNamespace(metadata={}, segments=[], directory=Path(raw), save_metadata=Mock())
                settings = SimpleNamespace(storage_root=Path(raw), categories=['测试'], library_layout='legacy')
                asset = None
                complete = {'id': 'lesson', 'status': 'completed', 'directory': raw}
                def handler(request):
                    if request.url.path == '/api/library':
                        return httpx.Response(200, json={'records': [], 'category_profiles': {}})
                    if request.url.path.endswith('/summary-jobs'):
                        self.assertEqual(record.metadata.get('review_material_ids'), [asset] if enabled and not failure else None)
                        return httpx.Response(200, json={'accepted': True})
                    self.fail(str(request.url))
                local = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                async def extract(*args):
                    nonlocal asset
                    self.assertEqual(service.imports['A']['state'], 'running')
                    shown = await service.get_status()
                    self.assertEqual(shown['imports'][0]['message'], '正在从 VGA 提取课堂课件')
                    if failure:
                        raise ValueError('failed')
                    pdf = Path(raw) / 'test.pdf'
                    pdf.write_bytes(b'%PDF-test')
                    item, _ = CourseFiles(settings).import_file('测试', pdf, 'A(VGA课件).pdf', '课件')
                    asset = item['id']
                    return asset
                extractor = AsyncMock(side_effect=extract)
                with patch.object(service.httpx, 'AsyncClient', return_value=local), \
                     patch('sonalore_app.storage.app_settings', settings), \
                     patch.object(service, 'import_stream', AsyncMock(return_value=complete)), \
                     patch.object(service.app.state, 'recording_store', SimpleNamespace(find=lambda _: record), create=True), \
                     patch.object(service.client, 'vga_sources', return_value=[{'url': 'screen'}]) as sources, \
                     patch.object(service, 'extract_courseware', extractor):
                    await service.import_group(group, {'vga_extract': enabled, 'summary_provider': {'model': 'test'}})
                    self.assertEqual(service.imports['A']['state'], 'completed')
                    if enabled and not failure:
                        await service.import_vga(group, complete, '测试', service.imports['A'])
                        extractor.assert_awaited_once()
                        sources.assert_called_once()
                    elif failure:
                        self.assertIn('本地资料库', service.imports['A']['warnings'][-1])
                    else:
                        sources.assert_not_called()
                        extractor.assert_not_awaited()

    async def test_missing_vga_falls_back_without_extraction(self):
        with tempfile.TemporaryDirectory() as raw, \
             patch.object(service.app.state, 'recording_store', SimpleNamespace(find=lambda _: Mock(metadata={})), create=True), \
             patch.object(service.client, 'vga_sources', return_value=[]), \
             patch.object(service, 'extract_courseware', AsyncMock()) as extract:
            entry = {}
            await service.import_vga({'id': 'A'}, {'id': 'lesson', 'directory': raw}, '测试', entry)
            self.assertEqual(entry['vga']['status'], 'fallback')
            extract.assert_not_awaited()

    async def test_import_group_uses_vga_only_for_substantial_courseware_gaps(self):
        from sonalore_app import material_scope, review_materials as rm
        from sonalore_app.course_files import CourseFiles
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            storage_root = root / 'storage'
            course_dir = storage_root / '激光原理'
            course_dir.mkdir(parents=True)
            rec_dir = course_dir / '上课录音' / 'lesson'
            rec_dir.mkdir(parents=True)
            ch3 = course_dir / '激光原理_Ch3_光学谐振腔.pdf'
            ch3.write_bytes(b'%PDF-ch3')
            settings = SimpleNamespace(storage_root=storage_root, categories=['激光原理'], library_layout='shared-courses-v1')
            files = CourseFiles(settings)
            item = files.list('激光原理')[0]
            record = SimpleNamespace(
                id='lesson',
                metadata={'category': '激光原理'},
                segments=[
                    {'id': 1, 'start': 0.0, 'end': 30.0, 'corrected': '本节讨论光学谐振腔稳定性条件与 ABCD 光线传输矩阵'},
                    {'id': 2, 'start': 30.0, 'end': 60.0, 'corrected': '重点分析 g 参数稳定图与共焦腔等效关系'},
                    {'id': 3, 'start': 60.0, 'end': 90.0, 'corrected': '例题求解对称双凹腔稳定性与镜面光斑半径'},
                ],
                directory=rec_dir,
                save_metadata=Mock(),
            )
            group = {'id': 'A', 'title': '激光原理测试', 'videos': [{'NewID': 'A'}], 'course_name': '激光原理',
                     'duration': 600, 'start': '2026-09-20 09:50', 'stop': '2026-09-20 11:25', 'periods': []}
            complete = {'id': 'lesson', 'status': 'completed', 'directory': str(rec_dir)}
            fake_pages = [{'page': 1, 'text': '光学谐振腔稳定性条件 ABCD 光线传输矩阵 g 参数稳定图 对称双凹腔光斑半径',
                           'visual_source': True, 'image_primary': False}]
            transcript = record.segments
            gap = {'id': 4, 'start': 90.0, 'end': 270.0, 'corrected':
                   '接下来推导弛豫振荡频率随泵浦功率的变化。粒子数反转引起自脉冲动态。比较调Q开关的脉冲宽度与峰值功率。'}
            for title, segments, pages, pinned_ids, ratio, expected_ids in [
                ('', [*transcript, {**gap, 'end': 120.0}], fake_pages, None, .75, None),
                ('第3章 光学谐振腔', [*transcript, gap], fake_pages, None, .3333, [item['id'], 'vga-asset']),
                ('第6章 激光器动力学', [gap], fake_pages, ['removed'], 0, ['vga-asset']),
                ('第6章 激光器动力学', [gap], fake_pages, [item['id']], None, [item['id']]),
                ('第3章 光学谐振腔', transcript, [{'page': 1, 'text': '《光学谐振腔》\n- 1 / 1 页 -'}], None, None, None),
            ]:
                with self.subTest(title=title, expected_ids=expected_ids, ratio=ratio):
                    service.imports.clear()
                    (rec_dir / '课程来源.json').unlink(missing_ok=True)
                    record.metadata.pop('review_material_ids', None)
                    record.metadata.pop('review_material_selection', None)
                    if pinned_ids is not None:
                        record.metadata.update(review_material_ids=pinned_ids, review_material_selection={'source': 'manual'})
                    record.segments = segments
                    bodies = []

                    def handler(request):
                        if request.url.path == '/api/library':
                            return httpx.Response(200, json={'records': [], 'category_profiles': {'激光原理': {}}})
                        if request.url.path.endswith('/summary-jobs'):
                            self.assertEqual(record.metadata.get('review_material_ids'), expected_ids)
                            bodies.append(json.loads(request.content))
                            return httpx.Response(200, json={'accepted': True})
                        self.fail(str(request.url))

                    local = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                    with patch.object(service.httpx, 'AsyncClient', return_value=local), \
                         patch.object(service, 'import_stream', AsyncMock(return_value=complete)), \
                         patch.object(service.app.state, 'recording_store', SimpleNamespace(find=lambda _: record), create=True), \
                         patch('sonalore_app.storage.app_settings', settings), \
                         patch.object(rm, 'native_page_cache', return_value=pages), \
                         patch.object(material_scope, 'lesson_title_for', return_value=title), \
                         patch.object(service.client, 'vga_sources', return_value=[{'url': 'screen'}]) as sources, \
                         patch.object(service, 'extract_courseware', AsyncMock(return_value='vga-asset')) as extractor:
                        await service.import_group(group, {'summary_provider': {'model': 'test'}})
                    expected_vga = 'vga-asset' in (expected_ids or [])
                    self.assertEqual(sources.call_count, int(expected_vga))
                    self.assertEqual(extractor.await_count, int(expected_vga))
                    receipt = service.imports['A']['vga']
                    self.assertEqual(receipt['status'], 'completed' if expected_vga else 'skipped')
                    self.assertEqual(receipt.get('local_coverage'), ratio)
                    self.assertEqual(bodies[0].get('preserve_review_materials', False), expected_vga)

    def setUp(self):
        self.groups = {ident: {'id': ident, 'title': ident, 'videos': [{'NewID': ident}]}
                       for ident in 'ABCDE'}
        self.stack = ExitStack()
        for name, value in {
            'job': None, 'catalog_job': None, 'status': {'state': 'connected', 'identity': {'name': 'test'}},
            'imports': {}, 'group_rows': self.groups, 'queue_state': {'items': [], 'paused': False},
            'options': {'summary_provider': {'model': 'saved'}}, 'stop_event': threading.Event(),
            'queue_wakeup': asyncio.Event(), 'platform_lock': asyncio.Lock(),
        }.items():
            self.stack.enter_context(patch.object(service, name, value))
        self.stack.enter_context(patch.object(service, 'save_imports'))
        self.stack.enter_context(patch.object(service, 'save_queue'))
        self.stack.enter_context(patch.object(service, 'reconcile_imports', AsyncMock()))

    async def asyncTearDown(self):
        service.stop_event.set()
        service.queue_wakeup.set()
        if service.job:
            await asyncio.wait_for(service.job, 3)
        if service.catalog_job:
            await asyncio.wait_for(service.catalog_job, 3)
        self.stack.close()

    async def test_interrupted_stream_library_item_resumes_original_stream_protocol(self):
        group = {'id': 'A', 'title': 'A', 'videos': [{'NewID': 'A'}],
                 'course_name': '测试', 'duration': 600, 'start': '2026-10-15 13:45',
                 'stop': '2026-10-15 15:20', 'periods': []}
        record = {'id': 'existing-stream', 'status': 'interrupted',
                  'source_filename': 'smartclass_A.flac', 'course_stream': True}
        def handler(request):
            self.assertEqual(request.url.path, '/api/library')
            return httpx.Response(200, json={'records': [record], 'category_profiles': {}})
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        resumed = {**record, 'directory': '/synthetic'}
        with patch.object(service.httpx, 'AsyncClient', return_value=client), \
                patch.object(service, 'import_stream', AsyncMock(return_value=resumed)) as stream, \
                patch.object(service, 'consume_stream', AsyncMock()) as old_file:
            await service.import_group(group, {'generate_summary': False})
        stream.assert_awaited_once()
        old_file.assert_not_awaited()
        self.assertEqual(service.imports['A']['record_id'], 'existing-stream')

    async def test_completed_slim_record_resumes_only_missing_summary(self):
        group = {'id': 'A', 'title': 'A', 'videos': [{'NewID': 'A'}],
                 'course_name': '测试', 'duration': 600, 'start': '2026-10-15 13:45',
                 'stop': '2026-10-15 15:20', 'periods': []}
        slim = {'id': 'saved-class', 'status': 'completed', 'source_filename': 'smartclass_A.flac',
                'course_stream': True}
        seen = []
        with tempfile.TemporaryDirectory() as directory:
            def handler(request):
                path = request.url.path
                seen.append((request.method, path))
                if path == '/api/library':
                    return httpx.Response(200, json={'records': [slim], 'category_profiles': {}})
                if path == '/api/recordings/saved-class':
                    return httpx.Response(200, json={'session': {**slim, 'directory': directory}})
                if path.endswith('/summary-jobs'):
                    self.assertEqual(request.headers.get('origin'), service.WORKBENCH)
                    return httpx.Response(200, json={'accepted': seen.count(('POST', path)) > 1})
                if path.endswith('/summary-status'):
                    return httpx.Response(200, json={'running': False, 'status': 'completed'})
                self.fail('Already transcribed audio must not be imported again: ' + path)
            client = httpx.AsyncClient
            with patch.object(service.httpx, 'AsyncClient', side_effect=lambda **kw: client(
                    transport=httpx.MockTransport(handler), **kw)), \
                 patch.object(service, 'import_stream', AsyncMock()) as stream, \
                 patch.object(service, 'consume_stream', AsyncMock()) as file_resume:
                with self.assertRaisesRegex(SmartClassError, '尚未确认'):
                    await service.import_group(group, {'generate_summary': True, 'summary_provider': {'model': 'saved'}})
                self.assertEqual(service.imports['A']['state'], 'interrupted')
                await service.import_group(group, {'generate_summary': True, 'summary_provider': {'model': 'saved'}})
            stream.assert_not_awaited()
            file_resume.assert_not_awaited()
            self.assertIn(('POST', '/api/recordings/saved-class/summary-jobs'), seen)
            self.assertEqual(service.imports['A']['state'], 'completed')
            self.assertEqual(service.imports['A']['directory'], directory)

    async def test_provider_collision_does_not_reassign_an_interrupted_import(self):
        service.imports['A'] = {'id': 'A', 'state': 'interrupted', 'record_id': 'saved'}
        with patch.object(service, 'provider_groups', {'demo': self.groups}):
            with self.assertRaises(service.HTTPException) as failed:
                await service.start_import(service.Selection(ids=['B', 'A'], provider_id='demo'))
        self.assertEqual(failed.exception.status_code, 409)
        self.assertEqual(service.queue_state['items'], [])
        self.assertEqual(list(service.imports), ['A'])
        self.assertEqual(service.imports['A']['record_id'], 'saved')

    async def test_legacy_unstarted_import_inherits_queued_provider(self):
        group = dict(self.groups['A'], provider_id='demo')
        service.imports['A'] = {'id': 'A', 'state': 'paused'}
        service.queue_state['items'].append({'group': group, 'state': 'paused', 'options': {}})
        with patch.object(service, 'provider_groups', {'demo': {'A': group}}), \
             patch.object(service, 'import_group', AsyncMock()):
            result = await service.start_import(service.Selection(ids=['A'], provider_id='demo'))
            await service.job
        self.assertEqual(result['added'], ['A'])
        self.assertEqual(service.imports['A']['provider_id'], 'demo')

    async def test_disabled_source_cannot_resolve_or_queue_cached_lessons(self):
        with patch.object(service.provider_registry, 'is_enabled', return_value=False):
            with self.assertRaisesRegex(service.HTTPException, '已停用'):
                await service.start_import(service.Selection(ids=['A']))
            with self.assertRaisesRegex(service.HTTPException, '已停用'):
                await service.resolve_provider_url(service.ResolveUrlRequest(query='lesson'))
        self.assertFalse(service.queue_state['items'])

    async def test_append_during_transcription_preserves_runner_options_and_bounds(self):
        downloaded, transcribing = asyncio.Event(), asyncio.Event()
        release = asyncio.Event()
        started, configs = [], {}

        async def run(group, config):
            ident = group['id']
            started.append(ident)
            configs[ident] = config
            if ident == 'A':
                downloaded.set()
                transcribing.set()
            await release.wait()

        with patch.object(service, 'import_group', run):
            await service.start_import(service.Selection(ids=['A']))
            await downloaded.wait()
            runner = service.job
            service.options['summary_provider']['model'] = 'new'
            accepted = await service.start_import(service.Selection(ids=['A', 'B', 'C', 'D']))
            await until(lambda: len(started) == 3)
            self.assertIs(service.job, runner)
            self.assertTrue(transcribing.is_set())
            self.assertEqual(started, ['A', 'B', 'C'])
            self.assertEqual(accepted['added'], ['B', 'C', 'D'])
            self.assertEqual(configs['A']['summary_provider']['model'], 'saved')
            self.assertEqual(configs['B']['summary_provider']['model'], 'new')
            again = await service.start_import(service.Selection(ids=['A', 'B']))
            self.assertTrue(again['already_queued'])
            release.set()
            await runner
            self.assertEqual(started, list('ABCD'))
            self.assertEqual(service.queue_view()['remaining'], 0)

    async def test_running_status_omits_finished_paused_and_failed_history(self):
        service.imports.update({state: {'id': state, 'state': state}
                               for state in ['running', 'queued', 'completed', 'paused', 'interrupted', 'error']})
        status = await service.get_status()
        self.assertEqual([entry['id'] for entry in status['imports']], ['running', 'queued'])

    async def test_pause_stops_admission_then_resume_keeps_unselected_work(self):
        started = []

        async def run(group, config):
            started.append(group['id'])
            await until(service.stop_event.is_set)
            raise SmartClassError('已暂停')

        with patch.object(service, 'import_group', run):
            await service.start_import(service.Selection(ids=list('ABCD')))
            await until(lambda: len(started) == 3)
            await service.stop()
            saved = await service.start_import(service.Selection(ids=['E']))
            self.assertTrue(saved['deferred'])
            self.assertEqual(saved['added'], ['E'])
            await service.job
            self.assertEqual(started, list('ABC'))
            self.assertTrue(all(i['state'] == 'paused' for i in service.queue_state['items']))
            self.assertTrue(all(i['state'] == 'paused' for i in service.imports.values()))
        with patch.object(service, 'import_group', AsyncMock()) as run:
            await service.start_import(service.Selection(ids=['E']))
            await service.job
            self.assertEqual(run.await_count, 1)
            self.assertTrue(all(i['state'] == 'paused' for i in service.queue_state['items'][:4]))
            await service.resume_queue()
            await service.job
            self.assertEqual(run.await_count, 5)

    async def test_retry_one_lesson_leaves_other_interrupted_lessons_alone(self):
        service.queue_state['items'] = [{'group': self.groups[k], 'state':'interrupted','options':{}}
                                        for k in ('A','B')]
        with patch.object(service,'import_group',AsyncMock()) as run:
            result = await service.resume_queue(lesson_id='B')
            self.assertTrue(result['started'])
            await service.job
            self.assertEqual([i['state'] for i in service.queue_state['items']], ['interrupted','completed'])
            run.assert_awaited_once_with(self.groups['B'], {})
            self.assertFalse((await service.resume_queue(lesson_id='B'))['started'])

    async def test_resume_restores_saved_login_without_manual_reconnect(self):
        service.status.update(identity=None, authenticated=False)
        service.queue_state['items'] = [{'group': self.groups['A'], 'state': 'interrupted', 'options': {}}]
        def verify_started(group, options):
            self.assertTrue(service.status['authenticated'])
        with patch.object(service.client, 'ensure_login', return_value={'name': 'saved'}) as login, \
             patch.object(service, 'import_group', AsyncMock(side_effect=verify_started)) as run:
            self.assertTrue((await service.resume_queue())['started'])
            with self.assertRaises(HTTPException):
                await service.resume_queue()
            await service.job
        login.assert_called_once()
        run.assert_awaited_once()
        self.assertEqual(service.queue_view()['remaining'], 0)

    async def test_platform_outage_does_not_block_local_work_or_lose_queue(self):
        service.status.update(identity=None, authenticated=False)
        service.queue_state['items'] = [{'group': self.groups['A'], 'state': 'interrupted', 'options': {}}]
        with patch.object(service.client, 'ensure_login', side_effect=SmartClassError('平台请求失败（HTTP 502）')) as login, \
             patch.object(service, 'import_group', AsyncMock()) as run:
            await service.resume_queue()
            await service.job
        login.assert_called_once()
        run.assert_awaited_once()
        self.assertFalse(service.status['authenticated'])
        self.assertIn('502', service.status['connection_warning'])
        self.assertEqual(service.queue_view()['remaining'], 0)

    async def test_old_completed_replay_without_note_owner_reappears_for_retry(self):
        service.queue_state['items'] = [{'group': self.groups[k], 'state':'completed','options':{}}
                                        for k in ('A','B')]
        for key in ('A','B'):
            service.imports[key] = {'record_id':key, 'state':'completed', 'summary_generated':False,
                                    'phases':{'summary':{'state':'error'}}}
        records = [{'id':'A','status':'completed','summary_job':{}},
                   {'id':'B','status':'completed','summary_job':{'status':'running'}}]
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={'records':records})))
        with patch.object(service.httpx, 'AsyncClient', return_value=client):
            await reconcile_imports()
        self.assertEqual([i['state'] for i in service.queue_state['items']], ['error','completed'])
        self.assertEqual(service.queue_view()['remaining'], 1)

    async def test_completed_note_reconciles_queue_without_regeneration(self):
        service.imports['A'] = {'record_id': 'saved', 'state': 'interrupted'}
        service.queue_state['items'] = [{'group': self.groups['A'], 'state': 'interrupted', 'options': {}}]
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'records': [
            {'id': 'saved', 'status': 'completed', 'summary_job': {'status': 'completed'}}]}))
        client = httpx.AsyncClient(transport=transport)
        with patch.object(service.httpx, 'AsyncClient', return_value=client):
            await reconcile_imports()
        self.assertEqual(service.queue_view()['remaining'], 0)
        self.assertEqual(service.imports['A']['state'], 'completed')

    async def test_reconcile_imports_uses_in_process_recording_store_when_mounted(self):
        service.imports['A'] = {'record_id': 'saved', 'state': 'interrupted'}
        service.queue_state['items'] = [{'group': self.groups['A'], 'state': 'interrupted', 'options': {}}]
        fake_rec = SimpleNamespace(
            id='saved',
            metadata={'status': 'completed', 'summary_job': {'status': 'completed'}, 'ai_note_summary': {'summary': 'ok'}},
        )
        fake_store = SimpleNamespace(find=lambda rid: fake_rec if rid == 'saved' else None)
        with patch.object(service.app.state, 'recording_store', fake_store, create=True), \
             patch.object(service.httpx, 'AsyncClient', side_effect=AssertionError('should not call /api/library')):
            await reconcile_imports()
        self.assertEqual(service.imports['A']['state'], 'completed')
        self.assertTrue(service.imports['A']['summary_generated'])

    async def test_slides_interruption_logs_stack_without_request_data(self):
        group = {**self.groups['A'], 'provider_id': 'bilibili', 'course_name': '向量'}
        item = {'group': group, 'state': 'queued', 'options': {'import_mode': 'slides_only'}}
        service.queue_state['items'] = [item]

        def fail_resolve(*args, **kwargs):
            request = httpx.Request('GET', 'https://media.invalid/lecture?token=test-query',
                                    headers={'Cookie': 'test-cookie', 'Authorization': 'Bearer test-auth'})
            try:
                raise ValueError(str(request.url))
            except ValueError as exc:
                raise httpx.ReadError(f'Cookie: {request.headers["cookie"]} Authorization: test-auth', request=request) from exc

        files = SimpleNamespace(store=SimpleNamespace(settings=SimpleNamespace(categories=['向量'])))
        with patch.dict(service.app.state._state, course_file_api=files), \
                patch.object(service.get_provider('bilibili'), 'resolve_media', fail_resolve), \
                self.assertLogs(service.__name__, level='WARNING') as logs:
            await service.run_queue()
        self.assertEqual(item['state'], 'interrupted')
        self.assertIn('网络或本机服务中断', service.imports['A']['message'])
        output = '\n'.join(logs.output)
        self.assertIn('ReadError', output)
        self.assertIn('extract_group_video', output)
        self.assertRegex(output, r'test_course_pipeline\.py:\d+ in fail_resolve')
        self.assertNotRegex(output, r'(?i)cookie|authorization|media\.invalid|test-query|test-auth')

    async def test_failed_task_does_not_retry_forever_and_can_be_appended_again(self):
        started, release = [], asyncio.Event()

        async def run(group, config):
            started.append(group['id'])
            if group['id'] == 'A':
                raise SmartClassError('网络中断')
            await release.wait()

        with patch.object(service, 'import_group', run):
            await service.start_import(service.Selection(ids=['A', 'B']))
            await until(lambda: service.queue_state['items'][0]['state'] == 'interrupted')
            await service.start_import(service.Selection(ids=['A']))
            await until(lambda: started.count('A') == 2)
            release.set()
            await service.job
            self.assertEqual(started.count('A'), 2)

    async def test_single_period_and_later_pair_never_download_same_source_together(self):
        self.groups['C']['videos'].append({'NewID': 'A'})
        started, release_first, release_rest = [], asyncio.Event(), asyncio.Event()
        async def run(group, config):
            started.append(group['id'])
            await (release_first if group['id'] == 'A' else release_rest).wait()
        with patch.object(service, 'import_group', run):
            await service.start_import(service.Selection(ids=['A', 'B', 'C']))
            await until(lambda: len(started) == 2)
            self.assertEqual(started, ['A', 'B'])
            release_first.set()
            await until(lambda: len(started) == 3)
            self.assertEqual(started, ['A', 'B', 'C'])
            release_rest.set()
            await service.job

    async def test_refresh_remains_available_while_queue_runs(self):
        release = asyncio.Event()
        async def run(*args):
            await release.wait()
        with patch.object(service, 'import_group', run), \
                patch.object(service.client, 'ensure_login', return_value={'name': 'test'}), \
                patch.object(service.client, 'courses', return_value=[]) as courses:
            await service.start_import(service.Selection(ids=['A']))
            runner = service.job
            await service.refresh_courses()
            await service.catalog_job
            self.assertIs(service.job, runner)
            self.assertEqual(service.status['state'], 'running')
            courses.assert_called_once()
            release.set()
            await runner

    async def test_complete_local_input_resumes_without_campus_urls_or_download(self):
        from types import SimpleNamespace
        saved={'course_stream':{'input_complete':True,'keys':['A'],
            'sources':[{'video_id':'A','segment_id':'1'}]}}
        record=SimpleNamespace(metadata=saved)
        store=SimpleNamespace(find=lambda ident:record if ident=='saved-record' else None)
        entry={'id':'A','record_id':'saved-record'};service.begin_import_progress(entry,{})
        group={'id':'A','title':'A','duration':100,'videos':[{'NewID':'A'}]}
        with tempfile.TemporaryDirectory() as raw:
            state={'id':'saved-record','directory':raw,'next_index':1,'status':'processing',
                'download_complete':True,'download_seconds':100,'asr_seconds':100,
                'corrected_segments':1,'segments':1,'ai_errors':0,'asr_complete':True}
            def handler(request):
                if request.method=='POST':
                    self.assertEqual(json.loads(request.content)['sources'],saved['course_stream']['sources'])
                    return httpx.Response(200,json=state)
                self.assertEqual(request.url.path,'/api/course-streams/saved-record')
                return httpx.Response(200,json={**state,'status':'completed'})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as local:
                with patch.object(service.app.state,'recording_store',store,create=True),patch.object(service.client,'audio_sources',side_effect=AssertionError('Unneeded campus call')),patch.object(service,'stream_audio',side_effect=AssertionError('Unneeded download')):
                    result=await service.import_stream(local,group,{},entry)
            self.assertEqual(result['status'],'completed')
            self.assertEqual(entry['phases']['asr']['state'],'completed')

    async def test_download_slot_moves_to_next_course_before_asr_finishes(self):
        states, downloaded = {}, []
        release_asr = asyncio.Event()
        with tempfile.TemporaryDirectory() as raw:
            def handler(request):
                if request.method == 'POST' and request.url.path == '/api/course-streams':
                    import json
                    ident = json.loads(request.content)['key']
                    directory = Path(raw) / ident
                    directory.mkdir()
                    states[ident] = {'id': ident, 'directory': str(directory), 'next_index': 0,
                                    'status': 'processing', 'download_complete': False,
                                    'download_seconds': 0, 'asr_seconds': 0,
                                    'corrected_segments': 0, 'segments': 0, 'ai_errors': 0}
                    return httpx.Response(200, json=states[ident])
                ident = request.url.path.split('/')[3]
                if request.url.path.endswith('/finish'):
                    states[ident].update(download_complete=True, download_seconds=100)
                    downloaded.append(ident)
                if release_asr.is_set():
                    states[ident].update(status='completed', asr_seconds=100)
                return httpx.Response(200, json=states[ident])

            def decode(sources, on_chunk, progress, stop, resume):
                on_chunk(bytes(32000), {'source': 1, 'samples': 0})
                return []

            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as local:
                with patch.object(service, 'download_slots', asyncio.Semaphore(1)), \
                        patch.object(service.client, 'audio_sources', return_value=[]), \
                        patch.object(service, 'stream_audio', decode):
                    tasks = []
                    for ident in 'ABC':
                        entry = {'id': ident}
                        service.begin_import_progress(entry, {})
                        tasks.append(asyncio.create_task(service.import_stream(local,
                            {'id': ident, 'title': ident, 'duration': 100, 'periods': []}, {}, entry)))
                    try:
                        async with asyncio.timeout(5):
                            while len(downloaded) < 3:
                                await asyncio.sleep(.01)
                        self.assertCountEqual(downloaded, 'ABC')
                        self.assertTrue(all(not task.done() for task in tasks))
                        self.assertTrue(all(state['asr_seconds'] == 0 for state in states.values()))
                        release_asr.set()
                        await asyncio.gather(*tasks)
                        service.save_imports.assert_any_call(force=False)
                    finally:
                        service.stop_event.set()
                        await asyncio.gather(*tasks, return_exceptions=True)

    async def test_note_wait_does_not_hold_the_only_course_ingestion_slot(self):
        with tempfile.TemporaryDirectory() as raw:
            groups = {ident: {**self.groups[ident], 'course_name': '测试', 'duration': 100,
                'start': '2026-10-15 13:45', 'stop': '2026-10-15 15:20', 'periods': []}
                for ident in 'AB'}
            service.group_rows.update(groups)
            submitted = []

            def handler(request):
                if request.url.path == '/api/library':
                    return httpx.Response(200, json={'records': [], 'category_profiles': {}})
                if request.url.path.endswith('/summary-jobs'):
                    submitted.append(request.url.path.split('/')[3])
                    return httpx.Response(200, json={'accepted': True})
                self.fail('Course ingestion must not poll a blocked note: ' + request.url.path)

            async def transcribed(local, group, config, entry):
                return {'id': group['id'], 'directory': raw, 'status': 'completed',
                    'ai_in_background': True, 'refinement': {'remaining_segments': 4}}

            real_client = httpx.AsyncClient
            with patch.object(service.httpx, 'AsyncClient',
                              side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handler))), \
                 patch.object(service, 'import_stream', transcribed), \
                 patch.object(service, 'PIPELINE_CONCURRENCY', 1):
                await service.start_import(service.Selection(ids=['A', 'B']))
                await asyncio.wait_for(service.job, 2)
            self.assertEqual(submitted, ['A', 'B'])
            self.assertEqual(service.queue_view()['remaining'], 0)
            for entry in service.imports.values():
                self.assertFalse(entry['summary_generated'])
                self.assertEqual(entry['phases']['asr']['state'], 'completed')
                self.assertEqual(entry['phases']['correction']['state'], 'running')
                self.assertEqual(entry['phases']['summary']['state'], 'running')

    async def test_note_submission_failure_keeps_successful_asr_and_error_truthful(self):
        group = {**self.groups['A'], 'course_name': '测试', 'duration': 100,
                 'start': '2026-10-15 13:45', 'stop': '2026-10-15 15:20', 'periods': []}
        with tempfile.TemporaryDirectory() as raw:
            def handler(request):
                if request.url.path == '/api/library':
                    return httpx.Response(200, json={'records': [], 'category_profiles': {}})
                return httpx.Response(409, json={'detail': 'synthetic AI configuration failure'})

            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            with patch.object(service.httpx, 'AsyncClient', return_value=client), \
                 patch.object(service, 'import_stream', AsyncMock(return_value={
                     'id': 'saved-record', 'directory': raw, 'status': 'completed'})):
                with self.assertRaisesRegex(SmartClassError, '笔记提交尚未确认'):
                    await service.import_group(group, {'generate_summary': True, 'summary_provider': {'model': 'saved'}})
            entry = service.imports['A']
            self.assertEqual(entry['state'], 'interrupted')
            self.assertFalse(entry['summary_generated'])
            self.assertEqual(entry['phases']['asr']['state'], 'completed')
            self.assertEqual(entry['phases']['summary']['state'], 'error')
            self.assertIn('尚未确认', entry['message'])


class ProgressCheckpointTests(unittest.TestCase):
    def test_progress_checkpoint_is_throttled_and_completion_forces_a_save(self):
        with tempfile.TemporaryDirectory() as raw, \
             patch.object(service, 'STATE_DIR', Path(raw)), \
             patch.object(service, 'imports', {'synthetic': {'progress': 12.7}}), \
             patch.object(service, '_last_import_save', 0), \
             patch.object(service.time, 'monotonic', side_effect=[10, 11, 12, 12.1]):
            service.save_imports(force=False)
            checkpoint = Path(raw) / 'imports.json'
            self.assertEqual(json.loads(checkpoint.read_text())['synthetic']['progress'], 12.7)
            service.imports['synthetic']['progress'] = 48.8
            service.save_imports(force=False)
            self.assertEqual(json.loads(checkpoint.read_text())['synthetic']['progress'], 12.7)
            service.save_imports(force=False)
            self.assertEqual(json.loads(checkpoint.read_text())['synthetic']['progress'], 48.8)
            service.imports['synthetic']['progress'] = 100
            service.save_imports()
            self.assertEqual(json.loads(checkpoint.read_text())['synthetic']['progress'], 100)


if __name__ == '__main__':
    unittest.main()
