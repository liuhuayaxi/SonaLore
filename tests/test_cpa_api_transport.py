from tests import isolation  # noqa: F401

import asyncio
import hashlib
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sonalore_app import ai, api_materials, batch_ai, review_scope, section_page_review
from sonalore_app.batch_pipeline import SegmentCorrectionPipeline
from sonalore_app.note_markdown_batches import write_batches
from sonalore_app.yuketang.vision import vision_provider
from tests.test_section_page_review import section


PROVIDER = {
    'transport': 'api', 'model': 'gemini-4-hydrogen-xhigh', 'base_url': 'https://gateway.invalid/v1',
    'context_window': 1_048_576, 'max_output_tokens': 8000, 'concurrency': 2,
    'api_mode': 'chat_completions', 'extra_params': {'reasoning_effort': 'low'},
}


def mocked_client(handler):
    @asynccontextmanager
    async def client(_timeout):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as session:
            yield session
    return client


def completion(content, headers=None):
    return httpx.Response(200, headers=headers, json={
        'choices': [{'finish_reason': 'stop', 'message': {'content': content}}],
    })


class APITextTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_budget_and_request_receipts_across_formats(self):
        bodies = []
        async def respond(request):
            body = json.loads(request.content)
            bodies.append(body)
            if 'messages' in body:
                return completion('ok', {'x-request-id': 'gateway-request'})
            return httpx.Response(200, json={'output_text': 'ok'})

        with patch.object(ai, 'shared_ai_client', mocked_client(respond)):
            for api_mode, effort, downstream in (
                ('chat_completions', 'low', 'gateway-request'), ('responses', 'medium', None),
            ):
                config = {'ai': {**PROVIDER, 'api_mode': api_mode, 'extra_params': {'reasoning_effort': effort}}}
                self.assertEqual(ai.output_limit_for(config, 'sentence', 160), 160)
                text = await ai.request_ai_text(instructions='reply', payload={}, config=config,
                                                mode='sentence', max_output_tokens=160)
                self.assertEqual(text, 'ok')
                if downstream:
                    self.assertEqual(ai.last_api_request_id.get(), downstream)
                else:
                    self.assertRegex(ai.last_api_request_id.get(), r'^api-[0-9a-f-]{36}$')
        self.assertEqual(bodies[0]['max_tokens'], 2208)
        self.assertEqual(bodies[1]['max_output_tokens'], 4256)

    async def test_explicit_protocol_never_replays_failed_request_on_other_endpoint(self):
        for protocol, expected in [('chat_completions', '/v1/chat/completions'), ('responses', '/v1/responses')]:
            paths = []
            async def reject(request):
                paths.append(request.url.path)
                return httpx.Response(404, json={'error': {'message': 'unsupported'}})
            with patch.object(ai, 'shared_ai_client', mocked_client(reject)):
                with self.assertRaises(ai.AIRequestError):
                    await ai.request_ai_text(instructions='reply', payload={}, mode='sentence',
                        config={'ai': {**PROVIDER, 'api_mode': protocol}}, max_output_tokens=128)
            self.assertEqual(paths, [expected])

    def test_budget_caps_and_disabled_thinking(self):
        base = PROVIDER['base_url']
        for extra in ({'reasoning_effort': 'none'}, {'reasoning_effort': 'off'},
                      {'reasoning_effort': 'disabled'}, {'enable_thinking': False, 'reasoning_effort': 'high'}):
            self.assertEqual(ai._wire_output_limit(160, 65_536, base, extra), 160)
        self.assertEqual(ai._wire_output_limit(512, 65_536, 'https://api.siliconflow.example',
                                               {'reasoning_effort': 'medium'}), 512)
        self.assertEqual(ai._wire_output_limit(512, 65_536, base, {'reasoning': {'effort': 'high'}}), 6656)
        self.assertEqual(ai._wire_output_limit(32_000, 1_048_576, base, {'reasoning_effort': 'medium'}), 32768)
        self.assertEqual(ai._wire_output_limit(4000, 8192, base, {'reasoning_effort': 'low'}), 4096)

    async def test_long_context_grouping_respects_output_budget(self):
        config = {'ai': {'correction_provider': PROVIDER}, 'ai_correction': True}
        self.assertTrue(ai.uses_long_context_gemini(config, 'correction'))
        for change in ({'base_url': ''}, {'context_window': 65_535}, {'model': 'other-model'}):
            self.assertFalse(ai.uses_long_context_gemini({'ai': {**PROVIDER, **change}}, 'sentence'))
        pipeline = SegmentCorrectionPipeline(None, config)
        try:
            self.assertTrue(pipeline.grouped)
            self.assertLessEqual(pipeline.batch_tokens, 3500)
            self.assertGreater(pipeline.batch_tokens, 3000)
        finally:
            pipeline.task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pipeline.task

    async def test_refinement_uses_nearby_context_and_preserves_the_entire_source(self):
        import app
        from sonalore_app.context_budget import estimate_tokens
        from tests.test_reader_pipeline import record_at

        with tempfile.TemporaryDirectory() as raw:
            record = record_at(Path(raw), ai_note_summary={})
            record.segments = [
                {'id': i, 'start': i * 30, 'end': i * 30 + 25, 'raw': f'第{i}段。' + '术语与课堂陈述。' * 36}
                for i in range(1, 86)
            ]
            config = {'ai': {'correction_provider': {**PROVIDER, 'concurrency': 6}}}
            seen = []
            affinity = set()
            active = peak = 0

            async def respond(request):
                nonlocal active, peak
                body = json.loads(request.content)
                self.assertEqual(body['response_format'], {'type': 'json_object'})
                self.assertEqual(body['max_tokens'], 8_000 + 2_048)
                self.assertEqual(request.headers['user-agent'], 'SonaLore/1 (transcript-correction)')
                affinity.add(request.headers['x-session-id'])
                source = json.loads(body['messages'][1]['content'])
                self.assertLessEqual(estimate_tokens(source['previous_transcript_context']), 1024)
                self.assertLessEqual(sum(estimate_tokens(row['content']) for row in body['messages']), 8000)
                seen.extend(item['id'] for item in source['segments'])
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(.001)
                active -= 1
                return completion(json.dumps({'blocks': [
                    {'segment_ids': [part['id']], 'corrected': part['text']} for part in source['segments']
                ]}))

            with patch.object(ai, 'shared_ai_client', mocked_client(respond)):
                await app._run_refinement_job_unlocked(record, config)
            self.assertEqual(sorted(seen), list(range(1, 86)))
            self.assertEqual(len(affinity), 1)
            self.assertEqual(peak, 2)

    async def test_truncated_correction_splits_once_and_keeps_the_good_half(self):
        config = {'ai': {'correction_provider': PROVIDER}}
        segments = [{'id': i, 'raw': f'原始转写{i}'} for i in range(1, 5)]
        calls, saved = [], []

        async def respond(request):
            body = json.loads(request.content)
            ids = [s['id'] for s in json.loads(body['messages'][1]['content'])['segments']]
            self.assertEqual(body['max_tokens'], 8_000 + 2_048)
            calls.append(ids)
            if ids == [1, 2]:
                return completion(json.dumps({'blocks': [
                    {'segment_ids': [i], 'corrected': f'转写{i}'} for i in ids
                ]}))
            return httpx.Response(200, json={
                'choices': [{'finish_reason': 'length', 'message': {'content': ''}}],
            })

        with patch.object(ai, 'shared_ai_client', mocked_client(respond)):
            with self.assertRaises(ai.AIRequestError) as failed:
                await ai.polish_timestamped_segments_resilient(segments, 'Chinese', config,
                                                                on_checkpoint=saved.extend)
        self.assertEqual(calls, [[1, 2, 3, 4], [1, 2], [3, 4]])
        self.assertEqual(failed.exception.kind, 'correction_split_limit')
        self.assertFalse(failed.exception.retriable)
        self.assertEqual([row['segment_ids'] for row in saved], [[1], [2]])

    async def test_rate_limits_stop_the_task_and_do_not_submit_the_queued_batches(self):
        import app
        from tests.test_reader_pipeline import record_at

        with tempfile.TemporaryDirectory() as raw:
            record = record_at(Path(raw), ai_note_summary={})
            record.segments = [
                {'id': i, 'start': i * 30, 'end': i * 30 + 25, 'raw': '录音原文。' * 140}
                for i in range(1, 30)
            ]
            config = {'ai': {'correction_provider': {**PROVIDER, 'concurrency': 6}}}
            calls = []

            async def respond(request):
                calls.append(request.url.path)
                await asyncio.sleep(.001)
                return httpx.Response(429, json={'error': {'code': 'rate_limit'}})

            with patch.object(ai, 'shared_ai_client', mocked_client(respond)):
                with self.assertRaises(ai.AIRequestError) as failed:
                    await app._run_refinement_job_unlocked(record, config)
            self.assertEqual(failed.exception.kind, 'rate_limit')
            self.assertFalse(app._may_auto_retry(failed.exception))
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(not s.get('corrected') for s in record.segments))

    async def test_invalid_json_is_not_replayed_for_gemini_correction(self):
        config = {'ai': {'correction_provider': PROVIDER}}
        calls = []

        async def respond(request):
            calls.append(request.url.path)
            return completion('unparseable')

        with patch.object(ai, 'shared_ai_client', mocked_client(respond)):
            with self.assertRaises(ai.AIRequestError) as failed:
                await ai.request_ai_json(instructions='reply', payload={}, config=config,
                                         mode='correction', max_output_tokens=160)
        self.assertEqual(failed.exception.kind, 'invalid_json')
        self.assertEqual(calls, ['/v1/chat/completions'])

    async def test_configured_summary_uses_illustrated_pipeline(self):
        record = Mock()
        config = {'ai': {'summary_provider': PROVIDER}}
        with patch('sonalore_app.refinement.finalize_corrections'), \
             patch('sonalore_app.fast_note.generate_fast', AsyncMock(return_value={'text': 'note'})) as generate, \
             patch.object(batch_ai, '_section_page_links', AsyncMock()) as links:
            self.assertEqual(await batch_ai.build_note_summary(record, config), {'text': 'note'})
        generate.assert_awaited_once_with(record, config)
        links.assert_awaited_once_with(record, config)

    async def test_anticipated_page_output_splits_before_request(self):
        doc = {'sections': [section(n, f'Topic {n}', 1) for n in range(1, 9)]}
        markdown = '# Notes\n' + '\n'.join(f'## Topic {n}\nA paragraph' for n in range(1, 9))
        config = {'ai': {'correction_provider': {**PROVIDER, 'max_output_tokens': 700}}}
        sizes = []
        async def answer(*, payload, max_output_tokens, **kwargs):
            sizes.append(len(payload['items']))
            self.assertLessEqual(max_output_tokens, 700)
            return {'items': [{'id': item['id'], 'page': 1, 'sure': True} for item in payload['items']]}
        with patch.object(ai, 'request_ai_json', answer):
            stats = await section_page_review.review(doc, markdown, [{'source_id': 's', 'pages': ['A page']}], config)
        self.assertEqual(sizes, [4, 4])
        self.assertEqual(stats['verified'], 8)

    async def test_markdown_checkpoint_prefers_fresh_api_receipt(self):
        payload = {'coverage': {'knowledge': [{'id': 'x'}]}, 'images': []}
        ai.last_api_request_id.set('previous-request')
        async def write(**kwargs):
            self.assertFalse(ai.last_api_request_id.get())
            ai.last_api_request_id.set('api-writer')
            return '<!-- knowledge:x -->text<!-- /knowledge:x -->'
        with tempfile.TemporaryDirectory() as raw, \
             patch('sonalore_app.note_markdown_batches.request_ai_text', write):
            _, receipts = await write_batches('write', payload, {}, Path(raw))
        self.assertEqual(receipts, ['api-writer'])


class APIMaterialTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.first = self.root / 'first.png'
        self.second = self.root / 'second.jpg'
        self.text = self.root / 'excerpt.txt'
        self.first.write_bytes(b'first')
        self.second.write_bytes(b'second')
        self.text.write_text('course excerpt')
        self.schema = {'type': 'object', 'required': ['seen'], 'properties': {'seen': {'type': 'boolean'}}}

    async def test_ordered_images_text_schema_and_hashed_receipt(self):
        async def respond(request):
            self.assertEqual(request.url.path, '/v1/chat/completions')
            body = json.loads(request.content)
            self.assertEqual(body['reasoning_effort'], 'low')
            self.assertEqual(body['max_tokens'], 10048)
            self.assertEqual(body['response_format']['json_schema']['schema'], self.schema)
            parts = body['messages'][1]['content']
            self.assertTrue(any('course excerpt' in item.get('text', '') for item in parts))
            self.assertEqual([item['image_url']['url'] for item in parts if item['type'] == 'image_url'],
                             ['data:image/jpeg;base64,c2Vjb25k', 'data:image/png;base64,Zmlyc3Q='])
            return completion('{"seen": true}', {'x-request-id': 'materials-request'})

        with patch.object(api_materials, 'shared_ai_client', mocked_client(respond)), \
             patch.object(ai.ai_secret_store, 'get', return_value='') as secrets:
            text, receipt = await api_materials.request_materials(
                'inspect', self.root, {**PROVIDER, '_mode': 'correction'},
                read_paths=[self.first, self.text, self.second], require_images=[self.second, self.first],
                schema=self.schema,
            )
        secrets.assert_called_once_with('correction', PROVIDER['base_url'])
        self.assertEqual(json.loads(text), {'seen': True})
        self.assertEqual(receipt['session_id'], 'materials-request')
        self.assertEqual(receipt['viewed_file_sha256'][str(self.text.resolve())],
                         hashlib.sha256(self.text.read_bytes()).hexdigest())
        self.assertEqual(json.loads(next((self.root / 'sessions').glob('api-*.json')).read_text()), receipt)

    async def test_responses_sends_ordered_images_and_validates_structured_output(self):
        async def respond(request):
            self.assertEqual(request.url.path, '/v1/responses')
            body = json.loads(request.content)
            self.assertNotIn('messages', body)
            self.assertNotIn('response_format', body)
            self.assertEqual(body['reasoning'], {'effort':'low'})
            self.assertEqual(body['text']['format']['schema'], self.schema)
            self.assertEqual(body['max_output_tokens'], 10048)
            content = body['input'][0]['content']
            self.assertEqual([p['image_url'] for p in content if p['type'] == 'input_image'],
                             ['data:image/jpeg;base64,c2Vjb25k', 'data:image/png;base64,Zmlyc3Q='])
            return httpx.Response(200, headers={'x-request-id':'vision-request'}, json={
                'output':[{'type':'message', 'content':[{'type':'output_text', 'text':'{"seen":true}'}]}]})
        with patch.object(api_materials, 'shared_ai_client', mocked_client(respond)):
            text, receipt = await api_materials.request_materials('inspect', self.root,
                {**PROVIDER, 'api_mode':'responses'}, read_paths=[self.first, self.second],
                require_images=[self.second, self.first], schema=self.schema)
        self.assertEqual(json.loads(text), {'seen':True})
        self.assertEqual(receipt['session_id'], 'vision-request')
        self.assertEqual(receipt['viewed_file_sha256'][str(self.first.resolve())], hashlib.sha256(b'first').hexdigest())

    async def test_retries_four_times_and_stores_only_failure_metadata(self):
        attempts = 0
        async def respond(request):
            nonlocal attempts
            attempts += 1
            return httpx.Response(503, text='upstream-private-diagnostic')
        with patch.object(api_materials, 'shared_ai_client', mocked_client(respond)), \
             patch.object(ai.asyncio, 'sleep', AsyncMock()):
            with self.assertRaises(api_materials.MaterialSessionError) as failure:
                await api_materials.request_materials('probe', self.root, PROVIDER)
        self.assertEqual(attempts, 5)
        self.assertEqual(failure.exception.kind, 'provider_busy')
        report = next((self.root / 'sessions').glob('failed-*.json')).read_text()
        self.assertNotIn('upstream-private-diagnostic', report + str(failure.exception))
        self.assertEqual(json.loads(report)['http_status'], 503)

    async def test_rejects_unallowed_paths_and_context_overflow_before_http(self):
        gate = Mock()
        with tempfile.TemporaryDirectory() as outside, patch.object(api_materials, 'shared_ai_client', gate):
            external = Path(outside) / 'external.png'
            external.touch()
            link = self.root / 'link.png'
            link.symlink_to(external)
            for provider, paths, kind in (
                (PROVIDER, [link], 'material_read_path'),
                ({**PROVIDER, 'context_window': 8192}, [self.first, self.second], 'input_too_long'),
            ):
                with self.assertRaises(api_materials.MaterialSessionError) as failure:
                    await api_materials.request_materials('probe', self.root, provider,
                                                          read_paths=paths, require_images=paths)
                self.assertEqual(failure.exception.kind, kind)
        gate.assert_not_called()

    async def test_rejects_schema_violation_and_post_request_mutation(self):
        for mutate, expected in ((False, 'invalid_json'), (True, 'material_changed')):
            async def respond(request):
                if mutate:
                    self.text.write_text('changed')
                return completion('{"seen": true}' if mutate else '{"seen": 1}')
            with patch.object(api_materials, 'shared_ai_client', mocked_client(respond)):
                with self.assertRaises(api_materials.MaterialSessionError) as failure:
                    await api_materials.request_materials('probe', self.root, PROVIDER,
                                                          read_paths=[self.text], schema=self.schema)
            self.assertEqual(failure.exception.kind, expected)
        self.assertFalse(list((self.root / 'sessions').glob('api-*.json')))

    async def test_scope_cache_and_yuketang_select_api_vision(self):
        source = {'source_id': 'slides', 'sha256': hashlib.sha256(b'second').hexdigest(),
                  'pages': [{'text': '学习重点'}], 'path': self.second.name, 'name': 'Slides'}
        image = {'page': 1, 'path': self.first.name, 'sha256': hashlib.sha256(b'first').hexdigest()}
        async def respond(request):
            return completion(json.dumps({'items': [{'page': 1, 'level': 'mastery', 'text': '原始要求'}],
                                          'read_pages': [1]}))
        package = {'sources': [source], 'learning_scope_candidates': [{'page': 1, 'source_id': 'slides'}],
                   'category': '课堂', 'course_id': 'test'}
        with patch.object(api_materials, 'shared_ai_client', mocked_client(respond)), \
             patch.object(review_scope, 'PRIVATE_ROOT', self.root), \
             patch.object(review_scope, 'text_only_source', return_value=False), \
             patch.object(review_scope, 'extract_image', return_value=image):
            one = await review_scope.prepare(package, self.root, {**PROVIDER, '_mode': 'correction'})
            two = await review_scope.prepare(package, self.root, {**PROVIDER, '_mode': 'correction'})
        self.assertTrue(one['enabled'])
        self.assertEqual(one, two)
        cache = json.loads(next((self.root / 'review-materials-cache').glob('*/*.json')).read_text())
        self.assertEqual(cache['receipt']['verification_method'], 'api_original_page_images')
        self.assertEqual(vision_provider({'ai': {'summary_provider': PROVIDER}})['_mode'], 'summary')
        self.assertIsNone(vision_provider({'ai': {'summary_provider': {'context_window': 131072}}}))
