from tests import isolation  # noqa: F401
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sonalore_app.knowledge.settings import embedding_contract, DEFAULTS as KNOWLEDGE
from sonalore_app.review_materials import safe_path, extract_image, bind_markdown_images,lesson_precedes
from sonalore_app.storage import RecordingRecord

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



class ReviewTests(unittest.IsolatedAsyncioTestCase):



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
