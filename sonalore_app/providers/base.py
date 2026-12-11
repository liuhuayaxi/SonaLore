"""Base protocol and data models for pluggable course/video providers."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field, fields, is_dataclass
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..paths import PRIVATE_ROOT

IMPORT_MODES = ("audio_asr_plus_vga", "video_direct_no_asr", "slides_only")


class ProviderError(RuntimeError):
    """Base error raised by course/video providers."""


class ProviderLoginRequired(ProviderError):
    """Raised when the provider session is unauthenticated or expired."""


class ProviderVerificationRequired(ProviderError):
    """Raised when the upstream platform requires interactive verification (e.g. CAPTCHA/2FA)."""


def private_json(path: Path, value: Any) -> None:
    """Write JSON atomically with 0o700 directory permissions for provider credentials/state."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        Path(name).replace(path)
    finally:
        Path(name).unlink(missing_ok=True)


class _DictDataclass(Mapping[str, Any]):
    """Allow dataclasses to be accessed both as attributes and as dicts."""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for f in fields(self):  # type: ignore[arg-type]
            val = getattr(self, f.name)
            if f.name == "extra" and isinstance(val, dict):
                for k, v in val.items():
                    result.setdefault(k, v)
                continue
            if isinstance(val, _DictDataclass):
                result[f.name] = val.to_dict()
            elif isinstance(val, list):
                result[f.name] = [
                    item.to_dict() if isinstance(item, _DictDataclass) else (asdict(item) if is_dataclass(item) else item)
                    for item in val
                ]
            else:
                result[f.name] = val
        return result

    def __getitem__(self, key: str) -> Any:
        data = self.to_dict()
        if key in data:
            return data[key]
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __len__(self) -> int:
        return len(self.to_dict())

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)


@dataclass
class AuthIdentity(_DictDataclass):
    username: str = ""
    name: str = ""
    school_id: str | int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class AuthStatus(_DictDataclass):
    authenticated: bool = False
    state: str = "idle"
    message: str = ""
    identity: dict[str, Any] | AuthIdentity | None = None
    credentials_saved: bool = False
    saved_accounts: list[dict[str, Any]] = field(default_factory=list)
    preferred_account: str = ""
    active_account: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CourseCatalogItem(_DictDataclass):
    key: str
    course_name: str
    teacher: str = ""
    term: str = ""
    video_total: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        base = super().to_dict()
        base.setdefault("CourseName", self.course_name)
        base.setdefault("TeacherName", self.teacher)
        base.setdefault("VideoTotal", self.video_total)
        return base


@dataclass
class LessonGroupItem(_DictDataclass):
    id: str
    course_key: str
    course_name: str
    title: str
    teacher: str = ""
    date: str = ""
    start: str = ""
    stop: str = ""
    periods: list[str] = field(default_factory=list)
    duration: float = 0.0
    videos: list[dict[str, Any]] = field(default_factory=list)
    provider_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class MediaTrackSpec(_DictDataclass):
    url: str
    video_id: str
    segment_id: str
    duration: float
    title: str = ""
    start: str = ""
    end: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    kind: str = "video"  # "video" | "audio" | "vga"
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class LessonMediaManifest(_DictDataclass):
    provider_id: str
    lesson_id: str
    title: str
    audio_segments: list[MediaTrackSpec | dict[str, Any]] = field(default_factory=list)
    video_segments: list[MediaTrackSpec | dict[str, Any]] = field(default_factory=list)
    subtitles: list[dict[str, Any]] | None = None
    default_import_mode: str = "audio_asr_plus_vga"
    source_meta: dict[str, Any] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


