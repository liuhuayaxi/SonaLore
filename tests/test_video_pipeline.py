from tests import isolation  # noqa: F401

import asyncio
import json
from pathlib import Path
import re
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
import httpx

from sonalore_app.course_file_routes import CourseFileAPI
from sonalore_app.course_files import CourseFiles
from sonalore_app.parallel_media import BLOCK_BYTES, MediaStreamError, PROBE_BYTES, parallel_media
from sonalore_app.storage import RecordingRecord
from sonalore_app.vga_emphasis import apply_emphasis
from sonalore_app.vga_filter import filter_slides
from sonalore_app.vga_slides import Slide
from sonalore_app.video_pipeline import (
    VideoContentJobSpec,
    VideoContentPipeline,
    VideoSegmentInput,
    extract_multi_segment_slides,
    generate_direct_video_note,
)
from tests.test_vga_filter import fixture
from tests.test_vga_slides import synthetic_video


class VideoPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.settings = SimpleNamespace(
            storage_root=self.root / "library",
            categories=["信号与系统"],
            library_layout="shared-courses-v1",
            known_roots=[str(self.root / "library")],
        )
        self.private_root = self.root / "private"
        for target in (
            "sonalore_app.vga_jobs.PRIVATE_ROOT",
            "sonalore_app.video_pipeline.PRIVATE_ROOT",
        ):
            patcher = patch(target, self.private_root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.video = self.root / "lecture.mp4"
        synthetic_video(self.video)

    def test_parallel_media_custom_headers_and_media_stream_error(self):
        seen_headers = []
        data = b"x" * (PROBE_BYTES + 1024)

        def handler(request: httpx.Request):
            seen_headers.append(dict(request.headers))
            start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", request.headers["range"]).groups())
            end = min(end, len(data) - 1)
            return httpx.Response(
                206,
                content=data[start : end + 1],
                headers={"content-range": f"bytes {start}-{end}/{len(data)}"},
            )

        real_client = httpx.Client
        with patch(
            "sonalore_app.parallel_media.httpx.Client",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
        ):
            with parallel_media(
                "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/test.m4s",
                threading.Event(),
                headers={"Referer": "https://www.bilibili.com/", "User-Agent": "SonaLoreTest/1.0"},
            ) as reader:
                self.assertEqual(reader.read(64), b"x" * 64)
        self.assertGreaterEqual(len(seen_headers), 1)
        self.assertEqual(seen_headers[0].get("referer"), "https://www.bilibili.com/")
        self.assertEqual(seen_headers[0].get("user-agent"), "SonaLoreTest/1.0")
        self.assertEqual(seen_headers[0].get("accept-encoding"), "identity")

        stop = threading.Event()
        stop.set()
        with patch(
            "sonalore_app.parallel_media.httpx.Client",
            side_effect=lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
        ):
            with self.assertRaises(MediaStreamError):
                with parallel_media("https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/test.m4s", stop):
                    pass

    async def test_apply_emphasis_with_in_memory_bili_subtitles_and_no_video(self):
        img_path = self.root / "slide.png"
        fixture("slide").save(img_path)
        filtered = filter_slides([Slide(1, 0.0, 12.0, 6.0, img_path)])
        bili_subtitles = [
            {"from": 1.0, "to": 4.0, "content": "同学们好，今天讲傅里叶变换"},
            {"from": 5.0, "to": 9.0, "content": "这个性质是期末考试重点，必考"},
        ]
        with patch("sonalore_app.vga_emphasis.find_audio") as find_mock, patch(
            "sonalore_app.vga_emphasis.transcribe_audio", new_callable=AsyncMock
        ) as asr_mock:
            await apply_emphasis(filtered, None, transcript=bili_subtitles, enabled=True)
            find_mock.assert_not_called()
            asr_mock.assert_not_called()
        self.assertTrue(filtered.pages[0].important)
        self.assertIn("期末考试重点", filtered.pages[0].transcript_text)

    async def test_multi_segment_extraction_and_direct_note_pipeline_without_asr(self):
        store = CourseFiles(self.settings)
        converted = []
        notes_triggered = []

        async def on_convert(category: str, asset_id: str):
            converted.append((category, asset_id))

        async def on_note(record: RecordingRecord, asset_id: str, spec: VideoContentJobSpec):
            notes_triggered.append((record.id, asset_id, spec.provider_id))

        pipeline = VideoContentPipeline(
            store,
            manifest_root=self.private_root / "vga-slides",
            convert_callback=on_convert,
            note_callback=on_note,
        )
        spec = VideoContentJobSpec(
            provider_id="bilibili",
            category="信号与系统",
            title="信号与系统 P1 傅里叶变换",
            video_segments=[
                VideoSegmentInput(source=self.video, duration_sec=15.0, segment_id="p1"),
                VideoSegmentInput(source=self.video, duration_sec=15.0, segment_id="p2"),
            ],
            extraction_mode="direct_note",
            filter_enabled=False,
            keep_homework=True,
            emphasis_enabled=True,
            transcript_mode="subtitles",
            external_transcript=[
                {"from": 0.2, "to": 1.2, "content": "第一页是期末考试重点"},
                {"from": 16.0, "to": 18.0, "content": "第二段视频讲解卷积定理"},
            ],
            source_metadata={"bvid": "BV1xx411c7mD", "cid": 123456, "page": 1},
        )
        result = await pipeline.run(spec)
        self.assertTrue(result.asset_id)
        self.assertTrue(result.conversion_started)
        self.assertTrue(result.note_generated)
        self.assertIsNotNone(result.recording_id)
        self.assertEqual(converted, [("信号与系统", result.asset_id)])
        self.assertEqual(notes_triggered, [(result.recording_id, result.asset_id, "bilibili")])

        manifest_path = self.private_root / "vga-slides" / f"{result.asset_id}.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["recording_id"], result.recording_id)
        self.assertTrue(manifest["pages"][0]["important"])

        record_dir = Path(result.record_directory)
        loaded = RecordingRecord.load(record_dir)
        self.assertEqual(loaded.metadata["status"], "completed")
        self.assertEqual(loaded.metadata["review_material_ids"], [result.asset_id])
        self.assertEqual(loaded.metadata["material_only_note"]["source"], "bilibili")
        self.assertEqual(loaded.metadata["material_only_note"]["asr_status"], "skipped_direct_video")
        self.assertEqual(len(loaded.segments), 2)
        source_json = json.loads((record_dir / "课程来源.json").read_text(encoding="utf-8"))
        self.assertEqual(source_json["provider_id"], "bilibili")
        self.assertEqual(source_json["bvid"], "BV1xx411c7mD")
        self.assertEqual(source_json["vga_asset_id"], result.asset_id)

    async def test_generate_direct_video_note_updates_record_and_markdown(self):
        store = CourseFiles(self.settings)
        pipeline = VideoContentPipeline(store, manifest_root=self.private_root / "vga-slides")
        spec = VideoContentJobSpec(
            provider_id="bilibili",
            category="信号与系统",
            title="无字幕纯视频课程",
            video_segments=[VideoSegmentInput(source=self.video)],
            extraction_mode="direct_note",
            transcript_mode="none",
            emphasis_enabled=False,
        )
        with patch(
            "sonalore_app.fast_note.generate_fast",
            new_callable=AsyncMock,
            return_value={"summary": "# 无字幕纯视频课程\n\n核心公式推导。", "abstract": "核心公式推导"},
        ) as fast_mock:
            result = await pipeline.run(spec, run_note_inline=True)
            fast_mock.assert_awaited_once()
        self.assertTrue(result.note_generated)
        loaded = RecordingRecord.load(Path(result.record_directory))
        self.assertEqual(loaded.metadata["status"], "completed")
        self.assertEqual(loaded.metadata["ai_note_summary"]["source"], "course_material_only")
        self.assertIn("核心公式推导", loaded.notes_path.read_text(encoding="utf-8"))

    async def test_vga_job_routes_support_extraction_modes_and_subtitles(self):
        api = CourseFileAPI(self.settings, None, None, asyncio.Lock())
        api.auto.request = MagicMock()
        service = FastAPI()
        service.include_router(api.router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service),
            base_url="http://test",
            headers={"X-SonaLore-Client": "course-files", "Origin": "http://test"},
        ) as client:
            bad = await client.post(
                "/api/course-files/from-vga",
                json={
                    "category": "信号与系统",
                    "video_path": str(self.video),
                    "extraction_mode": "invalid_mode",
                },
            )
            self.assertEqual(bad.status_code, 400)

            res = await client.post(
                "/api/course-files/from-vga",
                json={
                    "category": "信号与系统",
                    "video_path": str(self.video),
                    "display_name": "B站线性代数",
                    "extraction_mode": "direct_note",
                    "subtitles": [{"start": 1.0, "end": 3.0, "raw": "这是期末考试重点"}],
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            ident = res.json()["id"]
            await asyncio.gather(*list(api.tasks.values()))
            done = (await client.get(f"/api/course-files/from-vga/{ident}")).json()
            self.assertEqual(done["status"], "completed", done)
            self.assertEqual(done["extraction_mode"], "direct_note")
            self.assertTrue(done.get("conversion_triggered"))
            self.assertTrue(done.get("recording_id"))
            api.auto.request.assert_called_once_with("信号与系统", done["asset_id"])
            record = RecordingRecord.load(Path(done["record_directory"]))
            self.assertEqual(record.id, done["recording_id"])
            self.assertEqual(record.metadata["review_material_ids"], [done["asset_id"]])

    async def test_app_wires_direct_note_callback_and_smartclass_handles_ocr_and_summary_failure(self):
        import app as main_app
        from sonalore_app import smartclass_service
        from sonalore_app.video_pipeline import VideoContentResult

        self.assertIsNotNone(main_app.course_file_api.vga_jobs.note_callback)
        self.assertIs(smartclass_service.app.state.course_file_api, main_app.course_file_api)

        # Verify smartclass_service.import_group_direct_video wires convert_callback,
        # surfaces summary-jobs 503 as interrupted (not completed), and retries only summary.
        record_dir = self.root / "library" / "信号与系统" / "上课录音" / "direct-test"
        record_dir.mkdir(parents=True, exist_ok=True)
        record = RecordingRecord(record_dir, {"id": "rec-direct-503", "title": "视频课", "category": "信号与系统", "status": "completed"})

        class _FakeProvider:
            def resolve_media(self, group, mode="video_direct_no_asr"):
                return SimpleNamespace(
                    video_segments=[{"url": str(self.video_path), "headers": {}}],
                    subtitles=None,
                    source_meta={"bvid": "BV1test"},
                )

            def __init__(self, video_path):
                self.video_path = video_path

        pipeline_calls = []

        class _FakePipeline:
            def __init__(self, *, recording_store=None, convert_callback=None, **_kw):
                self.convert_callback = convert_callback

            async def run(self, spec, **_kw):
                pipeline_calls.append(self.convert_callback)
                self.assert_cb = self.convert_callback
                if self.convert_callback is not None:
                    res = self.convert_callback(spec.category, "asset-direct-1")
                    if asyncio.iscoroutine(res):
                        await res
                return VideoContentResult(
                    asset_id="asset-direct-1",
                    asset_name="视频课(VGA课件).pdf",
                    duplicate=False,
                    pages=3,
                    manifest={"pages": [{"page": 1}]},
                    warnings=[],
                    recording_id=record.id if spec.extraction_mode == "direct_note" else None,
                    record_directory=str(record_dir) if spec.extraction_mode == "direct_note" else None,
                    conversion_started=self.convert_callback is not None,
                    note_generated=False,
                )

        ocr_requests = []
        fake_course_api = SimpleNamespace(
            auto=SimpleNamespace(enabled=lambda: True, request=lambda cat, aid: ocr_requests.append((cat, aid)))
        )
        fake_store = SimpleNamespace(find=lambda rid: record if rid == record.id else None)

        summary_statuses = [503, 200]

        class _FakeResp:
            def __init__(self, status_code):
                self.status_code = status_code

            def raise_for_status(self):
                if self.status_code >= 400:
                    raise httpx.HTTPStatusError(
                        f"HTTP {self.status_code}",
                        request=httpx.Request("POST", "http://127.0.0.1:8765/api/recordings/x/summary-jobs"),
                        response=httpx.Response(self.status_code),
                    )

        class _FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def post(self, url, **kw):
                return _FakeResp(summary_statuses.pop(0))

        group = {"id": "bili:BV1test", "title": "视频课", "course_name": "信号与系统", "provider_id": "bilibili"}
        opts = {
            "provider_id": "bilibili",
            "category": "信号与系统",
            "generate_summary": True,
            "summary_provider": {"model": "gpt-test"},
        }
        entry = {"id": group["id"], "title": group["title"]}
        smartclass_service.begin_import_progress(entry, opts)

        with patch.object(smartclass_service, "get_provider", return_value=_FakeProvider(self.video)), \
             patch.object(smartclass_service, "save_imports", lambda *a, **kw: None), \
             patch("sonalore_app.video_pipeline.VideoContentPipeline", _FakePipeline), \
             patch.object(smartclass_service.httpx, "AsyncClient", _FakeAsyncClient), \
             patch.object(smartclass_service.app.state, "course_file_api", fake_course_api, create=True), \
             patch.object(smartclass_service.app.state, "recording_store", fake_store, create=True):
            with self.assertRaises(smartclass_service.SmartClassError):
                await smartclass_service.import_group_direct_video(
                    group, opts, entry, import_mode="video_direct_no_asr"
                )
            self.assertEqual(ocr_requests, [("信号与系统", "asset-direct-1")])
            self.assertEqual(entry["state"], "interrupted")
            self.assertEqual(entry["phases"]["summary"]["state"], "error")
            self.assertEqual(len(pipeline_calls), 1)

            # Retrying must reuse existing extracted PDF & record without running pipeline again
            await smartclass_service.import_group_direct_video(
                group, opts, entry, import_mode="video_direct_no_asr"
            )
            self.assertEqual(len(pipeline_calls), 1)
            self.assertEqual(entry["state"], "completed")

            # With generate_summary=False, message must not claim a recording record was created
            entry2 = {"id": "bili:BV1no-note", "title": "无笔记课", "phases": {}}
            await smartclass_service.import_group_direct_video(
                group, {**opts, "generate_summary": False}, entry2, import_mode="video_direct_no_asr"
            )
            self.assertEqual(entry2["state"], "completed")
            self.assertIn("未生成课堂记录", entry2["message"])

    async def test_vga_direct_note_failure_marks_failed_and_reimport_deduplicates_pdf(self):
        from fastapi import FastAPI
        import httpx
        from sonalore_app.course_file_routes import CourseFileAPI
        from sonalore_app.course_files import CourseFiles
        from sonalore_app.storage import RecordingStore

        def failing_note_callback(record, asset_id, spec):
            raise RuntimeError("请先在设置中配置 AI 笔记模型")

        api = CourseFileAPI(self.settings, None, None, asyncio.Lock(), note_callback=failing_note_callback)
        api.auto = MagicMock()
        api.auto.enabled.return_value = True
        service = FastAPI()
        service.include_router(api.router)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765", "X-SonaLore-Client": "course-files"},
        ) as client:
            res = await client.post(
                "/api/course-files/from-vga",
                json={
                    "category": "信号与系统",
                    "video_path": str(self.video),
                    "display_name": "重复课件测试",
                    "extraction_mode": "direct_note",
                },
            )
            self.assertEqual(res.status_code, 200, res.text)
            ident = res.json()["id"]
            await asyncio.gather(*list(api.tasks.values()))
            done = (await client.get(f"/api/course-files/from-vga/{ident}")).json()
            self.assertEqual(done["status"], "failed", done)
            self.assertFalse(done["note_job_submitted"])
            self.assertIn("AI 笔记模型", done["note_error"])
            self.assertTrue(done.get("asset_id"))

            # Re-importing same-name + same-size VGA PDF (e.g. timestamp-only diff) deduplicates in place,
            # while a different-size PDF with the same display name preserves the earlier archived slides.
            store = CourseFiles(self.settings)
            orig_item = next(it for it in store.list("信号与系统") if it["id"] == done["asset_id"])
            same_size_copy = self.root / "v2_same_size.pdf"
            same_size_copy.write_bytes(b"%PDF-1.4" + b"X" * max(0, orig_item["size"] - 8))
            replaced, dup = store.import_file("信号与系统", same_size_copy, "重复课件测试(VGA课件).pdf", "课件", replace_same_name=True)
            self.assertTrue(dup)
            self.assertEqual(replaced["id"], done["asset_id"])
            diff_size_copy = self.root / "v3_diff_size.pdf"
            diff_size_copy.write_bytes(b"%PDF-1.4 different-video-slides")
            separate, dup2 = store.import_file("信号与系统", diff_size_copy, "重复课件测试(VGA课件).pdf", "课件", replace_same_name=True)
            self.assertFalse(dup2)
            self.assertNotEqual(separate["id"], done["asset_id"])
            matching = [it for it in store.list("信号与系统") if it["name"] == "重复课件测试(VGA课件).pdf"]
            self.assertEqual(len(matching), 2)


if __name__ == "__main__":
    unittest.main()
