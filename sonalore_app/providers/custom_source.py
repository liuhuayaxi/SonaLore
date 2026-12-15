"""User-configurable Custom Video & Course Source Provider for SonaLore."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlencode, urlparse, urlunparse

import httpx

from .base import (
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

RESOLVER_TYPES = ("direct_media", "webhook", "command")
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_MEDIA_EXT_RE = re.compile(
    r"\.(mp4|m3u8|aac|mp3|flac|wav|mkv|webm|mov|flv|m4s|ts)(?:$|[?#])",
    re.IGNORECASE,
)
_HTML_MEDIA_URL_RE = re.compile(
    r"""https?://[^\s"'<>\\]+\.(?:mp4|m3u8)(?:\?[^\s"'<>\\]*)?""",
    re.IGNORECASE,
)
_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")


def normalize_custom_provider_spec(
    raw: dict[str, Any],
    *,
    existing_id: str = "",
) -> dict[str, Any]:
    """Validate and normalize a user-supplied custom provider specification."""
    if not isinstance(raw, dict):
        raise ValueError("自定义来源配置必须为对象")

    name = str(raw.get("name") or "").strip()
    if not name:
        raise ValueError("自定义来源名称不能为空")

    raw_id = str(raw.get("id") or existing_id or "").strip()
    if not raw_id:
        digest = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
        ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", name).strip("_").lower()
        raw_id = f"custom_{ascii_part[:20]}_{digest}" if ascii_part else f"custom_{digest}"
    if not _SLUG_RE.fullmatch(raw_id):
        raise ValueError(f"无效的来源 ID: {raw_id!r}（仅允许字母、数字、下划线和连字符）")

    short_label = str(raw.get("short_label") or name[:16]).strip() or name[:16]
    enabled = bool(raw.get("enabled", True))

    resolver_type = str(raw.get("resolver_type") or "direct_media").strip().lower()
    if resolver_type not in RESOLVER_TYPES:
        raise ValueError(
            f"不支持的解析器类型: {resolver_type!r}（可选: {', '.join(RESOLVER_TYPES)}）"
        )

    default_mode = str(raw.get("default_import_mode") or "video_direct_no_asr").strip()
    if default_mode not in IMPORT_MODES:
        raise ValueError(
            f"不支持的默认导入模式: {default_mode!r}（可选: {', '.join(IMPORT_MODES)}）"
        )

    webhook_url = str(raw.get("webhook_url") or raw.get("endpoint") or "").strip()
    webhook_method = str(raw.get("webhook_method") or "GET").strip().upper()
    if webhook_method not in ("GET", "POST"):
        webhook_method = "GET"
    if resolver_type == "webhook" and not webhook_url:
        raise ValueError("Webhook 解析模式需要填写 webhook_url 接口地址")

    command_template = str(raw.get("command_template") or raw.get("command") or "").strip()
    if resolver_type == "command" and not command_template:
        raise ValueError("命令行解析模式需要填写 command_template 命令模板")

    raw_headers = raw.get("headers") or {}
    headers: dict[str, str] = {}
    if isinstance(raw_headers, dict):
        for k, v in raw_headers.items():
            k_str = str(k or "").strip()
            v_str = str(v or "").strip()
            if k_str and v_str and k_str.lower() != "cookie":
                headers[k_str] = v_str

    placeholder = str(
        raw.get("placeholder")
        or (
            "输入视频直链 (.mp4/.m3u8)、JSON 清单地址或本地视频路径"
            if resolver_type == "direct_media"
            else "输入课程视频页面链接或视频 ID"
        )
    ).strip()

    return {
        "id": raw_id,
        "name": name,
        "short_label": short_label,
        "enabled": enabled,
        "resolver_type": resolver_type,
        "default_import_mode": default_mode,
        "webhook_url": webhook_url,
        "webhook_method": webhook_method,
        "command_template": command_template,
        "headers": headers,
        "placeholder": placeholder,
    }


