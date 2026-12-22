"""NJUPT (Nanjing University of Posts and Telecommunications) SmartClass provider plugin.

Self-contained university course platform plugin implementing `CourseProvider`.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import ssl
import sys
import threading
import time
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit, urlunsplit

import certifi
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
import httpx

from ...paths import PRIVATE_ROOT
from ..base import (
    AuthIdentity,
    AuthStatus,
    CourseCatalogItem,
    CourseProvider,
    LessonGroupItem,
    LessonMediaManifest,
    MediaTrackSpec,
    ProviderError,
    ProviderLoginRequired,
    ProviderVerificationRequired,
    private_json,
)

PORTAL = "https://njupt.smartclass.cn"
CAS = "https://i.njupt.edu.cn"
SERVICE = PORTAL + "/SystemSpace/Redirect.aspx"
STATE_DIR = PRIVATE_ROOT / "smartclass"
CHECK_KEY = "1629428467008"
# Public transport cipher shipped by SmartClass's hber.js; not an account secret.
SMARTCLASS_KEY = b"80bdbdbaf7494add99198960d715d41b"
SMARTCLASS_IV = b"bdbaf7494add9919"
_INTERMEDIATE_CERTS_DIR = Path(__file__).with_name("certs")


@lru_cache(maxsize=1)
def smartclass_ssl_context() -> ssl.SSLContext:
    """Standard certifi verification plus bundled public intermediate CAs omitted by VOD nodes."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    if _INTERMEDIATE_CERTS_DIR.is_dir():
        for pem_file in sorted(_INTERMEDIATE_CERTS_DIR.glob("*.pem")):
            ctx.load_verify_locations(cafile=str(pem_file))
    return ctx


def _runtime_mod():
    return sys.modules.get("sonalore_app.smartclass") or sys.modules[__name__]


class _SmartClassErrorMeta(type):
    """Treat MediaStreamError as a SmartClassError for backwards-compatible callers/tests."""

    def __subclasscheck__(cls, subclass: type) -> bool:
        if super().__subclasscheck__(subclass):
            return True
        if cls is SmartClassError and isinstance(subclass, type):
            return any(c.__name__ == "MediaStreamError" for c in getattr(subclass, "__mro__", ()))
        return False

    def __instancecheck__(cls, instance: object) -> bool:
        if super().__instancecheck__(instance):
            return True
        if cls is SmartClassError:
            return any(c.__name__ == "MediaStreamError" for c in type(instance).__mro__)
        return False


class SmartClassError(ProviderError, metaclass=_SmartClassErrorMeta):
    pass


class LoginRequired(SmartClassError, ProviderLoginRequired):
    pass


class VerificationRequired(SmartClassError, ProviderVerificationRequired):
    pass


def connection_error(exc: httpx.HTTPError, stage: str) -> str:
    """Describe the failed stage without exposing query strings or credentials."""
    host = exc.request.url.host if getattr(exc, "request", None) else "学校服务器"
    if isinstance(exc, httpx.TimeoutException):
        reason = "连接超时" if isinstance(exc, httpx.ConnectTimeout) else "响应超时"
    elif isinstance(exc, httpx.ConnectError):
        reason = (
            "域名解析失败"
            if any(t in str(exc).lower() for t in ("nodename", "name resolution", "getaddrinfo"))
            else "连接未建立"
        )
    else:
        reason = "连接在传输中断开"
    return f"{stage}失败：{host} {reason}。切换网络后可点“使用已保存账号登录”重连。"


def current_term(now: datetime | None = None) -> str:
    now = now or datetime.now()
    year = now.year if now.month >= 8 else now.year - 1
    return f"{year}-{year + 1}-{'1' if now.month >= 8 or now.month == 1 else '2'}"


def course_key(course: dict) -> str:
    if course.get("replay_catalog"):
        return "replays:" + hashlib.sha256(
            json.dumps(
                [course["CourseName"], course.get("TeacherName") or "", course["term"]],
                ensure_ascii=False,
            ).encode()
        ).hexdigest()[:20]
    return ":".join(str(course.get(k, "")) for k in ("CourseID", "ClassID", "TeacherID"))


def term_dates(term: str) -> tuple[str, str]:
    year, _, semester = term.split("-")
    return (
        (f"{year}-08-01", f"{int(year) + 1}-01-31")
        if semester == "1"
        else (f"{int(year) + 1}-02-01", f"{int(year) + 1}-07-31")
    )


def parse_date(value: str) -> datetime:
    return datetime.fromisoformat(str(value).replace("/", "-"))


