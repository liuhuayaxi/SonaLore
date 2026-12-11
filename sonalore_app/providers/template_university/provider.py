"""Starter template for building a new university course/replay provider plugin.

How to adapt this for your university:
1. Copy `sonalore_app/providers/template_university/` to `sonalore_app/providers/<your_school_id>/`.
2. Edit `manifest.json`:
   - Set `"id"` to `"<your_school_id>"`, `"name"` to your school's platform name, and remove `"template": true`.
3. Implement the 4 core methods below (`authenticate`, `list_courses`, `list_lessons`, `resolve_media`).
4. Restart SonaLore — your university plugin will automatically appear in the UI and API!
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..base import (
    IMPORT_MODES,
    AuthIdentity,
    AuthStatus,
    CourseCatalogItem,
    CourseProvider,
    LessonGroupItem,
    LessonMediaManifest,
    MediaTrackSpec,
    ProviderError,
    ProviderLoginRequired,
    private_json,
)


class TemplateUniversityProvider(CourseProvider):
    """Reference ~120-line skeleton showing the SonaLore university plugin contract."""

    DEFAULT_MANIFEST: dict[str, Any] = {
        "id": "template_university",
        "name": "示例高校课堂（开发模板）",
        "short_label": "高校模板",
        "version": "1.0.0",
        "kind": "catalog",
        "template": True,
        "entrypoint": "provider:TemplateUniversityProvider",
        "capabilities": {
            "auth_type": "credentials",
            "discovery_mode": "course_catalog",
            "import_modes": [
                "audio_asr_plus_vga",
                "video_direct_no_asr",
                "slides_only",
            ],
            "default_import_mode": "audio_asr_plus_vga",
            "supports_pending": False,
            "supports_replay_jump": True,
            "supports_browser_bridge": False,
        },
    }

    def __init__(self, manifest: dict[str, Any] | None = None, state_dir: Path | None = None) -> None:
        super().__init__(manifest=manifest, state_dir=state_dir)
        self._creds_path = self.state_dir / "credentials.json"

    # ---- 1. Authentication & Session Lifecycle ----

    def _load_saved_account(self) -> dict[str, str]:
        if not self._creds_path.exists():
            return {}
        try:
            data = json.loads(self._creds_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def get_auth_status(self) -> AuthStatus:
        saved = self._load_saved_account()
        username = str(saved.get("username") or "").strip()
        is_authed = bool(username)
        identity = AuthIdentity(username=username, name=str(saved.get("name") or username)) if is_authed else None
        return AuthStatus(
            authenticated=is_authed,
            state="authenticated" if is_authed else "idle",
            message=f"已登录：{username}" if is_authed else "请使用校园统一身份认证登录",
            identity=identity,
            credentials_saved=is_authed,
            saved_accounts=[{"username": username, "name": username}] if is_authed else [],
            preferred_account=username,
            active_account=username if is_authed else None,
        )

    def authenticate(self, credentials: dict[str, Any], *, save: bool = True) -> AuthIdentity:
        username = str(credentials.get("username") or "").strip()
        password = str(credentials.get("password") or "").strip()
        if not username or not password:
            raise ProviderError("请输入学号和密码")

        # TODO: Replace with real SSO / CAS / OAuth login request to your school's server.
        # IMPORTANT: Never print passwords, cookies, or tokens to stdout/logs.
        identity = AuthIdentity(username=username, name=username)
        if save:
            private_json(self._creds_path, {"username": username, "name": username})
        return identity

    def ensure_session(self) -> AuthIdentity:
        saved = self._load_saved_account()
        username = str(saved.get("username") or "").strip()
        if not username:
            raise ProviderLoginRequired("请先登录校园课程平台")
        return AuthIdentity(username=username, name=str(saved.get("name") or username))

    def forget_account(self, username: str = "") -> bool:
        if self._creds_path.exists():
            self._creds_path.unlink(missing_ok=True)
        return True

    # ---- 2. Course & Lesson Discovery ----

    def list_courses(self, term: str | None = None) -> list[CourseCatalogItem]:
        self.ensure_session()
        # TODO: Fetch the student's semester course list from your university API.
        return [
            CourseCatalogItem(
                key="demo_course_01",
                course_name="示例课程：计算机网络",
                teacher="示例教师",
                term=term or "2026-Spring",
                video_total=1,
            )
        ]

    def list_lessons(self, course_key: str) -> list[LessonGroupItem]:
        self.ensure_session()
        # TODO: Fetch recorded lectures for `course_key` from your university API.
        return [
            LessonGroupItem(
                id=f"{course_key}_lesson_01",
                course_key=course_key,
                course_name="示例课程：计算机网络",
                title="第 1 讲：体系结构与协议栈",
                teacher="示例教师",
                date="2026-03-01",
                start="08:00",
                stop="09:40",
                periods=["1-2节"],
                duration=2700.0,
                videos=[
                    {
                        "NewID": "demo_vid_01",
                        "Id": "seg_01",
                        "video_id": "demo_vid_01",
                        "segment_id": "seg_01",
                        "Title": "第1节",
                        "Duration": 2700.0,
                    }
                ],
                provider_id=self.provider_id,
            )
        ]

    # ---- 3. Media Stream & Subtitle Resolution ----

    def resolve_media(
        self,
        lesson: LessonGroupItem | dict[str, Any],
        *,
        mode: str = "",
    ) -> LessonMediaManifest:
        effective_mode = mode if mode in IMPORT_MODES else self.default_import_mode
        data = lesson.to_dict() if hasattr(lesson, "to_dict") else dict(lesson)
        lesson_id = str(data.get("id") or "demo_lesson")
        title = str(data.get("title") or "示例课堂录播")
        duration = float(data.get("duration") or 2700.0)

        # TODO: Resolve real MP4 / HLS (.m3u8) / DASH stream URLs and required headers (Referer, Cookie, etc.).
        headers = {"User-Agent": "Mozilla/5.0 SonaLore/1.0"}
        video_track = MediaTrackSpec(
            url="https://courses.example.edu.cn/media/demo_vid_01_ppt.mp4",
            video_id="demo_vid_01",
            segment_id="seg_01",
            duration=duration,
            title=title,
            headers=headers,
            kind="vga",
        )
        audio_tracks: list[MediaTrackSpec | dict[str, Any]] = []
        if effective_mode not in ("video_direct_no_asr", "slides_only"):
            audio_tracks.append(
                MediaTrackSpec(
                    url="https://courses.example.edu.cn/media/demo_vid_01_teacher.mp4",
                    video_id="demo_vid_01",
                    segment_id="seg_01",
                    duration=duration,
                    title=title,
                    headers=headers,
                    kind="audio",
                )
            )

        return LessonMediaManifest(
            provider_id=self.provider_id,
            lesson_id=lesson_id,
            title=title,
            audio_segments=audio_tracks,
            video_segments=[video_track],
            subtitles=None,
            default_import_mode=self.default_import_mode,
            source_meta={"provider_id": self.provider_id, "import_mode": effective_mode},
        )

    # ---- 4. Replay Timestamp Jump URL ----

    def build_replay_target(
        self,
        record_sources: list[dict[str, Any]] | dict[str, Any],
        selected_segment: dict[str, Any] | None = None,
        relative_sec: float = 0.0,
    ) -> dict[str, Any] | None:
        seg = selected_segment or (record_sources[0] if isinstance(record_sources, list) and record_sources else {})
        if not isinstance(seg, dict):
            return None
        video_id = str(seg.get("video_id") or seg.get("NewID") or "demo_vid_01")
        segment_id = str(seg.get("segment_id") or seg.get("Id") or "seg_01")
        sec = max(0, int(float(relative_sec or 0.0)))
        return {
            "video_id": video_id,
            "segment_id": segment_id,
            "seconds": round(max(0.0, float(relative_sec or 0.0)), 3),
            "source_title": str(seg.get("title") or seg.get("Title") or video_id),
            "provider_id": self.provider_id,
            "label": self.short_label,
            "url": f"https://courses.example.edu.cn/replay/{video_id}?segment={segment_id}&t={sec}",
        }