def build_manifest_from_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """Build a standard CourseProvider manifest dictionary from a normalized custom spec."""
    default_mode = spec.get("default_import_mode") or "video_direct_no_asr"
    if default_mode not in IMPORT_MODES:
        default_mode = "video_direct_no_asr"
    return {
        "id": spec["id"],
        "name": spec["name"],
        "short_label": spec.get("short_label") or spec["name"],
        "version": "1.0.0",
        "kind": "url_input",
        "custom": True,
        "resolver_type": spec.get("resolver_type") or "direct_media",
        "entrypoint": "custom_source:CustomSourceProvider",
        "capabilities": {
            "auth_type": "optional_cookie",
            "discovery_mode": "url_or_id",
            "import_modes": list(IMPORT_MODES),
            "default_import_mode": default_mode,
            "supports_pending": False,
            "supports_replay_jump": True,
            "supports_browser_bridge": False,
        },
        "auth_fields": [
            {
                "key": "sessdata",
                "label": "Cookie (可选)",
                "type": "password",
                "required": False,
                "placeholder": "粘贴站点 Cookie（如 SESSION=...; token=...）",
            }
        ],
        "url_input": {
            "placeholder": spec.get("placeholder")
            or "输入视频直链 (.mp4/.m3u8) 或课程网页链接",
            "button_label": "解析视频",
            "supports_multipart": True,
        },
    }