def lesson_groups(videos: list[dict], course: dict) -> list[dict]:
    """Pair consecutive periods without merging different days, teachers or titles."""
    unique = {v["NewID"]: v for v in videos if v.get("NewID")}
    rows = sorted(unique.values(), key=lambda v: (v["StartTime"], v.get("NodeName", "")))
    groups = []
    for row in rows:
        title = str(row.get("Title") or "")
        teacher = str(row.get("Teachers") or course.get("TeacherName") or "")
        name = title.split(teacher, 1)[0].strip() if teacher and teacher in title else course["CourseName"]
        start = parse_date(row["StartTime"])
        stop = parse_date(row.get("EndTime") or row.get("StopTime"))
        previous = groups[-1] if groups else None
        joins = False
        if previous and len(previous["videos"]) == 1:
            last = previous["videos"][-1]
            gap = (start - parse_date(last.get("EndTime") or last.get("StopTime"))).total_seconds()
            node1, node2 = str(last.get("NodeName", "")), str(row.get("NodeName", ""))
            adjacent = not (node1.isdigit() and node2.isdigit()) or int(node2) == int(node1) + 1
            joins = (
                previous["course_name"] == name
                and previous["teacher"] == teacher
                and last.get("ClassRoomName") == row.get("ClassRoomName")
                and previous["date"] == start.date().isoformat()
                and 0 <= gap <= 10 * 60
                and adjacent
            )
        if joins:
            previous["videos"].append(row)
            previous["stop"] = stop.isoformat(sep=" ")
        else:
            groups.append(
                {
                    "course_key": course_key(course),
                    "course_name": name,
                    "teacher": teacher,
                    "date": start.date().isoformat(),
                    "start": start.isoformat(sep=" "),
                    "stop": stop.isoformat(sep=" "),
                    "videos": [row],
                }
            )
    for group in groups:
        ids = [v["NewID"] for v in group["videos"]]
        group["id"] = hashlib.sha256("|".join(ids).encode()).hexdigest()[:20]
        group["periods"] = [str(v.get("NodeName") or "") for v in group["videos"]]
        group["duration"] = sum(float(v.get("Duration") or 0) for v in group["videos"])
        group["title"] = f"{group['course_name']} · {group['date']} {group['start'][11:16]}–{group['stop'][11:16]}"
    return sorted(groups, key=lambda g: g["start"], reverse=True)


def media_url(url: str) -> str:
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or not re.fullmatch(r"njuptvod\d+\.smartclass\.cn", p.hostname or "")
        or p.port not in (None, 443, 8010)
        or p.username
        or p.password
    ):
        raise SmartClassError("回放媒体服务器不在南邮已适配的范围内")
    return url


def vga_track(index: dict) -> dict:
    return next(
        (
            track
            for key, track in index.items()
            if "vga" in key.lower() and isinstance(track, dict) and track.get("Src")
        ),
        {},
    )


def parse_index(text: str) -> dict:
    # Index.json is a JS assignment containing JSON. Parse data; never execute JS.
    raw = re.sub(r"^\s*(?:var|let|const)\s+\w+\s*=\s*", "", text.lstrip("\ufeff"))
    value = json.loads(raw.strip().rstrip(";"))
    if not isinstance(value, dict):
        raise SmartClassError("回放索引格式无效")
    if value.get("FictitiousCutVideos"):
        raise SmartClassError("此回放包含虚拟剪辑，暂不支持自动提取")
    return value


def encrypt_cas(value: str) -> str:
    """Matches the university's published AES-CBC login form implementation."""
    key = ("iam" + CHECK_KEY).encode()
    padder = padding.PKCS7(128).padder()
    raw = padder.update(value.encode("utf-8")) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    return (enc.update(raw) + enc.finalize()).hex()


def decrypt_platform(value: str) -> str:
    decoder = Cipher(algorithms.AES(SMARTCLASS_KEY), modes.CBC(SMARTCLASS_IV)).decryptor()
    raw = decoder.update(bytes.fromhex(value)) + decoder.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(raw) + unpadder.finalize()).decode("utf-8")


