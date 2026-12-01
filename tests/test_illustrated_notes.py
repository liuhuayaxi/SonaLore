from tests import isolation  # noqa: F401
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sonalore_app.inference_providers import DEFAULTS, InferenceSettings, normalize
from sonalore_app.knowledge.settings import embedding_contract, DEFAULTS as KNOWLEDGE
from sonalore_app.review_materials import safe_path, extract_image, bind_markdown_images,lesson_precedes
from sonalore_app.storage import RecordingRecord

spec=importlib.util.spec_from_file_location('classroom_test',Path(__file__).resolve().parents[1]/'ai-infer-node/server/classroom.py')
node=importlib.util.module_from_spec(spec);spec.loader.exec_module(node)


REMOTE_DEFAULTS = {**DEFAULTS, 'base_url': 'http://127.0.0.1:19876'}


class ReplicaTests(unittest.TestCase):
    def test_course_contract_filters_and_incremental_delete(self):
        with tempfile.TemporaryDirectory() as raw:
            store=node.VectorReplica(Path(raw)/'vectors.db')
            contract={'dimension':2,'revision':'a'}
            def put(course,ident,kind='lecture',lesson='lesson-one',derived=False):
                return store.sync({'course_id':course,'contract':contract,'upsert':[{'id':ident,'version':'v1','vector':[1.,0.],
                    'source_type':kind,'lesson_id':lesson,'derived':derived}]})
            put('physics','p');put('chemistry','c');put('physics','future',lesson='future');put('physics','ai','summary',derived=True)
            result=store.search({'course_id':'physics','contract':contract,'vector':[1.,0.],'lesson_id':'lesson-one'})
            self.assertEqual([m['chunk_id'] for m in result['matches']],['p'])
            self.assertEqual(store.search({'course_id':'physics','contract':{**contract,'revision':'b'},'vector':[1.,0.]})['matches'],[])
            prior=result['index_version']
            store.sync({'course_id':'physics','contract':contract,'delete':['p']})
            self.assertNotEqual(store.version('physics',contract),prior)
            self.assertNotIn('p',store.manifest('physics',contract))
            self.assertIn('c',store.manifest('chemistry',contract))

    def test_rejects_nonfinite_unnormalized_or_wrong_dimension_vectors(self):
        with tempfile.TemporaryDirectory() as raw:
            store=node.VectorReplica(Path(raw)/'db')
            for vector in ([1.], [2.,0.], [float('nan'),0.]):
                with self.subTest(vector=vector),self.assertRaises(ValueError):
                    store.sync({'course_id':'c','contract':{'dimension':2},'upsert':[{'id':'x','version':'1','vector':vector,'source_type':'lecture'}]})
            self.assertEqual(store.manifest('c',{'dimension':2}),{})


