from __future__ import annotations

import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

_WINDOWS_RESERVED_DEVICES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_URL_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")


def service_header(headers, suffix):
    """Accept the previous header on cached pages and installed clients."""
    return headers.get(f'x-sonalore-{suffix}', headers.get(f'x-qwenasr-{suffix}'))


def _http_origin(value: str) -> tuple[str, str, int] | None:
    """Parse a serialized browser origin; reject credentials and URL suffixes."""
    if not value or any(char.isspace() or ord(char) < 32 for char in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            return None
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        return parsed.scheme, parsed.hostname.lower(), port
    except ValueError:
        return None


def websocket_origin_allowed(origin: str | None, request_url: str, additional_origins: str = "") -> bool:
    source = _http_origin(origin or "")
    if source is None:
        # Browsers always send Origin for this endpoint. Opaque or missing
        # origins must not attach to an existing microphone session.
        return False
    allowed = {parsed for value in additional_origins.split(",")
               if (parsed := _http_origin(value.strip())) is not None}
    try:
        request = urlsplit(request_url)
        scheme = {"ws": "http", "wss": "https"}.get(request.scheme)
        if scheme and request.hostname in {"localhost", "127.0.0.1", "::1"}:
            same_origin = _http_origin(f"{scheme}://{request.netloc}")
            if same_origin is not None:
                allowed.add(same_origin)
    except ValueError:
        return False
    return source in allowed


def http_request_allowed(request, additional_origins='', *, testing=False):
    """Protect the loopback server against cross-site writes, subresource probes, and DNS rebinding."""
    current = _http_origin(str(request.base_url))
    configured = {_http_origin(value.strip()) for value in additional_origins.split(',') if value.strip()}
    configured.discard(None)
    local_hosts = {'localhost', '127.0.0.1', '::1'} | ({'test', 'testserver'} if testing else set())
    if current is None or (current[1] not in local_hosts and current not in configured):
        return False
    origin = request.headers.get('origin')
    if origin:
        source = _http_origin(origin)
        bridge = request.url.path.startswith('/api/course-streams') and service_header(request.headers, 'client') == 'smartclass'
        if source != current and source not in configured:
            if not (bridge and source and source[1] in local_hosts and source[2] == 8765):
                return False
    else:
        fetch_site = request.headers.get('sec-fetch-site')
        if fetch_site in {'cross-site', 'same-site'} and request.method not in {'GET', 'HEAD'}:
            return False
        if fetch_site == 'cross-site':
            path = getattr(request.url, 'path', '') or ''
            is_oauth_cb = path.endswith('/oauth/callback') and request.headers.get('sec-fetch-mode') == 'navigate'
            if (path.startswith('/api/') or path.startswith('/course/api/')) and not is_oauth_cb:
                return False
    return True


def validate_local_input_path(raw: str | os.PathLike, *, label: str = "文件路径") -> Path:
    """Validate a user-supplied local path and reject UNC/SMB/device/control-char vectors."""
    if not isinstance(raw, (str, os.PathLike)):
        raise ValueError(f"{label}格式无效")
    text = str(raw).strip()
    if not text:
        raise ValueError(f"{label}不能为空")
    if any(ord(ch) < 32 for ch in text):
        raise ValueError(f"{label}包含非法控制字符")
    if _URL_SCHEME_RE.match(text):
        raise ValueError(f"{label}必须是本机文件系统路径，不能使用 URL")
    upper = text.upper()
    if upper.startswith("\\\\?\\UNC\\") or upper.startswith("\\\\.\\"):
        raise ValueError(f"安全限制：不允许访问远程网络共享或系统设备路径（{label}）")
    if text.startswith("\\\\") and not upper.startswith("\\\\?\\"):
        raise ValueError(f"安全限制：不允许访问远程 UNC 网络路径（{label}）")
    if (os.name == "nt" or sys.platform == "win32") and text.startswith("//"):
        raise ValueError(f"安全限制：不允许访问远程网络路径（{label}）")
    parts = [p for p in re.split(r"[\\/]+", text) if p]
    for part in parts:
        stem = part.split(".", 1)[0].rstrip(" :").upper()
        if stem in _WINDOWS_RESERVED_DEVICES:
            raise ValueError(f"安全限制：{label}包含受保护的系统设备名（{part}）")
    return Path(text).expanduser()