class SavedAccounts:
    """The legacy single-account file is upgraded on the next successful save."""

    def __init__(self, directory):
        self.path = Path(directory) / "credentials.json"
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            data = {}
        self.accounts = data.get("accounts", {})
        self.preferred = data.get("preferred", "")
        if data.get("username") and data.get("password"):
            self.preferred = data["username"]
            self.accounts = {self.preferred: {"password": data["password"], "name": ""}}

    def credentials(self, username=None):
        username = self.preferred if username is None else username
        account = self.accounts.get(username)
        return (username, account["password"]) if account else None

    def public(self):
        return [
            {"username": username, "name": entry.get("name", "")}
            for username, entry in self.accounts.items()
        ]

    def remember(self, username, password, name):
        self.accounts[username] = {"password": password, "name": name}
        self.preferred = username
        private_json(self.path, {"accounts": self.accounts, "preferred": username})

    def forget(self, username):
        del self.accounts[username]
        if username == self.preferred:
            self.preferred = ""
        private_json(self.path, {"accounts": self.accounts, "preferred": self.preferred})


def portal_identity(source: str) -> dict:
    match = re.search(r"var\s+userInfo\s*=\s*(\[.*?\])\s*;", source, re.S)
    if match:
        try:
            users = json.loads(match.group(1))
            if users and users[0].get("UserID"):
                return users[0]
        except (ValueError, IndexError, TypeError):
            pass
    raise LoginRequired("课程平台尚未建立有效登录会话")