class AssetTests(unittest.TestCase):
    def test_history_order_uses_instants_and_never_future_or_unknown_timezone(self):
        current='2026-10-12T09:50:00+08:00'
        self.assertFalse(lesson_precedes('2026-10-12T09:00:00Z',current))
        self.assertFalse(lesson_precedes('2026-10-12T01:50:00Z',current))
        self.assertTrue(lesson_precedes('2026-10-12T01:49:00Z',current))
        self.assertFalse(lesson_precedes('2026-10-11T08:00:00',current))
    def test_unsafe_paths_and_symlink_escape(self):
        with tempfile.TemporaryDirectory() as raw,tempfile.TemporaryDirectory() as external:
            root=Path(raw);(root/'link').symlink_to(external,target_is_directory=True)
            for value in ('../a','/etc/passwd','https://x/a','x\\a','link/private.png'):
                with self.subTest(value=value),self.assertRaises(ValueError):safe_path(root,value)

    def test_original_page_crop_provenance_and_hash_guard(self):
        import fitz
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);(root/'sources').mkdir();source=root/'sources/a.pdf'
            doc=fitz.open();page=doc.new_page();page.insert_text((50,50),'Original lesson diagram');doc.save(source);doc.close()
            original_hash=hashlib.sha256(source.read_bytes()).hexdigest()
            package={'course_id':'course-a','sources':[{'source_id':'a','course_id':'course-a','path':'sources/a.pdf','sha256':original_hash,'name':'a.pdf','pages':[{'page':1}]}]}
            image=extract_image(root,package,{'source_id':'a','page':1,'concept':'topic','reason':'labels'})
            self.assertEqual(image['source_sha256'],original_hash);self.assertTrue((root/image['path']).is_file())
            for request in ({'source_id':'other','page':1},{'source_id':'a','page':2},{'source_id':'a','page':1,'bbox':[.9,0,.1,1]}):
                with self.assertRaises(ValueError):extract_image(root,package,request)
            source.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'版本'):extract_image(root,package,{'source_id':'a','page':1})

    def test_writer_source_page_locators_bind_only_to_real_inspected_images(self):
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);(root/'assets').mkdir();file=root/'assets/fig-0123456789abcdef.png';file.write_bytes(b'PNG fixture')
            sid='a'*32;image={'source_id':sid,'page':3,'path':'assets/'+file.name,'image_id':file.stem,'sha256':hashlib.sha256(file.read_bytes()).hexdigest()}
            md=f'![diagram](figures/{sid}_p3.png)\n\n![text slide](figures/{sid}_p4.png)'
            bound=bind_markdown_images(md,root,[image],[{'image':{'source_id':sid,'page':4},'reason':'text-only slide'}])
            self.assertIn('](assets/'+file.name+')',bound);self.assertNotIn('_p4',bound)
            with self.assertRaises(ValueError):bind_markdown_images(f'![made up](figures/{sid}_p99.png)',root,[image])
            with self.assertRaises(ValueError):bind_markdown_images('![escape](../outside.png)',root,[image])

    def test_edit_keeps_figure_package_and_history_preserves_assets(self):
        with tempfile.TemporaryDirectory() as raw:
            record=RecordingRecord(Path(raw),{'id':'sample-record','ai_note_summary':{'summary':'old','review_package':'.review-notes/old'}})
            record.save_all();record.update_note_summary('new')
            note=record.metadata['ai_note_summary']
            self.assertEqual((note['summary'],note['review_package'],note['source']),('new','.review-notes/old','edited'))
            self.assertNotIn('review_warning',note)  # a manual edit needs no PDF re-export or review
            from sonalore_app.note_history import versions,read_version
            old=read_version(record,versions(record)[0]['id'])
            self.assertEqual(old['review_package'],'.review-notes/old')



class RoutingTests(unittest.TestCase):
    def test_windows_worker_contract_matches_mac_and_rejects_semantic_drift(self):
        spec=importlib.util.spec_from_file_location('classroom_worker_test',Path(__file__).resolve().parents[1]/'ai-infer-node/workers/classroom_worker.py')
        worker=importlib.util.module_from_spec(spec);spec.loader.exec_module(worker)
        contract=embedding_contract(KNOWLEDGE);worker.verify_contract(contract)
        for key,value in [('revision','old'),('dimension',3),('pooling','mean'),('query_instruction','other'),('compute_dtype','float32')]:
            with self.subTest(key=key),self.assertRaises(ValueError):worker.verify_contract({**contract,key:value})
        from sonalore_app.knowledge.reranking import CONTRACT
        self.assertEqual(worker.RERANK_CONTRACT,CONTRACT)
    def test_power_saving_enforces_both_remote_only_and_snapshot_is_immutable(self):
        with tempfile.TemporaryDirectory() as raw:
            settings=InferenceSettings(Path(raw)/'routing.json')
            settings.save({**REMOTE_DEFAULTS,'classroom_power_saving':True})
            self.assertEqual(settings.for_task('asr')['asr_provider'],'remote_only')
            self.assertEqual(settings.for_task('knowledge')['knowledge_provider'],'remote_only')
            snapshot=settings.for_task('asr')
            settings.save({**REMOTE_DEFAULTS,'asr_provider':'local'})
            self.assertEqual(settings.for_task('asr',snapshot)['asr_provider'],'remote_only')

    def test_new_upload_cannot_use_stale_browser_local_override_in_power_mode(self):
        from sonalore_app.upload_jobs import UploadJobs
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);settings=InferenceSettings(root/'routing.json');settings.save({**REMOTE_DEFAULTS,'classroom_power_saving':True})
            jobs=UploadJobs(None,None,lambda value:value,lambda _:None)
            jobs.root=root/'uploads';jobs.path=jobs.root/'jobs.json';jobs.schedule=lambda *args:None
            source=root/'audio.wav';source.write_bytes(b'preserved audio')
            with patch('sonalore_app.inference_providers.inference_settings',settings):
                job=jobs.create(source,'audio.wav',{'inference_settings':{'asr_provider':'local','mineru_provider':'local'}})
            self.assertEqual(job['config']['inference_settings']['asr_provider'],'remote_only')
            self.assertTrue(job['config']['inference_settings']['classroom_power_saving'])

    def test_replay_resume_uses_original_provider_snapshot(self):
        from sonalore_app.course_stream import CourseStreamJob
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw);record=RecordingRecord(root,{'id':'sample-course','course_stream':{'chunks':[],
                'inference_settings':{**REMOTE_DEFAULTS,'asr_provider':'remote_only'}}})
            job=CourseStreamJob(record,{'inference_settings':{'asr_provider':'local'}},None,set())
            self.assertEqual(job.config['inference_settings']['asr_provider'],'remote_only')

    def test_power_saving_never_constructs_local_embedder(self):
        from sonalore_app.knowledge.embeddings import get_embedder,close_embedder
        with patch('sonalore_app.inference_providers.inference_settings.for_task',return_value={**REMOTE_DEFAULTS,'knowledge_provider':'remote_only'}),patch('sonalore_app.knowledge.embeddings.LocalEmbedder') as local:
            close_embedder();embedder=get_embedder();self.assertTrue(embedder.remote);local.assert_not_called();close_embedder()



class ReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_settings_wait_for_audio_boundary_and_keep_old_clip_snapshot(self):
        from sonalore_app.live_session import TranscriptionSession
        from types import SimpleNamespace
        session=TranscriptionSession(SimpleNamespace(),None,None)
        original={**REMOTE_DEFAULTS,'asr_provider':'remote_only'}
        session.config['inference_settings']=original.copy();session.speaking=True;session.chunks=[b'audio']
        saved={**REMOTE_DEFAULTS,'asr_provider':'local'}
        with patch('sonalore_app.inference_providers.inference_settings.for_task',return_value=saved):
            self.assertTrue(session.update_config({'inference_settings':original}))
        self.assertEqual(session.config['inference_settings']['asr_provider'],'remote_only')
        session.apply_pending_config()
        self.assertEqual(session.config['inference_settings']['asr_provider'],'local')
        self.assertEqual(original['asr_provider'],'remote_only')

    async def test_course_replay_passes_remote_snapshot_and_persistent_operation_dir(self):
        from sonalore_app.course_stream import CourseStreamJob
        from tests.test_course_stream import make_record
        from types import SimpleNamespace
        import numpy as np
        with tempfile.TemporaryDirectory() as raw:
            record=make_record(Path(raw));model=SimpleNamespace(active_jobs=0,cancel_unload=lambda:None,schedule_unload=lambda:None,
                transcribe=AsyncMock(return_value=('Windows replay text','Chinese',.1)))
            routing={**REMOTE_DEFAULTS,'asr_provider':'remote_only'}
            job=CourseStreamJob(record,{'inference_settings':routing},model,set());job.start()
            await job.accept(0,(np.ones(16000,dtype='<i2')*1000).tobytes(),{'source':0,'samples':16000});await job.finish_input(1)
            await asyncio.wait_for(job.task,5)
            arguments=model.transcribe.await_args.kwargs
            self.assertEqual(arguments['inference_config'],routing)
            self.assertTrue(arguments['operation_dir'].is_relative_to(record.directory/'.course-operations'))
            self.assertEqual(record.metadata['status'],'completed')

    async def test_agy_vision_requires_actual_tool_read_and_fresh_cli_invocation(self):
        from tests.agy_fixtures import available_material_sandbox
        self.enterContext(available_material_sandbox())
        from sonalore_app.agy_materials import request_materials
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw).resolve();picture=root/'page.png';picture.write_bytes(b'image-fixture')
            provider={'transport':'agy_cli','context_window':256000,'cli_model':'gemini-3.8-flash-high'}
            def process(events):
                stdout=asyncio.StreamReader();stdout.feed_data(('\n'.join(json.dumps(e) for e in events)+'\n').encode());stdout.feed_eof()
                stderr=asyncio.StreamReader();stderr.feed_eof()
                return SimpleNamespace(stdout=stdout,stderr=stderr,stdin=SimpleNamespace(write=lambda _:None,drain=AsyncMock(),close=lambda:None),wait=AsyncMock(),returncode=0)
            result={'event':'result','result':{'status':'SUCCESS','response':'{"viewed":true}','conversation_id':'fresh-review'}}
            init={'event':'init','conversation_id':'fresh-review'}
            read={'event':'step_update','step_update':{'state':'DONE','step_type':'tool','tool_info':{'name':'view_file','parameters':{'AbsolutePath':str(picture)}}}}
            with patch('sonalore_app.agy_materials.executable',return_value='/usr/bin/true'),patch('sonalore_app.agy_materials.asyncio.create_subprocess_exec',return_value=process([init,read,result])) as launch:
                text,receipt=await request_materials('Inspect image',root,provider,read_paths=[picture],require_images=[picture])
                args=launch.call_args.args
                self.assertNotIn('--continue',args);self.assertNotIn('--conversation',args);self.assertNotIn('--dangerously-skip-permissions',args)
                self.assertIn('--sandbox',args);self.assertEqual(receipt['viewed_files'],[str(picture)]);self.assertEqual(receipt['sandbox_version'],2)
            structured={'status':'needs_revision','viewed_pages':[1],'issues':[{'page':1,'severity':'blocking','problem':'formula','evidence':'actual image','suggestion':'fix'}]}
            result['result'].update(response='{"status":"passed"}\n{"second":"finish text"}',structured_output=structured)
            with patch('sonalore_app.agy_materials.executable',return_value='/usr/bin/true'),patch('sonalore_app.agy_materials.asyncio.create_subprocess_exec',return_value=process([init,read,result])) as launch:
                text,receipt=await request_materials('Inspect image',root,provider,read_paths=[picture],require_images=[picture],schema={'type':'object'})
                self.assertEqual(json.loads(text),structured)
                self.assertTrue(receipt['structured_output_used']);self.assertIn('--json-schema',launch.call_args.args)
            with patch('sonalore_app.agy_materials.executable',return_value='/usr/bin/true'),patch('sonalore_app.agy_materials.asyncio.create_subprocess_exec',return_value=process([init,result])):
                with self.assertRaisesRegex(RuntimeError,'实际读取'):await request_materials('Claim image seen',root,provider,read_paths=[picture],require_images=[picture])
            read['step_update']['tool_info']['output']='Permission denied'
            with patch('sonalore_app.agy_materials.executable',return_value='/usr/bin/true'),patch('sonalore_app.agy_materials.asyncio.create_subprocess_exec',return_value=process([init,read,result])):
                with self.assertRaisesRegex(RuntimeError,'未能实际读取'):await request_materials('Read failed',root,provider,read_paths=[picture],require_images=[picture])

    async def test_note_download_serves_the_saved_markdown(self):
        import app
        from fastapi import HTTPException
        from types import SimpleNamespace
        from urllib.parse import quote
        with tempfile.TemporaryDirectory() as raw:
            root=Path(raw)
            record=RecordingRecord(root,{'id':'md-download-record','status':'completed','title':'复习笔记'})
            with patch.object(app,'recording_store',SimpleNamespace(find=lambda _:record)):
                with self.assertRaises(HTTPException) as missing:
                    await app.download_recording(record.id,'ai-summary')
                self.assertEqual(missing.exception.status_code,404)
                record.metadata['ai_note_summary']={'summary':'# 复习笔记\n\n![图](assets/fig-0123456789abcdef.png)'}
                response=await app.download_recording(record.id,'ai-summary')
            self.assertEqual(response.media_type,'text/markdown; charset=utf-8')
            self.assertEqual(response.filename,'复习笔记-课后复习笔记.md')
            self.assertEqual(Path(response.path).read_text(),record.metadata['ai_note_summary']['summary']+'\n')
            self.assertIn(quote('课后复习笔记.md'),response.headers['content-disposition'])
            self.assertEqual(response.headers['cache-control'],'no-store')
            # The library still advertises the same URL (SmartClass links reuse it).
            self.assertEqual(record.public(include_segments=False)['downloads']['ai_summary'],
                             f'/api/recordings/{record.id}/download/ai-summary')



if __name__=='__main__':unittest.main()
