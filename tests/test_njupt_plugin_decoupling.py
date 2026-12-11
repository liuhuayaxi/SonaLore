"""Unit tests for the decoupled NJUPT SmartClass provider plugin and multi-provider course service."""
from __future__ import annotations

from tests import isolation  # noqa: F401

import asyncio
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from sonalore_app import course_dates, course_identity, course_import_status, course_replay, note_prompts
from sonalore_app import smartclass, smartclass_pending, smartclass_service as service
from sonalore_app.parallel_media import MediaStreamError
from sonalore_app.providers import get_provider, list_providers, provider_registry
from sonalore_app.providers.njupt_smartclass import NJUPTSmartClassProvider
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
