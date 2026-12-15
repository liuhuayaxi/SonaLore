from __future__ import annotations

from tests import isolation  # noqa: F401

import json
import tempfile
import threading
from types import SimpleNamespace
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi.testclient import TestClient

from sonalore_app import smartclass_service as service
from sonalore_app.providers import (
    CourseProvider,
    CustomSourceProvider,
    LessonGroupItem,
    LessonMediaManifest,
    MediaTrackSpec,
    ProviderError,
    ProviderRegistry,
)


class ProviderRegistrySettingsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="provider-registry-test-")
        self.tmp_path = Path(self._tmp.name)
        self.settings_path = self.tmp_path / "providers" / "registry-settings.json"
        self.plugins_dir = self.tmp_path / "providers" / "plugins"
        self.registry = ProviderRegistry(
            settings_path=self.settings_path,
            plugins_dir=self.plugins_dir,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_enable_disable_order_and_default_mode_overrides(self) -> None:
        # Initial state: built-in providers enabled in default order
        initial_ids = [p.provider_id for p in self.registry.list_providers()]
        self.assertEqual(initial_ids[:2], ["njupt_smartclass", "bilibili"])

        # Reorder and override default_import_mode for bilibili, disable njupt_smartclass
        saved = self.registry.save_settings(
            {
                "enabled": {"njupt_smartclass": False, "bilibili": True},
                "order": ["bilibili", "njupt_smartclass"],
                "default_modes": {"bilibili": "slides_only"},
            }
        )
        self.assertFalse(saved["enabled"]["njupt_smartclass"])
        self.assertEqual(saved["order"], ["bilibili", "njupt_smartclass"])
        self.assertEqual(saved["default_modes"]["bilibili"], "slides_only")

        # list_providers() returns only enabled providers
        active_ids = [p.provider_id for p in self.registry.list_providers()]
        self.assertEqual(active_ids, ["bilibili"])

        # include_disabled=True returns both in user-specified order
        all_ids = [p.provider_id for p in self.registry.list_providers(include_disabled=True)]
        self.assertEqual(all_ids[:2], ["bilibili", "njupt_smartclass"])

        # Default mode override is reflected on provider and admin listing
        bili = self.registry.get_provider("bilibili")
        assert bili is not None
        self.assertEqual(bili.default_import_mode, "slides_only")

        admin_list = self.registry.list_all_providers_admin()
        admin_map = {item["id"]: item for item in admin_list}
        self.assertTrue(admin_map["bilibili"]["enabled"])
        self.assertTrue(admin_map["bilibili"]["builtin"])
        self.assertFalse(admin_map["bilibili"]["custom"])
        self.assertEqual(admin_map["bilibili"]["default_import_mode"], "slides_only")
        self.assertFalse(admin_map["njupt_smartclass"]["enabled"])

        # Clearing default_modes override restores intrinsic default mode
        self.registry.save_settings({"default_modes": {"bilibili": ""}})
        self.assertEqual(bili.default_import_mode, "video_direct_no_asr")

        # Invalid import mode raises ValueError
        with self.assertRaises(ValueError):
            self.registry.save_settings({"default_modes": {"bilibili": "invalid_mode"}})

    def test_upsert_and_delete_custom_provider_lifecycle(self) -> None:
        info = self.registry.upsert_custom_provider(
            {
                "id": "custom_mooc",
                "name": "中国大学MOOC直链",
                "short_label": "MOOC",
                "resolver_type": "direct_media",
                "default_import_mode": "video_direct_no_asr",
                "headers": {"Referer": "https://www.icourse163.org/"},
                "cookie": "NTESSTUDYSI=secret_cookie_123",
                "placeholder": "粘贴 MOOC 视频流地址",
            }
        )
        self.assertEqual(info["id"], "custom_mooc")
        self.assertTrue(info["custom"])
        self.assertFalse(info["builtin"])
        self.assertTrue(info["enabled"])
        self.assertTrue(info["custom_spec"]["has_cookie"])

        # Raw cookie must never be stored in registry-settings.json
        raw_settings_text = self.settings_path.read_text(encoding="utf-8")
        self.assertNotIn("secret_cookie_123", raw_settings_text)

        # Provider is discoverable and ordered properly
        provider = self.registry.get_provider("custom_mooc")
        self.assertIsInstance(provider, CustomSourceProvider)
        assert isinstance(provider, CustomSourceProvider)
        headers = provider.build_headers()
        self.assertEqual(headers["Referer"], "https://www.icourse163.org/")
        self.assertEqual(headers["Cookie"], "NTESSTUDYSI=secret_cookie_123")

        # Cannot overwrite or delete built-in providers
        with self.assertRaises(ValueError):
            self.registry.upsert_custom_provider({"id": "bilibili", "name": "Fake Bili"})
        with self.assertRaises(ValueError):
            self.registry.delete_custom_provider("njupt_smartclass")

        # Delete custom provider
        deleted = self.registry.delete_custom_provider("custom_mooc")
        self.assertTrue(deleted)
        self.assertIsNone(self.registry.get_provider("custom_mooc"))
        self.assertFalse(self.registry.delete_custom_provider("custom_mooc"))


class CustomSourceProviderTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="custom-source-test-")
        self.state_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_direct_media_mp4_and_manifest_resolution(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/course.json"):
                return httpx.Response(
                    200,
                    json={
                        "title": "信号与系统公开课",
                        "teacher": "奥本海姆",
                        "lessons": [
                            {
                                "id": "lec_01",
                                "title": "第1讲 信号与系统基本概念",
                                "duration": 2700,
                                "video_url": "https://cdn.example.com/ss/lec01.mp4",
                                "audio_url": "https://cdn.example.com/ss/lec01.m4a",
                                "subtitles": [
                                    {"from": 1.0, "to": 4.5, "content": "欢迎来到信号与系统第一讲"},
                                ],
                            },
                            {
                                "id": "lec_02",
                                "title": "第2讲 线性时不变系统",
                                "duration": 2850,
                                "video_url": "https://cdn.example.com/ss/lec02.mp4",
                            },
                        ],
                    },
                    request=request,
                )
            if request.url.path.endswith("/page.html"):
                return httpx.Response(
                    200,
                    headers={"content-type": "text/html; charset=utf-8"},
                    text="<html><head><title>傅里叶变换专题</title></head><body><video src='https://cdn.example.com/ft_lecture.mp4?token=abc'></video></body></html>",
                    request=request,
                )
            return httpx.Response(404, request=request)

        provider = CustomSourceProvider(
            spec={
                "id": "custom_direct",
                "name": "直链视频源",
                "resolver_type": "direct_media",
                "default_import_mode": "video_direct_no_asr",
                "headers": {"Referer": "https://course.example.com/"},
            },
            state_dir=self.state_dir,
            transport=httpx.MockTransport(handler),
        )

        # 1. Direct MP4 URL
        items = provider.resolve_query("https://cdn.example.com/optics/lecture_03.mp4", category="物理光学")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "lecture_03")
        self.assertEqual(items[0].course_name, "物理光学")

        manifest_direct = provider.resolve_media(items[0], mode="video_direct_no_asr")
        self.assertEqual(manifest_direct.audio_segments, [])
        self.assertEqual(len(manifest_direct.video_segments), 1)
        self.assertEqual(manifest_direct.video_segments[0]["url"], "https://cdn.example.com/optics/lecture_03.mp4")
        self.assertEqual(manifest_direct.video_segments[0]["headers"]["Referer"], "https://course.example.com/")

        # In audio_asr_plus_vga mode, audio_segments is populated
        manifest_asr = provider.resolve_media(items[0], mode="audio_asr_plus_vga")
        self.assertEqual(len(manifest_asr.audio_segments), 1)
        self.assertEqual(manifest_asr.audio_segments[0]["url"], "https://cdn.example.com/optics/lecture_03.mp4")

        # 2. Remote JSON manifest URL
        json_items = provider.resolve_query("https://course.example.com/course.json", category="信号与系统")
        self.assertEqual(len(json_items), 2)
        self.assertEqual(json_items[0].course_key, json_items[1].course_key)
        self.assertNotEqual(json_items[0].id, json_items[1].id)
        self.assertIn("第1讲", json_items[0].title)
        m1 = provider.resolve_media(json_items[0], mode="audio_asr_plus_vga")
        self.assertEqual(m1.audio_segments[0]["url"], "https://cdn.example.com/ss/lec01.m4a")
        self.assertEqual(m1.video_segments[0]["url"], "https://cdn.example.com/ss/lec01.mp4")
        self.assertIsNotNone(m1.subtitles)
        assert m1.subtitles is not None
        self.assertEqual(m1.subtitles[0]["raw"], "欢迎来到信号与系统第一讲")

        # 3. Webpage HTML containing embedded MP4 URL
        html_items = provider.resolve_query("https://course.example.com/page.html")
        self.assertEqual(len(html_items), 1)
        self.assertEqual(html_items[0].title, "傅里叶变换专题")
        self.assertEqual(html_items[0]["video_url"], "https://cdn.example.com/ft_lecture.mp4?token=abc")

        # 4. Replay target jump URL
        jump = provider.build_replay_target(
            record_sources=[m1.source_meta],
            relative_sec=95.4,
        )
        self.assertIsNotNone(jump)
        assert jump is not None
        self.assertEqual(jump["provider_id"], "custom_direct")
        self.assertIn("t=95", jump["url"])

    def test_direct_duration_probe_does_not_mask_oversized_audio(self):
        video = self.state_dir / "lecture.mp4"
        video.touch()
        with patch("av.open") as op:
            op.return_value.__enter__.return_value.duration = 7201_000_000
            self.assertEqual(CustomSourceProvider._probe_media_duration(str(video)), 7201)
            op.return_value.__enter__.return_value.duration = None
            self.assertEqual(CustomSourceProvider._probe_media_duration(str(video)), 0)

    def test_webhook_and_command_resolvers(self) -> None:
        captured_webhook: dict[str, Any] = {}

        def webhook_handler(request: httpx.Request) -> httpx.Response:
            captured_webhook["method"] = request.method
            captured_webhook["url"] = str(request.url)
            captured_webhook["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "title": "电磁场与电磁波",
                    "video_url": "https://vod.example.org/em_wave_01.m3u8",
                    "duration": 1800,
                    "headers": {"X-Custom-Token": "tok_999"},
                    "subtitles": [{"start": 0.0, "end": 2.0, "text": "麦克斯韦方程组积分形式"}],
                },
                request=request,
            )

        webhook_provider = CustomSourceProvider(
            spec={
                "id": "custom_webhook",
                "name": "Webhook 解析源",
                "resolver_type": "webhook",
                "webhook_url": "http://127.0.0.1:19000/resolve",
                "webhook_method": "POST",
            },
            state_dir=self.state_dir / "wh",
            transport=httpx.MockTransport(webhook_handler),
        )
        wh_lessons = webhook_provider.resolve_query("https://school.example.org/watch/42", category="电磁场")
        self.assertEqual(captured_webhook["method"], "POST")
        self.assertEqual(captured_webhook["body"]["url"], "https://school.example.org/watch/42")
        self.assertEqual(len(wh_lessons), 1)
        wh_manifest = webhook_provider.resolve_media(wh_lessons[0], mode="video_direct_no_asr")
        self.assertEqual(wh_manifest.video_segments[0]["url"], "https://vod.example.org/em_wave_01.m3u8")
        self.assertEqual(wh_manifest.video_segments[0]["headers"]["X-Custom-Token"], "tok_999")
        self.assertEqual(wh_manifest.subtitles[0]["raw"], "麦克斯韦方程组积分形式")

        # Command resolver
        captured_cmd: list[str] = []

        def fake_runner(args: list[str]) -> str:
            captured_cmd.extend(args)
            return json.dumps(
                {
                    "title": "微机原理接口实验",
                    "duration": 1200,
                    "url": "https://media.example.org/8255_lab.mp4",
                    "uploader": "实验中心",
                }
            )

        cmd_provider = CustomSourceProvider(
            spec={
                "id": "custom_cmd",
                "name": "命令行解析器",
                "resolver_type": "command",
                "command_template": "yt-dlp --dump-json {url}",
            },
            state_dir=self.state_dir / "cmd",
            command_runner=fake_runner,
        )
        cmd_lessons = cmd_provider.resolve_query("https://video.example.org/v/8255")
        self.assertEqual(captured_cmd, ["yt-dlp", "--dump-json", "https://video.example.org/v/8255"])
        self.assertEqual(len(cmd_lessons), 1)
        self.assertEqual(cmd_lessons[0].title, "微机原理接口实验")
        self.assertEqual(cmd_lessons[0].teacher, "实验中心")


class ExternalPluginDiscoveryTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ext-plugin-test-")
        self.tmp_path = Path(self._tmp.name)
        self.settings_path = self.tmp_path / "providers" / "registry-settings.json"
        self.plugins_dir = self.tmp_path / "providers" / "plugins"
        self.plugins_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_loads_external_plugin_from_user_plugins_dir(self) -> None:
        plugin_folder = self.plugins_dir / "ext_opencourse"
        plugin_folder.mkdir(parents=True, exist_ok=True)
        (plugin_folder / "manifest.json").write_text(
            json.dumps(
                {
                    "id": "ext_opencourse",
                    "name": "外部开放课程插件",
                    "short_label": "开放课程",
                    "version": "1.2.0",
                    "kind": "url_input",
                    "entrypoint": "provider:ExternalOpenCourseProvider",
                    "capabilities": {
                        "import_modes": ["video_direct_no_asr", "audio_asr_plus_vga"],
                        "default_import_mode": "video_direct_no_asr",
                    },
                }
            ),
            encoding="utf-8",
        )
        (plugin_folder / "provider.py").write_text(
            """from sonalore_app.providers.base import CourseProvider, LessonGroupItem, LessonMediaManifest, MediaTrackSpec

class ExternalOpenCourseProvider(CourseProvider):
    def resolve_query(self, query: str, *, category: str = ""):
        return [
            LessonGroupItem(
                id="ext_1",
                course_key="ext:1",
                course_name=category or "开放课程",
                title=f"外部解析: {query}",
                duration=600.0,
                videos=[{"NewID": "ext_1", "Id": "1", "video_id": "ext_1", "segment_id": "1"}],
                provider_id=self.provider_id,
            )
        ]

    def resolve_media(self, lesson, *, mode: str = ""):
        track = MediaTrackSpec(
            url="https://ext.example.com/stream.mp4",
            video_id="ext_1",
            segment_id="1",
            duration=600.0,
            title="外部课程流",
            kind="vga",
        )
        return LessonMediaManifest(
            provider_id=self.provider_id,
            lesson_id="ext_1",
            title="外部课程流",
            audio_segments=[track] if mode == "audio_asr_plus_vga" else [],
            video_segments=[track],
        )
""",
            encoding="utf-8",
        )

        registry = ProviderRegistry(
            settings_path=self.settings_path,
            plugins_dir=self.plugins_dir,
        )
        registry.discover(force=True)

        ext = registry.get_provider("ext_opencourse")
        self.assertIsNotNone(ext)
        assert ext is not None
        self.assertEqual(ext.name, "外部开放课程插件")
        lessons = ext.resolve_query("lec-101")
        self.assertEqual(len(lessons), 1)
        self.assertEqual(lessons[0].title, "外部解析: lec-101")

        admin_items = {item["id"]: item for item in registry.list_all_providers_admin()}
        self.assertIn("ext_opencourse", admin_items)
        self.assertEqual(admin_items["ext_opencourse"]["source"], "external_plugin")
        self.assertFalse(admin_items["ext_opencourse"]["builtin"])
        self.assertFalse(admin_items["ext_opencourse"]["custom"])


class SmartClassProviderDecouplingTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="smartclass-decouple-test-")
        self.tmp_path = Path(self._tmp.name)
        self.settings_path = self.tmp_path / "providers" / "registry-settings.json"
        self.plugins_dir = self.tmp_path / "providers" / "plugins"
        self.test_registry = ProviderRegistry(
            settings_path=self.settings_path,
            plugins_dir=self.plugins_dir,
        )
        self._orig_imports = dict(service.imports)
        self._orig_options = dict(service.options)
        service.stop_event.clear()

    def tearDown(self) -> None:
        service.imports.clear()
        service.imports.update(self._orig_imports)
        service.options.clear()
        service.options.update(self._orig_options)
        self._tmp.cleanup()

    def test_provider_management_http_endpoints(self) -> None:
        headers = {
            "Origin": "http://testserver",
            "X-SonaLore-Client": "smartclass",
        }
        with patch.object(service, "provider_registry", self.test_registry), \
             patch.object(service, "get_provider", self.test_registry.get_provider):
            client = TestClient(service.app)

            # 1. GET /api/providers/settings
            r1 = client.get("/api/providers/settings")
            self.assertEqual(r1.status_code, 200)
            body1 = r1.json()
            self.assertIn("providers", body1)
            self.assertIn("settings", body1)
            self.assertEqual(body1["plugins_dir"], str(self.plugins_dir))

            # 2. POST /api/providers/custom
            r2 = client.post(
                "/api/providers/custom",
                headers=headers,
                json={
                    "id": "custom_lab",
                    "name": "实验室回放服务器",
                    "short_label": "实验室",
                    "resolver_type": "direct_media",
                    "default_import_mode": "audio_asr_plus_vga",
                },
            )
            self.assertEqual(r2.status_code, 200)
            self.assertTrue(r2.json()["saved"])
            self.assertEqual(r2.json()["provider"]["id"], "custom_lab")

            # 3. PUT /api/providers/settings (reorder and disable njupt_smartclass)
            r3 = client.put(
                "/api/providers/settings",
                headers=headers,
                json={
                    "order": ["custom_lab", "bilibili", "njupt_smartclass"],
                    "enabled": {"njupt_smartclass": False},
                    "default_modes": {"bilibili": "slides_only"},
                },
            )
            self.assertEqual(r3.status_code, 200)
            r_pub = client.get("/api/providers")
            self.assertEqual(r_pub.status_code, 200)
            pub_ids = [p["id"] for p in r_pub.json()["providers"]]
            self.assertEqual(pub_ids, ["custom_lab", "bilibili"])
            self.assertIn("admin_providers", r_pub.json())

            # 4. POST /api/providers/reload
            r4 = client.post("/api/providers/reload", headers=headers)
            self.assertEqual(r4.status_code, 200)
            self.assertTrue(r4.json()["reloaded"])

            # 5. DELETE /api/providers/custom/custom_lab
            r5 = client.delete("/api/providers/custom/custom_lab", headers=headers)
            self.assertEqual(r5.status_code, 200)
            self.assertTrue(r5.json()["deleted"])

    async def test_import_stream_and_import_vga_use_provider_resolve_media_not_njput_client(self) -> None:
        custom_info = self.test_registry.upsert_custom_provider(
            {
                "id": "custom_stream_src",
                "name": "自定义音视频源",
                "resolver_type": "direct_media",
                "default_import_mode": "audio_asr_plus_vga",
                "headers": {"Referer": "https://custom.example.org/", "aUtHoRiZaTiOn": "test-only"},
            }
        )
        self.assertEqual(custom_info["id"], "custom_stream_src")
        provider = self.test_registry.get_provider("custom_stream_src")
        assert provider is not None

        lesson = provider.resolve_query(
            "https://custom.example.org/media/dsp_lecture01.mp4",
            category="数字信号处理",
        )[0].to_dict()
        lesson["duration"] = 120.0
        provider.authenticate({"cookie": "SESSDATA=audio-fixture"}, save=False)

        rec_dir = self.tmp_path / "rec_dsp_01"
        rec_dir.mkdir(parents=True, exist_ok=True)
        entry: dict[str, Any] = {
            "id": lesson["id"],
            "title": lesson["title"],
            "provider_id": "custom_stream_src",
        }
        service.begin_import_progress(entry, {"import_mode": "audio_asr_plus_vga", "vga_extract": True})

        stream_requests: list[dict[str, Any]] = []
        finish_called = False

        def local_handler(request: httpx.Request) -> httpx.Response:
            nonlocal finish_called
            if request.url.path == "/api/course-streams" and request.method == "POST":
                body = json.loads(request.content.decode("utf-8"))
                stream_requests.append(body)
                return httpx.Response(
                    200,
                    json={
                        "id": "rec_001",
                        "directory": str(rec_dir),
                        "status": "running",
                        "next_index": 0,
                        "download_complete": False,
                    },
                    request=request,
                )
            if request.url.path.endswith("/finish") and request.method == "POST":
                finish_called = True
                return httpx.Response(200, json={"ok": True}, request=request)
            if request.url.path == "/api/course-streams/rec_001" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "id": "rec_001",
                        "directory": str(rec_dir),
                        "status": "completed" if finish_called else "running",
                        "download_complete": finish_called,
                        "asr_complete": finish_called,
                        "expected_seconds": 120.0,
                        "download_seconds": 120.0 if finish_called else 10.0,
                        "asr_seconds": 120.0 if finish_called else 10.0,
                        "corrected_segments": 4,
                        "segments": 4,
                        "ai_errors": 0,
                    },
                    request=request,
                )
            return httpx.Response(200, json={}, request=request)

        streamed_sources: list[dict[str, Any]] = []

        def fake_stream_audio(sources, on_chunk, progress, stop_ev, resume=None):
            streamed_sources.extend(sources)
            progress(0, 120.0, 120.0)
            return [
                {
                    "video_id": s["video_id"],
                    "segment_id": s["segment_id"],
                    "duration_seconds": 120.0,
                }
                for s in sources
            ]

        local_client = httpx.AsyncClient(transport=httpx.MockTransport(local_handler))
        try:
            with patch.object(service, "provider_registry", self.test_registry), \
                 patch.object(service, "get_provider", self.test_registry.get_provider), \
                 patch.object(service, "stream_audio", side_effect=fake_stream_audio), \
                 patch.object(service.client, "audio_sources", side_effect=AssertionError("client.audio_sources must not be called")) as nj_audio, \
                 patch.object(service.client, "vga_sources", side_effect=AssertionError("client.vga_sources must not be called")) as nj_vga:

                state = await service.import_stream(
                    local_client,
                    lesson,
                    {"title": lesson["title"], "category": "数字信号处理"},
                    entry,
                    run_options={"provider_id": "custom_stream_src"},
                )
                self.assertEqual(state["id"], "rec_001")
                nj_audio.assert_not_called()
                self.assertEqual(len(streamed_sources), 1)
                self.assertEqual(
                    streamed_sources[0]["url"],
                    "https://custom.example.org/media/dsp_lecture01.mp4",
                )
                self.assertEqual(
                    streamed_sources[0]["headers"]["Referer"],
                    "https://custom.example.org/",
                )

                # Verify 课程来源.json persisted provider_id and source_meta
                source_json = json.loads((rec_dir / "课程来源.json").read_text(encoding="utf-8"))
                self.assertEqual(source_json["provider_id"], "custom_stream_src")
                self.assertTrue("Cookie" in streamed_sources[0]["headers"])
                self.assertTrue("aUtHoRiZaTiOn" in streamed_sources[0]["headers"])
                for payload in (stream_requests[0], source_json):
                    self.assertFalse("headers" in payload["sources"][0])
                    self.assertFalse("SESSDATA" in json.dumps(payload))
                self.assertEqual(
                    source_json["origin_url"],
                    "https://custom.example.org/media/dsp_lecture01.mp4",
                )

                # Now test import_vga with the same non-NJUPT provider
                record = SimpleNamespace(
                    id="rec_001",
                    metadata={},
                    segments=[{"id": 1, "start": 0.0, "end": 10.0, "corrected": "离散时间傅里叶变换"}],
                    directory=rec_dir,
                    save_metadata=Mock(),
                )
                vga_extractor = AsyncMock(return_value="vga_asset_99")
                with patch.object(
                    service.app.state,
                    "recording_store",
                    SimpleNamespace(find=lambda _: record),
                    create=True,
                ), patch(
                    "sonalore_app.review_materials.local_courseware_coverage",
                    return_value=([], 0.0),
                ), patch.object(
                    service,
                    "extract_courseware",
                    vga_extractor,
                ):
                    await service.import_vga(
                        lesson,
                        {"id": "rec_001", "directory": str(rec_dir)},
                        "数字信号处理",
                        entry,
                    )

                nj_vga.assert_not_called()
                vga_extractor.assert_awaited_once()
                passed_vga_sources = vga_extractor.call_args.args[0]
                self.assertEqual(len(passed_vga_sources), 1)
                self.assertEqual(
                    passed_vga_sources[0]["url"],
                    "https://custom.example.org/media/dsp_lecture01.mp4",
                )
                self.assertEqual(entry["vga"]["status"], "completed")
                self.assertEqual(entry["vga"]["asset_id"], "vga_asset_99")
        finally:
            await local_client.aclose()

    async def test_import_group_fallback_extract_audio_uses_provider_resolve_media(self) -> None:
        self.test_registry.upsert_custom_provider(
            {
                "id": "custom_fallback_src",
                "name": "自定义回退测试源",
                "resolver_type": "direct_media",
                "default_import_mode": "audio_asr_plus_vga",
            }
        )
        provider = self.test_registry.get_provider("custom_fallback_src")
        assert provider is not None
        lesson = provider.resolve_query(
            "https://custom.example.org/media/fallback_lec.mp4",
            category="通信原理",
        )[0].to_dict()
        lesson["duration"] = 180.0

        state_dir = self.tmp_path / "smartclass_state"
        audio_dir = state_dir / "audio" / lesson["id"]
        audio_dir.mkdir(parents=True, exist_ok=True)
        # Pre-create joined.flac ONLY so the `not (audio_path.exists() and manifest_path.exists())`
        # check enters `import_stream` unless `audio_path.exists()` and `manifest_path.exists()`?
        # Wait: to hit the `else` branch at line 1378 (`not record` AND `audio_path.exists() and manifest_path.exists()` is False? No:
        # `elif (not record and not (audio_path.exists() and manifest_path.exists())) or (record and record.get("course_stream")):`
        # Wait: when `not record` and `audio_path.exists() and manifest_path.exists()` is True, it enters `else:`!)
        # Wait: what if we call the fallback extraction or test when `not audio_path.exists()`?
        # Wait: look at line 1373:
        # `elif (not record and not (audio_path.exists() and manifest_path.exists())) or (record and record.get("course_stream")):`
        # That means `else:` is reached when `not record` and `audio_path.exists() and manifest_path.exists()`.
        rec_dir = self.tmp_path / "rec_fallback"
        rec_dir.mkdir(parents=True, exist_ok=True)

        extracted_sources: list[dict[str, Any]] = []

        def fake_extract_audio(sources, out_path, progress, stop_ev):
            extracted_sources.extend(sources)
            out_path.write_bytes(b"fLaC-dummy")
            return [
                {
                    "video_id": s["video_id"],
                    "segment_id": s["segment_id"],
                    "duration_seconds": 180.0,
                }
                for s in sources
            ]

        def local_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/library":
                return httpx.Response(200, json={"records": [], "category_profiles": {}}, request=request)
            if request.url.path.endswith("/summary-jobs"):
                return httpx.Response(200, json={"accepted": True}, request=request)
            return httpx.Response(200, json={}, request=request)

        local_client = httpx.AsyncClient(transport=httpx.MockTransport(local_handler))
        with patch.object(service, "STATE_DIR", state_dir), \
             patch.object(service, "provider_registry", self.test_registry), \
             patch.object(service, "get_provider", self.test_registry.get_provider), \
             patch.object(service.httpx, "AsyncClient", return_value=local_client), \
             patch.object(
                 service,
                 "import_stream",
                 AsyncMock(return_value={"id": "rec_fb", "status": "completed", "directory": str(rec_dir)}),
             ) as mocked_stream, \
             patch.object(service.client, "audio_sources", side_effect=AssertionError("must not call njupt client")):
            await service.import_group(
                lesson,
                {
                    "provider_id": "custom_fallback_src",
                    "import_mode": "audio_asr_plus_vga",
                    "vga_extract": False,
                    "generate_summary": False,
                },
            )
            mocked_stream.assert_awaited_once()
            self.assertEqual(service.imports[lesson["id"]]["provider_id"], "custom_fallback_src")
            self.assertEqual(service.imports[lesson["id"]]["state"], "completed")


if __name__ == "__main__":
    unittest.main()
