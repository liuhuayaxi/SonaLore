"""Bilibili course video provider plugin (direct video/slide extraction + optional CC subtitles)."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime
import json
import logging
from pathlib import Path
import re
from threading import Lock
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx

from ..base import (
    IMPORT_MODES,
    AuthIdentity,
    AuthStatus,
    CourseProvider,
    LessonGroupItem,
    LessonMediaManifest,
    MediaTrackSpec,
    ProviderError,
    private_json,
)

BV_RE = re.compile(r"(BV1[0-9A-Za-z]{9})")
B23_URL_RE = re.compile(r"https?://b23\.tv/[0-9A-Za-z_-]+", re.IGNORECASE)
PAGE_SUFFIX_RE = re.compile(r"_p(\d+)$", re.IGNORECASE)

BILIBILI_REFERER = "https://www.bilibili.com/"
BILIBILI_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class _AccessLimited(ProviderError):
    def __init__(self):
        super().__init__("B 站暂时限制了访问（HTTP 412），请稍后重试、填写 SESSDATA Cookie，或在浏览器中打开视频检查访问状态。")


class BilibiliProvider(CourseProvider):
    """Course video provider for Bilibili (BV ID, video URL, or b23.tv shortlink)."""

    DEFAULT_MANIFEST: dict[str, Any] = {
        "id": "bilibili",
        "name": "Bilibili 课程视频",
        "short_label": "Bilibili",
        "version": "1.0.0",
        "kind": "url_input",
        "entrypoint": "provider:BilibiliProvider",
        "capabilities": {
            "auth_type": "optional_cookie",
            "discovery_mode": "url_or_id",
            "import_modes": [
                "video_direct_no_asr",
                "slides_only",
                "audio_asr_plus_vga",
            ],
            "default_import_mode": "video_direct_no_asr",
            "supports_pending": False,
            "supports_replay_jump": True,
            "supports_browser_bridge": False,
        },
    }

    def __init__(
        self,
        manifest: dict[str, Any] | None = None,
        state_dir: Path | None = None,
        *,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(manifest=manifest, state_dir=state_dir)
        self._http_client = http_client
        self._transport = transport
        self._creds_path = self.state_dir / "credentials.json"
        self._sessdata: str | None = None
        self._visitor_lock = Lock()
        self._buvid3 = ""
        self._visitor_expires = 0

    # ---- Cookie / Session Management ----

    def _load_sessdata(self) -> str:
        if self._sessdata is not None:
            return self._sessdata
        if self._creds_path.exists():
            try:
                raw = json.loads(self._creds_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    val = str(raw.get("sessdata") or "").strip()
                    self._sessdata = val
                    return val
            except Exception:
                pass
        self._sessdata = ""
        return ""

    @staticmethod
    def _clean_sessdata(raw_value: str) -> str:
        val = str(raw_value or "").strip()
        if not val:
            return ""
        # Support pasting full cookie string like "SESSDATA=xxx; bili_jct=yyy"
        for part in val.split(";"):
            item = part.strip()
            if item.upper().startswith("SESSDATA="):
                return item.split("=", 1)[1].strip()
        return val

    def _client(self):
        if self._http_client is not None:
            return nullcontext(self._http_client)
        return httpx.Client(timeout=20.0, transport=self._transport)

    def _visitor_id(self) -> str:
        # Keep only the site's anonymous visitor cookie for this provider instance.
        with self._visitor_lock:
            if time.time() < self._visitor_expires:
                return self._buvid3
            self._buvid3 = ""
            self._visitor_expires = time.time() + 60
            try:
                with self._client() as client, client.stream(
                    "GET", BILIBILI_REFERER, headers={"User-Agent": BILIBILI_USER_AGENT},
                    timeout=8.0, follow_redirects=False,
                ) as response:
                    if response.status_code == 412:
                        raise _AccessLimited()
                    for cookie in response.cookies.jar:
                        if cookie.name == "buvid3" and cookie.value and not cookie.is_expired():
                            self._buvid3 = cookie.value
                            self._visitor_expires = cookie.expires or float("inf")
                            break
            except httpx.HTTPError:
                # A homepage outage need not prevent the API from working.
                pass
            return self._buvid3

    def build_headers(self, *, include_cookie: bool = True, include_login: bool = True) -> dict[str, str]:
        headers = {
            "Referer": BILIBILI_REFERER,
            "User-Agent": BILIBILI_USER_AGENT,
        }
        if include_cookie:
            visitor = self._visitor_id()
            cookies = [f"buvid3={visitor}"] if visitor else []
            sessdata = self._load_sessdata() if include_login else ""
            if sessdata:
                cookies.append(f"SESSDATA={sessdata}")
            if cookies:
                headers["Cookie"] = "; ".join(cookies)
        return headers

    def get_auth_status(self) -> AuthStatus:
        sessdata = self._load_sessdata()
        has_cookie = bool(sessdata)
        identity = AuthIdentity(
            username="bilibili_cookie" if has_cookie else "guest",
            name="Bilibili 已配置 Cookie" if has_cookie else "Bilibili 游客模式",
        )
        return AuthStatus(
            authenticated=has_cookie,
            state="authenticated" if has_cookie else "guest",
            message=(
                "已配置 SESSDATA Cookie（支持高清画质与 AI 字幕）"
                if has_cookie
                else "免登录模式（支持公开视频直连；配置 SESSDATA 可解锁高清与 AI 字幕）"
            ),
            identity=identity,
            credentials_saved=has_cookie,
            saved_accounts=[{"username": "bilibili_cookie", "name": "Bilibili SESSDATA"}] if has_cookie else [],
            preferred_account="bilibili_cookie" if has_cookie else "",
            active_account="bilibili_cookie" if has_cookie else None,
        )

    def authenticate(self, credentials: dict[str, Any], *, save: bool = True) -> AuthIdentity:
        raw_cookie = (
            credentials.get("sessdata")
            or credentials.get("cookie")
            or credentials.get("password")
            or ""
        )
        cleaned = self._clean_sessdata(str(raw_cookie))
        self._sessdata = cleaned
        if not cleaned:
            self.forget_account()
            return AuthIdentity(username="guest", name="Bilibili 游客模式")
        if save:
            private_json(self._creds_path, {"sessdata": cleaned})
        return AuthIdentity(username="bilibili_cookie", name="Bilibili 已配置 Cookie")

    def ensure_session(self) -> AuthIdentity:
        sessdata = self._load_sessdata()
        if sessdata:
            return AuthIdentity(username="bilibili_cookie", name="Bilibili 已配置 Cookie")
        return AuthIdentity(username="guest", name="Bilibili 游客模式")

    def forget_account(self, username: str = "") -> bool:
        self._sessdata = ""
        if self._creds_path.exists():
            try:
                self._creds_path.unlink()
                return True
            except OSError:
                return False
        return True

    # ---- HTTP Client Helper ----

    def _request_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        include_login: bool = True,
    ) -> Any:
        headers = self._download_headers(url, include_login=include_login)
        with self._client() as client:
            resp = client.get(url, params=params, headers=headers, follow_redirects=True)
            if resp.status_code == 412:
                raise _AccessLimited()
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, dict) and data.get("code") == -412:
                raise _AccessLimited()
            return data

    def _download_headers(self, url: str, *, include_login: bool = True) -> dict[str, str]:
        target = urlparse(url)
        host = target.hostname or ""
        trusted = target.scheme == "https" and host.endswith(
            (".bilibili.com", ".bilivideo.com", ".bilivideo.cn", ".hdslb.com")
        )
        return self.build_headers(include_cookie=trusted, include_login=include_login)

    def _resolve_shortlink(self, short_url: str) -> str:
        headers = self.build_headers(include_cookie=False)
        with self._client() as client:
            resp = client.get(short_url, headers=headers, timeout=15.0, follow_redirects=True)
            if resp.status_code == 412:
                raise _AccessLimited()
            return str(resp.url)

    # ---- URL / BV Parsing ----

    def parse_input(self, query: str) -> tuple[str, int | None]:
        """Extract (bvid, optional_page_number) from a BV ID, Bilibili video URL, or b23.tv link."""
        text = str(query or "").strip()
        if not text:
            raise ProviderError("请输入 Bilibili BV 号或视频链接")

        if "b23.tv/" in text.lower() and not BV_RE.search(text):
            short_match = B23_URL_RE.search(text)
            target_url = short_match.group(0) if short_match else (
                text if text.startswith(("http://", "https://")) else f"https://{text}"
            )
            try:
                text = self._resolve_shortlink(target_url)
            except Exception as exc:
                raise ProviderError(f"解析 b23.tv 短链失败: {exc}") from exc

        bv_match = BV_RE.search(text)
        if not bv_match:
            raise ProviderError(f"未能在输入中识别有效的 BV 号: {query!r}")
        bvid = bv_match.group(1)

        selected_page: int | None = None
        if "?" in text:
            try:
                parsed = urlparse(text if "://" in text else f"https://www.bilibili.com/{text}")
                qs = parse_qs(parsed.query)
                p_vals = qs.get("p") or []
                if p_vals:
                    p_int = int(str(p_vals[0]).strip())
                    if p_int >= 1:
                        selected_page = p_int
            except (ValueError, TypeError):
                selected_page = None

        return bvid, selected_page

    # ---- Course & Multi-Part Discovery ----

    def resolve_query(self, query: str, *, category: str = "") -> list[LessonGroupItem]:
        """Resolve a BV ID or Bilibili URL into selectable LessonGroupItems (one per page/part)."""
        bvid, selected_page = self.parse_input(query)
        try:
            payload = self._request_json(
                "https://api.bilibili.com/x/web-interface/view",
                params={"bvid": bvid},
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"请求 Bilibili 视频信息失败 ({bvid}): {exc}") from exc

        if not isinstance(payload, dict) or payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            msg = payload.get("message") if isinstance(payload, dict) else "未知错误"
            raise ProviderError(f"Bilibili 视频信息接口返回错误 ({bvid}): {msg}")

        data = payload["data"]
        view_title = str(data.get("title") or bvid).strip()
        owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
        owner_name = str(owner.get("name") or "").strip()
        pubdate_raw = data.get("pubdate")
        date_str = ""
        if isinstance(pubdate_raw, (int, float)) and pubdate_raw > 0:
            try:
                date_str = datetime.fromtimestamp(int(pubdate_raw)).strftime("%Y-%m-%d")
            except Exception:
                date_str = ""

        pages = data.get("pages") if isinstance(data.get("pages"), list) else []
        if not pages:
            pages = [
                {
                    "cid": data.get("cid") or 1,
                    "page": 1,
                    "part": view_title,
                    "duration": data.get("duration") or 0,
                }
            ]

        course_name = str(category or "").strip() or view_title
        course_key = f"bilibili:{bvid}"
        total_pages = len(pages)
        items: list[LessonGroupItem] = []

        for page_entry in pages:
            if not isinstance(page_entry, dict):
                continue
            cid = int(page_entry.get("cid") or data.get("cid") or 1)
            page_num = int(page_entry.get("page") or 1)
            part_title = str(page_entry.get("part") or "").strip()
            duration = float(page_entry.get("duration") or data.get("duration") or 0.0)

            if total_pages > 1 and part_title and part_title != view_title:
                full_title = f"{view_title} · P{page_num} {part_title}"
                segment_title = f"P{page_num} {part_title}"
            elif total_pages > 1:
                full_title = f"{view_title} · P{page_num}"
                segment_title = f"P{page_num}"
            else:
                full_title = view_title
                segment_title = part_title or view_title

            video_dict = {
                "NewID": f"{bvid}_p{page_num}",
                "Id": str(cid),
                "video_id": bvid,
                "segment_id": str(cid),
                "bvid": bvid,
                "cid": cid,
                "page": page_num,
                "Title": segment_title,
                "Duration": duration,
                "CourseName": course_name,
                "TeacherName": owner_name,
                "Date": date_str,
                "provider_id": "bilibili",
            }

            is_selected = selected_page is None or selected_page == page_num
            items.append(
                LessonGroupItem(
                    id=f"bili_{bvid}_{cid}",
                    course_key=course_key,
                    course_name=course_name,
                    title=full_title,
                    teacher=owner_name,
                    date=date_str,
                    periods=[f"P{page_num}"],
                    duration=duration,
                    videos=[video_dict],
                    provider_id="bilibili",
                    extra={
                        "bvid": bvid,
                        "cid": cid,
                        "page": page_num,
                        "part": part_title,
                        "view_title": view_title,
                        "selected_page": selected_page,
                        "selected": is_selected,
                    },
                )
            )

        return items

    # ---- Media Stream & Subtitle Resolution ----

    @staticmethod
    def _extract_lesson_identifiers(lesson: LessonGroupItem | dict[str, Any]) -> tuple[str, int, int, float, str, str]:
        """Return (bvid, cid, page, duration, title, lesson_id) from a LessonGroupItem or dict."""
        data = lesson.to_dict() if hasattr(lesson, "to_dict") else dict(lesson)
        videos = data.get("videos") if isinstance(data.get("videos"), list) else []
        first_vid = videos[0] if videos and isinstance(videos[0], dict) else {}

        bvid = str(
            data.get("bvid")
            or first_vid.get("bvid")
            or first_vid.get("video_id")
            or ""
        ).strip()
        cid_raw = (
            data.get("cid")
            or first_vid.get("cid")
            or first_vid.get("segment_id")
            or first_vid.get("Id")
            or 0
        )
        page_raw = data.get("page") or first_vid.get("page") or 1
        duration = float(data.get("duration") or first_vid.get("Duration") or 0.0)
        title = str(data.get("title") or first_vid.get("Title") or bvid or "Bilibili Video").strip()
        lesson_id = str(data.get("id") or "").strip()

        if (not bvid or not cid_raw) and lesson_id.startswith("bili_"):
            parts = lesson_id.split("_")
            if len(parts) >= 3:
                bvid = bvid or parts[1]
                try:
                    cid_raw = cid_raw or int(parts[2])
                except ValueError:
                    pass

        if not bvid:
            course_key = str(data.get("course_key") or "")
            m = BV_RE.search(course_key) or BV_RE.search(lesson_id)
            if m:
                bvid = m.group(1)

        try:
            cid = int(cid_raw)
        except (ValueError, TypeError):
            cid = 0

        try:
            page = max(1, int(page_raw))
        except (ValueError, TypeError):
            page = 1

        if not lesson_id:
            lesson_id = f"bili_{bvid}_{cid}" if bvid and cid else (bvid or "bilibili_lesson")

        return bvid, cid, page, duration, title, lesson_id

    def _fetch_subtitles(self, bvid: str, cid: int) -> list[dict[str, Any]] | None:
        """Fetch Bilibili CC / AI subtitles and normalize to [{'start', 'end', 'raw'}]."""
        endpoints = (
            "https://api.bilibili.com/x/player/wbi/v2",
            "https://api.bilibili.com/x/player/v2",
        )
        sub_list: list[dict[str, Any]] = []
        for endpoint in endpoints:
            try:
                payload = self._request_json(endpoint, params={"bvid": bvid, "cid": cid})
                if isinstance(payload, dict) and payload.get("code") == 0:
                    data = payload.get("data") or {}
                    subtitle_block = data.get("subtitle") if isinstance(data, dict) else {}
                    candidates = subtitle_block.get("subtitles") if isinstance(subtitle_block, dict) else []
                    if isinstance(candidates, list) and candidates:
                        sub_list = [c for c in candidates if isinstance(c, dict) and c.get("subtitle_url")]
                        if sub_list:
                            break
            except _AccessLimited:
                return None
            except Exception:
                continue

        if not sub_list:
            return None

        # Prefer Chinese subtitles if multiple tracks exist
        chosen = sub_list[0]
        for item in sub_list:
            lan = str(item.get("lan") or "").lower()
            if "zh" in lan:
                chosen = item
                break

        sub_url = str(chosen.get("subtitle_url") or "").strip()
        if not sub_url:
            return None
        if sub_url.startswith("//"):
            sub_url = f"https:{sub_url}"

        try:
            sub_json = self._request_json(sub_url, include_login=False)
        except Exception:
            return None

        body = sub_json.get("body") if isinstance(sub_json, dict) else None
        if not isinstance(body, list):
            return None

        normalized: list[dict[str, Any]] = []
        for entry in body:
            if not isinstance(entry, dict):
                continue
            raw_text = str(entry.get("content") or "").strip()
            if not raw_text:
                continue
            try:
                start_sec = round(float(entry.get("from") or 0.0), 2)
                end_sec = round(float(entry.get("to") or start_sec), 2)
            except (ValueError, TypeError):
                continue
            normalized.append(
                {
                    "start": start_sec,
                    "end": max(start_sec, end_sec),
                    "raw": raw_text,
                }
            )

        return normalized or None

    @staticmethod
    def _pick_best_dash_video(videos: list[dict[str, Any]]) -> dict[str, Any] | None:
        valid = [
            v for v in videos
            if isinstance(v, dict) and str(v.get("baseUrl") or v.get("base_url") or "").strip()
        ]
        if not valid:
            return None
        # Prefer AVC (codecid == 7 or avc1) so ffmpeg decodes quickly across all platforms
        avc = [
            v for v in valid
            if v.get("codecid") == 7 or str(v.get("codecs") or "").lower().startswith("avc")
        ]
        pool = avc if avc else valid
        return sorted(
            pool,
            key=lambda v: (int(v.get("id") or 0), int(v.get("bandwidth") or 0)),
            reverse=True,
        )[0]

    @staticmethod
    def _pick_best_dash_audio(audios: list[dict[str, Any]]) -> dict[str, Any] | None:
        valid = [
            a for a in audios
            if isinstance(a, dict) and (a.get("baseUrl") or a.get("base_url"))
        ]
        if not valid:
            return None
        return sorted(
            valid,
            key=lambda a: (int(a.get("id") or 0), int(a.get("bandwidth") or 0)),
            reverse=True,
        )[0]

    def resolve_media(
        self,
        lesson: LessonGroupItem | dict[str, Any],
        *,
        mode: str = "",
    ) -> LessonMediaManifest:
        """Resolve Bilibili DASH video-only stream (no ASR needed), optional audio, and CC subtitles."""
        effective_mode = mode if mode in IMPORT_MODES else self.default_import_mode
        bvid, cid, page, duration, title, lesson_id = self._extract_lesson_identifiers(lesson)

        if not bvid:
            raise ProviderError("Bilibili 课程条目缺少 bvid")

        if cid <= 0:
            resolved_items = self.resolve_query(bvid)
            chosen_item = resolved_items[0]
            for item in resolved_items:
                if item.get("page") == page:
                    chosen_item = item
                    break
            bvid, cid, page, duration, title, lesson_id = self._extract_lesson_identifiers(chosen_item)

        subtitles = self._fetch_subtitles(bvid, cid)

        playurl_endpoints = (
            "https://api.bilibili.com/x/player/wbi/playurl",
            "https://api.bilibili.com/x/player/playurl",
        )
        failure = f"获取 Bilibili 视频流地址失败 ({bvid} cid={cid})"
        last_error = failure

        for endpoint in playurl_endpoints:
            try:
                payload = self._request_json(
                    endpoint,
                    params={
                        "bvid": bvid,
                        "cid": cid,
                        "fnval": 16,
                        "fnver": 0,
                        "fourk": 1,
                        "qn": 80,
                    },
                )
            except _AccessLimited:
                raise
            except (httpx.HTTPError, ValueError):
                last_error = f"{failure}：播放接口请求失败，请稍后重试"
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("code") != 0:
                reason = payload.get("message") or payload.get("code") or "无可用流"
                last_error = f"{failure}：{reason}"
                continue

            # A successful response can contain metadata without any playable video.
            play_data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
            dash = play_data.get("dash") if isinstance(play_data.get("dash"), dict) else {}
            videos = dash.get("video")
            best_video = self._pick_best_dash_video(videos) if isinstance(videos, list) else None
            direct = play_data.get("durl") if isinstance(play_data.get("durl"), list) else []
            durl_list = [
                item for item in direct
                if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"].strip()
            ]
            if best_video or durl_list:
                break
            last_error = f"未能从 Bilibili 响应中解析出视频流 ({bvid} cid={cid})"
            logging.getLogger(__name__).warning(
                "Bilibili playurl code=0 without video: endpoint=%s cid=%d page=%d mode=%s",
                urlparse(endpoint).path, cid, page, effective_mode,
            )
        else:
            raise ProviderError(last_error)

        if duration <= 0.0:
            timelength_ms = play_data.get("timelength")
            if isinstance(timelength_ms, (int, float)) and timelength_ms > 0:
                duration = round(float(timelength_ms) / 1000.0, 2)

        video_segments: list[MediaTrackSpec | dict[str, Any]] = []
        audio_segments: list[MediaTrackSpec | dict[str, Any]] = []
        need_audio = effective_mode not in ("video_direct_no_asr", "slides_only")

        if dash:
            if best_video:
                video_url = str(best_video.get("baseUrl") or best_video.get("base_url") or "").strip()
                video_segments.append(
                    MediaTrackSpec(
                        url=video_url,
                        video_id=bvid,
                        segment_id=str(cid),
                        duration=duration,
                        title=title,
                        headers=self._download_headers(video_url),
                        kind="vga",
                        extra={
                            "bvid": bvid,
                            "cid": str(cid),
                            "page": page,
                            "NewID": f"{bvid}_p{page}",
                            "Id": str(cid),
                            "Title": title,
                            "Duration": duration,
                        },
                    )
                )
            if need_audio:
                best_audio = self._pick_best_dash_audio(dash.get("audio") or [])
                if best_audio:
                    audio_url = str(best_audio.get("baseUrl") or best_audio.get("base_url") or "").strip()
                    audio_segments.append(
                        MediaTrackSpec(
                            url=audio_url,
                            video_id=bvid,
                            segment_id=str(cid),
                            duration=duration,
                            title=title,
                            headers=self._download_headers(audio_url),
                            kind="audio",
                            extra={
                                "bvid": bvid,
                                "cid": str(cid),
                                "page": page,
                                "NewID": f"{bvid}_p{page}",
                                "Id": str(cid),
                                "Title": title,
                                "Duration": duration,
                            },
                        )
                    )

        if not video_segments:
            for durl_item in durl_list:
                direct_url = str(durl_item["url"]).strip()
                seg_dur = float(durl_item.get("length") or 0.0) / 1000.0 if durl_item.get("length") else duration
                spec_extra = {
                    "bvid": bvid,
                    "cid": str(cid),
                    "page": page,
                    "NewID": f"{bvid}_p{page}",
                    "Id": str(cid),
                    "Title": title,
                    "Duration": seg_dur,
                }
                video_segments.append(
                    MediaTrackSpec(
                        url=direct_url,
                        video_id=bvid,
                        segment_id=str(cid),
                        duration=seg_dur,
                        title=title,
                        headers=self._download_headers(direct_url),
                        kind="vga",
                        extra=dict(spec_extra),
                    )
                )
                if need_audio:
                    audio_segments.append(
                        MediaTrackSpec(
                            url=direct_url,
                            video_id=bvid,
                            segment_id=str(cid),
                            duration=seg_dur,
                            title=title,
                            headers=self._download_headers(direct_url),
                            kind="audio",
                            extra=dict(spec_extra),
                        )
                    )

        return LessonMediaManifest(
            provider_id="bilibili",
            lesson_id=lesson_id,
            title=title,
            audio_segments=audio_segments,
            video_segments=video_segments,
            subtitles=subtitles,
            default_import_mode="video_direct_no_asr",
            source_meta={
                "provider_id": "bilibili",
                "bvid": bvid,
                "cid": str(cid),
                "page": page,
                "import_mode": effective_mode,
                "has_subtitles": bool(subtitles),
            },
        )

    # ---- Replay Jump Target ----

    def build_replay_target(
        self,
        record_sources: list[dict[str, Any]] | dict[str, Any],
        selected_segment: dict[str, Any] | None = None,
        relative_sec: float = 0.0,
    ) -> dict[str, Any] | None:
        """Build a Bilibili timestamp jump URL (?p=<page>&t=<seconds>)."""
        candidates: list[dict[str, Any]] = []
        if isinstance(selected_segment, dict):
            candidates.append(selected_segment)
        if isinstance(record_sources, dict):
            candidates.append(record_sources)
        elif isinstance(record_sources, list):
            candidates.extend(s for s in record_sources if isinstance(s, dict))

        bvid = ""
        cid = ""
        page = 1
        source_title = ""

        for item in candidates:
            if not bvid:
                raw_vid = str(item.get("bvid") or item.get("video_id") or item.get("NewID") or "")
                m = BV_RE.search(raw_vid)
                if m:
                    bvid = m.group(1)
            if not cid:
                raw_cid = str(item.get("cid") or item.get("segment_id") or item.get("Id") or "").strip()
                if raw_cid and not BV_RE.fullmatch(raw_cid):
                    cid = raw_cid
            if page == 1:
                if item.get("page"):
                    try:
                        page = max(1, int(item["page"]))
                    except (ValueError, TypeError):
                        pass
                else:
                    new_id = str(item.get("NewID") or item.get("video_id") or "")
                    pm = PAGE_SUFFIX_RE.search(new_id)
                    if pm:
                        page = max(1, int(pm.group(1)))
            if not source_title:
                source_title = str(item.get("source_title") or item.get("title") or item.get("Title") or "").strip()

        if not bvid:
            return None

        sec_float = round(max(0.0, float(relative_sec or 0.0)), 3)
        sec_int = max(0, int(sec_float))
        url = f"https://www.bilibili.com/video/{bvid}?p={page}&t={sec_int}"
        return {
            "video_id": bvid,
            "segment_id": cid or "1",
            "seconds": sec_float,
            "source_title": source_title or bvid,
            "provider_id": "bilibili",
            "label": "Bilibili",
            "page": page,
            "url": url,
        }
