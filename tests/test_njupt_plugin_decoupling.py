"""Unit tests for the decoupled NJUPT SmartClass provider plugin and multi-provider course service."""
from __future__ import annotations

from tests import isolation  # noqa: F401

import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sonalore_app import course_dates, course_identity, course_import_status, course_replay, note_prompts
from sonalore_app import smartclass, smartclass_pending, smartclass_service as service
from sonalore_app.parallel_media import MediaStreamError
from sonalore_app.providers import get_provider, list_providers, provider_registry
from sonalore_app.providers.njupt_smartclass import NJUPTSmartClassProvider
from sonalore_app.providers.template_university.provider import TemplateUniversityProvider
from sonalore_app.video_pipeline import VideoContentResult


class NJUPTPluginDecouplingTests(unittest.TestCase):
    def test_registry_discovers_njupt_and_bilibili_plugins(self):
        providers = list_providers(include_templates=False)
        ids = [p.provider_id for p in providers]
        self.assertIn("njupt_smartclass", ids)
        self.assertIn("bilibili", ids)
        self.assertNotIn("template_university", ids)

        njupt = get_provider("njupt_smartclass")
        self.assertIsInstance(njupt, NJUPTSmartClassProvider)
        self.assertEqual(njupt.kind, "catalog")
        self.assertEqual(njupt.default_import_mode, "audio_asr_plus_vga")
        self.assertIn("video_direct_no_asr", njupt.supported_import_modes)
        self.assertIsNotNone(njupt.prompts_dir())
        self.assertTrue((njupt.prompts_dir() / "weiji.md").exists())

    def test_backwards_compatible_shims_and_exception_hierarchy(self):
        self.assertTrue(issubclass(smartclass.SmartClassError, Exception))
        self.assertTrue(issubclass(MediaStreamError, smartclass.SmartClassError))
        self.assertIsInstance(MediaStreamError("stream interrupted"), smartclass.SmartClassError)
        self.assertIs(smartclass.NJUPTSmartClassProvider, NJUPTSmartClassProvider)
        self.assertEqual(smartclass_pending.DEFAULT_RULES["lesson_rules"][0]["course_name"], "微型计算机原理与接口技术")

    def test_note_prompts_loads_from_provider_prompts_dir(self):
        modules = note_prompts.course_modules()
        self.assertIn("weiji", modules)
        self.assertIn("tongxin", modules)
        self.assertEqual(note_prompts.course_for("微型计算机原理与接口技术"), "weiji")

    def test_course_replay_supports_both_njupt_and_bilibili_providers(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            bili_record = SimpleNamespace(
                id="bili-rec-1",
                directory=directory,
                metadata={
                    "title": "信号与系统 B站课",
                    "course_stream": {
                        "provider_id": "bilibili",
                        "sources": [
                            {
                                "provider_id": "bilibili",
                                "video_id": "BV1xx411c7mD",
                                "bvid": "BV1xx411c7mD",
                                "segment_id": "10001",
                                "cid": "10001",
                                "page": 2,
                                "duration": 600,
                                "title": "P2 傅里叶变换",
                            }
                        ],
                    },
                },
            )
            sources = course_replay.replay_sources(bili_record)
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["provider_id"], "bilibili")
            target = course_replay.replay_target(bili_record, 125.4)
            self.assertEqual(target["provider_id"], "bilibili")
            self.assertIn("bilibili.com/video/BV1xx411c7mD", target["url"])
            self.assertIn("p=2", target["url"])
            self.assertIn("t=125", target["url"])

    def test_course_identity_and_dates_recognize_multi_provider_records(self):
        with tempfile.TemporaryDirectory() as raw:
            directory = Path(raw)
            rec = SimpleNamespace(
                id="rec-bili",
                directory=directory,
                metadata={
                    "source_filename": "bilibili_bili_BV1xx411c7mD_10001.flac",
                    "course_stream": {"sources": []},
                },
            )
            matched, is_supp = course_identity.match_record([rec], "bili_BV1xx411c7mD_10001", [])
            self.assertIs(matched, rec)
            self.assertFalse(is_supp)

            meta = {
                "status": "completed",
                "started_at": "2026-10-10T10:00:00+08:00",
                "source_filename": "bilibili_lesson1.flac",
                "course_time": {"start": "2026-09-15 08:00:00", "end": "2026-09-15 09:35:00"},
            }
            self.assertTrue(course_dates.apply_course_dates(meta, directory))
            self.assertEqual(meta["started_at"], "2026-09-15T08:00:00+08:00")


class CatalogIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            service, STATE_DIR=self.root, status={}, course_rows={}, group_rows={}, provider_courses={},
            provider_groups={}, queue_state={"items": []}, pending_cache={}, imports={}, PENDING_DELAY=0,
            platform_lock=asyncio.Lock(),
        ))
        self.enterContext(patch.object(service.app, "state",
                                       SimpleNamespace(recording_store=SimpleNamespace(list_records=lambda: []))))
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=service.app), base_url="http://testserver",
            headers={"Origin": "http://testserver", "X-SonaLore-Client": "smartclass"}))

    async def test_resolved_video_cannot_pollute_school_pending_or_overwrite_catalog(self):
        date = (datetime.now(smartclass_pending.TZ) - timedelta(days=1)).date().isoformat()
        course = {"CourseName": "光学", "CourseID": 1, "ClassID": 2, "TeacherID": 3}
        key = smartclass.course_key(course)
        lesson = {"NewID": "optics", "StartTime": date + " 08:00", "StopTime": date + " 09:30"}
        bili = {"course_key": key, "id": "bili", "title": "视频", "videos": [{"NewID": "bv1"}]}
        self.enterContext(patch.object(service.client, "ensure_login", return_value={"name": "学生"}))
        self.enterContext(patch.object(service.client, "courses", return_value=[course]))
        videos = self.enterContext(patch.object(service.client, "videos", return_value=[lesson]))
        self.enterContext(patch.object(get_provider("bilibili"), "resolve_query", return_value=[bili]))
        ready = asyncio.Event()
        self.enterContext(patch.object(service.app.state, "startup_catalog", ready, create=True))
        first_read = asyncio.create_task(self.http.get("/api/pending?days=3"))
        await asyncio.sleep(0)
        self.assertFalse(first_read.done())
        await service.load_courses(verify_session=True)
        self.assertEqual((await first_read).status_code, 200)
        response = await self.http.post("/api/resolve-url", json={"query": "BV1", "provider_id": "bilibili"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(service.course_rows[key]["CourseID"], 1)
        pending = await self.http.get("/api/pending?days=3&refresh=true")
        self.assertEqual(pending.status_code, 200, pending.text)
        self.assertEqual([item["course_name"] for item in pending.json()["items"]], ["光学"])
        self.assertEqual(videos.call_count, 2)
        self.assertEqual(videos.call_args.args[0]["CourseID"], 1)
        await service.load_courses()
        self.assertIn("bili", service.groups_for("bilibili"))

    async def test_catalog_plugin_login_status_lessons_and_refresh_without_school_client(self):
        provider = TemplateUniversityProvider({"id": "campus", "kind": "catalog"}, self.root)
        self.enterContext(patch.dict(provider_registry._providers, campus=provider))
        self.enterContext(patch.object(service.client, "courses", side_effect=AssertionError))
        self.enterContext(patch.object(service.client, "videos", side_effect=AssertionError))
        response = await self.http.post("/api/connect", json={
            "provider_id": "campus", "username": "student", "password": "fixture", "save": True})
        self.assertEqual(response.status_code, 200, response.text)
        refresh = await self.http.post("/api/refresh?provider_id=campus")
        self.assertEqual(refresh.status_code, 200, refresh.text)
        catalog = (await self.http.get("/api/status?provider_id=campus")).json()["courses"]
        self.assertEqual(catalog[0]["CourseName"], "示例课程：计算机网络")
        response = await self.http.get("/api/lessons", params={"course": catalog[0]["key"], "provider_id": "campus"})
        self.assertEqual(response.status_code, 200, response.text)
        lesson, = response.json()["groups"]
        self.assertEqual(lesson["provider_id"], "campus")
        self.assertEqual(lesson["import_status"]["state"], "new")
        self.assertFalse(service.course_rows or service.group_rows)
        self.assertEqual((await self.http.get("/api/pending?provider_id=campus")).status_code, 400)


class DirectVideoServicePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_import_group_direct_video_mode_skips_asr_and_runs_video_pipeline(self):
        with tempfile.TemporaryDirectory() as raw:
            group = {
                "id": "bili_BV1xx411c7mD_101",
                "provider_id": "bilibili",
                "course_key": "bilibili:BV1xx411c7mD",
                "course_name": "信号与系统",
                "title": "信号与系统 · P1 绪论",
                "start": "2026-10-01 08:00:00",
                "stop": "2026-10-01 08:45:00",
                "duration": 2700,
                "periods": ["1"],
                "videos": [{"NewID": "BV1xx411c7mD_101"}],
                "bvid": "BV1xx411c7mD",
                "cid": "101",
                "page": 1,
            }
            fake_manifest = SimpleNamespace(
                video_segments=[
                    {
                        "url": "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/test.m4s",
                        "video_id": "BV1xx411c7mD",
                        "segment_id": "101",
                        "duration": 2700.0,
                        "title": "P1 绪论",
                        "headers": {"Referer": "https://www.bilibili.com/"},
                    }
                ],
                audio_segments=[],
                subtitles=[{"start": 1.0, "end": 5.0, "raw": "本节课重点讲解线性时不变系统"}],
                source_meta={"bvid": "BV1xx411c7mD", "cid": "101", "page": 1},
            )
            fake_result = VideoContentResult(
                asset_id="a" * 32,
                asset_name="信号与系统 · P1 绪论(VGA课件).pdf",
                duplicate=False,
                pages=12,
                manifest={"pages": [{"page": 1, "end_sec": 120.0}]},
                recording_id="video-rec-001",
                record_directory=raw,
                conversion_started=True,
                note_generated=False,
            )
            bili_provider = get_provider("bilibili")
            with patch.object(service, "imports", {}), \
                 patch.object(service.app, "state", SimpleNamespace(course_file_api=SimpleNamespace(
                     store=SimpleNamespace(settings=SimpleNamespace(categories=[])),
                     lock=None, start_conversion=AsyncMock(), wait_for_conversion=AsyncMock()))), \
                 patch.object(service, "save_imports"), \
                 patch.object(service, "stop_event", threading.Event()), \
                 patch.object(bili_provider, "resolve_media", return_value=fake_manifest) as resolve_mock, \
                 patch("sonalore_app.video_pipeline.VideoContentPipeline.run", AsyncMock(return_value=fake_result)) as run_mock, \
                 patch.object(service, "import_stream", AsyncMock(side_effect=AssertionError("ASR must not run in direct video mode"))):
                await service.import_group(
                    group,
                    {
                        "provider_id": "bilibili",
                        "import_mode": "video_direct_no_asr",
                        "category": "信号与系统",
                        "generate_summary": False,
                    },
                )
                resolve_mock.assert_called_once()
                run_mock.assert_awaited_once()
                spec = run_mock.await_args.args[0]
                self.assertEqual(spec.provider_id, "bilibili")
                self.assertEqual(spec.extraction_mode, "slides_ocr_pdf")
                self.assertEqual(spec.transcript_mode, "subtitles")
                entry = service.imports[group["id"]]
                self.assertEqual(entry["state"], "completed")
                self.assertEqual(entry["record_id"], "video-rec-001")
                self.assertEqual(entry["vga"]["asset_id"], "a" * 32)
                self.assertNotIn("asr", entry["phases"])

    async def test_providers_and_resolve_url_endpoints(self):
        info = await service.get_providers()
        provider_ids = [p["id"] for p in info["providers"]]
        self.assertIn("njupt_smartclass", provider_ids)
        self.assertIn("bilibili", provider_ids)

        bili_provider = get_provider("bilibili")
        fake_lessons = [
            {
                "id": "bili_BV1xx411c7mD_101",
                "course_key": "bilibili:BV1xx411c7mD",
                "course_name": "信号与系统",
                "title": "P1 绪论",
                "teacher": "UP主",
                "date": "2026-10-01",
                "start": "2026-10-01 08:00:00",
                "stop": "2026-10-01 08:45:00",
                "periods": ["P1"],
                "duration": 2700.0,
                "videos": [{"NewID": "BV1xx411c7mD_101", "NodeName": "P1"}],
                "provider_id": "bilibili",
            }
        ]
        with patch.object(bili_provider, "resolve_query", return_value=fake_lessons), \
             patch.object(service, "import_statuses", AsyncMock(return_value={})):
            res = await service.resolve_provider_url(
                service.ResolveUrlRequest(provider_id="bilibili", query="BV1xx411c7mD", category="信号与系统")
            )
            self.assertEqual(res["provider_id"], "bilibili")
            self.assertEqual(len(res["groups"]), 1)
            self.assertEqual(res["groups"][0]["course_name"], "信号与系统")

            res_null_cat = await service.resolve_provider_url(
                service.ResolveUrlRequest(provider_id="bilibili", query="BV1xx411c7mD", category=None)
            )
            self.assertEqual(res_null_cat["provider_id"], "bilibili")

        with patch.object(bili_provider, "forget_account", return_value=True) as forget_mock:
            forgotten = await service.forget_account(
                service.SavedAccountSelection(provider_id="bilibili", username="bilibili_cookie")
            )
            self.assertTrue(forgotten["forgotten"])
            forget_mock.assert_called_once_with("bilibili_cookie")

        sel = service.Selection(
            ids=[],
            group_ids=["bili_BV1xx411c7mD_101"],
            account=None,
            course=None,
            provider_id="bilibili",
            import_mode="video_direct_no_asr",
            category=None,
            lessons=fake_lessons,
        )
        self.assertEqual(sel.group_ids, ["bili_BV1xx411c7mD_101"])
        self.assertIsNone(sel.account)


if __name__ == "__main__":
    unittest.main()