class CustomSourceProvider(CourseProvider):
    """Configurable course/video provider supporting direct streams, webhooks, and commands."""

    _is_custom = True
    _source = "custom"

    def __init__(
        self,
        spec: dict[str, Any] | None = None,
        manifest: dict[str, Any] | None = None,
        state_dir: Path | None = None,
        *,
        http_client: httpx.Client | None = None,
        transport: httpx.BaseTransport | None = None,
        command_runner: Callable[[list[str]], str] | None = None,
    ) -> None:
        raw_spec = dict(spec or manifest or {})
        self.spec = normalize_custom_provider_spec(raw_spec)
        built_manifest = build_manifest_from_spec(self.spec)
        if manifest:
            built_manifest.update(
                {k: v for k, v in manifest.items() if k not in ("capabilities", "url_input")}
            )
        super().__init__(manifest=built_manifest, state_dir=state_dir)
        self._http_client = http_client
        self._transport = transport
        self._command_runner = command_runner
        self._creds_path = self.state_dir / "credentials.json"
        self._cookie: str | None = None

        if raw_spec.get("cookie") is not None:
            cookie_val = str(raw_spec.get("cookie") or "").strip()
            if cookie_val:
                self.authenticate({"cookie": cookie_val}, save=True)
            elif raw_spec.get("cookie") == "":
                self.forget_account()

    @property
    def resolver_type(self) -> str:
        return str(self.spec.get("resolver_type") or "direct_media")

    def public_spec(self) -> dict[str, Any]:
        """Return the serializable custom configuration without exposing secret cookies."""
        return {
            **self.spec,
            "has_cookie": bool(self._load_cookie()),
        }

    # ---- Cookie & Header Management ----

    def _load_cookie(self) -> str:
        if self._cookie is not None:
            return self._cookie
        if self._creds_path.exists():
            try:
                data = json.loads(self._creds_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    val = str(data.get("cookie") or data.get("sessdata") or "").strip()
                    self._cookie = val
                    return val
            except Exception:
                pass
        self._cookie = ""
        return ""

    def build_headers(
        self,
        *,
        include_cookie: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {"User-Agent": DEFAULT_USER_AGENT}
        configured = self.spec.get("headers")
        if isinstance(configured, dict):
            for k, v in configured.items():
                if k and v:
                    headers[str(k)] = str(v)
        if isinstance(extra_headers, dict):
            for k, v in extra_headers.items():
                if k and v:
                    headers[str(k)] = str(v)
        if include_cookie:
            cookie = self._load_cookie()
            if cookie:
                headers["Cookie"] = cookie
        return headers

    def get_auth_status(self) -> AuthStatus:
        cookie = self._load_cookie()
        has_cookie = bool(cookie)
        account_id = f"{self.provider_id}_cookie"
        identity = AuthIdentity(
            username=account_id if has_cookie else "guest",
            name=f"{self.short_label} 已配置 Cookie" if has_cookie else f"{self.short_label} 免登录模式",
        )
        return AuthStatus(
            authenticated=has_cookie,
            state="authenticated" if has_cookie else "guest",
            message=(
                f"已保存 {self.short_label} 访问 Cookie"
                if has_cookie
                else "免登录直连模式（如需鉴权可配置站点 Cookie）"
            ),
            identity=identity,
            credentials_saved=has_cookie,
            saved_accounts=[{"username": account_id, "name": f"{self.short_label} Cookie"}] if has_cookie else [],
            preferred_account=account_id if has_cookie else "",
            active_account=account_id if has_cookie else None,
        )

    def authenticate(self, credentials: dict[str, Any], *, save: bool = True) -> AuthIdentity:
        raw_cookie = (
            credentials.get("cookie")
            or credentials.get("sessdata")
            or credentials.get("password")
            or ""
        )
        cleaned = str(raw_cookie).strip()
        if cleaned.lower().startswith("cookie:"):
            cleaned = cleaned.split(":", 1)[1].strip()
        self._cookie = cleaned
        if not cleaned:
            self.forget_account()
            return AuthIdentity(username="guest", name=f"{self.short_label} 免登录模式")
        if save:
            private_json(self._creds_path, {"cookie": cleaned})
        return AuthIdentity(
            username=f"{self.provider_id}_cookie",
            name=f"{self.short_label} 已配置 Cookie",
        )

    def ensure_session(self) -> AuthIdentity:
        if self._load_cookie():
            return AuthIdentity(
                username=f"{self.provider_id}_cookie",
                name=f"{self.short_label} 已配置 Cookie",
            )
        return AuthIdentity(username="guest", name=f"{self.short_label} 免登录模式")

    def forget_account(self, username: str = "") -> bool:
        self._cookie = ""
        if self._creds_path.exists():
            try:
                self._creds_path.unlink()
                return True
            except OSError:
                return False
        return True

    # ---- HTTP & Subtitle Helpers ----

    def _http_request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        include_cookie: bool = True,
    ) -> httpx.Response:
        headers = self.build_headers(include_cookie=include_cookie)
        if self._http_client is not None:
            resp = self._http_client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
                follow_redirects=True,
            )
            resp.raise_for_status()
            return resp
        with httpx.Client(
            timeout=20.0,
            follow_redirects=True,
            transport=self._transport,
        ) as client:
            resp = client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
            )
            resp.raise_for_status()
            return resp

    @staticmethod
    def _normalize_subtitles(raw_subs: Any) -> list[dict[str, Any]] | None:
        if not isinstance(raw_subs, list):
            return None
        normalized: list[dict[str, Any]] = []
        for item in raw_subs:
            if not isinstance(item, dict):
                continue
            text = str(
                item.get("raw")
                or item.get("text")
                or item.get("content")
                or ""
            ).strip()
            if not text:
                continue
            try:
                start_sec = round(
                    float(
                        item.get("start")
                        if item.get("start") is not None
                        else (item.get("from") or 0.0)
                    ),
                    2,
                )
                end_sec = round(
                    float(
                        item.get("end")
                        if item.get("end") is not None
                        else (item.get("to") if item.get("to") is not None else start_sec)
                    ),
                    2,
                )
            except (ValueError, TypeError):
                continue
            normalized.append(
                {
                    "start": start_sec,
                    "end": max(start_sec, end_sec),
                    "raw": text,
                }
            )
        return normalized or None

    @staticmethod
    def _derive_title_and_id(url_or_path: str, fallback_title: str = "") -> tuple[str, str]:
        text = str(url_or_path or "").strip()
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        if fallback_title.strip():
            return fallback_title.strip(), digest
        parsed = urlparse(text)
        if parsed.scheme in ("http", "https", "file"):
            qs = parse_qs(parsed.query)
            if qs.get("title") and str(qs["title"][0]).strip():
                return str(qs["title"][0]).strip(), digest
            path_part = unquote(parsed.path or "").rstrip("/")
            stem = Path(path_part).stem if path_part else ""
            if stem and stem.lower() not in ("index", "playlist", "master", "stream", "video", "play"):
                return stem, digest
            host = parsed.hostname or "video"
            return f"{host}_{digest[:6]}", digest
        stem = Path(text).stem
        return (stem or f"video_{digest[:6]}"), digest

    def _build_lesson_group(
        self,
        *,
        origin_query: str,
        category: str,
        title: str,
        video_url: str,
        audio_url: str = "",
        duration: float = 0.0,
        teacher: str = "",
        date_str: str = "",
        page: int = 1,
        lesson_id: str = "",
        video_id: str = "",
        segment_id: str = "",
        subtitles: list[dict[str, Any]] | None = None,
        extra_headers: dict[str, str] | None = None,
        selected: bool = True,
    ) -> LessonGroupItem:
        derived_title, digest = self._derive_title_and_id(video_url or origin_query, title)
        vid = str(video_id or f"{self.provider_id}_{digest}")
        seg_id = str(segment_id or page or "1")
        lid = str(lesson_id or f"{self.provider_id}_{digest}_{seg_id}")
        course_name = str(category or "").strip() or derived_title
        course_key = f"{self.provider_id}:{digest}"
        norm_subs = self._normalize_subtitles(subtitles)
        clean_headers = (
            {str(k): str(v) for k, v in extra_headers.items() if k and v}
            if isinstance(extra_headers, dict)
            else {}
        )

        video_dict: dict[str, Any] = {
            "NewID": f"{vid}_p{page}",
            "Id": seg_id,
            "video_id": vid,
            "segment_id": seg_id,
            "page": page,
            "Title": derived_title,
            "Duration": float(duration or 0.0),
            "CourseName": course_name,
            "TeacherName": teacher,
            "Date": date_str,
            "url": video_url,
            "video_url": video_url,
            "audio_url": audio_url,
            "origin_url": origin_query,
            "provider_id": self.provider_id,
        }
        if clean_headers:
            video_dict["headers"] = clean_headers

        return LessonGroupItem(
            id=lid,
            course_key=course_key,
            course_name=course_name,
            title=derived_title,
            teacher=teacher,
            date=date_str,
            periods=[f"P{page}"],
            duration=float(duration or 0.0),
            videos=[video_dict],
            provider_id=self.provider_id,
            extra={
                "video_id": vid,
                "segment_id": seg_id,
                "page": page,
                "video_url": video_url,
                "audio_url": audio_url,
                "origin_url": origin_query,
                "subtitles": norm_subs,
                "headers": clean_headers,
                "selected": selected,
            },
        )

    def _parse_structured_payload(
        self,
        payload: Any,
        *,
        origin_query: str,
        category: str,
    ) -> list[LessonGroupItem]:
        """Convert a JSON dictionary (webhook/manifest/yt-dlp output) into LessonGroupItems."""
        if not isinstance(payload, dict):
            raise ProviderError(f"{self.short_label} 返回的 JSON 格式无效")

        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        top_title = str(data.get("title") or payload.get("title") or "").strip()
        top_teacher = str(
            data.get("teacher")
            or data.get("uploader")
            or data.get("author")
            or payload.get("teacher")
            or ""
        ).strip()
        top_date = str(data.get("date") or payload.get("date") or "").strip()
        top_headers = data.get("headers") if isinstance(data.get("headers"), dict) else (
            payload.get("headers") if isinstance(payload.get("headers"), dict) else {}
        )
        top_subs = data.get("subtitles") or payload.get("subtitles")

        raw_list = (
            data.get("lessons")
            or data.get("episodes")
            or data.get("segments")
            or data.get("items")
            or data.get("pages")
            or data.get("entries")
        )
        if isinstance(raw_list, list) and raw_list:
            items: list[LessonGroupItem] = []
            total = len(raw_list)
            for idx, entry in enumerate(raw_list, start=1):
                if not isinstance(entry, dict):
                    continue
                v_url = str(
                    entry.get("video_url")
                    or entry.get("mp4_url")
                    or entry.get("m3u8_url")
                    or entry.get("url")
                    or ""
                ).strip()
                a_url = str(entry.get("audio_url") or "").strip()
                if not v_url and not a_url:
                    continue
                part_title = str(entry.get("title") or entry.get("part") or f"P{idx}").strip()
                if total > 1 and top_title and part_title != top_title:
                    full_title = f"{top_title} · {part_title}"
                else:
                    full_title = part_title or top_title
                dur = float(entry.get("duration") or data.get("duration") or 0.0)
                page_num = int(entry.get("page") or idx)
                item_headers = {**top_headers, **(entry.get("headers") if isinstance(entry.get("headers"), dict) else {})}
                item_subs = entry.get("subtitles") if entry.get("subtitles") is not None else top_subs
                items.append(
                    self._build_lesson_group(
                        origin_query=str(entry.get("origin_url") or entry.get("webpage_url") or origin_query),
                        category=category or top_title,
                        title=full_title,
                        video_url=v_url or a_url,
                        audio_url=a_url,
                        duration=dur,
                        teacher=str(entry.get("teacher") or top_teacher),
                        date_str=str(entry.get("date") or top_date),
                        page=page_num,
                        lesson_id=str(entry.get("id") or ""),
                        video_id=str(entry.get("video_id") or ""),
                        segment_id=str(entry.get("segment_id") or page_num),
                        subtitles=item_subs,
                        extra_headers=item_headers,
                        selected=bool(entry.get("selected", True)),
                    )
                )
            if items:
                # The picker sends a single course key for all selected episodes.
                _, digest = self._derive_title_and_id(origin_query)
                for item in items:
                    item.course_key = f"{self.provider_id}:{digest}"
                return items

        video_url = str(
            data.get("video_url")
            or data.get("mp4_url")
            or data.get("m3u8_url")
            or data.get("url")
            or ""
        ).strip()
        audio_url = str(data.get("audio_url") or "").strip()
        if not video_url and not audio_url:
            raise ProviderError(f"{self.short_label} 响应中未找到有效的视频或音频地址")

        duration = float(data.get("duration") or 0.0)
        return [
            self._build_lesson_group(
                origin_query=str(data.get("origin_url") or data.get("webpage_url") or origin_query),
                category=category,
                title=top_title,
                video_url=video_url or audio_url,
                audio_url=audio_url,
                duration=duration,
                teacher=top_teacher,
                date_str=top_date,
                page=1,
                lesson_id=str(data.get("id") or ""),
                video_id=str(data.get("video_id") or ""),
                segment_id=str(data.get("segment_id") or "1"),
                subtitles=top_subs,
                extra_headers=top_headers,
            )
        ]

    # ---- Query Resolution ----

    def resolve_query(self, query: str, *, category: str = "") -> list[LessonGroupItem]:
        text = str(query or "").strip()
        if not text:
            raise ProviderError(f"请输入 {self.short_label} 视频链接或路径")

        rtype = self.resolver_type
        if rtype == "webhook":
            return self._resolve_via_webhook(text, category=category)
        if rtype == "command":
            return self._resolve_via_command(text, category=category)
        return self._resolve_direct_media(text, category=category)

    @staticmethod
    def _probe_media_duration(url_or_path: str, headers: dict[str, str] | None = None) -> float:
        target = str(url_or_path or "").strip()
        if not target:
            return 0.0
        parsed = urlparse(target)
        local_drive = bool(Path(target).drive)
        if not local_drive and parsed.scheme not in ("", "http", "https", "file"):
            return 0.0
        if local_drive or parsed.scheme in ("", "file"):
            local_path = Path(unquote(parsed.path)) if parsed.scheme == "file" else Path(target)
            if not local_path.is_file():
                return 0.0
            target = str(local_path)
        try:
            import av
            options = {}
            if parsed.scheme in ("http", "https"):
                options["rw_timeout"] = "5000000"
                if headers:
                    options["headers"] = "\r\n".join(f"{k}: {v}" for k, v in headers.items()) + "\r\n"
            with av.open(target, options=options or None, timeout=5.0) as container:
                if container.duration and container.duration > 0:
                    return round(float(container.duration) / 1_000_000.0, 2)
        except Exception:
            return 0.0
        return 0.0

    def _resolve_direct_media(self, query: str, *, category: str = "") -> list[LessonGroupItem]:
        if query.startswith("{") and query.endswith("}"):
            try:
                payload = json.loads(query)
                return self._parse_structured_payload(payload, origin_query=query, category=category)
            except json.JSONDecodeError as exc:
                raise ProviderError(f"解析 JSON 媒体清单失败: {exc}") from exc

        parsed = urlparse(query)
        path_lower = (parsed.path or "").lower()

        if parsed.scheme in ("http", "https") and path_lower.endswith(".json"):
            try:
                resp = self._http_request("GET", query)
                return self._parse_structured_payload(resp.json(), origin_query=query, category=category)
            except ProviderError:
                raise
            except Exception as exc:
                raise ProviderError(f"获取远程 JSON 媒体清单失败: {exc}") from exc

        if (
            parsed.scheme in ("http", "https")
            and not _MEDIA_EXT_RE.search(query)
            and (path_lower.endswith((".html", ".htm")) or (self._http_client is not None or self._transport is not None))
        ):
            try:
                resp = self._http_request("GET", query)
                ctype = resp.headers.get("content-type", "").lower()
                if "application/json" in ctype:
                    return self._parse_structured_payload(resp.json(), origin_query=query, category=category)
                if "text/html" in ctype or path_lower.endswith((".html", ".htm")):
                    html_text = resp.text
                    match = _HTML_MEDIA_URL_RE.search(html_text)
                    if match:
                        title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.IGNORECASE | re.DOTALL)
                        page_title = re.sub(r"\s+", " ", title_match.group(1)).strip() if title_match else ""
                        return [
                            self._build_lesson_group(
                                origin_query=query,
                                category=category,
                                title=page_title,
                                video_url=match.group(0),
                            )
                        ]
            except ProviderError:
                raise
            except Exception:
                pass

        probed_duration = 0.0
        if self._http_client is None and self._transport is None:
            probed_duration = self._probe_media_duration(query, self.build_headers(include_cookie=False))
        return [
            self._build_lesson_group(
                origin_query=query,
                category=category,
                title="",
                video_url=query,
                duration=probed_duration,
            )
        ]

    def _resolve_via_webhook(self, query: str, *, category: str = "") -> list[LessonGroupItem]:
        webhook_url = str(self.spec.get("webhook_url") or "").strip()
        if not webhook_url:
            raise ProviderError(f"{self.short_label} 未配置 webhook_url")
        method = str(self.spec.get("webhook_method") or "GET").upper()
        try:
            if method == "POST":
                resp = self._http_request(
                    "POST",
                    webhook_url,
                    json_body={"url": query, "query": query, "category": category, "provider_id": self.provider_id},
                )
            else:
                resp = self._http_request(
                    "GET",
                    webhook_url,
                    params={"url": query, "query": query, "category": category},
                )
            payload = resp.json()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"调用 {self.short_label} Webhook 解析失败: {exc}") from exc
        return self._parse_structured_payload(payload, origin_query=query, category=category)

    def _resolve_via_command(self, query: str, *, category: str = "") -> list[LessonGroupItem]:
        template = str(self.spec.get("command_template") or "").strip()
        if not template:
            raise ProviderError(f"{self.short_label} 未配置 command_template")
        try:
            raw_tokens = shlex.split(template)
        except ValueError as exc:
            raise ProviderError(f"命令模板格式错误: {exc}") from exc
        if not raw_tokens:
            raise ProviderError(f"{self.short_label} 命令模板为空")

        replaced = False
        args: list[str] = []
        for token in raw_tokens:
            if "{url}" in token or "{query}" in token:
                args.append(token.replace("{url}", query).replace("{query}", query))
                replaced = True
            else:
                args.append(token)
        if not replaced:
            args.append(query)

        try:
            if self._command_runner is not None:
                stdout = self._command_runner(args)
            else:
                proc = subprocess.run(
                    args,
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                stdout = proc.stdout
        except Exception as exc:
            raise ProviderError(f"执行解析命令失败: {exc}") from exc

        output = str(stdout or "").strip()
        if not output:
            raise ProviderError("解析命令未返回任何输出")

        if output.startswith("{"):
            try:
                payload = json.loads(output)
                return self._parse_structured_payload(payload, origin_query=query, category=category)
            except json.JSONDecodeError:
                pass

        lines = [line.strip() for line in output.splitlines() if line.strip()]
        if lines and lines[0].startswith("{"):
            parsed_items: list[LessonGroupItem] = []
            for idx, line in enumerate(lines, start=1):
                try:
                    row = json.loads(line)
                    parsed_items.extend(
                        self._parse_structured_payload(row, origin_query=query, category=category)
                    )
                except Exception:
                    continue
            if parsed_items:
                return parsed_items

        media_url = lines[-1]
        title = lines[0] if len(lines) > 1 and not lines[0].startswith(("http://", "https://", "/")) else ""
        return [
            self._build_lesson_group(
                origin_query=query,
                category=category,
                title=title,
                video_url=media_url,
            )
        ]

    # ---- Media Stream Resolution ----

    def resolve_media(
        self,
        lesson: LessonGroupItem | dict[str, Any],
        *,
        mode: str = "",
    ) -> LessonMediaManifest:
        effective_mode = mode if mode in IMPORT_MODES else self.default_import_mode
        data = lesson.to_dict() if hasattr(lesson, "to_dict") else dict(lesson)
        videos = data.get("videos") if isinstance(data.get("videos"), list) else []
        first_vid = videos[0] if videos and isinstance(videos[0], dict) else {}

        video_url = str(
            data.get("video_url")
            or data.get("url")
            or first_vid.get("video_url")
            or first_vid.get("url")
            or ""
        ).strip()
        audio_url = str(
            data.get("audio_url")
            or first_vid.get("audio_url")
            or ""
        ).strip()
        origin_url = str(
            data.get("origin_url")
            or first_vid.get("origin_url")
            or video_url
            or ""
        ).strip()

        if not video_url and not audio_url and origin_url:
            resolved = self.resolve_query(origin_url, category=str(data.get("course_name") or ""))
            if resolved:
                data = resolved[0].to_dict()
                videos = data.get("videos") or []
                first_vid = videos[0] if videos else {}
                video_url = str(data.get("video_url") or first_vid.get("url") or "").strip()
                audio_url = str(data.get("audio_url") or first_vid.get("audio_url") or "").strip()

        if not video_url and not audio_url:
            raise ProviderError(f"{self.short_label} 课次缺少可用的媒体流地址")

        duration = float(data.get("duration") or first_vid.get("Duration") or 0.0)
        title = str(data.get("title") or first_vid.get("Title") or self.short_label).strip()
        lesson_id = str(data.get("id") or f"{self.provider_id}_lesson").strip()
        video_id = str(
            data.get("video_id")
            or first_vid.get("video_id")
            or first_vid.get("NewID")
            or lesson_id
        ).strip()
        segment_id = str(
            data.get("segment_id")
            or first_vid.get("segment_id")
            or first_vid.get("Id")
            or "1"
        ).strip()
        page = int(data.get("page") or first_vid.get("page") or 1)

        lesson_headers = data.get("headers") if isinstance(data.get("headers"), dict) else (
            first_vid.get("headers") if isinstance(first_vid.get("headers"), dict) else None
        )
        stream_headers = self.build_headers(include_cookie=True, extra_headers=lesson_headers)
        subtitles = self._normalize_subtitles(data.get("subtitles"))

        spec_extra = {
            "video_id": video_id,
            "segment_id": segment_id,
            "page": page,
            "NewID": f"{video_id}_p{page}",
            "Id": segment_id,
            "Title": title,
            "Duration": duration,
            "origin_url": origin_url or video_url,
            "provider_id": self.provider_id,
        }

        need_audio = effective_mode not in ("video_direct_no_asr", "slides_only")
        video_segments: list[MediaTrackSpec | dict[str, Any]] = []
        audio_segments: list[MediaTrackSpec | dict[str, Any]] = []

        if video_url:
            video_segments.append(
                MediaTrackSpec(
                    url=video_url,
                    video_id=video_id,
                    segment_id=segment_id,
                    duration=duration,
                    title=title,
                    headers=dict(stream_headers),
                    kind="vga",
                    extra=dict(spec_extra),
                )
            )

        if need_audio:
            effective_audio_url = audio_url or video_url
            if effective_audio_url:
                audio_segments.append(
                    MediaTrackSpec(
                        url=effective_audio_url,
                        video_id=video_id,
                        segment_id=segment_id,
                        duration=duration,
                        title=title,
                        headers=dict(stream_headers),
                        kind="audio",
                        extra=dict(spec_extra),
                    )
                )

        return LessonMediaManifest(
            provider_id=self.provider_id,
            lesson_id=lesson_id,
            title=title,
            audio_segments=audio_segments,
            video_segments=video_segments,
            subtitles=subtitles,
            default_import_mode=self.default_import_mode,
            source_meta={
                "provider_id": self.provider_id,
                "video_id": video_id,
                "segment_id": segment_id,
                "page": page,
                "origin_url": origin_url or video_url,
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
        candidates: list[dict[str, Any]] = []
        if isinstance(selected_segment, dict):
            candidates.append(selected_segment)
        if isinstance(record_sources, dict):
            candidates.append(record_sources)
        elif isinstance(record_sources, list):
            candidates.extend(s for s in record_sources if isinstance(s, dict))

        target_url = ""
        video_id = ""
        segment_id = "1"
        source_title = ""

        for item in candidates:
            if not target_url:
                target_url = str(
                    item.get("origin_url")
                    or item.get("webpage_url")
                    or item.get("url")
                    or item.get("video_url")
                    or ""
                ).strip()
            if not video_id:
                video_id = str(item.get("video_id") or item.get("NewID") or "").strip()
            if segment_id == "1" and item.get("segment_id"):
                segment_id = str(item["segment_id"])
            if not source_title:
                source_title = str(
                    item.get("source_title")
                    or item.get("title")
                    or item.get("Title")
                    or ""
                ).strip()

        if not target_url:
            return None

        sec_float = round(max(0.0, float(relative_sec or 0.0)), 3)
        sec_int = max(0, int(sec_float))
        jump_url = target_url
        if target_url.startswith(("http://", "https://")) and sec_int > 0:
            parsed = urlparse(target_url)
            qs = parse_qs(parsed.query, keep_blank_values=True)
            qs["t"] = [str(sec_int)]
            jump_url = urlunparse(parsed._replace(query=urlencode(qs, doseq=True)))

        return {
            "video_id": video_id or self.provider_id,
            "segment_id": segment_id,
            "seconds": sec_float,
            "source_title": source_title or self.short_label,
            "provider_id": self.provider_id,
            "label": self.short_label,
            "url": jump_url,
        }

    def public_info(self) -> dict[str, Any]:
        info = super().public_info()
        info["custom"] = True
        info["resolver_type"] = self.resolver_type
        info["custom_spec"] = self.public_spec()
        return info
