from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient

import tests.isolation  # noqa: F401
from sonalore_app.providers import ProviderRegistry, get_provider, list_providers
from sonalore_app.providers.base import ProviderError
from sonalore_app.providers.bilibili import BilibiliProvider
from sonalore_app.providers.template_university import TemplateUniversityProvider


def _make_mock_bilibili_transport(state: dict[str, Any] | None = None) -> httpx.MockTransport:
    recorded = state if state is not None else {}
    recorded.setdefault("requests", [])

    def handler(request: httpx.Request) -> httpx.Response:
        recorded["requests"].append(request)
        url_str = str(request.url)
        host = request.url.host or ""
        path = request.url.path or ""

        if host == "www.bilibili.com" and path == "/":
            return httpx.Response(200, headers={"Set-Cookie": "buvid3=test-visitor; Domain=.bilibili.com; Path=/; Secure"})
        if path == recorded.get("refused_path"):
            return httpx.Response(412)

        if host == "b23.tv":
            return httpx.Response(
                302,
                headers={"Location": "https://www.bilibili.com/video/BV1xx411c7mD?p=2"},
                request=request,
            )

        if path == "/x/web-interface/view":
            bvid = request.url.params.get("bvid", "BV1xx411c7mD")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "message": "0",
                    "data": {
                        "bvid": bvid,
                        "cid": 1001,
                        "title": "计算机网络微课堂",
                        "pubdate": 1710000000,
                        "duration": 1800,
                        "owner": {"mid": 99, "name": "湖科大教书匠"},
                        "pages": [
                            {
                                "cid": 1001,
                                "page": 1,
                                "part": "概述与因特网组成",
                                "duration": 850,
                            },
                            {
                                "cid": 1002,
                                "page": 2,
                                "part": "OSI与TCP/IP体系结构",
                                "duration": 950,
                            },
                        ],
                    },
                },
                request=request,
            )

        if path in ("/x/player/wbi/v2", "/x/player/v2"):
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "subtitle": {
                            "subtitles": [
                                {
                                    "id": 1,
                                    "lan": "ai-zh",
                                    "lan_doc": "中文（自动生成）",
                                    "subtitle_url": "//aisubtitle.hdslb.com/bfs/ai_subtitle/test_1002.json",
                                }
                            ]
                        }
                    },
                },
                request=request,
            )

        if "aisubtitle.hdslb.com" in host:
            return httpx.Response(
                200,
                json={
                    "body": [
                        {"from": 0.5, "to": 3.25, "content": "同学们好，今天我们学习五层协议体系结构"},
                        {"from": 3.25, "to": 7.8, "content": "物理层、数据链路层、网络层、运输层和应用层"},
                    ]
                },
                request=request,
            )

        if path in ("/x/player/wbi/playurl", "/x/player/playurl"):
            if path in recorded.get("empty_play_paths", ()):
                return httpx.Response(200, json={"code": 0, "data": {
                    "timelength": 950000, "dash": {"video": [{"id": 80}], "audio": []},
                    "durl": [{"length": 950000}],
                }})
            if recorded.get("use_durl_only"):
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "timelength": 950000,
                            "durl": [
                                {
                                    "order": 1,
                                    "length": 950000,
                                    "url": "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/mp4_fallback.mp4",
                                }
                            ],
                        },
                    },
                    request=request,
                )
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "timelength": 950000,
                        "dash": {
                            "duration": 950,
                            "video": [
                                {
                                    "id": 80,
                                    "codecid": 12,
                                    "codecs": "hev1.1.6.L120.90",
                                    "bandwidth": 1500000,
                                    "baseUrl": "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/hevc_1080p.m4s",
                                },
                                {
                                    "id": 80,
                                    "codecid": 7,
                                    "codecs": "avc1.640028",
                                    "bandwidth": 1800000,
                                    "baseUrl": "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/avc_1080p.m4s",
                                },
                            ],
                            "audio": [
                                {
                                    "id": 30280,
                                    "bandwidth": 192000,
                                    "baseUrl": "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/audio_192k.m4s",
                                }
                            ],
                        },
                    },
                },
                request=request,
            )

        return httpx.Response(404, json={"code": -404, "message": f"Unhandled URL: {url_str}"}, request=request)

    return httpx.MockTransport(handler)


class ProviderRegistryTestCase(unittest.TestCase):
    def test_registry_discovers_bilibili_and_hides_template_by_default(self) -> None:
        registry = ProviderRegistry()
        registry.discover()

        provider_ids = [p.provider_id for p in registry.list_providers()]
        self.assertIn("bilibili", provider_ids)
        self.assertNotIn("template_university", provider_ids)

        all_ids = [p.provider_id for p in registry.list_providers(include_templates=True)]
        self.assertIn("bilibili", all_ids)
        self.assertIn("template_university", all_ids)

        bili = get_provider("bilibili")
        info = bili.public_info()
        self.assertEqual(info["id"], "bilibili")
        self.assertEqual(info["kind"], "url_input")
        self.assertEqual(info["capabilities"]["default_import_mode"], "video_direct_no_asr")
        self.assertIn("video_direct_no_asr", info["capabilities"]["import_modes"])
        self.assertTrue(any(p.provider_id == "bilibili" for p in list_providers()))


class BilibiliProviderTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="bili-provider-test-")
        self.state_dir = Path(self._tmp.name)
        self.mock_state: dict[str, Any] = {}
        self.transport = _make_mock_bilibili_transport(self.mock_state)
        self.provider = BilibiliProvider(state_dir=self.state_dir, transport=self.transport)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_input_supports_bvid_url_and_b23_shortlink(self) -> None:
        bvid, page = self.provider.parse_input("BV1xx411c7mD")
        self.assertEqual(bvid, "BV1xx411c7mD")
        self.assertIsNone(page)

        bvid2, page2 = self.provider.parse_input("https://www.bilibili.com/video/BV1xx411c7mD?p=2&spm_id_from=333")
        self.assertEqual(bvid2, "BV1xx411c7mD")
        self.assertEqual(page2, 2)

        bvid3, page3 = self.provider.parse_input("https://b23.tv/abcDEF1")
        self.assertEqual(bvid3, "BV1xx411c7mD")
        self.assertEqual(page3, 2)

        with self.assertRaises(ProviderError):
            self.provider.parse_input("https://example.com/not-a-bilibili-link")

    def test_resolve_query_returns_multipart_lessons_with_dict_and_attr_access(self) -> None:
        lessons = self.provider.resolve_query(
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
            category="计算机网络",
        )
        self.assertEqual(len(lessons), 2)

        p1, p2 = lessons[0], lessons[1]
        self.assertEqual(p1.id, "bili_BV1xx411c7mD_1001")
        self.assertEqual(p1["course_name"], "计算机网络")
        self.assertEqual(p1["teacher"], "湖科大教书匠")
        self.assertFalse(p1["selected"])

        self.assertEqual(p2.id, "bili_BV1xx411c7mD_1002")
        self.assertIn("P2 OSI与TCP/IP体系结构", p2.title)
        self.assertTrue(p2["selected"])
        self.assertEqual(p2.videos[0]["NewID"], "BV1xx411c7mD_p2")
        self.assertEqual(p2.videos[0]["cid"], 1002)

    def test_resolve_media_video_direct_no_asr_skips_audio_and_normalizes_subtitles(self) -> None:
        lessons = self.provider.resolve_query("BV1xx411c7mD")
        manifest = self.provider.resolve_media(lessons[1], mode="video_direct_no_asr")

        self.assertEqual(manifest.provider_id, "bilibili")
        self.assertEqual(manifest.default_import_mode, "video_direct_no_asr")
        # In video_direct_no_asr mode, audio_segments MUST be empty so ASR is never required
        self.assertEqual(manifest.audio_segments, [])
        self.assertEqual(len(manifest.video_segments), 1)

        v_track = manifest.video_segments[0]
        self.assertEqual(v_track["url"], "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/avc_1080p.m4s")
        self.assertEqual(v_track["kind"], "vga")
        self.assertEqual(v_track["headers"]["Referer"], "https://www.bilibili.com/")
        self.assertIn("Mozilla/5.0", v_track["headers"]["User-Agent"])

        self.assertIsNotNone(manifest.subtitles)
        assert manifest.subtitles is not None
        self.assertEqual(len(manifest.subtitles), 2)
        self.assertEqual(
            manifest.subtitles[0],
            {
                "start": 0.5,
                "end": 3.25,
                "raw": "同学们好，今天我们学习五层协议体系结构",
            },
        )

    def test_resolve_media_audio_asr_plus_vga_includes_audio_stream(self) -> None:
        lessons = self.provider.resolve_query("BV1xx411c7mD")
        manifest = self.provider.resolve_media(lessons[0], mode="audio_asr_plus_vga")

        self.assertEqual(len(manifest.video_segments), 1)
        self.assertEqual(len(manifest.audio_segments), 1)
        self.assertEqual(
            manifest.audio_segments[0]["url"],
            "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/audio_192k.m4s",
        )
        self.assertEqual(manifest.audio_segments[0]["kind"], "audio")

    def test_resolve_media_durl_mp4_fallback(self) -> None:
        self.mock_state["use_durl_only"] = True
        lessons = self.provider.resolve_query("BV1xx411c7mD")
        manifest = self.provider.resolve_media(lessons[0], mode="video_direct_no_asr")
        self.assertEqual(len(manifest.video_segments), 1)
        self.assertEqual(
            manifest.video_segments[0]["url"],
            "https://upos-sz-mirrorcos.bilivideo.com/upgcxcode/mp4_fallback.mp4",
        )
        self.assertEqual(manifest.audio_segments, [])

    def test_guest_resolve_route_and_media_share_site_visitor_cookie(self) -> None:
        from sonalore_app import smartclass_service as service

        with patch.object(service, "get_provider", return_value=self.provider), \
                patch.object(service, "provider_groups", {}), \
                patch.dict(service.app.state._state, recording_store=Mock(list_records=lambda: [])), \
                TestClient(service.app, base_url="http://127.0.0.1:8765") as client:
            headers = {"Origin": "http://127.0.0.1:8765", "X-SonaLore-Client": "smartclass"}
            data = {"provider_id": "bilibili", "query": "BV1ys411472E"}
            result = client.post("/api/resolve-url", json=data, headers=headers)
            self.assertEqual(result.status_code, 200)
            group = result.json()["groups"][0]
            manifest = self.provider.resolve_media(group, mode="audio_asr_plus_vga")
            requests = self.mock_state["requests"]
            self.assertEqual([r.url.path for r in requests], [
                "/", "/x/web-interface/view", "/x/player/wbi/v2",
                "/bfs/ai_subtitle/test_1002.json", "/x/player/wbi/playurl",
            ])
            for request in requests[1:]:
                self.assertTrue(request.headers.get("Cookie") == "buvid3=test-visitor")
            for track in manifest.video_segments + manifest.audio_segments:
                self.assertTrue(track.headers.get("Cookie") == "buvid3=test-visitor")
            self.assertFalse(self.provider.get_auth_status().authenticated)

            self.mock_state["refused_path"] = "/x/web-interface/view"
            refused = client.post("/api/resolve-url", json=data, headers=headers)
            self.assertEqual(refused.status_code, 400)
            self.assertIn("412", refused.json()["detail"])
            self.assertIn("稍后重试", refused.json()["detail"])
            self.assertNotIn("Precondition Failed", refused.json()["detail"])
            self.mock_state["refused_path"] = "/x/player/wbi/playurl"
            with self.assertRaisesRegex(ProviderError, "稍后重试"):
                self.provider.resolve_media(group)

    def test_optional_sessdata_cookie_lifecycle(self) -> None:
        status0 = self.provider.get_auth_status()
        self.assertFalse(status0.authenticated)
        self.assertEqual(status0.state, "guest")

        identity = self.provider.authenticate({"sessdata": "SESSDATA=demo_sess_123; bili_jct=xyz"}, save=True)
        self.assertEqual(identity.username, "bilibili_cookie")

        reloaded = BilibiliProvider(state_dir=self.state_dir, transport=self.transport)
        status1 = reloaded.get_auth_status()
        self.assertTrue(status1.authenticated)
        self.assertTrue(set(reloaded.build_headers()["Cookie"].split("; ")) ==
                        {"SESSDATA=demo_sess_123", "buvid3=test-visitor"})
        manifest = reloaded.resolve_media(reloaded.resolve_query("BV1xx411c7mD")[0])
        self.assertTrue("SESSDATA=" in manifest.video_segments[0].headers["Cookie"])
        subtitle = next(r for r in self.mock_state["requests"] if r.url.host == "aisubtitle.hdslb.com")
        self.assertTrue(subtitle.headers.get("Cookie") == "buvid3=test-visitor")

        reloaded.forget_account()
        self.assertFalse(reloaded.get_auth_status().authenticated)
        self.assertTrue(reloaded.build_headers()["Cookie"] == "buvid3=test-visitor")

    def test_build_replay_target_constructs_bilibili_timestamp_url(self) -> None:
        target = self.provider.build_replay_target(
            record_sources=[{"video_id": "BV1xx411c7mD", "segment_id": "1002", "page": 2, "title": "P2 体系结构"}],
            relative_sec=128.6,
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target["provider_id"], "bilibili")
        self.assertEqual(target["label"], "Bilibili")
        self.assertEqual(target["url"], "https://www.bilibili.com/video/BV1xx411c7mD?p=2&t=128")

    def test_412_anti_bot_error_prompts_sessdata_cookie(self) -> None:
        transport = httpx.MockTransport(lambda req: httpx.Response(412, text="Precondition Failed"))
        provider = BilibiliProvider(state_dir=self.state_dir, transport=transport)
        with self.assertRaises(ProviderError) as ctx:
            provider.resolve_query("BV1xx411c7mD")
        msg = str(ctx.exception)
        self.assertIn("SESSDATA", msg)
        self.assertIn("412", msg)
        self.assertNotIn("developer.mozilla.org", msg)


class TemplateUniversityProviderTestCase(unittest.TestCase):
    def test_template_university_contract(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tpl-univ-test-") as tmp:
            provider = TemplateUniversityProvider(state_dir=Path(tmp))
            self.assertFalse(provider.get_auth_status().authenticated)
            provider.authenticate({"username": "B220101", "password": "secret"}, save=True)
            self.assertTrue(provider.get_auth_status().authenticated)

            courses = provider.list_courses()
            self.assertEqual(len(courses), 1)
            lessons = provider.list_lessons(courses[0].key)
            self.assertEqual(len(lessons), 1)

            manifest = provider.resolve_media(lessons[0], mode="video_direct_no_asr")
            self.assertEqual(manifest.audio_segments, [])
            self.assertEqual(len(manifest.video_segments), 1)

            replay = provider.build_replay_target(lessons[0].videos, relative_sec=45.0)
            self.assertIsNotNone(replay)
            assert replay is not None
            self.assertIn("t=45", replay["url"])


if __name__ == "__main__":
    unittest.main()