class SmartClassClient:
    def __init__(self, state_dir: Path = STATE_DIR, transport=None):
        self.state_dir = Path(state_dir)
        self.transport = transport
        self.last_stage = "连接学校"
        self._new_http()
        self.username = None
        self.user = {}
        self.platform_token = ""
        self.csrf_key = ""
        self.time_offset = 0
        self._operation = threading.local()

    @contextmanager
    def operation(self, cancelled, deadline):
        self._operation.cancelled = cancelled
        self._operation.deadline = deadline
        try:
            yield
        finally:
            self._operation.__dict__.clear()

    def check_operation(self):
        cancelled = getattr(self._operation, "cancelled", None)
        if cancelled is not None and cancelled.is_set():
            raise SmartClassError("已取消登录或课程刷新")
        remaining = getattr(self._operation, "deadline", float("inf")) - _runtime_mod().time.monotonic()
        if remaining <= 0:
            raise SmartClassError("学校响应超时，请稍后重试")
        return remaining

    def _new_http(self):
        cookies = self.http.cookies if hasattr(self, "http") else None
        if hasattr(self, "http"):
            self.http.close()
        self.http = httpx.Client(
            timeout=httpx.Timeout(90, connect=15),
            transport=self.transport,
            headers={"User-Agent": "Mozilla/5.0 SonaLore-CourseSync/1.0"},
            cookies=cookies,
            trust_env=False,
        )

    def close(self):
        self.http.close()

    def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Follow only the university/platform CAS chain; never downgrade TLS."""
        mod = _runtime_mod()
        for _ in range(12):
            parts = urlsplit(url)
            if parts.hostname not in {"i.njupt.edu.cn", "njupt.smartclass.cn"} or parts.port not in (None, 443, 80):
                raise SmartClassError("认证跳转到了未配置的域名，已停止")
            url = urlunsplit(("https", parts.hostname, parts.path, parts.query, ""))
            for attempt in range(3 if method.upper() == "GET" else 1):
                remaining = self.check_operation()
                try:
                    if remaining != float("inf"):
                        kwargs["timeout"] = min(15, remaining)
                    response = self.http.request(method, url, **kwargs)
                    self.check_operation()
                    if method.upper() == "GET" and response.status_code in {429, 502, 503, 504} and attempt < 2:
                        response.close()
                        mod.time.sleep(0.5 * (attempt + 1))
                        continue
                    break
                except httpx.HTTPError:
                    if method.upper() != "GET" or attempt == 2:
                        raise
                    self._new_http()
                    mod.time.sleep(0.5 * (attempt + 1))
            kwargs.pop("params", None)
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise SmartClassError("认证响应缺少跳转地址")
                url = urljoin(str(response.url), location)
                if response.status_code == 303 or (response.status_code in (301, 302) and method.upper() == "POST"):
                    method = "GET"
                    kwargs = {}
                elif urlsplit(url).hostname != response.url.host and method.upper() != "GET":
                    raise SmartClassError("认证请求禁止把登录表单转发到其他域名")
                continue
            if response.is_error:
                raise SmartClassError(f"平台请求失败（HTTP {response.status_code}）")
            return response
        raise SmartClassError("认证跳转次数过多")

    def cas_json(self, path: str) -> dict:
        value = self.request("GET", CAS + path).json()
        if not value.get("success") or not isinstance(value.get("result"), dict):
            raise SmartClassError("无法读取学校登录配置")
        return value["result"]

    def csrf_token(self) -> str:
        if not self.csrf_key:
            value = self.request("GET", PORTAL + "/config.json").json()
            config = json.loads(decrypt_platform(value["domainConfig"]))
            self.csrf_key = config["csrkKey"]
        return "".join(self.csrf_key[int(c)] for c in str(int(_runtime_mod().time.time() * 1000 + self.time_offset)))

    def api(self, path: str, params: dict | None = None, method: str = "GET"):
        headers = {"X-Requested-With": "XMLHttpRequest", "Referer": PORTAL + "/UserSpace/CourseCenter.aspx"}
        if self.platform_token:
            headers["platform_token"] = self.platform_token
        query = {"csrkToken": self.csrf_token()}
        kwargs = {"headers": headers}
        if method == "GET":
            query.update(params or {})
        else:
            kwargs["data"] = params or {}
        response = self.request(method, PORTAL + path, params=query, **kwargs)
        try:
            value = response.json()
        except ValueError:
            raise LoginRequired("课程接口没有返回有效数据，登录可能已过期")
        if isinstance(value, dict) and "Success" in value:
            if not value["Success"]:
                raise SmartClassError("课程接口拒绝请求，请重新连接账号后重试")
            value = value.get("Value")
        return value

    def prepare_api(self):
        self.csrf_key = ""
        self.time_offset = 0
        now = self.api("/Home/GettimeDif")
        self.time_offset = int(now) - _runtime_mod().time.time() * 1000

    def ensure_login(self) -> dict:
        """Check the actual portal session and restore saved credentials once."""
        self.last_stage = "检查学校登录状态"
        try:
            self.user = portal_identity(self.request("GET", PORTAL + "/UserSpace/CourseCenter.aspx").text)
        except LoginRequired:
            self.user = {}
            saved = SavedAccounts(self.state_dir).credentials(self.username)
            if not saved:
                raise LoginRequired("请先配置并保存本机南邮账号") from None
            return self.login(*saved)
        return {"name": self.user.get("Name", ""), "school_id": self.user.get("SchoolID")}

    def my_videos(self, term: str, course: dict | None = None) -> list[dict]:
        """Use the portal's '与我相关' feed, including teacherless replays."""
        start, stop = term_dates(term)
        rows, seen = [], set()
        for page in range(1, 1001):
            data = self.api(
                "/WebApi/V1/video/GetMyVideoList",
                {
                    "PageSize": 50,
                    "PageNumber": page,
                    "StartDate": start,
                    "EndDate": stop,
                    "Sort": "StartTime",
                    "Order": 1,
                    "IncludePublic": "false",
                    "TitleKey": course["CourseName"] if course else "",
                },
            )
            if not isinstance(data, dict) or not isinstance(data.get("Data"), list):
                raise SmartClassError("个人回放列表格式变化，无法继续同步")
            fresh = 0
            for row in data["Data"]:
                if not row.get("NewID") or row["NewID"] in seen:
                    continue
                seen.add(row["NewID"])
                fresh += 1
                if start <= str(row.get("StartTime") or "")[:10] <= stop:
                    if not course or (
                        row.get("CourseName") == course["CourseName"]
                        and (row.get("Teachers") or "") == (course.get("TeacherName") or "")
                    ):
                        rows.append(row)
            if data["Data"] and not fresh:
                raise SmartClassError("个人回放分页重复，已停止以免漏读")
            if not data["Data"] or page * 50 >= int(data.get("TotalCount", page * 50)):
                return rows
        raise SmartClassError("个人回放分页超出预期")

    def courses(self, term: str | None = None) -> list[dict]:
        self.last_stage = "获取本学期课程"
        if not self.user:
            self.user = portal_identity(self.request("GET", PORTAL + "/UserSpace/CourseCenter.aspx").text)
        self.prepare_api()
        if self.user.get("UserType") != 2:
            raise SmartClassError("当前课程同步适配学生账号")
        term = term or current_term()
        start_date, stop_date = term_dates(term)
        courses, seen = [], set()
        for page in range(1, 1001):
            data = self.api(
                "/WebApi/V1/video/GetCourseLists",
                {
                    "schoolId": self.user["SchoolID"],
                    "StudentID": self.user["ID"],
                    "type": 0,
                    "pageNumber": page,
                    "pageSize": 12,
                    "IsDeleted": "false",
                    "IsPublish": "true",
                    "sort": "StartTime",
                    "order": "",
                    "startDate": start_date,
                    "stopDate": stop_date,
                    "CourseID": "",
                    "TeacherID": "",
                    "TeacherUserID": "",
                    "organizationID": "",
                    "titleKey": "",
                    "attribute": "",
                    "Source": "",
                    "IsProcessSuccess": "",
                    "IsProcessing": "",
                    "IsNeedLive": "",
                    "CollectorID": "",
                    "ViewerID": "",
                    "IsPublic": "",
                    "ClassroomID": "",
                    "NodeID": "",
                    "GradeID": "",
                    "subjectID": "",
                    "ActivityID": "",
                    "TagID": "",
                },
            )
            if not isinstance(data, dict) or not isinstance(data.get("Data"), list):
                raise SmartClassError("课程列表格式变化，无法继续同步")
            rows = data["Data"]
            fresh = 0
            for row in rows:
                key = (row.get("CourseID"), row.get("ClassID"), row.get("TeacherID"))
                if key not in seen:
                    seen.add(key)
                    fresh += 1
                    courses.append(row)
            if rows and not fresh:
                raise SmartClassError("课程分页重复，已停止以免漏读")
            if not rows or page * 12 >= int(data.get("TotalCount", len(courses))):
                discovered = {}
                for video in self.my_videos(term):
                    name, teacher = video.get("CourseName"), video.get("Teachers") or ""
                    if not name:
                        continue
                    matches = [
                        c
                        for c in courses
                        if c.get("CourseName") == name and (c.get("TeacherName") or "") == teacher
                    ]
                    if matches:
                        continue
                    supplemental = discovered.setdefault(
                        (name, teacher),
                        {
                            "CourseName": name,
                            "TeacherName": teacher,
                            "VideoTotal": 0,
                            "replay_catalog": True,
                            "term": term,
                        },
                    )
                    supplemental["VideoTotal"] += 1
                courses.extend(discovered.values())
                return courses
        raise SmartClassError("课程分页超出预期，已停止")

    def videos(self, course: dict) -> list[dict]:
        self.last_stage = "获取课次回放"
        if course.get("replay_catalog"):
            self.prepare_api()
            return self.my_videos(course["term"], course)
        rows, seen = [], set()
        for page in range(1, 1001):
            data = self.api(
                "/WebApi/V1/video/GetCourseVideos",
                {
                    "courseid": course["CourseID"],
                    "teacherID": course["TeacherID"],
                    "classID": course["ClassID"],
                    "pageSize": 50,
                    "pageNumber": page,
                    "Type": 0,
                    "order": 0,
                },
            )
            if not isinstance(data, dict) or not isinstance(data.get("Data"), list):
                raise SmartClassError("回放列表格式变化")
            fresh = 0
            for row in data["Data"]:
                if row.get("NewID") and row["NewID"] not in seen:
                    seen.add(row["NewID"])
                    rows.append(row)
                    fresh += 1
            if not data["Data"] or len(seen) >= int(data.get("TotalCount", len(rows))):
                return rows
            if not fresh:
                raise SmartClassError("回放分页重复，已停止以免漏读")
        raise SmartClassError("回放分页超出预期")

    def audio_sources(self, group: dict) -> list[dict]:
        return self.media_sources(group)

    def vga_sources(self, group: dict) -> list[dict]:
        return self.media_sources(group, screen=True)

    def media_sources(self, group: dict, *, screen=False) -> list[dict]:
        mod = _runtime_mod()
        sources = []
        for video in group["videos"]:
            info = self.api(
                "/Video/GetVideoInfoDtoByID",
                {"NewId": video["NewID"], "isGetLink": "true", "isloadstudent": "false"},
            )
            segments = info.get("VideoSegmentInfo") or []
            if not segments:
                raise SmartClassError("这节回放尚未生成可用视频")
            for segment in sorted(segments, key=lambda s: s.get("Index", 0)):
                if segment.get("IsProcessing") or not segment.get("IsProcessSuccess"):
                    raise SmartClassError("平台仍在处理这节视频，请稍后刷新")
                index_url = media_url(segment["IndexJsonFileUri"])
                response = mod.httpx.get(
                    index_url,
                    timeout=30,
                    follow_redirects=False,
                    headers={"Referer": PORTAL + "/"},
                    trust_env=False,
                    verify=smartclass_ssl_context(),
                )
                if response.status_code != 200:
                    raise SmartClassError("无法读取回放索引，请刷新登录状态后重试")
                index = parse_index(response.text)
                track = vga_track(index) if screen else index.get("Video1") or {}
                if screen and not track:
                    return []
                if not track.get("Src") or (not screen and not track.get("Width")):
                    raise SmartClassError("这节回放未提供可访问的 video1")
                if str(index.get("File", "mp4")).lower() != "mp4":
                    raise SmartClassError("当前只适配平台 MP4 回放")
                source_url = media_url(urljoin(index_url, track["Src"].replace("\\", "/")))
                sources.append(
                    {
                        "url": source_url,
                        "video_id": video["NewID"],
                        "segment_id": segment["ID"],
                        "duration": float(segment["Duration"]),
                        "title": video["Title"],
                        "start": video["StartTime"],
                        "end": video.get("EndTime") or video.get("StopTime"),
                    }
                )
        return sources

    def browser_replay_target(self, video_id: str) -> dict:
        """Resolve the first playable segment without downloading audio or creating a recording."""
        if not re.fullmatch(r"[0-9a-fA-F]{32}", video_id):
            raise SmartClassError("回放编号无效")
        info = self.api(
            "/Video/GetVideoInfoDtoByID",
            {"NewId": video_id, "isGetLink": "true", "isloadstudent": "false"},
        )
        segments = info.get("VideoSegmentInfo") or []
        if not segments:
            raise SmartClassError("这节回放尚未生成可用视频")
        segment = min(segments, key=lambda item: item.get("Index", 0))
        if segment.get("IsProcessing") or not segment.get("IsProcessSuccess"):
            raise SmartClassError("平台仍在处理这节视频，请稍后刷新")
        ident = str(segment.get("ID") or "")
        if not re.fullmatch(r"[1-9][0-9]*", ident):
            raise SmartClassError("学校返回的视频片段编号无效")
        return {
            "video_id": video_id,
            "segment_id": ident,
            "seconds": 0,
            "source_title": str(info.get("Title") or "课堂回放"),
            "url": PORTAL + "/PlayPages/Video.aspx?" + urlencode({"NewID": video_id, "SegementID": ident}),
        }

    def browser_login_ticket(self) -> str:
        """Acquire a fresh CAS service ticket for consumption by the browser."""
        url = CAS + "/cas/login?service=" + quote(SERVICE, safe="")
        used_session = False
        for _ in range(12):
            parsed = urlsplit(url)
            if (
                parsed.hostname not in {"i.njupt.edu.cn", "njupt.smartclass.cn"}
                or parsed.username
                or parsed.password
                or parsed.port not in (None, 80, 443)
            ):
                raise SmartClassError("浏览器认证跳转地址无效")
            url = urlunsplit(("https", parsed.hostname, parsed.path, parsed.query, ""))
            if parsed.hostname == "njupt.smartclass.cn":
                if parsed.path == "/SystemSpace/Redirect.aspx" and parse_qs(parsed.query).get("ticket"):
                    return url
                raise SmartClassError("浏览器认证未返回服务票据")
            response = self.http.get(url)
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                url = urljoin(str(response.url), response.headers["location"])
                continue
            session = parse_qs(response.url.query.decode()).get("service", [""])[0]
            if not used_session and session:
                used_session = True
                url = CAS + "/ssoLogin/index?" + urlencode({"sessionId": session})
                continue
            raise LoginRequired("学校登录会话已失效，请重新登录南邮账号")
        raise SmartClassError("浏览器认证跳转次数过多")

    def login(self, username: str, password: str) -> dict:
        identity = self._authenticate(username, password)
        self.username = username
        private_json(self.state_dir / "identity.json", self.user)
        return identity

    def verify_account(self, username, password):
        """Validate a switch separately so a failed/cancelled login leaves the live session intact."""
        candidate = SmartClassClient(self.state_dir, self.transport)
        candidate._operation = self._operation
        try:
            identity = candidate._authenticate(username, password)
            return identity, candidate.user, httpx.Cookies(candidate.http.cookies)
        finally:
            self.last_stage = candidate.last_stage
            candidate.close()

    def use_account(self, username, user, cookies):
        self.username = username
        self.user = user
        self.http.cookies = cookies
        self.platform_token = self.csrf_key = ""
        self.time_offset = 0

    def _authenticate(self, username, password):
        self._new_http()
        self.last_stage = "打开统一认证"
        self.user = {}
        self.platform_token = ""
        self.csrf_key = ""
        self.http.cookies.clear()
        entry = self.request("GET", CAS + "/cas/login", params={"service": SERVICE})
        service = parse_qs(entry.url.query.decode()).get("service", [""])[0]
        if not service:
            raise SmartClassError("学校没有返回 CAS 登录会话标识")
        rule = self.cas_json("/loginrule/tLoginRule/getActiveRule")
        if rule.get("passwordLoginFlag") != 1:
            raise VerificationRequired("学校当前未开放密码登录")
        if rule.get("verificationCodeFlag") == 1 and rule.get("codeFailCount") == 0:
            raise VerificationRequired("学校当前要求验证码，需在统一认证页面完成验证")
        allocation = self.cas_json("/AppLoginAllocation/queryLoginAllocationByService?service=" + service)
        payload = {
            "checkKey": CHECK_KEY,
            "username": encrypt_cas(username),
            "password": encrypt_cas(password),
            "captchaVerification": None,
            "appId": allocation.get("loginAppId") or allocation.get("appId"),
            "mode": "none",
        }
        self.last_stage = "提交统一认证登录"
        response = self.request("POST", CAS + "/ssoLogin/login", json=payload).json()
        if response.get("code") != 200:
            if response.get("code") in (511, 512):
                raise VerificationRequired("学校要求修改密码或绑定手机号，请先在统一认证页面处理")
            if (
                response.get("result", {})
                and isinstance(response.get("result"), dict)
                and response["result"].get("codeType")
            ):
                raise VerificationRequired("学校要求验证码，本次自动登录已停止")
            raise LoginRequired("统一认证登录未成功，请检查账号密码；程序不会循环尝试错误密码")
        result = response.get("result") or {}
        token = result.get("token")
        if not token:
            raise SmartClassError("统一认证响应缺少登录令牌")
        self.http.cookies.set("tgc", token, domain="i.njupt.edu.cn", path="/")
        self.last_stage = "建立课程平台会话"
        self.request("GET", CAS + "/ssoLogin/index", params={"sessionId": service})
        page = self.request("GET", PORTAL + "/UserSpace/CourseCenter.aspx")
        self.user = portal_identity(page.text)
        return {"name": self.user.get("Name", ""), "school_id": self.user.get("SchoolID")}


