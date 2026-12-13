from tests import isolation  # noqa: F401

import asyncio
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import httpx

from sonalore_app.course_files import CourseFiles
from sonalore_app.parallel_media import BLOCK_BYTES, MediaStreamError, PROBE_BYTES, parallel_media
from sonalore_app.storage import AppSettings, RecordingRecord, RecordingStore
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

    def test_media_412_reports_access_failure_before_decoder_fallback(self):
        transport = httpx.MockTransport(lambda _: httpx.Response(412))
        real_client = httpx.Client
        with patch.object(httpx, "Client", side_effect=lambda **kw: real_client(transport=transport, **kw)):
            with self.assertRaisesRegex(MediaStreamError, "412.*稍后重试"):
                with parallel_media("https://cdn.bilivideo.com/lesson.m4s", threading.Event()):
                    self.fail("请求受限时不应再交给解码器")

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
            source_metadata={"bvid": "BV1xx411c7mD", "cid": 123456, "page": 1,
                             "tracks": [{"Headers": {"aUtHoRiZaTiOn": "private-test-value"}}]},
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
        self.assertFalse("private-test-value" in json.dumps(source_json))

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
            autospec=True,
            return_value={"summary": "# 无字幕纯视频课程\n\n核心公式推导。", "abstract": "核心公式推导"},
        ) as fast_mock:
            result = await pipeline.run(spec, run_note_inline=True)
            fast_mock.assert_awaited_once()
        self.assertTrue(result.note_generated)
        loaded = RecordingRecord.load(Path(result.record_directory))
        self.assertEqual(loaded.metadata["status"], "completed")
        self.assertEqual(loaded.metadata["ai_note_summary"]["source"], "course_material_only")
        self.assertIn("核心公式推导", loaded.notes_path.read_text(encoding="utf-8"))

    def prepare_workbench(self):
        import app
        from sonalore_app import smartclass_service as service

        self.enterContext(patch("sonalore_app.storage.app_settings", self.settings))
        records = RecordingStore()
        api = app.course_file_api
        files = CourseFiles(self.settings)
        for obj in (api, api.vga_jobs):
            self.enterContext(patch.object(obj, "store", files))
            self.enterContext(patch.object(obj, "recordings", records))
        self.enterContext(patch.object(api.vga_jobs, "jobs", {}))
        self.enterContext(patch.object(api.vga_jobs, "root", self.private_root))
        self.enterContext(patch.object(api.vga_jobs, "path", self.private_root / "jobs.json"))
        self.assertIs(service.app.state.course_file_api, api)
        self.enterContext(patch.dict(service.app.state._state, recording_store=records))
        self.enterContext(patch.object(app, "recording_store", records))

        async def convert(worker, source, output, *args, **kwargs):
            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, output)
            return {}

        self.convert = self.enterContext(patch("sonalore_app.course_file_routes.conversion_worker",
                                               side_effect=convert))
        return api

    async def test_vga_job_routes_support_extraction_modes_and_subtitles(self):
        import app

        api = self.prepare_workbench()
        self.enterContext(patch.object(app.ai_preferences, "task_config", return_value={}))
        self.enterContext(patch.object(app, "generate_recording_title", side_effect=ValueError()))
        push = self.enterContext(patch.object(app.ideashell_auto_push, "enqueue"))

        async def generate(record, config):
            self.assertEqual(config["_note_material_coverage"], "selected_files")
            asset, _ = api.store.get("信号与系统", record.metadata["review_material_ids"][0])
            self.assertEqual(asset["conversion"]["status"], "completed")
            note = {"summary": "# 核心公式推导"}
            record.metadata["ai_note_summary"] = note
            record.save_metadata()
            return note

        self.enterContext(patch.object(app, "build_note_summary", side_effect=generate))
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
            self.assertTrue(done["note_submitted"])
            self.convert.assert_awaited_once()
            await asyncio.gather(*app.background_summary_tasks.values())
            record = RecordingRecord.load(Path(done["record_directory"]))
            self.assertEqual(record.id, done["recording_id"])
            self.assertEqual(record.metadata["review_material_ids"], [done["asset_id"]])
            self.assertEqual(record.metadata["summary_job"]["status"], "completed")
            self.assertIn("核心公式", record.metadata["ai_note_summary"]["summary"])
            push.assert_called_once()

    async def prepare_bilibili_page(self):
        from sonalore_app import smartclass_service as service
        from sonalore_app.providers.bilibili import BilibiliProvider
        from tests.test_bilibili_provider import _make_mock_bilibili_transport

        self.prepare_new_course()
        self.enterContext(patch.multiple(
            service, imports={}, STATE_DIR=self.private_root / "smartclass", status={}, job=None,
            options={}, queue_state={"items": []}, provider_groups={}, queue_wakeup=asyncio.Event(),
            stop_event=threading.Event(), import_completed_hooks=[]))
        self.site = {}
        api = self.enterContext(httpx.Client(transport=_make_mock_bilibili_transport(self.site)))
        provider = BilibiliProvider(state_dir=self.private_root, http_client=api)
        self.enterContext(patch.object(service, "get_provider", return_value=provider))
        self.course = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service.app), base_url="http://testserver",
            headers={"Origin": "http://testserver", "X-SonaLore-Client": "smartclass"}))
        query = {"provider_id": "bilibili", "query": "BV1ys411472E"}
        response = await self.course.post("/api/resolve-url", json=query)
        resolved = response.raise_for_status().json()
        self.ident = resolved["groups"][1]["id"]
        script = Path(__file__).parent / "fixtures" / "course_page.cjs"
        page = await asyncio.to_thread(subprocess.run, ["node", str(script)], input=json.dumps(resolved),
                                       capture_output=True, encoding="utf-8", check=True, timeout=15)
        resolve, *posts = json.loads(page.stdout)
        self.posts = posts
        self.assertEqual(resolve, {"url": "/api/resolve-url", "body": query})
        self.assertEqual([post["url"] for post in self.posts], ["/api/options", "/api/options", "/api/import"])
        self.assertEqual(self.posts[-1]["body"]["ids"], [self.ident])
        video = self.video.read_bytes()

        def media(transport, request):
            self.assertTrue(request.url.host.endswith(".bilivideo.com"))
            return httpx.Response(206, content=video,
                                  headers={"content-range": f"bytes 0-{len(video)-1}/{len(video)}"})

        self.enterContext(patch.object(httpx.HTTPTransport, "handle_request", media))

    async def run_bilibili_posts(self, posts):
        from sonalore_app import smartclass_service as service

        self.site["requests"].clear()
        for post in posts:
            response = await self.course.post(post["url"], json=post["body"])
            response.raise_for_status()
        self.assertTrue(response.json()["started"])
        await service.job
        item, = service.queue_state["items"]
        self.assertEqual(item["options"]["import_mode"], "slides_only")
        return [request for request in self.site["requests"] if request.url.path.endswith("/playurl")]

    @unittest.skipUnless(shutil.which("node"), "Course page request generation requires Node.js")
    async def test_slides_page_falls_back_on_empty_wbi_without_resume(self):
        from sonalore_app import smartclass_service as service

        await self.prepare_bilibili_page()
        self.site["empty_play_paths"] = ["/x/player/wbi/playurl"]
        requests = await self.run_bilibili_posts(self.posts)
        self.assertEqual([r.url.path for r in requests], ["/x/player/wbi/playurl", "/x/player/playurl"])
        entry = service.imports[self.ident]
        self.assertEqual(entry["state"], "completed", entry["message"])
        self.assertEqual(entry["vga"]["pages"], 3)
        status = await self.course.get("/api/status", params={
            "course": "bilibili:BV1ys411472E", "provider_id": "bilibili"})
        lesson = status.raise_for_status().json()["lesson_statuses"][self.ident]
        self.assertEqual(lesson["label"], "课件已归档")

    @unittest.skipUnless(shutil.which("node"), "Course page request generation requires Node.js")
    async def test_slides_page_reports_no_stream_and_matches_api_and_resume(self):
        from sonalore_app import course_tasks, smartclass_service as service

        await self.prepare_bilibili_page()
        self.site["empty_play_paths"] = ["/x/player/wbi/playurl", "/x/player/playurl"]
        direct = {"provider_id": "bilibili", "import_mode": "slides_only",
                  "course": "bilibili:BV1ys411472E", "ids": [self.ident]}
        with patch.multiple(service, queue_state={"items": []}, imports={}):
            api_requests = await self.run_bilibili_posts([{"url": "/api/import", "body": direct}])
        page_requests = await self.run_bilibili_posts(self.posts)
        entry = service.imports[self.ident]
        self.assertEqual(entry["state"], "interrupted")
        self.assertIn("未能从 Bilibili 响应中解析出视频流", entry["message"])
        self.assertEqual(entry["phases"]["download"]["detail"], entry["message"])
        with patch.object(course_tasks, "PRIVATE_ROOT", self.private_root):
            task, = course_tasks.course_tasks()
            self.assertEqual(task["course_items"][0]["message"], entry["message"])
        status = await self.course.get("/api/status", params={
            "course": direct["course"], "provider_id": "bilibili"})
        lesson = status.raise_for_status().json()["lesson_statuses"][self.ident]
        self.assertIn(entry["message"], lesson["detail"])
        self.site["empty_play_paths"] = ["/x/player/wbi/playurl"]
        self.site["use_durl_only"] = True
        resume_requests = await self.run_bilibili_posts([{"url": "/api/resume", "body": {}}])
        for requests in (api_requests, page_requests, resume_requests):
            self.assertEqual([r.url.path for r in requests], ["/x/player/wbi/playurl", "/x/player/playurl"])
            self.assertEqual([r.url for r in requests], [r.url for r in api_requests])
            self.assertTrue(all(r.headers == first.headers for r, first in zip(requests, api_requests)))
        self.assertEqual(dict(page_requests[0].url.params), {
            "bvid": "BV1ys411472E", "cid": "1002", "qn": "80", "fnval": "16", "fnver": "0", "fourk": "1"})
        self.assertEqual(service.imports[self.ident]["state"], "completed")

    async def test_bilibili_download_uses_current_login_but_archives_no_headers(self):
        from sonalore_app import smartclass_service as service
        from sonalore_app.providers.bilibili import BilibiliProvider
        from tests.test_bilibili_provider import _make_mock_bilibili_transport

        self.prepare_workbench()
        api = self.enterContext(httpx.Client(transport=_make_mock_bilibili_transport()))
        provider = BilibiliProvider(state_dir=self.private_root, http_client=api)
        groups = provider.resolve_query("BV1ys411472E", category="信号与系统")
        self.enterContext(patch.multiple(service, imports={}, STATE_DIR=self.private_root,
                                         stop_event=threading.Event()))
        self.enterContext(patch.object(service, "get_provider", return_value=provider))
        video = self.video.read_bytes()
        downloaded = []

        def media(request):
            downloaded.append(request.headers.get("Cookie", ""))
            return httpx.Response(206, content=video,
                                  headers={"content-range": f"bytes 0-{len(video)-1}/{len(video)}"})

        client, async_client = httpx.Client, httpx.AsyncClient
        self.enterContext(patch.object(httpx, "Client", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(media), **kw)))
        summary = httpx.MockTransport(lambda _: httpx.Response(200, json={"accepted": True}))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: async_client(
            transport=summary, **kw)))
        for group, generate in zip(groups, (True, False)):
            provider.authenticate({"sessdata": f"fixture-{group.id}"}, save=False)
            downloaded.clear()
            await service.import_group(group.to_dict(), {
                "import_mode": "video_direct_no_asr", "generate_summary": generate,
            })
            self.assertTrue(downloaded)
            self.assertTrue(all(f"SESSDATA=fixture-{group.id}" in value and "buvid3=" in value
                                for value in downloaded))
            directory = Path(service.imports[group.id]["directory"])
            source = (directory / "课程来源.json").read_text(encoding="utf-8")
            session = (directory / "session.json").read_text(encoding="utf-8")
            track = json.loads(source)["sources"][0]
            self.assertEqual(track["video_id"], "BV1ys411472E")
            self.assertEqual(track["segment_id"], str(group.videos[0]["cid"]))
            self.assertFalse(any(marker in source + session for marker in ("SESSDATA", "buvid3", "fixture-")))
            self.assertNotIn("headers", track.keys())

    async def test_direct_course_video_ocr_and_retry_only_unconfirmed_note(self):
        from sonalore_app import course_tasks, storage, smartclass_service as service

        self.prepare_workbench()
        group = {"id": "p1", "title": "信号第一讲", "provider_id": "bilibili", "course_name": "信号与系统",
                 "videos": [{"NewID": "p1"}]}
        opts = {"import_mode": "video_direct_no_asr", "generate_summary": True}
        item = {"group": group, "options": opts, "state": "queued"}
        self.enterContext(patch.multiple(service, queue_state={"items": [item]}, imports={}, status={}, job=None,
                                         import_completed_hooks=[],
                                         STATE_DIR=self.private_root / "smartclass", stop_event=threading.Event(),
                                         queue_wakeup=asyncio.Event()))
        manifest = SimpleNamespace(video_segments=[{"source": str(self.video)}], subtitles=None, source_meta={})
        provider = service.get_provider("bilibili")
        resolve = self.enterContext(patch.object(provider, "resolve_media", return_value=manifest))
        requests = []

        def post(request):
            requests.append(request)
            self.assertEqual(request.headers.get("origin"), service.WORKBENCH)
            return httpx.Response(503 if len(requests) == 1 else 200, json={"accepted": len(requests) == 3})

        client = httpx.AsyncClient
        with patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
                transport=httpx.MockTransport(post), **kw)):
            await service.run_queue()
            entry = service.imports[group["id"]]
            self.assertEqual(item["state"], "interrupted", entry)
            self.assertLess(entry["progress"], 100)
            self.assertEqual(entry["phases"]["summary"]["state"], "error")
            ident = entry["record_id"]
            record = service.app.state.recording_store.find(ident)
            self.assertEqual(record.metadata["review_material_ids"], [entry["vga"]["asset_id"]])
            self.assertEqual(entry["vga"]["pages"], 3)
            self.assertEqual(entry["vga"]["ocr"], "completed")
            self.assertEqual((await service.import_statuses([group]))["p1"]["state"], "interrupted")
            with patch.object(course_tasks, "PRIVATE_ROOT", self.private_root), \
                    patch.object(storage, "recording_store", service.app.state.recording_store):
                task, = course_tasks.course_tasks()
                self.assertEqual(task["status"], "interrupted")
                self.assertIn("retry", task["actions"])
                self.assertLess(task["progress"], 100)
                phases = task["course_items"][0]["phases"]
                self.assertEqual([p["key"] for p in phases], ["download", "vga", "summary"])
            self.video.unlink()
            for state in ("interrupted", "completed"):
                await service.resume_queue("p1")
                await service.job
                self.assertEqual(item["state"], state, entry)
                self.assertEqual((await service.import_statuses([group]))["p1"]["state"], state)
            self.assertEqual(entry["record_id"], ident)
            self.assertEqual([req.url.path for req in requests], [f"/api/recordings/{ident}/summary-jobs"] * 3)
            resolve.assert_called_once()
            self.convert.assert_awaited_once()

    async def test_cancel_local_video_releases_slot_during_shared_ocr(self):
        api = self.prepare_workbench()
        started, release = asyncio.Event(), asyncio.Event()
        convert = self.convert.side_effect

        async def blocked(*args, **kwargs):
            started.set()
            await release.wait()
            return await convert(*args, **kwargs)

        self.convert.side_effect = blocked
        routes = FastAPI()
        routes.include_router(api.router)
        path = "/api/course-files/from-vga"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=routes), base_url="http://test",
                headers={"X-SonaLore-Client": "course-files", "Origin": "http://test"}) as client:
            result = await client.post(path, json={"category": "信号与系统", "video_path": str(self.video),
                                                   "extraction_mode": "direct_note"})
            ident = result.json()["id"]
            task = api.tasks[("信号与系统", "vga:" + ident)]
            try:
                await asyncio.wait_for(started.wait(), 10)
                await client.post(f"{path}/{ident}/cancel")
                done, _ = await asyncio.wait({task}, timeout=2)
                self.assertIn(task, done)
                job = (await client.get(f"{path}/{ident}")).json()
                self.assertEqual(job["status"], "cancelled")
                self.assertFalse(job.get("note_submitted"))
                self.assertFalse(api.tasks[("信号与系统", job["asset_id"])].done())
            finally:
                release.set()
                await asyncio.gather(*list(api.tasks.values()))

    def prepare_new_course(self):
        with patch.object(AppSettings, "load"):
            settings = AppSettings()
        settings.storage_root = self.settings.storage_root
        settings.add_known_root(settings.storage_root)
        settings.library_layout = self.settings.library_layout
        self.enterContext(patch.object(settings, "save"))
        self.settings = settings
        return self.prepare_workbench()

    async def test_custom_video_without_summary_and_slides_only(self):
        from sonalore_app import smartclass_service as service

        self.prepare_new_course()
        self.enterContext(patch.multiple(service, imports={}, STATE_DIR=self.private_root,
                                         stop_event=threading.Event()))
        manifest = SimpleNamespace(video_segments=[{"source": str(self.video)}], subtitles=None, source_meta={})
        provider = SimpleNamespace(resolve_media=lambda group, mode: manifest)
        self.enterContext(patch.object(service, "get_provider", return_value=provider))
        for mode in ("slides_only", "video_direct_no_asr"):
            group = {"id": mode, "title": "例题 | 什么是信号?", "provider_id": "custom",
                     "course_name": "信号:系统*入门"}
            await service.import_group(group, {"import_mode": mode, "generate_summary": False})
            entry = service.imports[mode]
            self.assertEqual(entry["category"], "信号-系统-入门")
            self.assertIn(entry["category"], self.settings.categories)
            self.settings.save.assert_called_once()
            self.assertEqual(entry["state"], "completed")
            self.assertEqual(entry["vga"]["pages"], 3)
            if mode == "slides_only":
                self.assertNotIn("record_id", entry)
                self.convert.assert_not_called()
            else:
                self.convert.assert_awaited_once()
                rec = service.app.state.recording_store.find(entry["record_id"])
                self.assertEqual(rec.metadata["review_material_ids"], [entry["vga"]["asset_id"]])
                self.assertFalse(rec.metadata.get("summary_job"))

    async def test_slides_upgrade_binds_archived_pdf_from_portable_category(self):
        self.settings.library_layout = "legacy"
        await self.check_slides_upgrade()

    async def test_slides_upgrade_retries_binding_without_repeating_asr_or_extraction(self):
        await self.check_slides_upgrade(fail_binding=True)

    async def test_slides_upgrade_follows_renamed_course_without_recreating_old_folder(self):
        await self.check_slides_upgrade(rename=True)

    async def check_slides_upgrade(self, fail_binding=False, rename=False):
        from sonalore_app import course_tasks, storage, smartclass_service as service
        from sonalore_app.course_stream import CourseStreamManager, course_stream_router

        api = self.prepare_new_course()
        records = service.app.state.recording_store
        model = SimpleNamespace(active_jobs=0, cancel_unload=lambda: None, schedule_unload=lambda: None,
                                transcribe=AsyncMock(return_value=("向量与线性组合", "Chinese", .1)))
        manager = CourseStreamManager(model, records, self.settings, set())
        self.addAsyncCleanup(manager.close)
        self.enterContext(patch.dict(service.app.state._state, course_stream_manager=manager))
        workbench = FastAPI()
        workbench.include_router(course_stream_router(manager))

        @workbench.get("/api/library")
        def library():
            return {"records": [record.list_item() for record in records.list_records()],
                    "category_profiles": self.settings.category_profiles}

        @workbench.get("/api/recordings/{ident}")
        def recording(ident: str):
            return {"session": records.find(ident).public()}

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
            transport=httpx.ASGITransport(app=workbench), **kw)))
        group = {"id": "lecture", "title": "向量", "provider_id": "bilibili", "duration": 3,
                 "course_name": "【官方双语/合集】线性代数的本质 - 系列合集", "videos": [{"NewID": "p1"}]}
        category = "【官方双语-合集】线性代数的本质 - 系列合集"
        self.enterContext(patch.multiple(
            service, imports={}, STATE_DIR=self.private_root / "smartclass", status={}, job=None,
            options={"generate_summary": False, "ai_correction": False, "vga_extract": True},
            queue_state={"items": []}, provider_groups={"bilibili": {"lecture": group}},
            queue_wakeup=asyncio.Event(), stop_event=threading.Event(), import_completed_hooks=[]))
        audio = {"video_id": "p1", "segment_id": 1, "duration": 3}
        manifest = SimpleNamespace(video_segments=[{"source": str(self.video)}], audio_segments=[audio],
                                   subtitles=None, source_meta={})
        resolve = self.enterContext(patch.object(service.get_provider("bilibili"), "resolve_media", return_value=manifest))

        def send_pcm(sources, on_chunk, *args):
            on_chunk(bytes(3 * 16000 * 2), {"source": 1, "samples": 0})
            return [{**audio, "duration_seconds": 3}]

        self.enterContext(patch.object(service, "stream_audio", send_pcm))
        selection = service.Selection(ids=["lecture"], provider_id="bilibili", import_mode="slides_only")
        await service.start_import(selection)
        await service.job
        entry = service.imports["lecture"]
        self.assertEqual(entry["state"], "completed", entry)
        asset = entry["vga"]["asset_id"]
        _, pdf = api.store.file(category, asset)
        self.assertTrue(pdf.is_file())
        self.video.unlink()
        if rename:
            from sonalore_app.categories import change_category
            original = category
            category = "线性代数选修课"
            change_category(self.settings, records, original, category)
            self.assertTrue(api.store.file(category, asset)[1].is_file())
            manifest.video_segments = []
        service.imports = service.read_json(service.STATE_DIR / "imports.json", {})
        selection.import_mode = "audio_asr_plus_vga"
        if fail_binding:
            write = storage.atomic_json

            def fail_save(path, data, **kwargs):
                if Path(path).name == "session.json" and data.get("review_material_ids") == [asset]:
                    raise OSError("cannot persist material binding")
                return write(path, data, **kwargs)

            with patch.object(storage, "atomic_json", fail_save):
                await service.start_import(selection)
                await service.job
            entry = service.imports["lecture"]
            self.assertEqual(entry["state"], "interrupted", entry)
            self.assertEqual(entry["phases"]["vga"]["state"], "error")
            state = (await service.import_statuses([group]))["lecture"]
            self.assertEqual(state["state"], "interrupted")
            self.assertIn("课件绑定失败", state["detail"])
            self.assertFalse(state.get("vga_ready"))
            with patch.object(course_tasks, "PRIVATE_ROOT", self.private_root), \
                    patch.object(storage, "recording_store", records):
                task, = course_tasks.course_tasks()
                self.assertIn("retry", task["actions"])
                self.assertIn("课件绑定失败", task["course_items"][0]["message"])
            service.imports = service.read_json(service.STATE_DIR / "imports.json", {})
            service.queue_state = service.read_json(service.STATE_DIR / "queue.json", {})
            await service.resume_queue("lecture")
        else:
            await service.start_import(selection)
        await service.job
        entry = service.imports["lecture"]
        if rename:
            self.assertNotIn(original, self.settings.categories)
            self.assertFalse((self.settings.storage_root / original).exists())
        self.assertEqual(entry["state"], "completed", entry)
        record = records.find(entry["record_id"])
        self.assertEqual(entry["category"], category)
        self.assertEqual(record.metadata["category"], category)
        self.assertEqual(record.metadata["review_material_ids"], [asset])
        self.assertEqual(service.read_json(record.directory / "课程来源.json", {})["vga"]["asset_id"], asset)
        self.assertEqual([item["id"] for item in api.store.list(category)], [asset])
        self.assertTrue((await service.import_statuses([group]))["lecture"]["vga_ready"])
        # A later user choice takes precedence over the saved slides receipt.
        record.metadata.update(review_material_ids=[], review_material_selection={"source": "manual"})
        record.save_metadata()
        await service.import_vga(group, record.public(), category, entry)
        self.assertEqual(records.find(record.id).metadata["review_material_ids"], [])
        self.assertEqual(resolve.call_count, 2)
        model.transcribe.assert_awaited_once()

    async def test_slides_archive_can_upgrade_to_transcription_after_restart(self):
        from sonalore_app import smartclass_service as service

        self.prepare_workbench()
        group = {"id": "lecture", "title": "课件", "course_name": "信号与系统", "provider_id": "bilibili", "duration": 15,
                 "videos": [{"NewID": "bv1"}]}
        self.enterContext(patch.multiple(
            service, imports={}, STATE_DIR=self.private_root, status={}, job=None,
            options={"provider_id": service.SCHOOL, "generate_summary": False, "vga_extract": False},
            queue_state={"items": []}, provider_groups={"bilibili": {"lecture": group}},
            queue_wakeup=asyncio.Event(), stop_event=threading.Event(), import_completed_hooks=[]))
        manifest = SimpleNamespace(video_segments=[{"source": str(self.video)}], audio_segments=[{"video_id": "bv1"}],
                                   subtitles=None, source_meta={})
        resolve = self.enterContext(patch.object(service.get_provider("bilibili"), "resolve_media", return_value=manifest))
        selection = service.Selection(ids=["lecture"], provider_id="bilibili", import_mode="slides_only")
        self.assertTrue((await service.start_import(selection))["started"])
        await service.job
        service.imports = service.read_json(self.private_root / "imports.json", {})
        service.queue_state = service.read_json(self.private_root / "queue.json", {})
        service.imports["lecture"].pop("import_mode")  # previously saved entries
        state = (await service.import_statuses([group]))["lecture"]
        self.assertEqual(state["state"], "slides_only")
        self.assertTrue(state["vga_ready"])
        self.assertTrue((await service.start_import(selection))["already_queued"])
        selection.import_mode = "audio_asr_plus_vga"
        def workbench(request):
            if request.url.path == "/api/library":
                return httpx.Response(200, json={"records": []})
            self.assertEqual(request.url.path, "/api/course-streams")
            self.assertEqual(json.loads(request.content)["sources"], manifest.audio_segments)
            return httpx.Response(200, json={"status": "completed", "id": "asr-record", "directory": str(self.private_root)})

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(workbench), **kw)))
        added = await service.start_import(selection)
        self.assertEqual(added["added"], ["lecture"])
        self.assertTrue((await service.start_import(selection))["already_queued"])
        await service.job
        item, = service.queue_state["items"]
        self.assertEqual(item["options"]["import_mode"], "audio_asr_plus_vga")
        self.assertEqual(item["state"], "completed", service.imports["lecture"])
        self.assertEqual(service.imports["lecture"]["record_id"], "asr-record")
        self.assertEqual(resolve.call_args.kwargs["mode"], "audio_asr_plus_vga")

    async def test_direct_video_is_not_an_audio_prefix_or_completed_transcription(self):
        from sonalore_app import course_identity, smartclass_service as service

        self.prepare_workbench()
        group = {"id": "first", "course_name": "信号与系统", "title": "第一节", "duration": 15,
                 "provider_id": "bilibili", "videos": [{"NewID": "first"}]}
        self.enterContext(patch.multiple(
            service, imports={}, STATE_DIR=self.private_root, stop_event=threading.Event()))
        source = {"video_id": "first", "segment_id": "1"}
        manifest = SimpleNamespace(video_segments=[{**source, "source": str(self.video)}],
                                   audio_segments=[source], subtitles=None, source_meta={})
        self.enterContext(patch.object(service.get_provider("bilibili"), "resolve_media", return_value=manifest))
        await service.import_group(group, {"import_mode": "video_direct_no_asr", "generate_summary": False})
        entry = service.imports["first"]
        video = service.app.state.recording_store.find(entry["record_id"])
        pair = [source, {"video_id": "second", "segment_id": "2"}]
        self.assertEqual(course_identity.match_record([video], "both", pair), (None, False))

        def workbench(request):
            if request.url.path == "/api/library":
                return httpx.Response(200, json={"records": [{"id": video.id, "status": "completed"}]})
            self.assertEqual(request.url.path, "/api/course-streams")
            self.assertEqual(course_identity.match_record([video], "first", [source]), (None, False))
            return httpx.Response(200, json={"status": "completed", "id": "audio", "directory": str(self.root)})

        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(
            transport=httpx.MockTransport(workbench), **kw)))
        entry["state"] = "interrupted"
        await service.import_group(group, {"import_mode": "audio_asr_plus_vga", "generate_summary": False,
                                           "vga_extract": False})
        self.assertEqual(entry["record_id"], "audio")
        self.assertTrue(video.directory.exists())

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
                    recording_id=record.id if spec.create_record else None,
                    record_directory=str(record_dir) if spec.create_record else None,
                    conversion_started=self.convert_callback is not None,
                    note_generated=False,
                )

        ocr_requests = []

        async def _fake_conv(cat, aid, **_kw):
            ocr_requests.append((cat, aid))

        async def _fake_wait(cat, aid, **_kw):
            return None

        fake_course_api = SimpleNamespace(
            store=SimpleNamespace(settings=SimpleNamespace(categories=["信号与系统"])),
            lock=asyncio.Lock(),
            start_conversion=_fake_conv,
            convert_video_slides=_fake_conv,
            wait_for_conversion=_fake_wait,
            auto=SimpleNamespace(enabled=lambda: True, request=lambda cat, aid: ocr_requests.append((cat, aid))),
        )
        fake_store = SimpleNamespace(find=lambda rid: record if rid == record.id else None)

        summary_statuses = [503, 200]

        class _FakeResp:
            def __init__(self, status_code):
                self.status_code = status_code

            def json(self):
                return {"accepted": True}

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

        orig_course_api = getattr(smartclass_service.app.state, "course_file_api", None)
        orig_rec_store = getattr(smartclass_service.app.state, "recording_store", None)
        smartclass_service.app.state.course_file_api = fake_course_api
        smartclass_service.app.state.recording_store = fake_store
        try:
            with patch.object(smartclass_service, "get_provider", return_value=_FakeProvider(self.video)), \
                 patch.object(smartclass_service, "save_imports", lambda *a, **kw: None), \
                 patch("sonalore_app.video_pipeline.VideoContentPipeline", _FakePipeline), \
                 patch.object(smartclass_service.httpx, "AsyncClient", _FakeAsyncClient):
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

                # With generate_summary=False, message confirms slides & record archived without ASR
                entry2 = {"id": "bili:BV1no-note", "title": "无笔记课", "phases": {}}
                await smartclass_service.import_group_direct_video(
                    group, {**opts, "generate_summary": False}, entry2, import_mode="video_direct_no_asr"
                )
                self.assertEqual(entry2["state"], "completed")
                self.assertIn("课堂记录已归档", entry2["message"])
        finally:
            if orig_course_api is not None:
                smartclass_service.app.state.course_file_api = orig_course_api
            if orig_rec_store is not None:
                smartclass_service.app.state.recording_store = orig_rec_store

    async def test_vga_direct_note_failure_marks_failed_and_reimport_deduplicates_pdf(self):
        from fastapi import FastAPI
        import httpx
        from sonalore_app.course_file_routes import CourseFileAPI
        from sonalore_app.course_files import CourseFiles
        from sonalore_app.storage import RecordingStore

        def failing_note_callback(record, asset_id, spec):
            raise RuntimeError("请先在设置中配置 AI 笔记模型")

        api = CourseFileAPI(self.settings, None, None, asyncio.Lock(), note_callback=failing_note_callback)
        api.vga_jobs.start_conversion = AsyncMock()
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
            self.assertEqual(len(store.list("信号与系统")), 2)


if __name__ == "__main__":
    unittest.main()
