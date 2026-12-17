"""Pluggable backup targets (WebDAV, S3-compatible object storage, Local/Mounted directory).

Provides target configuration validation, sanitized public status helpers, pure-Python
AWS Signature Version 4 signing, and incremental upload/verification adapters.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import mimetypes
import ntpath
import os
import re
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote, urlsplit

import httpx

from .media_retention import file_worker

BACKEND_TYPES = ("google_drive", "webdav", "s3", "local_dir")
DEFAULT_ROOT_FOLDER = "SonaLore备份"
COPY_CHUNK = 4 * 1024 * 1024


class DriveError(Exception):
    pass


def is_backup_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(path))


async def _verify_download(client, url, headers, item, expected_sha, check_stop, *, same_origin_redirects=False):
    """Read back in bounded chunks when metadata cannot prove content equality."""
    current = httpx.URL(url)
    try:
        for _ in range(6):
            check_stop()
            async with client.stream("GET", current, headers={**headers, "Accept-Encoding": "identity"},
                                     follow_redirects=False) as response:
                if same_origin_redirects and response.next_request is not None:
                    target = response.next_request.url
                    if target.scheme != current.scheme or target.netloc != current.netloc or target.userinfo:
                        raise DriveError("WebDAV 下载跳转到其他来源，无法安全校验，请配置直连地址")
                    current = target
                    continue
                if response.status_code == 404:
                    return False
                if response.status_code != 200:
                    raise DriveError(f"无法读取远端文件进行校验（HTTP {response.status_code}），请检查读取权限")
                digest = hashlib.sha256()
                size = 0
                async for chunk in response.aiter_bytes():
                    check_stop()
                    size += len(chunk)
                    if size > item["size"]:
                        return False
                    digest.update(chunk)
                return size == item["size"] and digest.hexdigest() == expected_sha
    except httpx.HTTPError as exc:
        raise DriveError("读取远端文件进行校验时连接中断，请重试") from exc
    raise DriveError("WebDAV 下载跳转次数过多，无法校验")


def _clean_relative_prefix(value: str, default: str = DEFAULT_ROOT_FOLDER) -> str:
    cleaned = (value or "").strip().strip("/")
    if not cleaned:
        return default
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise DriveError("备份目录前缀不能包含 .. 或相对跳转路径")
    return "/".join(parts)


def _validate_relative_item_path(relative: str) -> PurePosixPath:
    # Validate before PurePosixPath normalizes dot/empty components. A POSIX
    # component is later joined to a native Path, where Windows interprets
    # backslashes, drive letters, devices and alternate data streams specially.
    if not isinstance(relative, str) or not relative:
        raise DriveError("备份文件路径无效")
    parts = relative.split("/")
    if (any(ord(char) < 32 or ord(char) == 127 for char in relative)
            or any(char in relative for char in '\\:<>"|?*')
            or any(part in {"", ".", ".."} or part.rstrip(" .") != part
                   or (ntpath.isreserved(part) if hasattr(ntpath, "isreserved")
                       else PureWindowsPath(part).is_reserved()) for part in parts)):
        raise DriveError("备份文件相对路径不安全")
    return PurePosixPath(relative)


def validate_webdav_config(raw: dict, existing: dict | None = None) -> dict:
    if not isinstance(raw, dict):
        raise DriveError("WebDAV 配置格式无效")
    prev = existing if isinstance(existing, dict) else {}
    url = str(raw.get("url", prev.get("url", ""))).strip()
    username = str(raw.get("username", prev.get("username", ""))).strip()
    password = raw.get("password")
    if password is None or password == "":
        password = prev.get("password", "")
    elif not isinstance(password, str):
        raise DriveError("WebDAV 密码格式无效")
    root_path = _clean_relative_prefix(
        str(raw.get("root_path", prev.get("root_path", DEFAULT_ROOT_FOLDER))),
        default=DEFAULT_ROOT_FOLDER,
    )
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DriveError("请输入有效的 WebDAV 服务器地址（以 https:// 或 http:// 开头）")
    if not username:
        raise DriveError("请输入 WebDAV 用户名")
    if not password:
        raise DriveError("请输入 WebDAV 密码或应用专用密码")
    return {
        "url": url.rstrip("/") + "/",
        "username": username,
        "password": password,
        "root_path": root_path,
    }


def validate_s3_config(raw: dict, existing: dict | None = None) -> dict:
    if not isinstance(raw, dict):
        raise DriveError("S3 配置格式无效")
    prev = existing if isinstance(existing, dict) else {}
    endpoint = str(raw.get("endpoint", prev.get("endpoint", ""))).strip()
    region = str(raw.get("region", prev.get("region", "auto"))).strip() or "auto"
    bucket = str(raw.get("bucket", prev.get("bucket", ""))).strip()
    access_key_id = str(raw.get("access_key_id", prev.get("access_key_id", ""))).strip()
    secret_access_key = raw.get("secret_access_key")
    if secret_access_key is None or secret_access_key == "":
        secret_access_key = prev.get("secret_access_key", "")
    elif not isinstance(secret_access_key, str):
        raise DriveError("S3 Secret Access Key 格式无效")
    raw_prefix = raw.get("prefix", prev.get("prefix", DEFAULT_ROOT_FOLDER))
    prefix = _clean_relative_prefix(str(raw_prefix), default=DEFAULT_ROOT_FOLDER) if raw_prefix != "" else ""
    path_style = raw.get("path_style", prev.get("path_style", False))
    if type(path_style) is not bool:
        raise DriveError("S3 path_style 必须为布尔值")
    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DriveError("请输入有效的 S3 Endpoint 地址（以 https:// 或 http:// 开头）")
    if not bucket or "/" in bucket or ".." in bucket:
        raise DriveError("请输入有效的 S3 存储桶（Bucket）名称")
    if not access_key_id:
        raise DriveError("请输入 S3 Access Key ID")
    if not secret_access_key:
        raise DriveError("请输入 S3 Secret Access Key")
    return {
        "endpoint": endpoint.rstrip("/"),
        "region": region,
        "bucket": bucket,
        "access_key_id": access_key_id,
        "secret_access_key": secret_access_key,
        "prefix": prefix,
        "path_style": path_style,
    }


def validate_local_dir_config(
    raw: dict,
    existing: dict | None = None,
    *,
    storage_root: Path,
    private_root: Path,
) -> dict:
    if not isinstance(raw, dict):
        raise DriveError("本地备份目录配置格式无效")
    prev = existing if isinstance(existing, dict) else {}
    target_str = str(raw.get("target_dir", prev.get("target_dir", ""))).strip()
    if not target_str or "\x00" in target_str:
        raise DriveError("请输入有效的本地或挂载盘备份目录路径")
    target_path = Path(target_str)
    if not target_path.is_absolute():
        raise DriveError("本地备份目录必须为绝对路径")
    if is_backup_link(target_path):
        raise DriveError("本地备份目录不能为符号链接或目录联接")
    if target_path.exists() and not target_path.is_dir():
        raise DriveError("本地备份目标路径已存在且不是目录")
    target_resolved = target_path.resolve(strict=False)
    library_resolved = Path(storage_root).resolve(strict=False)
    private_resolved = Path(private_root).resolve(strict=False)
    if (
        target_resolved == library_resolved
        or target_resolved.is_relative_to(library_resolved)
        or library_resolved.is_relative_to(target_resolved)
    ):
        raise DriveError("本地备份目录不能位于资料库内部或包含资料库目录")
    if (
        target_resolved == private_resolved
        or target_resolved.is_relative_to(private_resolved)
        or private_resolved.is_relative_to(target_resolved)
    ):
        raise DriveError("本地备份目录不能位于私有配置目录内部或包含私有目录")
    return {"target_dir": str(target_path)}


def public_backends_summary(state: dict) -> dict:
    """Return sanitized status and masked config for all supported backup backends."""
    account_id = state.get("account_id")
    gd_account = state.get("accounts", {}).get(account_id, {})
    tokens = state.get("tokens", {})
    gd_configured = bool(state.get("client"))
    gd_connected = bool(tokens.get("refresh_token")) and not state.get("auth_error")

    backends = state.get("backends", {})

    webdav_state = backends.get("webdav", {}) if isinstance(backends.get("webdav"), dict) else {}
    webdav_cfg = webdav_state.get("config", {}) if isinstance(webdav_state.get("config"), dict) else {}
    webdav_configured = bool(
        webdav_cfg.get("url") and webdav_cfg.get("username") and webdav_cfg.get("password")
    )
    webdav_host = urlsplit(webdav_cfg.get("url", "")).netloc
    webdav_public = {
        "configured": webdav_configured,
        "connected": webdav_configured and not webdav_state.get("auth_error"),
        "account": (
            {"name": f"WebDAV · {webdav_host}", "email": webdav_cfg.get("username", "")}
            if webdav_configured
            else {}
        ),
        "error": webdav_state.get("auth_error"),
        "last_success": webdav_state.get("last_success"),
        "folder_url": None,
        "config": {
            "url": webdav_cfg.get("url", ""),
            "username": webdav_cfg.get("username", ""),
            "root_path": webdav_cfg.get("root_path", DEFAULT_ROOT_FOLDER),
            "has_password": bool(webdav_cfg.get("password")),
        },
    }

    s3_state = backends.get("s3", {}) if isinstance(backends.get("s3"), dict) else {}
    s3_cfg = s3_state.get("config", {}) if isinstance(s3_state.get("config"), dict) else {}
    s3_configured = bool(
        s3_cfg.get("endpoint")
        and s3_cfg.get("bucket")
        and s3_cfg.get("access_key_id")
        and s3_cfg.get("secret_access_key")
    )
    s3_host = urlsplit(s3_cfg.get("endpoint", "")).netloc
    s3_public = {
        "configured": s3_configured,
        "connected": s3_configured and not s3_state.get("auth_error"),
        "account": (
            {"name": f"S3 · {s3_cfg.get('bucket', '')}", "email": s3_host}
            if s3_configured
            else {}
        ),
        "error": s3_state.get("auth_error"),
        "last_success": s3_state.get("last_success"),
        "folder_url": None,
        "config": {
            "endpoint": s3_cfg.get("endpoint", ""),
            "region": s3_cfg.get("region", "auto"),
            "bucket": s3_cfg.get("bucket", ""),
            "access_key_id": s3_cfg.get("access_key_id", ""),
            "prefix": s3_cfg.get("prefix", DEFAULT_ROOT_FOLDER),
            "path_style": bool(s3_cfg.get("path_style", False)),
            "has_secret_key": bool(s3_cfg.get("secret_access_key")),
        },
    }

    local_state = backends.get("local_dir", {}) if isinstance(backends.get("local_dir"), dict) else {}
    local_cfg = local_state.get("config", {}) if isinstance(local_state.get("config"), dict) else {}
    target_dir = local_cfg.get("target_dir", "")
    local_configured = bool(target_dir)
    local_name = Path(target_dir).name or target_dir if local_configured else ""
    local_public = {
        "configured": local_configured,
        "connected": local_configured and not local_state.get("auth_error"),
        "account": (
            {"name": f"本地目录 · {local_name}", "email": target_dir}
            if local_configured
            else {}
        ),
        "error": local_state.get("auth_error"),
        "last_success": local_state.get("last_success"),
        "folder_url": None,
        "config": {
            "target_dir": target_dir,
        },
    }

    return {
        "google_drive": {
            "configured": gd_configured,
            "connected": gd_connected,
            "account": dict(state.get("account", {})),
            "error": state.get("auth_error"),
            "last_success": gd_account.get("last_success"),
            "folder_url": (
                "https://drive.google.com/drive/folders/" + gd_account["root_id"]
                if gd_account.get("root_ready")
                else None
            ),
        },
        "webdav": webdav_public,
        "s3": s3_public,
        "local_dir": local_public,
    }


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def sign_s3_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    payload_hash: str,
    access_key_id: str,
    secret_access_key: str,
    region: str = "auto",
    now: datetime | None = None,
) -> dict[str, str]:
    """Compute AWS Signature Version 4 headers using Python's standard library."""
    parsed = urlsplit(url)
    dt = now or datetime.now(timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    datestamp = amz_date[:8]

    out_headers = dict(headers or {})
    out_headers["Host"] = parsed.netloc
    out_headers["x-amz-date"] = amz_date
    out_headers["x-amz-content-sha256"] = payload_hash

    lower_map = {k.lower(): " ".join(str(v).strip().split()) for k, v in out_headers.items()}
    signed_keys = sorted(
        k for k in lower_map if k in {"host", "content-type", "content-length"} or k.startswith("x-amz-")
    )
    canonical_headers = "".join(f"{k}:{lower_map[k]}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)

    query_pairs = []
    if parsed.query:
        for part in parsed.query.split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                query_pairs.append((k, v))
            elif part:
                query_pairs.append((part, ""))
        query_pairs.sort(key=lambda item: (item[0], item[1]))
    canonical_query = "&".join(f"{k}={v}" for k, v in query_pairs)

    canonical_uri = parsed.path or "/"
    canonical_request = "\n".join(
        [
            method.upper(),
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{datestamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(("AWS4" + secret_access_key).encode("utf-8"), datestamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out_headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return out_headers


class WebDAVTarget:
    """Incremental backup target for WebDAV servers (Nutstore, Nextcloud, Synology, OpenList)."""

    def __init__(self, config: dict, *, client: httpx.AsyncClient, check_stop=lambda: None):
        self.config = config
        self.client = client
        self.check_stop = check_stop
        self.base_url = config["url"].rstrip("/")
        self.root_path = _clean_relative_prefix(config.get("root_path", DEFAULT_ROOT_FOLDER))
        raw_credentials = f"{config['username']}:{config['password']}".encode("utf-8")
        self._auth = "Basic " + base64.b64encode(raw_credentials).decode("ascii")
        self.checked_dirs: set[str] = set()

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        base = {"Authorization": self._auth}
        if extra:
            base.update(extra)
        return base

    def _build_url(self, relative: str = "", *, is_dir: bool = False) -> str:
        parts = [p for p in self.root_path.split("/") if p]
        if relative and relative != ".":
            posix = _validate_relative_item_path(relative)
            parts.extend(posix.parts)
        encoded = "/".join(quote(p, safe="-_.~") for p in parts)
        url = f"{self.base_url}/{encoded}" if encoded else self.base_url
        if is_dir and not url.endswith("/"):
            url += "/"
        return url

    async def _request(self, method: str, url: str, *, accepted=(200,), **kwargs) -> httpx.Response:
        self.check_stop()
        headers = self._headers(kwargs.pop("headers", None))
        try:
            response = await self.client.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise DriveError("连接 WebDAV 服务器中断，进度已保留，请重试") from exc
        if response.status_code in {401, 403}:
            raise DriveError("WebDAV 认证失败或无访问权限，请检查用户名与应用密码")
        if response.status_code not in accepted:
            raise DriveError(f"WebDAV 请求失败（HTTP {response.status_code}）")
        return response

    async def ensure_dir(self, relative_dir: str = "") -> None:
        parts = [p for p in self.root_path.split("/") if p]
        if relative_dir and relative_dir != ".":
            posix = _validate_relative_item_path(relative_dir)
            parts.extend(posix.parts)
        accumulated = []
        for part in parts:
            accumulated.append(part)
            key = "/".join(accumulated)
            if key in self.checked_dirs:
                continue
            encoded = "/".join(quote(p, safe="-_.~") for p in accumulated)
            dir_url = f"{self.base_url}/{encoded}/"
            await self._request("MKCOL", dir_url, accepted=(200, 201, 204, 301, 405))
            self.checked_dirs.add(key)

    async def stat_remote(self, relative: str, **_kwargs) -> dict | None:
        url = self._build_url(relative)
        response = await self._request(
            "PROPFIND",
            url,
            accepted=(200, 207, 404, 405, 501),
            headers={"Depth": "0"},
        )
        if response.status_code == 404:
            return None
        if response.status_code in {405, 501}:
            head = await self._request("HEAD", url, accepted=(200, 204, 404))
            if head.status_code == 404:
                return None
            length = head.headers.get("Content-Length")
            return {"exists": True, "size": int(length) if length and length.isdigit() else None}
        text = response.text or ""
        match = re.search(
            r"<(?:\w+:)?getcontentlength[^>]*>\s*(\d+)\s*</(?:\w+:)?getcontentlength>",
            text,
            flags=re.IGNORECASE,
        )
        if match:
            return {"exists": True, "size": int(match.group(1))}
        # PROPFIND Content-Length describes the XML response, not the file.
        return {"exists": True, "size": None}

    async def matches(self, item: dict, hashes: dict) -> bool:
        remote = await self.stat_remote(item["relative"])
        if not remote or remote["size"] not in (None, item["size"]):
            return False
        return await _verify_download(self.client, self._build_url(item["relative"]), self._headers(),
                                      item, hashes["sha256"], self.check_stop, same_origin_redirects=True)

    async def upload_file(self, item: dict, snapshot_path: Path, hashes: dict) -> bool:
        parent = str(PurePosixPath(item["relative"]).parent)
        await self.ensure_dir("" if parent == "." else parent)
        url = self._build_url(item["relative"])
        data = await file_worker(snapshot_path.read_bytes)
        content_type = mimetypes.guess_type(item["path"].name)[0] or "application/octet-stream"
        await self._request(
            "PUT",
            url,
            accepted=(200, 201, 204),
            content=data,
            headers={
                "Content-Length": str(item["size"]),
                "Content-Type": content_type,
            },
        )
        if not await self.matches(item, hashes):
            raise DriveError("WebDAV 远端文件大小或内容校验不一致，未标记成功，请重试")
        return True

    async def test_connection(self) -> None:
        response = await self._request(
            "PROPFIND",
            self.base_url + "/",
            accepted=(200, 207, 405),
            headers={"Depth": "0"},
        )
        if response.status_code in {200, 207, 405}:
            await self.ensure_dir("")


class S3Target:
    """Incremental backup target for S3-compatible object storage using pure-Python SigV4."""

    def __init__(self, config: dict, *, client: httpx.AsyncClient, check_stop=lambda: None):
        self.config = config
        self.client = client
        self.check_stop = check_stop
        self.endpoint = config["endpoint"].rstrip("/")
        self.region = config.get("region") or "auto"
        self.bucket = config["bucket"]
        self.access_key_id = config["access_key_id"]
        self.secret_access_key = config["secret_access_key"]
        raw_prefix = config.get("prefix", DEFAULT_ROOT_FOLDER)
        self.prefix = _clean_relative_prefix(raw_prefix) if raw_prefix != "" else ""
        self.path_style = bool(config.get("path_style", False))

    def _object_key(self, relative: str) -> str:
        posix = _validate_relative_item_path(relative)
        rel_str = posix.as_posix()
        return f"{self.prefix}/{rel_str}" if self.prefix else rel_str

    def _build_url(self, relative: str | None = None, *, query: str = "") -> str:
        parsed = urlsplit(self.endpoint)
        base_path = parsed.path.rstrip("/")
        encoded_bucket = quote(self.bucket, safe="-_.~")
        encoded_key = ""
        if relative is not None:
            key = self._object_key(relative)
            encoded_key = "/".join(quote(part, safe="-_.~") for part in key.split("/"))

        if self.path_style or parsed.netloc.startswith(f"{self.bucket}."):
            netloc = parsed.netloc
            if parsed.netloc.startswith(f"{self.bucket}."):
                path_parts = [p for p in (base_path, encoded_key) if p]
            else:
                path_parts = [p for p in (base_path, encoded_bucket, encoded_key) if p]
        else:
            netloc = f"{self.bucket}.{parsed.netloc}"
            path_parts = [p for p in (base_path, encoded_key) if p]

        full_path = "/" + "/".join(p.strip("/") for p in path_parts if p.strip("/"))
        url = f"{parsed.scheme}://{netloc}{full_path}"
        if query:
            url += "?" + query
        return url

    def _signed_headers(self, method, url, payload_hash, headers=None):
        return sign_s3_request(
            method, url, headers=headers, payload_hash=payload_hash,
            access_key_id=self.access_key_id, secret_access_key=self.secret_access_key, region=self.region,
        )

    async def _signed_request(
        self,
        method: str,
        url: str,
        *,
        payload_hash: str,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
        accepted=(200,),
    ) -> httpx.Response:
        self.check_stop()
        signed_headers = self._signed_headers(method, url, payload_hash, headers)
        try:
            response = await self.client.request(method, url, headers=signed_headers, content=content)
        except httpx.HTTPError as exc:
            raise DriveError("连接 S3 对象存储中断，进度已保留，请重试") from exc
        if response.status_code in {401, 403}:
            raise DriveError("S3 认证失败或无访问权限，请检查密钥、存储桶与区域配置")
        if response.status_code not in accepted:
            raise DriveError(f"S3 请求失败（HTTP {response.status_code}）")
        return response

    async def stat_remote(self, relative: str, **_kwargs) -> dict | None:
        url = self._build_url(relative)
        empty_sha = hashlib.sha256(b"").hexdigest()
        response = await self._signed_request("HEAD", url, payload_hash=empty_sha, accepted=(200, 404))
        if response.status_code == 404:
            return None
        length = response.headers.get("Content-Length")
        etag = response.headers.get("ETag", "").strip().strip('"')
        return {
            "exists": True,
            "size": int(length) if length and length.isdigit() else None,
            "etag": etag,
        }

    async def matches(self, item: dict, hashes: dict) -> bool:
        remote = await self.stat_remote(item["relative"])
        if not remote or remote["size"] not in (None, item["size"]):
            return False
        # Multipart uploads and some encrypted objects have opaque ETags.
        if remote["etag"] and remote["etag"].lower() == hashes.get("md5"):
            return True
        url = self._build_url(item["relative"])
        headers = self._signed_headers("GET", url, hashlib.sha256(b"").hexdigest())
        return await _verify_download(self.client, url, headers, item, hashes["sha256"], self.check_stop)

    async def upload_file(self, item: dict, snapshot_path: Path, hashes: dict) -> bool:
        url = self._build_url(item["relative"])
        data = await file_worker(snapshot_path.read_bytes)
        content_type = mimetypes.guess_type(item["path"].name)[0] or "application/octet-stream"
        await self._signed_request(
            "PUT",
            url,
            payload_hash=hashes["sha256"],
            content=data,
            accepted=(200, 201, 204),
            headers={
                "Content-Length": str(item["size"]),
                "Content-Type": content_type,
            },
        )
        if not await self.matches(item, hashes):
            raise DriveError("S3 远端文件大小或内容校验不一致，未标记成功，请重试")
        return True

    async def test_connection(self) -> None:
        url = self._build_url(None, query="list-type=2&max-keys=1")
        empty_sha = hashlib.sha256(b"").hexdigest()
        await self._signed_request("GET", url, payload_hash=empty_sha, accepted=(200, 204))


class LocalDirTarget:
    """Incremental backup target for a local directory, external drive, NAS mount, or sync folder."""

    def __init__(
        self,
        config: dict,
        *,
        storage_root: Path,
        private_root: Path,
        check_stop=lambda: None,
    ):
        validate_local_dir_config(
            config,
            storage_root=storage_root,
            private_root=private_root,
        )
        self.target_dir = Path(config["target_dir"])
        self.storage_root = Path(storage_root)
        self.private_root = Path(private_root)
        self.check_stop = check_stop

    def _dest_path(self, relative: str) -> Path:
        posix = _validate_relative_item_path(relative)
        if is_backup_link(self.target_dir):
            raise DriveError("本地备份目标目录不能为符号链接或目录联接，已拒绝写入")
        current = self.target_dir
        for part in posix.parts:
            current = current / part
            if is_backup_link(current):
                raise DriveError("本地备份目标路径中发现符号链接或目录联接，已拒绝写入")
        return current

    async def matches(self, item: dict, hashes: dict) -> bool:
        def verify():
            dest = self._dest_path(item["relative"])
            if not dest.is_file() or dest.stat().st_size != item["size"]:
                return False
            digest = hashlib.sha256()
            with dest.open("rb") as stream:
                while chunk := stream.read(COPY_CHUNK):
                    self.check_stop()
                    digest.update(chunk)
            return digest.hexdigest() == hashes["sha256"]

        return await file_worker(verify)

    async def upload_file(self, item: dict, snapshot_path: Path, hashes: dict) -> bool:
        self.check_stop()

        def _copy():
            validate_local_dir_config(
                {"target_dir": str(self.target_dir)},
                storage_root=self.storage_root,
                private_root=self.private_root,
            )
            dest = self._dest_path(item["relative"])
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".sonalore-backup-", dir=dest.parent)
            tmp_path = Path(tmp_name)
            try:
                sha = hashlib.sha256()
                with os.fdopen(fd, "wb") as target_f, snapshot_path.open("rb") as source_f:
                    while chunk := source_f.read(COPY_CHUNK):
                        self.check_stop()
                        target_f.write(chunk)
                        sha.update(chunk)
                    target_f.flush()
                    os.fsync(target_f.fileno())
                if sha.hexdigest() != hashes["sha256"]:
                    raise DriveError("本地备份写入校验不一致，请重试")
                os.replace(tmp_path, dest)
            except Exception:
                tmp_path.unlink(missing_ok=True)
                raise

        try:
            await file_worker(_copy)
            if not await self.matches(item, hashes):
                raise DriveError("本地备份目标文件校验失败，未标记成功")
            return True
        except OSError as exc:
            raise DriveError("本地备份目录无法写入，请检查磁盘连接与写入权限") from exc

    async def test_connection(self) -> None:
        def _probe():
            validate_local_dir_config(
                {"target_dir": str(self.target_dir)},
                storage_root=self.storage_root,
                private_root=self.private_root,
            )
            self.target_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".sonalore-probe-", dir=self.target_dir)
            os.close(fd)
            Path(tmp_name).unlink(missing_ok=True)

        try:
            await file_worker(_probe)
        except OSError as exc:
            raise DriveError("本地备份目录不可写，请检查外置盘挂载状态或目录权限") from exc