class NJUPTSmartClassProvider(CourseProvider):
    """Pluggable `CourseProvider` adapter for NJUPT SmartClass (`njupt.smartclass.cn`)."""

    DEFAULT_MANIFEST = json.loads(
        (Path(__file__).with_name("manifest.json")).read_text(encoding="utf-8")
    )

    def __init__(
        self,
        manifest: dict[str, Any] | None = None,
        state_dir: Path | None = None,
        *,
        client: SmartClassClient | None = None,
        platform_lock: asyncio.Lock | None = None,
        course_cache: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(manifest=manifest, state_dir=state_dir or STATE_DIR)
        self.client = client or SmartClassClient(self.state_dir)
        self.platform_lock = platform_lock or asyncio.Lock()
        self._course_cache = dict(course_cache or {})

    def get_auth_status(self) -> AuthStatus:
        accounts = SavedAccounts(self.state_dir)
        authenticated = bool(self.client.user and self.client.user.get("UserID"))
        identity = (
            {"name": self.client.user.get("Name", ""), "school_id": self.client.user.get("SchoolID")}
            if authenticated
            else None
        )
        return AuthStatus(
            authenticated=authenticated,
            state="connected" if authenticated else "idle",
            message="已连接南邮智课平台" if authenticated else "",
            identity=identity,
            credentials_saved=bool(accounts.accounts),
            saved_accounts=accounts.public(),
            preferred_account=accounts.preferred,
            active_account=self.client.username,
        )

    def authenticate(self, credentials: dict[str, Any], *, save: bool = True) -> AuthIdentity:
        username = str(credentials.get("username") or "").strip()
        password = str(credentials.get("password") or "")
        if not username or not password:
            raise SmartClassError("请输入学号/工号和统一认证密码")
        identity = self.client.login(username, password)
        if save:
            SavedAccounts(self.state_dir).remember(username, password, identity.get("name", ""))
        return AuthIdentity(
            username=username,
            name=str(identity.get("name") or ""),
            school_id=identity.get("school_id"),
        )

    def ensure_session(self) -> AuthIdentity:
        info = self.client.ensure_login()
        return AuthIdentity(
            username=str(self.client.username or ""),
            name=str(info.get("name") or ""),
            school_id=info.get("school_id"),
        )

    def forget_account(self, username: str = "") -> bool:
        accounts = SavedAccounts(self.state_dir)
        target = username or accounts.preferred
        if not target or target not in accounts.accounts:
            return False
        accounts.forget(target)
        return True

    def list_courses(self, term: str | None = None) -> list[CourseCatalogItem]:
        rows = self.client.courses(term=term) if term else self.client.courses()
        self._course_cache.clear()
        items: list[CourseCatalogItem] = []
        for row in rows:
            key = course_key(row)
            row["key"] = key
            self._course_cache[key] = row
            items.append(
                CourseCatalogItem(
                    key=key,
                    course_name=str(row.get("CourseName") or ""),
                    teacher=str(row.get("TeacherName") or ""),
                    term=str(row.get("term") or term or current_term()),
                    video_total=int(row.get("VideoTotal") or 0),
                    extra=dict(row),
                )
            )
        return items

    def list_lessons(self, course_key_val: str) -> list[LessonGroupItem]:
        course = self._course_cache.get(course_key_val)
        if not course:
            for item in self.list_courses():
                if item.key == course_key_val:
                    course = item.extra
                    break
        if not course:
            raise SmartClassError("找不到所选课程，请先刷新本学期课程")
        vids = self.client.videos(course)
        groups = lesson_groups(vids, course)
        return [
            LessonGroupItem(
                id=g["id"],
                course_key=g["course_key"],
                course_name=g["course_name"],
                title=g["title"],
                teacher=g.get("teacher", ""),
                date=g.get("date", ""),
                start=g.get("start", ""),
                stop=g.get("stop", ""),
                periods=list(g.get("periods") or []),
                duration=float(g.get("duration") or 0.0),
                videos=list(g.get("videos") or []),
                provider_id="njupt_smartclass",
            )
            for g in groups
        ]

    def resolve_media(
        self,
        lesson: LessonGroupItem | dict[str, Any],
        *,
        mode: str = "",
    ) -> LessonMediaManifest:
        group = lesson.to_dict() if isinstance(lesson, LessonGroupItem) else dict(lesson)
        effective_mode = mode or self.default_import_mode
        audio_tracks: list[MediaTrackSpec] = []
        video_tracks: list[MediaTrackSpec] = []

        if effective_mode == "audio_asr_plus_vga":
            for src in self.client.audio_sources(group):
                audio_tracks.append(
                    MediaTrackSpec(
                        url=src["url"],
                        video_id=str(src["video_id"]),
                        segment_id=str(src["segment_id"]),
                        duration=float(src["duration"]),
                        title=str(src.get("title") or ""),
                        start=str(src.get("start") or ""),
                        end=str(src.get("end") or ""),
                        headers={"Referer": PORTAL + "/"},
                        kind="audio",
                    )
                )

        # Resolve VGA screen tracks or fallback to Video1 when extracting directly from video
        vga_list = self.client.vga_sources(group)
        if not vga_list and effective_mode in ("video_direct_no_asr", "slides_only"):
            vga_list = self.client.audio_sources(group)
        for src in vga_list:
            video_tracks.append(
                MediaTrackSpec(
                    url=src["url"],
                    video_id=str(src["video_id"]),
                    segment_id=str(src["segment_id"]),
                    duration=float(src["duration"]),
                    title=str(src.get("title") or ""),
                    start=str(src.get("start") or ""),
                    end=str(src.get("end") or ""),
                    headers={"Referer": PORTAL + "/"},
                    kind="vga",
                )
            )

        return LessonMediaManifest(
            provider_id="njupt_smartclass",
            lesson_id=str(group.get("id") or ""),
            title=str(group.get("title") or ""),
            audio_segments=audio_tracks,
            video_segments=video_tracks,
            subtitles=None,
            default_import_mode=effective_mode,
            source_meta={
                "provider_id": "njupt_smartclass",
                "course_name": group.get("course_name", ""),
                "start": group.get("start", ""),
                "stop": group.get("stop", ""),
            },
        )

    def build_replay_target(
        self,
        record_sources: list[dict[str, Any]] | dict[str, Any],
        selected_segment: dict[str, Any] | None = None,
        relative_sec: float = 0.0,
    ) -> dict[str, Any] | None:
        seg = selected_segment or (record_sources[0] if isinstance(record_sources, list) and record_sources else None)
        if not isinstance(seg, dict):
            return None
        video_id = str(seg.get("video_id") or "")
        segment_id = str(seg.get("segment_id") or "")
        if not re.fullmatch(r"[0-9a-fA-F]{32}", video_id) or not re.fullmatch(r"[1-9][0-9]*", segment_id):
            return None
        params = urlencode({"NewID": video_id, "SegementID": segment_id})
        return {
            **seg,
            "provider_id": "njupt_smartclass",
            "provider_label": self.short_label,
            "seconds": round(float(relative_sec), 1),
            "url": f"{PORTAL}/PlayPages/Video.aspx?{params}",
        }

    def extra_router(self):
        from .replay_bridge import replay_bridge_router

        return replay_bridge_router(self.client, self.platform_lock)

    def prompts_dir(self) -> Path | None:
        d = Path(__file__).with_name("prompts")
        return d if d.is_dir() else None