class CourseProvider(ABC):
    """Abstract base class for SonaLore course/video source plugins."""

    DEFAULT_MANIFEST: dict[str, Any] = {}

    def __init__(self, manifest: dict[str, Any] | None = None, state_dir: Path | None = None) -> None:
        self.manifest: dict[str, Any] = dict(manifest or self.DEFAULT_MANIFEST)
        pid = str(self.manifest.get("id") or "unknown")
        if state_dir is not None:
            self.state_dir = Path(state_dir)
        else:
            self.state_dir = PRIVATE_ROOT / "providers" / pid

    @property
    def provider_id(self) -> str:
        return str(self.manifest.get("id") or "")

    @property
    def name(self) -> str:
        return str(self.manifest.get("name") or self.provider_id)

    @property
    def short_label(self) -> str:
        return str(self.manifest.get("short_label") or self.name)

    @property
    def kind(self) -> str:
        """'catalog' (school course list) or 'url_input' (URL/BV direct resolver)."""
        return str(self.manifest.get("kind") or "catalog")

    @property
    def capabilities(self) -> dict[str, Any]:
        caps = self.manifest.get("capabilities")
        return dict(caps) if isinstance(caps, dict) else {}

    @property
    def default_import_mode(self) -> str:
        mode = self.capabilities.get("default_import_mode")
        return str(mode) if mode in IMPORT_MODES else "audio_asr_plus_vga"

    @property
    def supported_import_modes(self) -> list[str]:
        modes = self.capabilities.get("import_modes")
        if isinstance(modes, list) and modes:
            return [str(m) for m in modes if m in IMPORT_MODES]
        return list(IMPORT_MODES)

    # ---- Authentication & Account Lifecycle ----

    def get_auth_status(self) -> AuthStatus | dict[str, Any]:
        return AuthStatus(authenticated=False, state="idle", message="")

    def authenticate(self, credentials: dict[str, Any], *, save: bool = True) -> AuthIdentity | dict[str, Any]:
        raise NotImplementedError(f"Provider {self.provider_id} does not implement authenticate()")

    def ensure_session(self) -> AuthIdentity | dict[str, Any] | None:
        return None

    def forget_account(self, username: str = "") -> bool:
        return False

    # ---- Course & Lesson Discovery ----

    def list_courses(self, term: str | None = None) -> list[CourseCatalogItem | dict[str, Any]]:
        """Return semester courses for 'catalog' providers."""
        return []

    def list_lessons(self, course_key: str) -> list[LessonGroupItem | dict[str, Any]]:
        """Return lessons for a selected course in 'catalog' providers."""
        return []

    def resolve_query(self, query: str, *, category: str = "") -> list[LessonGroupItem | dict[str, Any]]:
        """Resolve a URL, BV ID, or search query into selectable LessonGroupItems for 'url_input' providers."""
        raise NotImplementedError(f"Provider {self.provider_id} does not support URL/query resolution")

    # ---- Media Stream & Subtitle Resolution ----

    @abstractmethod
    def resolve_media(
        self,
        lesson: LessonGroupItem | dict[str, Any],
        *,
        mode: str = "",
    ) -> LessonMediaManifest:
        """Resolve audio tracks, video/VGA tracks (with HTTP headers), and optional subtitles for a lesson."""

    # ---- Replay Jump Target ----

    def build_replay_target(
        self,
        record_sources: list[dict[str, Any]] | dict[str, Any],
        selected_segment: dict[str, Any] | None = None,
        relative_sec: float = 0.0,
    ) -> dict[str, Any] | None:
        """Build a browser jump URL and label for a recording timestamp."""
        return None

    # ---- Optional Extensions ----

    def extra_router(self) -> Any | None:
        """Optional FastAPI APIRouter for provider-specific endpoints."""
        return None

    def prompts_dir(self) -> Path | None:
        """Optional directory of course-specific prompt markdown files."""
        return None

    def public_info(self) -> dict[str, Any]:
        """Serializable metadata for GET /course/api/providers."""
        auth = self.get_auth_status()
        auth_dict = auth.to_dict() if isinstance(auth, _DictDataclass) else dict(auth)
        return {
            "id": self.provider_id,
            "name": self.name,
            "short_label": self.short_label,
            "version": str(self.manifest.get("version") or "1.0.0"),
            "kind": self.kind,
            "capabilities": {
                **self.capabilities,
                "import_modes": self.supported_import_modes,
                "default_import_mode": self.default_import_mode,
            },
            "auth_fields": list(self.manifest.get("auth_fields") or []),
            "url_input": dict(self.manifest.get("url_input") or {}),
            "auth": auth_dict,
        }
