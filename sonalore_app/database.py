"""Unified SQLite storage engine replacing scattered JSON state files.

Private state and explicitly written application documents live in a single
SQLite WAL database (``<PRIVATE_ROOT>/sonalore.db``) with normalized relational
tables plus a transparent virtual document layer for ``pathlib.Path`` / ``os`` /
``shutil`` callers.
"""
from __future__ import annotations

import atexit
import contextlib
import errno
import fnmatch
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat as stat_module
import sys
import threading
import time
from typing import Any

if __name__ == "__main__" and "sonalore_app.database" not in sys.modules:
    sys.modules["sonalore_app.database"] = sys.modules["__main__"]

# Save unpatched OS / Path primitives once per interpreter process.
if not hasattr(sys, "_sonalore_raw_primitives"):
    sys._sonalore_raw_primitives = {  # type: ignore[attr-defined]
        "os_stat": os.stat,
        "os_lstat": os.lstat,
        "os_chmod": os.chmod,
        "os_replace": os.replace,
        "os_rename": os.rename,
        "os_unlink": os.unlink,
        "os_remove": os.remove,
        "os_walk": os.walk,
        "os_scandir": os.scandir,
        "os_rmdir": os.rmdir,
        "os_open": os.open,
        "os_realpath": os.path.realpath,
        "path_exists": Path.exists,
        "path_is_file": Path.is_file,
        "path_is_dir": Path.is_dir,
        "path_is_symlink": Path.is_symlink,
        "path_read_bytes": Path.read_bytes,
        "path_read_text": Path.read_text,
        "path_write_bytes": Path.write_bytes,
        "path_write_text": Path.write_text,
        "path_unlink": Path.unlink,
        "path_stat": Path.stat,
        "path_lstat": Path.lstat,
        "path_chmod": Path.chmod,
        "path_open": Path.open,
        "path_iterdir": Path.iterdir,
        "path_glob": Path.glob,
        "path_rglob": Path.rglob,
        "path_replace": Path.replace,
        "path_rename": Path.rename,
        "path_rmdir": Path.rmdir,
        "shutil_move": shutil.move,
        "shutil_rmtree": shutil.rmtree,
        "shutil_copy2": shutil.copy2,
        "shutil_copyfile": shutil.copyfile,
    }

_PRIMS = sys._sonalore_raw_primitives  # type: ignore[attr-defined]
_RAW_OS_STAT = _PRIMS["os_stat"]
_RAW_OS_LSTAT = _PRIMS["os_lstat"]
_RAW_OS_CHMOD = _PRIMS["os_chmod"]
_RAW_OS_REPLACE = _PRIMS["os_replace"]
_RAW_OS_RENAME = _PRIMS["os_rename"]
_RAW_OS_UNLINK = _PRIMS["os_unlink"]
_RAW_OS_REMOVE = _PRIMS["os_remove"]
_RAW_OS_WALK = _PRIMS["os_walk"]
_RAW_OS_SCANDIR = _PRIMS["os_scandir"]
_RAW_OS_RMDIR = _PRIMS["os_rmdir"]
_RAW_OS_OPEN = _PRIMS["os_open"]
_RAW_OS_REALPATH = _PRIMS["os_realpath"]

_IN_RAW_CALL = threading.local()

_RAW_PATH_EXISTS = _PRIMS["path_exists"]
_RAW_PATH_IS_FILE = _PRIMS["path_is_file"]
_RAW_PATH_IS_DIR = _PRIMS["path_is_dir"]
_RAW_PATH_IS_SYMLINK = _PRIMS["path_is_symlink"]
_RAW_PATH_READ_BYTES = _PRIMS["path_read_bytes"]
_RAW_PATH_READ_TEXT = _PRIMS["path_read_text"]
_RAW_PATH_WRITE_BYTES = _PRIMS["path_write_bytes"]
_RAW_PATH_WRITE_TEXT = _PRIMS["path_write_text"]
_RAW_PATH_UNLINK = _PRIMS["path_unlink"]
_RAW_PATH_STAT = _PRIMS["path_stat"]
_RAW_PATH_LSTAT = _PRIMS["path_lstat"]
_RAW_PATH_CHMOD = _PRIMS["path_chmod"]
_RAW_PATH_OPEN = _PRIMS["path_open"]
_RAW_PATH_ITERDIR = _PRIMS["path_iterdir"]
_RAW_PATH_GLOB = _PRIMS["path_glob"]
_RAW_PATH_RGLOB = _PRIMS["path_rglob"]
_RAW_PATH_REPLACE = _PRIMS["path_replace"]
_RAW_PATH_RENAME = _PRIMS["path_rename"]
_RAW_PATH_RMDIR = _PRIMS["path_rmdir"]

_RAW_SHUTIL_MOVE = _PRIMS["shutil_move"]
_RAW_SHUTIL_RMTREE = _PRIMS["shutil_rmtree"]
_RAW_SHUTIL_COPY2 = _PRIMS["shutil_copy2"]
_RAW_SHUTIL_COPYFILE = _PRIMS["shutil_copyfile"]


def _raw_is_symlink(p: str | os.PathLike) -> bool:
    try:
        return stat_module.S_ISLNK(_RAW_OS_LSTAT(os.fspath(p)).st_mode)
    except OSError:
        return False


def _raw_is_file(p: str | os.PathLike) -> bool:
    try:
        return stat_module.S_ISREG(_RAW_OS_STAT(os.fspath(p)).st_mode)
    except OSError:
        return False


def _raw_is_dir(p: str | os.PathLike) -> bool:
    try:
        return stat_module.S_ISDIR(_RAW_OS_STAT(os.fspath(p)).st_mode)
    except OSError:
        return False


def _raw_exists(p: str | os.PathLike, *, follow_symlinks: bool = True) -> bool:
    try:
        (_RAW_OS_STAT if follow_symlinks else _RAW_OS_LSTAT)(os.fspath(p))
        return True
    except OSError:
        return False


def _raw_read_bytes(p: str | os.PathLike) -> bytes:
    with open(os.fspath(p), "rb") as f:
        return f.read()


def _raw_write_bytes(p: str | os.PathLike, data: bytes) -> int:
    with open(os.fspath(p), "wb") as f:
        return f.write(data)


def _raw_unlink_safe(p: str | os.PathLike) -> None:
    try:
        _RAW_OS_UNLINK(os.fspath(p))
    except OSError:
        pass


def _raw_realpath(path_str: str) -> str:
    """Resolve symlinks and Windows 8.3 short paths using native realpath without hook recursion."""
    prev = getattr(_IN_RAW_CALL, "active", False)
    _IN_RAW_CALL.active = True
    try:
        res = _RAW_OS_REALPATH(os.path.abspath(os.path.expanduser(path_str)))
    except OSError:
        res = os.path.abspath(os.path.expanduser(path_str))
    finally:
        _IN_RAW_CALL.active = prev
    if os.name == "nt":
        res = os.path.normpath(res)
    return res


_ROOT = Path(_raw_realpath(str(Path(__file__).resolve().parent.parent)))

_STATIC_JSON_NAMES = frozenset({
    "manifest.json",
    "package.json",
    "package-lock.json",
    "tsconfig.json",
    "prepared-assets.json",
    "catalog.json",
    "resources.json",
    "page-links.json",
    "model.safetensors.index.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "generation_config.json",
    "preprocessor_config.json",
    "special_tokens_map.json",
    "added_tokens.json",
    "qwenasr-model-identity.json",
    "备份清单.json",
})

_EXCLUDED_DIR_PARTS = frozenset({
    "sharingnotes_local",
    "sharingnotes-local",
    "publish-fixture",
    "browser-profile",
    "node_modules",
    ".git",
    ".github",
    ".venv",
    "models",
    "backups",
    "compat-backups",
    "library-migrations",
    "repair-backups",
    "mineru-upgrade-backups",
    "sonalore-rename-backup",
    "note-backups",
    "local-git-backups",
    "runtimes",
    "mineru4",
    "note-audit-20261103",
    "course-title-renames-20261117",
    "wj-fix",
    "yk-fix",
})

_REPO_STATIC_SUBDIRS = frozenset({
    "sonalore_app",
    "tests",
    "scripts",
    "docs",
    "output",
})

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS settings_store (
    key TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    doc_path TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS secrets_store (
    key TEXT PRIMARY KEY,
    namespace TEXT NOT NULL,
    doc_path TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS task_queues (
    queue_name TEXT NOT NULL,
    item_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '',
    doc_path TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (queue_name, item_id)
);
CREATE INDEX IF NOT EXISTS idx_task_queues_doc ON task_queues(doc_path);

CREATE TABLE IF NOT EXISTS recordings (
    recording_id TEXT PRIMARY KEY,
    category TEXT NOT NULL DEFAULT '未分类',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    directory TEXT NOT NULL UNIQUE,
    started_at TEXT,
    recorded_at TEXT,
    ended_at TEXT,
    updated_at TEXT,
    sample_count INTEGER NOT NULL DEFAULT 0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    segments_json TEXT NOT NULL DEFAULT '[]',
    note_markdown TEXT NOT NULL DEFAULT '',
    source_manifest_json TEXT,
    updated_epoch REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recordings_category ON recordings(category);
CREATE INDEX IF NOT EXISTS idx_recordings_status ON recordings(status);

CREATE TABLE IF NOT EXISTS course_assets (
    category TEXT NOT NULL,
    asset_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    directory TEXT NOT NULL,
    doc_path TEXT NOT NULL,
    asset_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (category, asset_id)
);
CREATE INDEX IF NOT EXISTS idx_course_assets_doc ON course_assets(doc_path);

CREATE TABLE IF NOT EXISTS yuketang_store (
    scope TEXT NOT NULL,
    classroom_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    doc_path TEXT NOT NULL UNIQUE,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (scope, classroom_id, item_id)
);

CREATE TABLE IF NOT EXISTS kv_documents (
    doc_path TEXT PRIMARY KEY,
    parent_dir TEXT NOT NULL,
    filename TEXT NOT NULL,
    namespace TEXT NOT NULL,
    owner_id TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    raw_bytes BLOB NOT NULL,
    is_valid_json INTEGER NOT NULL DEFAULT 1,
    mode INTEGER NOT NULL DEFAULT 384,
    mtime_ns INTEGER NOT NULL,
    size_bytes INTEGER NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS library_locations (
    library_id TEXT PRIMARY KEY,
    root TEXT NOT NULL UNIQUE,
    settings_path TEXT NOT NULL UNIQUE,
    private_dir TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS library_documents (
    library_id TEXT NOT NULL REFERENCES library_locations ON DELETE CASCADE,
    relative_path TEXT NOT NULL,
    doc_path TEXT NOT NULL UNIQUE REFERENCES kv_documents ON DELETE CASCADE,
    PRIMARY KEY(library_id, relative_path)
);
CREATE TRIGGER IF NOT EXISTS library_insert AFTER INSERT ON kv_documents
BEGIN
    INSERT INTO library_documents(library_id, relative_path, doc_path)
        SELECT library_id, replace(substr(new.doc_path, length(root)+2), char(92), '/'), new.doc_path
        FROM library_locations WHERE substr(new.doc_path, 1, length(root))=root
          AND substr(new.doc_path, length(root)+1, 1) IN ('/', char(92));
END;
CREATE INDEX IF NOT EXISTS idx_kv_parent_dir ON kv_documents(parent_dir, filename, doc_path);
CREATE INDEX IF NOT EXISTS idx_kv_namespace ON kv_documents(namespace);
CREATE INDEX IF NOT EXISTS idx_kv_filename_parent ON kv_documents(filename, parent_dir, doc_path);
CREATE UNIQUE INDEX IF NOT EXISTS idx_kv_stat ON kv_documents(doc_path, mode, mtime_ns, size_bytes);
"""


SCHEMA_VERSION = 4


def _upgrade_schema(conn: sqlite3.Connection) -> None:
    """Repair derived fields only. Keep original bytes, timestamps and modes."""
    if conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION:
        return
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("数据库版本高于当前程序，请先升级 SonaLore")
        if version < 1:
            # kv_documents is authoritative. A metadata-only REPLACE used to reset
            # both of these fields, even on databases with intact transcripts.
            conn.execute("""
                UPDATE recordings SET
                  segments_json = coalesce((
                    SELECT payload_json FROM kv_documents
                    WHERE parent_dir = recordings.directory AND filename = 'transcript.json'
                      AND is_valid_json = 1), segments_json),
                  source_manifest_json = coalesce((
                    SELECT payload_json FROM kv_documents
                    WHERE parent_dir = recordings.directory AND filename = '课程来源.json'
                      AND is_valid_json = 1), source_manifest_json)
            """)
            conn.execute("DROP INDEX IF EXISTS idx_kv_filename")
        if version < 2:
            rows = conn.execute("""
                SELECT doc_path, filename FROM kv_documents
                WHERE (filename = 'transcript.json' AND namespace = 'recording'
                       AND instr(doc_path, '.review-notes') > 0)
                   OR (namespace = 'general' AND (filename = '.recording-discard.json'
                       OR instr(doc_path, '.review-notes') > 0 OR instr(doc_path, '.course-chunks') > 0))
            """).fetchall()
            for path, name in rows:
                namespace, owner = _classify_document(path, name)
                if namespace in {"review_notes", "course_chunks", "recording_aux"}:
                    conn.execute("UPDATE kv_documents SET namespace=?, owner_id=? WHERE doc_path=?",
                                 (namespace, owner, path))
        if version < 4:
            conn.execute("DROP INDEX IF EXISTS idx_kv_parent_dir")
            conn.execute("DROP INDEX IF EXISTS idx_kv_filename_parent")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kv_parent_dir ON kv_documents(parent_dir, filename, doc_path)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kv_filename_parent ON kv_documents(filename, parent_dir, doc_path)")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kv_stat ON kv_documents(doc_path, mode, mtime_ns, size_bytes)")
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _norm_path_str(path: str | os.PathLike) -> str:
    """Normalize a path without following the final component if it is a symlink."""
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="surrogateescape")
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = Path(os.getcwd()) / p
    parent_real = _raw_realpath(str(p.parent))
    res = os.path.join(parent_real, p.name)
    if os.name == "nt":
        res = os.path.normpath(res)
    return res


def _norm_dir_str(path: str | os.PathLike) -> str:
    raw = os.fspath(path)
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="surrogateescape")
    res = _raw_realpath(raw)
    return res.rstrip("/\\") or res


def _child_bounds(directory: str) -> tuple[str, str]:
    """Binary SQLite interval for descendants, excluding similarly named siblings."""
    return directory + os.sep, directory + chr(ord(os.sep) + 1)


def is_managed_json_path(path: str | os.PathLike, *, internal: bool = False) -> bool:
    """Return True when ``path`` is a SonaLore JSON document stored in SQLite."""
    try:
        raw = os.fspath(path)
    except TypeError:
        return False
    if isinstance(raw, bytes):
        return False
    name = os.path.basename(raw)
    if not (name.endswith(".json") or name.endswith(".json.last-good")):
        return False
    if name in _STATIC_JSON_NAMES:
        return False
    if name.endswith(("_content_list.json", "_middle.json", "_model.json", ".requests.json")):
        return False
    if name in {"results.json", "acceptance.json"}:
        return False
    try:
        norm = Path(_norm_path_str(raw))
    except OSError:
        return False
    parts = norm.parts
    if any(part in _EXCLUDED_DIR_PARTS for part in parts):
        return False
    if any(part.startswith(("sonalore-pdf-ai-", "sonalore-notes-")) for part in parts):
        return False
    for idx in range(len(parts) - 1):
        if parts[idx] == "docs" and parts[idx + 1] == "data":
            return False
    fixture_books = os.environ.get("FIXTURE_BOOKS")
    if fixture_books:
        try:
            if norm.is_relative_to(Path(_raw_realpath(fixture_books))):
                return False
        except (OSError, ValueError):
            pass
    if "services" in parts:
        svc_idx = parts.index("services")
        tail = parts[svc_idx + 1:]
        if tail and (tail[0] in {"mode.json", "standby.json", "instances.json", "stop.json"} or tail[0] == "http-cache"):
            return False
    try:
        rel = norm.relative_to(_ROOT)
        if rel.parts and rel.parts[0] in _REPO_STATIC_SUBDIRS:
            return False
    except ValueError:
        pass
    if name == "config.json":
        parent = norm.parent
        if (_raw_is_file(parent / "qwenasr-model-identity.json")
                or _raw_is_file(parent / "model.safetensors")
                or _raw_is_file(parent / "model.safetensors.index.json")):
            return False
    # Private app state is exclusively ours. A library may be Documents,
    # a sync folder, or even a code checkout. Never infer ownership of a
    # physical file from its extension, basename or a directory listing.
    private = _active_db_path().parent
    if norm.is_relative_to(Path(_norm_dir_str(private))):
        return True
    paths = sys.modules.get("sonalore_app.paths")
    data = getattr(paths, "DATA_ROOT", None) or os.environ.get("SONALORE_DATA_DIR") or _ROOT
    settings = Path(os.environ.get("SONALORE_SETTINGS_PATH") or Path(data) / "app-settings.json")
    if name in (settings.name, settings.name + ".last-good"):
        settings_key = _norm_path_str(settings)
        if str(norm) in (settings_key, settings_key + ".last-good"):
            return True
    # Explicit writes from durable.py opt application-owned documents in.
    # Existing data from older builds remains addressable by its exact key.
    if internal and _classify_document(str(norm), name)[0] != "general":
        return True
    if not _raw_exists(norm, follow_symlinks=False) and get_db().contains_key(str(norm)):
        return True
    # Older builds could leave sidecars on disk after indexing the session.
    # Never infer that a physical session itself is ours just by scanning.
    info = _recording_document(norm)
    return bool(info and name != "session.json" and
                get_db().contains_key(str(info[1] / "session.json")))


_CLOCK_LOCK = threading.Lock()
_LAST_NS = 0


def _monotonic_ns(candidate: int | None = None) -> int:
    global _LAST_NS
    now = candidate if candidate is not None else time.time_ns()
    with _CLOCK_LOCK:
        if now <= _LAST_NS:
            now = _LAST_NS + 1
        _LAST_NS = now
        return now


_SESSION_FILES = {
    "session.json": "recording", "transcript.json": "recording", "课程来源.json": "recording",
    "classroom-chat.json": "chat", "classroom-notes.json": "chat",
    ".recording-discard.json": "recording_aux",
}
_SESSION_DIRS = {
    ".note-history": "note_history", ".refinement-checkpoints": "refinement",
    ".refinement-history": "refinement", ".correction-finalizations": "refinement",
    ".correction-decisions": "refinement", ".correction-verifications": "refinement",
}
_REVIEW_FILES = {"task.json", "materials.json", "history.json", "learning-scope.json",
                 "images.json", "proposed-note.json", "image-bindings.json", "transcript.json"}


def _recording_document(path: Path) -> tuple[str, Path] | None:
    """Recognize only application sidecars and return their owning session directory."""
    parent, name = path.parent, path.name
    if ".review-notes" in parent.parts:
        # The note writer snapshots its input. It must never replace the ASR transcript.
        package = next(folder for folder in path.parents if folder.name == ".review-notes")
        relative = path.relative_to(package).parts
        if ((len(relative) == 2 and (name in _REVIEW_FILES or re.fullmatch(r"coverage-part-\d+\.json", name)))
                or (len(relative) >= 3 and relative[1] in {"markdown-batches", "sessions"})):
            return "review_notes", package.parent
        return None
    if parent.name == ".course-chunks" and path.stem.isdecimal():
        return "course_chunks", parent.parent
    if parent.name in _SESSION_DIRS:
        return _SESSION_DIRS[parent.name], parent.parent
    if name in _SESSION_FILES:
        return _SESSION_FILES[name], parent
    return None


def _classify_document(doc_path: str, filename: str) -> tuple[str, str]:
    """Return (namespace, owner_id) for a normalized document path."""
    lower = doc_path.replace("\\", "/")
    if filename in {"app-settings.json", "app-settings.json.last-good", "settings.json", "settings.json.last-good"}:
        return "settings", filename
    if filename in {
        "ai-settings.json", "mineru-settings.json", "mineru-timing.json",
        "intelligence-settings.json", "knowledge-settings.json", "asr-settings.json",
        "ideashell-preferences.json", "courseware-auto.json", "note-library.json",
        "options.json", "import-rules.json", "registry-settings.json",
        ".sonalore-course.json", ".qwenasr-course.json",
    }:
        return "settings", filename
    if (filename in {"ai-provider-secrets.json", "intelligence-secrets.json", "asr-secrets.json", "accounts.json", "credentials.json", "identity.json", "keys.json", "secrets.json"}
            or filename.endswith("-oauth.json") or filename == "oauth.json"):
        return "secrets", filename
    if filename in {
        "ideashell-auto-push.json", "pdf-jobs.json", "completed-history.json",
        "recording-discards.json", "queue.json", "imports.json", "removed-queue-items.json",
        "operation.json",
    } or (filename == "jobs.json" and ("/uploads/" in lower or "/vga-slides/" in lower or "/private/" in lower or "/local-data/" in lower)):
        return "queue", filename
    info = _recording_document(Path(doc_path))
    if info:
        return info[0], str(info[1])
    if filename in {"asset.json", "question.json"} or (filename == "index.json" and (".sonalore-files" in lower or ".qwenasr-files" in lower)):
        return "course_asset", str(Path(doc_path).parent)
    if "/yuketang/" in lower:
        return "yuketang", filename
    return "general", filename


def _raw_iterdir_paths(directory: Path) -> list[Path]:
    out: list[Path] = []
    try:
        with _RAW_OS_SCANDIR(str(directory)) as it:
            for entry in it:
                out.append(directory / entry.name)
    except OSError:
        pass
    return out


def _recording_files(directory: Path):
    """Do not traverse course materials, attachments, or directory links."""
    for name in _SESSION_FILES:
        path = directory / name
        if not _raw_is_symlink(path) and _raw_is_file(path):
            yield path
    for name in (*_SESSION_DIRS, ".course-chunks", ".review-notes"):
        folder = directory / name
        if _raw_is_symlink(folder) or not _raw_is_dir(folder):
            continue
        stack = [folder]
        while stack:
            parent = stack.pop()
            for path in _raw_iterdir_paths(parent):
                if _raw_is_symlink(path):
                    continue
                if _raw_is_dir(path):
                    if name == ".review-notes" and (parent == folder or
                            path.relative_to(folder).parts[1] in {"markdown-batches", "sessions"}):
                        stack.append(path)
                elif path.suffix == ".json" and _raw_is_file(path):
                    info = _recording_document(path)
                    if info and info[1] == directory:
                        yield path


class UnifiedDatabase:
    """Thread-safe SQLite database storing all SonaLore JSON state and metadata."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            _RAW_OS_CHMOD(str(self.db_path.parent), 0o700)
        except OSError:
            pass
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError(f"资料库版本 {version} 较新，请升级 SonaLore 后再打开")
            if version < SCHEMA_VERSION and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='kv_documents'").fetchone():
                from .recovery_start import snapshot
                snapshot(conn, self.db_path.parent, "upgrade")
            conn.executescript(SCHEMA_SQL)
            _upgrade_schema(conn)
            self._conn = conn
            from .portable import rebind_copy
            rebind_copy(self, conn)
        except BaseException:
            self._conn = None
            conn.close()
            raise
        try:
            _RAW_OS_CHMOD(str(self.db_path), 0o600)
        except OSError:
            pass
        self._conn = conn
        return conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    def bind_library(self, settings, library_id, root):
        from .portable import register
        with self._lock:
            register(self, self._connect(), settings, library_id, root, self.db_path.parent)

    def snapshot(self):
        from .recovery_start import snapshot
        with self._lock:
            return snapshot(self._connect(), self.db_path.parent, "manual")

    def integrity(self):
        from .recovery_start import check_database
        with self._lock:
            conn = self._connect()
            check_database(conn)
            return conn.execute("PRAGMA user_version").fetchone()[0]

    def _sync_domain_tables(self, conn: sqlite3.Connection, doc_path: str, filename: str,
                            namespace: str, owner_id: str, parsed: Any, now: float) -> None:
        payload_str = json.dumps(parsed, ensure_ascii=False)
        if namespace == "settings":
            conn.execute(
                """
                INSERT OR REPLACE INTO settings_store(key, namespace, doc_path, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_path, filename, doc_path, payload_str, now),
            )
        elif namespace == "secrets":
            conn.execute(
                """
                INSERT OR REPLACE INTO secrets_store(key, namespace, doc_path, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_path, filename, doc_path, payload_str, now),
            )
        elif namespace == "queue":
            queue_name = filename.removesuffix(".json")
            conn.execute("DELETE FROM task_queues WHERE doc_path = ?", (doc_path,))
            if isinstance(parsed, list):
                for idx, item in enumerate(parsed):
                    item_id = str(item.get("id") if isinstance(item, dict) and item.get("id") else idx)
                    status = str(item.get("status") or item.get("state") or "") if isinstance(item, dict) else ""
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO task_queues(queue_name, item_id, status, doc_path, payload_json, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (queue_name, f"{doc_path}:{item_id}", status, doc_path, json.dumps(item, ensure_ascii=False), now),
                    )
            elif isinstance(parsed, dict):
                items = parsed.get("items") if isinstance(parsed.get("items"), list) else None
                if items is not None:
                    for idx, item in enumerate(items):
                        gid = str((item.get("group") or {}).get("id") if isinstance(item, dict) else idx) or str(idx)
                        status = str(item.get("state") or item.get("status") or "") if isinstance(item, dict) else ""
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO task_queues(queue_name, item_id, status, doc_path, payload_json, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (queue_name, f"{doc_path}:{gid}", status, doc_path, json.dumps(item, ensure_ascii=False), now),
                        )
                else:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO task_queues(queue_name, item_id, status, doc_path, payload_json, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (queue_name, doc_path, str(parsed.get("status") or ""), doc_path, payload_str, now),
                    )
        elif namespace == "recording":
            directory = owner_id
            if filename == "session.json" and isinstance(parsed, dict) and parsed.get("id"):
                rec_id = str(parsed["id"])
                note_obj = parsed.get("ai_note_summary")
                note_md = str(note_obj.get("summary") or "") if isinstance(note_obj, dict) else ""
                # A replaced directory can belong to a different recording. Clear
                # only that stale projection, never its original documents.
                conn.execute("DELETE FROM recordings WHERE directory = ? AND recording_id <> ?",
                             (directory, rec_id))
                conn.execute(
                    """
                    INSERT INTO recordings(
                        recording_id, category, title, status, kind, directory,
                        started_at, recorded_at, ended_at, updated_at, sample_count,
                        metadata_json, note_markdown, updated_epoch,
                        segments_json, source_manifest_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       coalesce((SELECT payload_json FROM kv_documents
                                 WHERE parent_dir=? AND filename='transcript.json' AND is_valid_json=1), '[]'),
                       (SELECT payload_json FROM kv_documents
                        WHERE parent_dir=? AND filename='课程来源.json' AND is_valid_json=1))
                    ON CONFLICT(recording_id) DO UPDATE SET
                        category=excluded.category, title=excluded.title, status=excluded.status,
                        kind=excluded.kind, directory=excluded.directory, started_at=excluded.started_at,
                        recorded_at=excluded.recorded_at, ended_at=excluded.ended_at,
                        updated_at=excluded.updated_at, sample_count=excluded.sample_count,
                        metadata_json=excluded.metadata_json, note_markdown=excluded.note_markdown,
                        updated_epoch=excluded.updated_epoch,
                        segments_json=CASE WHEN directory=excluded.directory THEN segments_json
                                           ELSE excluded.segments_json END,
                        source_manifest_json=CASE WHEN directory=excluded.directory THEN source_manifest_json
                                                  ELSE excluded.source_manifest_json END
                    """,
                    (
                        rec_id,
                        str(parsed.get("category") or "未分类"),
                        str(parsed.get("title") or ""),
                        str(parsed.get("status") or ""),
                        str(parsed.get("kind") or ""),
                        directory,
                        parsed.get("started_at"),
                        parsed.get("recorded_at"),
                        parsed.get("ended_at"),
                        parsed.get("updated_at"),
                        int(parsed.get("sample_count") or 0),
                        payload_str,
                        note_md,
                        now, directory, directory,
                    ),
                )
            elif filename == "transcript.json":
                conn.execute(
                    "UPDATE recordings SET segments_json = ?, updated_epoch = ? WHERE directory = ?",
                    (payload_str, now, directory),
                )
            elif filename == "课程来源.json":
                conn.execute(
                    "UPDATE recordings SET source_manifest_json = ?, updated_epoch = ? WHERE directory = ?",
                    (payload_str, now, directory),
                )
        elif namespace == "course_asset" and isinstance(parsed, dict):
            if filename in {"asset.json", "question.json"} and parsed.get("id"):
                asset_id = str(parsed["id"])
                cat = str(parsed.get("category") or Path(doc_path).parent.parent.parent.name or "未分类")
                conn.execute(
                    """
                    INSERT OR REPLACE INTO course_assets(category, asset_id, kind, title, directory, doc_path, asset_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cat,
                        asset_id,
                        str(parsed.get("kind") or filename.removesuffix(".json")),
                        str(parsed.get("title") or parsed.get("number") or asset_id),
                        owner_id,
                        doc_path,
                        payload_str,
                        now,
                    ),
                )
        elif namespace == "yuketang":
            parts = doc_path.replace("\\", "/").split("/yuketang/", 1)[-1].split("/")
            scope = "/".join(parts[:-1]) if len(parts) > 1 else "root"
            cid = parts[1] if len(parts) > 2 else ""
            item_id = Path(doc_path).stem
            conn.execute(
                """
                INSERT OR REPLACE INTO yuketang_store(scope, classroom_id, item_id, doc_path, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (scope, cid, item_id, doc_path, payload_str, now),
            )

    def _delete_from_domain_tables(self, conn: sqlite3.Connection, doc_path: str, filename: str, owner_id: str) -> None:
        conn.execute("DELETE FROM settings_store WHERE doc_path = ?", (doc_path,))
        conn.execute("DELETE FROM secrets_store WHERE doc_path = ?", (doc_path,))
        conn.execute("DELETE FROM task_queues WHERE doc_path = ?", (doc_path,))
        conn.execute("DELETE FROM course_assets WHERE doc_path = ?", (doc_path,))
        conn.execute("DELETE FROM yuketang_store WHERE doc_path = ?", (doc_path,))
        if str(Path(doc_path).parent) != owner_id:
            return  # A nested review transcript belongs to a note task, not the ASR projection.
        if filename == "session.json":
            conn.execute("DELETE FROM recordings WHERE directory = ?", (owner_id,))
        elif filename == "transcript.json":
            conn.execute("UPDATE recordings SET segments_json = '[]' WHERE directory = ?", (owner_id,))
        elif filename == "课程来源.json":
            conn.execute("UPDATE recordings SET source_manifest_json = NULL WHERE directory = ?", (owner_id,))

    def ensure_migrated_file(self, path: str | os.PathLike, *, commit: bool = True) -> bool:
        """If a physical JSON file exists on disk at ``path``, import it into SQLite and unlink it."""
        if _raw_is_symlink(path) or not _raw_is_file(path):
            return False
        with self._lock:
            try:
                raw = _raw_read_bytes(path)
                st = _RAW_OS_STAT(os.fspath(path))
            except OSError:
                return False
            self._write_raw_locked(
                _norm_path_str(path),
                raw,
                mode=st.st_mode & 0o777,
                mtime_ns=st.st_mtime_ns,
                preserve_mtime=True,
                commit=commit,
            )
            if commit:
                _raw_unlink_safe(path)
            return True

    def adopt_recording(self, directory: Path, metadata: dict) -> None:
        """Reclaim a restored session as one transaction, only after an explicit load."""
        session = directory / "session.json"
        if (not _raw_is_file(session) or _raw_is_symlink(session) or _raw_is_symlink(directory)
                or not isinstance(metadata, dict) or not metadata.get("id")
                or metadata.get("kind") not in ("microphone", "upload")
                or not is_managed_json_path(session, internal=True)):
            return
        with self._lock:
            if not _raw_is_file(session):
                return
            migrated = []
            conn = self._connect()
            with conn:
                for path in _recording_files(directory):
                    if not is_managed_json_path(path, internal=True):
                        continue
                    before = _RAW_OS_LSTAT(path)
                    existing = conn.execute("SELECT raw_bytes FROM kv_documents WHERE doc_path=?",
                                            (_norm_path_str(path),)).fetchone()
                    if existing is not None and existing[0] != _raw_read_bytes(path):
                        raise FileExistsError(f"数据库中已有不同版本的课次文件 {path}")
                    if not self.ensure_migrated_file(path, commit=False):
                        raise OSError(f"无法读入恢复的课次文件 {path}")
                    migrated.append((path, before))
            for path, before in migrated:
                # A sync provider may replace a file during the transaction.
                with contextlib.suppress(FileNotFoundError):
                    after = _RAW_OS_LSTAT(path)
                    if (os.path.samestat(before, after) and before.st_size == after.st_size
                            and before.st_mtime_ns == after.st_mtime_ns):
                        _raw_unlink_safe(path)

    def ensure_migrated_dir(self, directory: str | os.PathLike, *, recursive: bool = False) -> int:
        """Scan ``directory`` on disk and migrate any managed JSON files into SQLite."""
        if _raw_is_symlink(directory) or not _raw_is_dir(directory):
            return 0
        d = Path(directory)
        migrated_paths: list[Path] = []
        with self._lock:
            conn = self._connect()
            with conn:
                stack = [d]
                while stack:
                    cur = stack.pop()
                    for child in _raw_iterdir_paths(cur):
                        if _raw_is_symlink(child):
                            continue
                        if _raw_is_dir(child):
                            if recursive and child.name not in _EXCLUDED_DIR_PARTS:
                                stack.append(child)
                        elif _raw_is_file(child) and is_managed_json_path(child):
                            if self.ensure_migrated_file(child, commit=False):
                                migrated_paths.append(child)
            for p in migrated_paths:
                _raw_unlink_safe(p)
        return len(migrated_paths)

    def _write_raw_locked(self, doc_path: str, raw: bytes, *, mode: int | None = None,
                          mtime_ns: int | None = None, preserve_mtime: bool = False,
                          commit: bool = True) -> None:
        conn = self._connect()
        p = Path(doc_path)
        parent_dir = _norm_dir_str(p.parent)
        filename = p.name
        namespace, owner_id = _classify_document(doc_path, filename)
        now = time.time()
        stamp_ns = int(mtime_ns) if (preserve_mtime and mtime_ns is not None) else _monotonic_ns(mtime_ns)
        parsed = None
        is_valid = 0
        payload_json = ""
        try:
            text = raw.decode("utf-8")
            parsed = json.loads(text)
            is_valid = 1
            payload_json = text
        except (UnicodeDecodeError, ValueError):
            pass

        if mode is None:
            existing = conn.execute(
                "SELECT mode FROM kv_documents WHERE doc_path = ?", (doc_path,)
            ).fetchone()
            mode = int(existing["mode"]) if existing else 0o600

        def _do_write() -> None:
            conn.execute(
                """
                INSERT INTO kv_documents(
                    doc_path, parent_dir, filename, namespace, owner_id,
                    payload_json, raw_bytes, is_valid_json, mode, mtime_ns, size_bytes, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_path) DO UPDATE SET
                    parent_dir = excluded.parent_dir,
                    filename = excluded.filename,
                    namespace = excluded.namespace,
                    owner_id = excluded.owner_id,
                    payload_json = excluded.payload_json,
                    raw_bytes = excluded.raw_bytes,
                    is_valid_json = excluded.is_valid_json,
                    mode = excluded.mode,
                    mtime_ns = excluded.mtime_ns,
                    size_bytes = excluded.size_bytes,
                    updated_at = excluded.updated_at
                """,
                (
                    doc_path, parent_dir, filename, namespace, owner_id,
                    payload_json, sqlite3.Binary(raw), is_valid, mode & 0o777,
                    stamp_ns, len(raw), now,
                ),
            )
            if is_valid:
                try:
                    self._sync_domain_tables(conn, doc_path, filename, namespace, owner_id, parsed, now)
                except sqlite3.IntegrityError:
                    logging.exception("无法更新 %s 索引，保留原始文档", namespace)
                    if namespace == "recording":
                        raise
            elif namespace == "recording":
                self._delete_from_domain_tables(conn, doc_path, filename, owner_id)

        if commit:
            with conn:
                _do_write()
        else:
            _do_write()

    def write_bytes(self, path: str | os.PathLike, data: bytes, *, mode: int | None = None,
                    require_parent: bool = False) -> None:
        p = Path(path)
        doc_path = _norm_path_str(p)
        with self._lock:
            parent = p.parent
            if require_parent:
                if not _raw_is_dir(parent) and not self.has_dir(parent):
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(p))
            else:
                os.makedirs(str(parent), exist_ok=True)
            self._write_raw_locked(doc_path, bytes(data), mode=mode)
            if not _raw_is_symlink(p) and _raw_is_file(p):
                _raw_unlink_safe(p)

    def write_recording(self, directory: Path, metadata: dict, segments: list) -> None:
        """Publish the recovery cursor, outstanding work and its text together."""
        docs = [(directory / name, json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8"))
                for name, value in (("session.json", metadata), ("transcript.json", segments))]
        with self._lock:
            directory.mkdir(parents=True, exist_ok=True)
            conn = self._connect()
            with conn:
                for path, raw in docs:
                    self._write_raw_locked(_norm_path_str(path), raw, commit=False)
            for path, _ in docs:
                if not _raw_is_symlink(path) and _raw_is_file(path):
                    _raw_unlink_safe(path)

    def write_json(self, path: str | os.PathLike, value: Any, *, mode: int | None = None) -> None:
        raw = json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8")
        self.write_bytes(path, raw, mode=mode, require_parent=False)

    def read_bytes(self, path: str | os.PathLike) -> bytes:
        self.ensure_migrated_file(path)
        doc_path = _norm_path_str(path)
        with self._lock:
            row = self._connect().execute(
                "SELECT raw_bytes FROM kv_documents WHERE doc_path = ?", (doc_path,)
            ).fetchone()
            if row is None:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
            return bytes(row["raw_bytes"])

    def read_json(self, path: str | os.PathLike) -> Any:
        raw = self.read_bytes(path)
        return json.loads(raw.decode("utf-8"))

    def has_document(self, path: str | os.PathLike) -> bool:
        self.ensure_migrated_file(path)
        return self.contains_key(_norm_path_str(path))

    def contains_key(self, doc_path: str) -> bool:
        """Read-only membership check. Never adopt an unrelated disk file."""
        with self._lock:
            if self._conn is None and not _raw_is_file(self.db_path):
                return False
            row = self._connect().execute(
                "SELECT 1 FROM kv_documents WHERE doc_path = ? LIMIT 1", (doc_path,)
            ).fetchone()
            return row is not None

    def has_dir(self, directory: str | os.PathLike) -> bool:
        norm_d = _norm_dir_str(directory)
        prefix, limit = _child_bounds(norm_d)
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                """
                SELECT 1 FROM kv_documents WHERE parent_dir = ?
                UNION ALL
                SELECT 1 FROM kv_documents WHERE parent_dir >= ? AND parent_dir < ?
                LIMIT 1
                """,
                (norm_d, prefix, limit),
            ).fetchone()
            return row is not None

    def delete_document(self, path: str | os.PathLike) -> bool:
        self.ensure_migrated_file(path)
        doc_path = _norm_path_str(path)
        filename = Path(doc_path).name
        _, owner_id = _classify_document(doc_path, filename)
        with self._lock:
            conn = self._connect()
            with conn:
                cur = conn.execute("DELETE FROM kv_documents WHERE doc_path = ?", (doc_path,))
                self._delete_from_domain_tables(conn, doc_path, filename, owner_id)
                return cur.rowcount > 0

    def chmod_document(self, path: str | os.PathLike, mode: int) -> None:
        self.ensure_migrated_file(path)
        doc_path = _norm_path_str(path)
        with self._lock:
            conn = self._connect()
            with conn:
                cur = conn.execute(
                    "UPDATE kv_documents SET mode = ? WHERE doc_path = ?",
                    (mode & 0o777, doc_path),
                )
                if cur.rowcount == 0 and not _raw_exists(path):
                    raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))

    def stat_document(self, path: str | os.PathLike) -> os.stat_result:
        self.ensure_migrated_file(path)
        doc_path = _norm_path_str(path)
        with self._lock:
            row = self._connect().execute(
                "SELECT rowid, mode, mtime_ns, size_bytes FROM kv_documents INDEXED BY idx_kv_stat WHERE doc_path = ?",
                (doc_path,),
            ).fetchone()
            if row is None:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
            mode = stat_module.S_IFREG | (int(row["mode"]) & 0o777)
            mtime_ns = int(row["mtime_ns"])
            mtime_sec = mtime_ns / 1_000_000_000
            size = int(row["size_bytes"])
            ino = int(row["rowid"])
            uid = os.getuid() if hasattr(os, "getuid") else 0
            gid = os.getgid() if hasattr(os, "getgid") else 0
            return os.stat_result(
                (mode, ino, -1, 1, uid, gid, size, mtime_sec, mtime_sec, mtime_sec),
                {"st_atime_ns": mtime_ns, "st_mtime_ns": mtime_ns, "st_ctime_ns": mtime_ns},
            )

    def list_direct_children(self, directory: str | os.PathLike) -> list[tuple[str, bool]]:
        """Return [(child_name, is_dir), ...] for virtual documents under ``directory``."""
        norm_d = _norm_dir_str(directory)
        prefix, limit = _child_bounds(norm_d)
        prefix_len = len(prefix)
        result: dict[str, bool] = {}
        with self._lock:
            conn = self._connect()
            for row in conn.execute(
                "SELECT filename FROM kv_documents WHERE parent_dir = ?", (norm_d,)
            ):
                result[str(row["filename"])] = False
            for row in conn.execute(
                "SELECT DISTINCT parent_dir FROM kv_documents WHERE (parent_dir >= ? AND parent_dir < ?)",
                (prefix, limit),
            ):
                sub = str(row["parent_dir"])[prefix_len:]
                first = re.split(r"[\\/]", sub, maxsplit=1)[0]
                if first and first not in result:
                    result[first] = True
        return sorted(result.items())

    def query_under_dir(self, directory: str | os.PathLike, *,
                        exact_filename: str | None = None) -> list[tuple[str, tuple[str, ...], Path]]:
        """Return [(doc_path_str, rel_parts, constructed_path), ...] at or below ``directory``."""
        norm_d = _norm_dir_str(directory)
        prefix, limit = _child_bounds(norm_d)
        with self._lock:
            if exact_filename:
                rows = self._connect().execute(
                    """
                    SELECT doc_path FROM kv_documents
                    WHERE filename = ? AND parent_dir = ?
                    UNION ALL
                    SELECT doc_path FROM kv_documents
                    WHERE filename = ? AND parent_dir >= ? AND parent_dir < ?
                    ORDER BY doc_path
                    """,
                    (exact_filename, norm_d, exact_filename, prefix, limit),
                ).fetchall()
            else:
                rows = self._connect().execute(
                    """
                    SELECT doc_path FROM kv_documents
                    WHERE parent_dir = ?
                    UNION ALL
                    SELECT doc_path FROM kv_documents
                    WHERE parent_dir >= ? AND parent_dir < ?
                    ORDER BY doc_path
                    """,
                    (norm_d, prefix, limit),
                ).fetchall()
        base = Path(directory)
        base_norm = Path(norm_d)
        results: list[tuple[str, tuple[str, ...], Path]] = []
        for row in rows:
            dp_str = str(row["doc_path"])
            dp = Path(dp_str)
            try:
                rel = dp.relative_to(base_norm)
                results.append((dp_str, rel.parts, base / rel))
            except ValueError:
                results.append((dp_str, (), dp))
        return results

    def relocate_prefix(self, old_path: str | os.PathLike, new_path: str | os.PathLike) -> int:
        """Move a single virtual document or an entire directory prefix inside SQLite."""
        old_doc = _norm_path_str(old_path)
        new_doc = _norm_path_str(new_path)
        old_dir = _norm_dir_str(old_path)
        new_dir = _norm_dir_str(new_path)
        prefix, limit = _child_bounds(old_dir)
        moved = 0
        with self._lock:
            conn = self._connect()
            with conn:
                row = conn.execute(
                    "SELECT raw_bytes, mode, mtime_ns FROM kv_documents WHERE doc_path = ?", (old_doc,)
                ).fetchone()
                if row is not None:
                    old_name = Path(old_doc).name
                    _, old_owner = _classify_document(old_doc, old_name)
                    conn.execute("DELETE FROM kv_documents WHERE doc_path = ?", (old_doc,))
                    self._delete_from_domain_tables(conn, old_doc, old_name, old_owner)
                    self._write_raw_locked(
                        new_doc,
                        bytes(row["raw_bytes"]),
                        mode=int(row["mode"]),
                        mtime_ns=int(row["mtime_ns"]),
                        preserve_mtime=True, commit=False,
                    )
                    moved += 1

                sub_rows = conn.execute(
                    """
                    SELECT doc_path, raw_bytes, mode, mtime_ns FROM kv_documents
                    WHERE parent_dir = ? OR (parent_dir >= ? AND parent_dir < ?)
                    """,
                    (old_dir, prefix, limit),
                ).fetchall()
                for sub in sub_rows:
                    src_dp = str(sub["doc_path"])
                    suffix = src_dp[len(old_dir):]
                    dst_dp = new_dir + suffix
                    src_name = Path(src_dp).name
                    _, src_owner = _classify_document(src_dp, src_name)
                    conn.execute("DELETE FROM kv_documents WHERE doc_path = ?", (src_dp,))
                    self._delete_from_domain_tables(conn, src_dp, src_name, src_owner)
                    self._write_raw_locked(
                        dst_dp,
                        bytes(sub["raw_bytes"]),
                        mode=int(sub["mode"]),
                        mtime_ns=int(sub["mtime_ns"]),
                        preserve_mtime=True, commit=False,
                    )
                    moved += 1
        return moved

    def export_tree(self, directory: Path) -> None:
        """Hand a complete, portable recording back to the OS trash."""
        with self._lock:
            created = []
            try:
                for key, _, path in self.query_under_dir(directory):
                    if _norm_path_str(path) != key or not _raw_is_dir(path.parent):
                        raise OSError("录音子目录已移动，请重新加载资料库")
                    row = self._connect().execute(
                        "SELECT raw_bytes, mode, mtime_ns FROM kv_documents WHERE doc_path=?", (key,)
                    ).fetchone()
                    # Use the real OS calls. A filesystem restore must work
                    # outside this Python process, including after a restart.
                    fd = _RAW_OS_OPEN(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                      getattr(os, "O_BINARY", 0), 0o600)
                    created.append(path)
                    with os.fdopen(fd, "wb") as out:
                        out.write(row["raw_bytes"])
                        out.flush()
                        os.fsync(out.fileno())
                    stamp = int(row["mtime_ns"])
                    os.utime(path, ns=(stamp, stamp))
                    _RAW_OS_CHMOD(path, int(row["mode"]) & 0o777)
                self.delete_prefix(directory)
            except BaseException:
                for path in created:
                    _raw_unlink_safe(path)
                raise

    def delete_prefix(self, directory: str | os.PathLike) -> int:
        """Delete all virtual documents inside ``directory``."""
        old_dir = _norm_dir_str(directory)
        prefix, limit = _child_bounds(old_dir)
        with self._lock:
            # Cleanup can run after the data directory is already gone.
            if self._conn is None and not _raw_is_file(self.db_path):
                return 0
            conn = self._connect()
            with conn:
                rows = conn.execute(
                    """
                    SELECT doc_path FROM kv_documents
                    WHERE parent_dir = ? OR (parent_dir >= ? AND parent_dir < ?)
                    """,
                    (old_dir, prefix, limit),
                ).fetchall()
                for row in rows:
                    dp = str(row["doc_path"])
                    name = Path(dp).name
                    _, owner = _classify_document(dp, name)
                    self._delete_from_domain_tables(conn, dp, name, owner)
                cur = conn.execute(
                    """
                    DELETE FROM kv_documents
                    WHERE parent_dir = ? OR (parent_dir >= ? AND parent_dir < ?)
                    """,
                    (old_dir, prefix, limit),
                )
                return cur.rowcount

    def stats_summary(self) -> dict[str, int]:
        """Return row counts across all unified tables."""
        with self._lock:
            conn = self._connect()
            tables = (
                "settings_store",
                "secrets_store",
                "task_queues",
                "recordings",
                "course_assets",
                "yuketang_store",
                "kv_documents",
            )
            return {
                t: int(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                for t in tables
            }


_DB_INSTANCES: dict[str, UnifiedDatabase] = {}
_DB_GUARD = threading.RLock()


def _active_db_path() -> Path:
    from . import paths as _paths_mod
    return Path(_paths_mod.PRIVATE_ROOT) / "sonalore.db"


def get_db(db_path: Path | None = None) -> UnifiedDatabase:
    target = Path(db_path) if db_path is not None else _active_db_path()
    key = _norm_path_str(target)
    with _DB_GUARD:
        instance = _DB_INSTANCES.get(key)
        if instance is None:
            instance = UnifiedDatabase(Path(key))
            _DB_INSTANCES[key] = instance
        return instance


class _DBWriteTextStream(io.StringIO):
    def __init__(self, target: Path, encoding: str = "utf-8") -> None:
        super().__init__()
        self._target = target
        self._encoding = encoding

    def close(self) -> None:
        if not self.closed:
            data = self.getvalue().encode(self._encoding)
            get_db().write_bytes(self._target, data)
        super().close()


class _DBWriteBytesStream(io.BytesIO):
    def __init__(self, target: Path) -> None:
        super().__init__()
        self._target = target

    def close(self) -> None:
        if not self.closed:
            get_db().write_bytes(self._target, self.getvalue())
        super().close()


def _match_glob_parts(rel_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    if not pat_parts:
        return not rel_parts
    if pat_parts[0] == "**":
        if _match_glob_parts(rel_parts, pat_parts[1:]):
            return True
        return bool(rel_parts) and _match_glob_parts(rel_parts[1:], pat_parts)
    if not rel_parts:
        return False
    if not fnmatch.fnmatchcase(rel_parts[0], pat_parts[0]):
        return False
    return _match_glob_parts(rel_parts[1:], pat_parts[1:])


# ---------------------------------------------------------------------------
# Virtualized pathlib.Path / os / shutil methods for managed JSON documents
# ---------------------------------------------------------------------------

def _hook_path_exists(self: Path, *, follow_symlinks: bool = True) -> bool:
    if _raw_is_symlink(self):
        return _raw_exists(self, follow_symlinks=follow_symlinks)
    if is_managed_json_path(self):
        return get_db().has_document(self)
    if _raw_exists(self, follow_symlinks=follow_symlinks):
        return True
    return get_db().has_dir(self)


def _hook_path_is_file(self: Path, *, follow_symlinks: bool = True) -> bool:
    if _raw_is_symlink(self):
        return _raw_is_file(self) if follow_symlinks else False
    if is_managed_json_path(self):
        return get_db().has_document(self)
    return _raw_is_file(self)


def _hook_path_is_dir(self: Path, *, follow_symlinks: bool = True) -> bool:
    if _raw_is_symlink(self):
        return _raw_is_dir(self) if follow_symlinks else False
    if is_managed_json_path(self):
        return False
    if _raw_is_dir(self):
        return True
    return get_db().has_dir(self)


def _hook_path_read_bytes(self: Path) -> bytes:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        return get_db().read_bytes(self)
    return _RAW_PATH_READ_BYTES(self)


def _hook_path_read_text(self: Path, encoding: str | None = None, errors: str | None = None) -> str:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        raw = get_db().read_bytes(self)
        return raw.decode(encoding or "utf-8", errors=errors or "strict")
    return _RAW_PATH_READ_TEXT(self, encoding=encoding, errors=errors)


def _hook_path_write_bytes(self: Path, data: bytes) -> int:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        raw = bytes(data)
        get_db().write_bytes(self, raw, require_parent=True)
        return len(raw)
    return _RAW_PATH_WRITE_BYTES(self, data)


def _hook_path_write_text(self: Path, data: str, encoding: str | None = None,
                          errors: str | None = None, newline: str | None = None) -> int:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        if not isinstance(data, str):
            raise TypeError(f"data must be str, not {type(data).__name__}")
        raw = data.encode(encoding or "utf-8", errors=errors or "strict")
        get_db().write_bytes(self, raw, require_parent=True)
        return len(data)
    return _RAW_PATH_WRITE_TEXT(self, data, encoding=encoding, errors=errors, newline=newline)


def _hook_path_unlink(self: Path, missing_ok: bool = False) -> None:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        deleted = get_db().delete_document(self)
        _raw_unlink_safe(self)
        if not deleted and not missing_ok:
            raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(self))
        return
    _RAW_PATH_UNLINK(self, missing_ok=missing_ok)


def _hook_path_stat(self: Path, *, follow_symlinks: bool = True) -> os.stat_result:
    if follow_symlinks and not _raw_is_symlink(self) and is_managed_json_path(self):
        return get_db().stat_document(self)
    return _RAW_OS_STAT(os.fspath(self), follow_symlinks=follow_symlinks)


def _hook_path_lstat(self: Path) -> os.stat_result:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        return get_db().stat_document(self)
    return _RAW_OS_LSTAT(os.fspath(self))


def _hook_path_chmod(self: Path, mode: int, *, follow_symlinks: bool = True) -> None:
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        get_db().chmod_document(self, mode)
        return
    _RAW_PATH_CHMOD(self, mode, follow_symlinks=follow_symlinks)


def _hook_path_open(self: Path, mode: str = "r", buffering: int = -1,
                    encoding: str | None = None, errors: str | None = None,
                    newline: str | None = None):
    if not _raw_is_symlink(self) and is_managed_json_path(self):
        if "r" in mode and "+" not in mode:
            raw = get_db().read_bytes(self)
            if "b" in mode:
                return io.BytesIO(raw)
            return io.StringIO(raw.decode(encoding or "utf-8", errors=errors or "strict"))
        if any(m in mode for m in ("w", "x")) and "+" not in mode:
            if "x" in mode and get_db().has_document(self):
                raise FileExistsError(errno.EEXIST, "File exists", str(self))
            if "b" in mode:
                return _DBWriteBytesStream(self)
            return _DBWriteTextStream(self, encoding=encoding or "utf-8")
    return _RAW_PATH_OPEN(self, mode=mode, buffering=buffering, encoding=encoding, errors=errors, newline=newline)


def _hook_path_iterdir(self: Path):
    db = get_db()
    seen: set[str] = set()
    has_any = _raw_is_dir(self)
    if has_any:
        for item in _raw_iterdir_paths(self):
            if not _raw_is_symlink(item) and _raw_is_file(item) and is_managed_json_path(item):
                db.ensure_migrated_file(item)
                seen.add(item.name)
                yield item
                continue
            seen.add(item.name)
            yield item
    virtual_children = db.list_direct_children(self)
    if not has_any and not virtual_children:
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(self))
    for name, _ in virtual_children:
        if name not in seen:
            seen.add(name)
            yield self / name


def _hook_path_glob(self: Path, pattern: str, **kwargs):
    if not pattern:
        raise ValueError(f"Unacceptable pattern: {pattern!r}")
    db = get_db()
    pat_parts = tuple(p for p in re.split(r"[\\/]+", pattern) if p and p != ".")
    seen: set[str] = set()
    leaf_pat = pat_parts[-1] if pat_parts else ""
    # A sync client or file manager may restore files after the first scan.
    # Only visit matching disk paths, then merge indexed virtual matches.
    if _raw_is_dir(self):
        for item in _RAW_PATH_GLOB(self, pattern, **kwargs):
            if not _raw_is_symlink(item) and _raw_is_file(item) and is_managed_json_path(item):
                db.ensure_migrated_file(item)
            norm_k = _norm_path_str(item)
            if norm_k not in seen:
                seen.add(norm_k)
                yield item
    exact_leaf = (
        leaf_pat
        if (leaf_pat.endswith((".json", ".json.last-good")) and not any(ch in leaf_pat for ch in "*?["))
        else None
    )
    check_intermediate_dirs = not leaf_pat.endswith((".json", ".json.last-good"))
    for norm_v, rel_parts, vpath in db.query_under_dir(self, exact_filename=exact_leaf):
        if norm_v in seen or not rel_parts:
            continue
        if _match_glob_parts(rel_parts, pat_parts):
            seen.add(norm_v)
            yield vpath
        if check_intermediate_dirs:
            for depth in range(1, len(rel_parts)):
                sub_rel = rel_parts[:depth]
                sub_path = self.joinpath(*sub_rel)
                norm_sub = _norm_dir_str(sub_path)
                if norm_sub not in seen and _match_glob_parts(sub_rel, pat_parts):
                    seen.add(norm_sub)
                    yield sub_path


def _hook_path_rglob(self: Path, pattern: str, **kwargs):
    clean = pattern.lstrip("/\\")
    full_pattern = f"**/{clean}" if clean else "**"
    return _hook_path_glob(self, full_pattern, **kwargs)


def _hook_os_replace(src, dst, *args, **kwargs) -> None:
    if args or kwargs:
        return _RAW_OS_REPLACE(src, dst, *args, **kwargs)
    if str(src).endswith(".db-atomic-check.tmp") and not _raw_exists(src, follow_symlinks=False):
        return
    src_p, dst_p = Path(src), Path(dst)
    if is_managed_json_path(dst_p) and not _raw_is_symlink(src_p) and _raw_is_file(src_p):
        raw = _raw_read_bytes(src_p)
        st = _RAW_OS_STAT(os.fspath(src_p))
        get_db().write_bytes(dst_p, raw, mode=st.st_mode & 0o777)
        _raw_unlink_safe(src_p)
        return
    if is_managed_json_path(src_p) and get_db().has_document(src_p):
        if is_managed_json_path(dst_p):
            get_db().relocate_prefix(src_p, dst_p)
            return
        raw = get_db().read_bytes(src_p)
        _raw_write_bytes(dst_p, raw)
        get_db().delete_document(src_p)
        return
    if _raw_exists(src_p, follow_symlinks=False):
        tree = _raw_is_dir(src_p) and not _raw_is_symlink(src_p)
        _RAW_OS_REPLACE(src, dst)
        if tree:
            get_db().relocate_prefix(src_p, dst_p)
        return
    if get_db().has_dir(src_p):
        get_db().relocate_prefix(src_p, dst_p)
        return
    _RAW_OS_REPLACE(src, dst)


def _hook_path_replace(self: Path, target: str | os.PathLike) -> Path:
    _hook_os_replace(self, target)
    return Path(target)


def _hook_path_rename(self: Path, target: str | os.PathLike) -> Path:
    _hook_os_replace(self, target)
    return Path(target)


def _hook_path_rmdir(self: Path) -> None:
    if get_db().has_dir(self):
        raise OSError(errno.ENOTEMPTY, "Directory not empty", str(self))
    _RAW_OS_RMDIR(os.fspath(self))


def _hook_os_stat(path, *args, **kwargs):
    if getattr(_IN_RAW_CALL, "active", False):
        return _RAW_OS_STAT(path, *args, **kwargs)
    if not isinstance(path, int) and not args:
        raw = os.fspath(path)
        if isinstance(raw, str) and (raw.endswith(".json") or raw.endswith(".json.last-good")):
            follow = kwargs.get("follow_symlinks", True)
            if follow and not _raw_is_symlink(raw) and is_managed_json_path(raw):
                return get_db().stat_document(raw)
    return _RAW_OS_STAT(path, *args, **kwargs)


def _hook_os_lstat(path, *args, **kwargs):
    if getattr(_IN_RAW_CALL, "active", False):
        return _RAW_OS_LSTAT(path, *args, **kwargs)
    if not isinstance(path, int) and not args and not kwargs:
        raw = os.fspath(path)
        if isinstance(raw, str) and (raw.endswith(".json") or raw.endswith(".json.last-good")):
            if not _raw_is_symlink(raw) and is_managed_json_path(raw):
                return get_db().stat_document(raw)
    return _RAW_OS_LSTAT(path, *args, **kwargs)


def _hook_os_chmod(path, mode, *args, **kwargs):
    if not getattr(_IN_RAW_CALL, "active", False) and not isinstance(path, int) and not args and not kwargs:
        raw = os.fspath(path)
        if isinstance(raw, str) and (raw.endswith(".json") or raw.endswith(".json.last-good")):
            if not _raw_is_symlink(raw) and is_managed_json_path(raw):
                get_db().chmod_document(raw, mode)
                return
    return _RAW_OS_CHMOD(path, mode, *args, **kwargs)


def _hook_os_unlink(path, *args, **kwargs):
    if not getattr(_IN_RAW_CALL, "active", False) and not isinstance(path, int) and not args and not kwargs:
        raw = os.fspath(path)
        if isinstance(raw, str) and (raw.endswith(".json") or raw.endswith(".json.last-good")):
            if not _raw_is_symlink(raw) and is_managed_json_path(raw):
                _hook_path_unlink(Path(raw), missing_ok=False)
                return
    return _RAW_OS_UNLINK(path, *args, **kwargs)


def _hook_os_path_exists(path) -> bool:
    if getattr(_IN_RAW_CALL, "active", False) or isinstance(path, int):
        return _raw_exists(path)
    raw = os.fsdecode(path)
    # Path("") means "."; os.path.exists("") must remain false.
    return bool(raw) and _hook_path_exists(Path(raw))


def _hook_os_path_lexists(path) -> bool:
    if getattr(_IN_RAW_CALL, "active", False) or isinstance(path, int):
        return _raw_exists(path, follow_symlinks=False)
    raw = os.fsdecode(path)
    if not raw:
        return False
    p = Path(raw)
    if _raw_is_symlink(p):
        return True
    return _hook_path_exists(p)


def _hook_os_path_isfile(path) -> bool:
    if getattr(_IN_RAW_CALL, "active", False) or isinstance(path, int):
        return _raw_is_file(path)
    raw = os.fsdecode(path)
    return bool(raw) and _hook_path_is_file(Path(raw))


def _hook_os_path_isdir(path) -> bool:
    if getattr(_IN_RAW_CALL, "active", False) or isinstance(path, int):
        return _raw_is_dir(path)
    raw = os.fsdecode(path)
    return bool(raw) and _hook_path_is_dir(Path(raw))


def _hook_os_walk(top, topdown: bool = True, onerror=None, followlinks: bool = False):
    if getattr(_IN_RAW_CALL, "active", False):
        yield from _RAW_OS_WALK(top, topdown=topdown, onerror=onerror, followlinks=followlinks)
        return
    top_path = Path(top)
    is_str = isinstance(top, str)
    db = get_db()

    visited_norm_dirs: set[str] = set()

    def _emit_dir(current_path: Path):
        norm_c = _norm_dir_str(current_path)
        if norm_c in visited_norm_dirs:
            return
        visited_norm_dirs.add(norm_c)
        real_dirs: list[str] = []
        real_files: list[str] = []
        if _raw_is_dir(current_path):
            try:
                with _RAW_OS_SCANDIR(str(current_path)) as it:
                    entries = list(it)
            except OSError as exc:
                if onerror is not None:
                    onerror(exc)
                return
            for entry in entries:
                name = entry.name
                child = current_path / name
                if _raw_is_symlink(child):
                    if _raw_is_dir(child):
                        real_dirs.append(name)
                    else:
                        real_files.append(name)
                elif _raw_is_dir(child):
                    real_dirs.append(name)
                elif _raw_is_file(child):
                    if is_managed_json_path(child):
                        db.ensure_migrated_file(child)
                    real_files.append(name)
        v_children = db.list_direct_children(current_path)
        dir_set = set(real_dirs)
        file_set = set(real_files)
        for v_name, v_is_dir in v_children:
            if v_is_dir:
                if v_name not in dir_set and v_name not in file_set:
                    real_dirs.append(v_name)
                    dir_set.add(v_name)
            else:
                if v_name not in file_set:
                    real_files.append(v_name)
                    file_set.add(v_name)
        dirs_list = sorted(real_dirs)
        files_list = sorted(real_files)
        root_out = str(current_path) if is_str else current_path
        if topdown:
            yield root_out, dirs_list, files_list
        for d_name in dirs_list:
            sub = current_path / d_name
            if not followlinks and _raw_is_symlink(sub):
                continue
            yield from _emit_dir(sub)
        if not topdown:
            yield root_out, dirs_list, files_list

    if _raw_is_dir(top_path) or db.has_dir(top_path):
        yield from _emit_dir(top_path)


@contextlib.contextmanager
def _physical_tree():
    previous = getattr(_IN_RAW_CALL, "active", False)
    _IN_RAW_CALL.active = True
    try:
        yield
    finally:
        _IN_RAW_CALL.active = previous


def _move_tree(db: UnifiedDatabase, source: Path, target: Path, copy_function) -> None:
    """Move the disk tree and virtual children without a destructive EXDEV fallback."""
    if _raw_exists(target, follow_symlinks=False) or db.has_dir(target):
        raise shutil.Error(f"目标目录已存在：{target}")
    if Path(_norm_dir_str(target)).is_relative_to(Path(_norm_dir_str(source))):
        raise shutil.Error("不能将目录移动到自身内部")
    if not _raw_is_dir(target.parent):
        target.parent.mkdir(parents=True, exist_ok=True)
    try:
        _RAW_OS_RENAME(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise
    else:
        try:
            db.relocate_prefix(source, target)
        except BaseException:
            _RAW_OS_RENAME(target, source)
            raise
        return

    # shutil.move's cross-device fallback calls rmtree(source) before
    # returning. Our rmtree hook would remove the only copy of the JSON.
    # Reserve the destination first: cleanup must never remove a directory
    # another process created between our existence check and the copy.
    target.mkdir()
    try:
        with _physical_tree():
            shutil.copytree(source, target, symlinks=True, copy_function=copy_function,
                            dirs_exist_ok=True)
        db.relocate_prefix(source, target)
    except BaseException:
        with _physical_tree():
            _RAW_SHUTIL_RMTREE(target)
        raise
    with _physical_tree():
        try:
            _RAW_SHUTIL_RMTREE(source)
        except OSError:
            # The target is now authoritative. Never roll back over a
            # partially removed source directory.
            logging.warning("资料已迁移，原目录未完全清理：%s", source, exc_info=True)


def _hook_shutil_move(src, dst, copy_function=shutil.copy2):
    src_p, dst_p = Path(src), Path(dst)
    dst_is_existing_dir = _raw_is_dir(dst_p) and not is_managed_json_path(dst_p)
    target_p = (dst_p / src_p.name) if dst_is_existing_dir else dst_p
    raw_exists = _raw_exists(src_p, follow_symlinks=False)
    if raw_exists:
        if _raw_is_dir(src_p) and not _raw_is_symlink(src_p) and get_db().has_dir(src_p):
            _move_tree(get_db(), src_p, target_p, copy_function)
            return str(target_p)
        return _RAW_SHUTIL_MOVE(src, dst, copy_function=copy_function)
    if is_managed_json_path(src_p) and get_db().has_document(src_p):
        get_db().relocate_prefix(src_p, target_p)
        return str(target_p)
    if get_db().has_dir(src_p):
        get_db().relocate_prefix(src_p, target_p)
        return str(target_p)
    return _RAW_SHUTIL_MOVE(src, dst, copy_function=copy_function)


def _close_dbs_under(directory: Path) -> None:
    norm_d = _norm_dir_str(directory)
    sep = "\\" if os.name == "nt" else "/"
    prefix = norm_d + sep
    with _DB_GUARD:
        for key, inst in list(_DB_INSTANCES.items()):
            if key == norm_d or key.startswith(prefix):
                inst.close()
                _DB_INSTANCES.pop(key, None)


def _close_all_dbs() -> None:
    with _DB_GUARD:
        for inst in list(_DB_INSTANCES.values()):
            inst.close()
        _DB_INSTANCES.clear()


atexit.register(_close_all_dbs)


def _hook_shutil_rmtree(path, ignore_errors: bool = False, onerror=None, **kwargs):
    if getattr(_IN_RAW_CALL, "active", False):
        return _RAW_SHUTIL_RMTREE(path, ignore_errors=ignore_errors, onerror=onerror, **kwargs)
    p = Path(path)
    if _raw_is_symlink(p) or kwargs.get("dir_fd") is not None:
        return _RAW_SHUTIL_RMTREE(path, ignore_errors=ignore_errors, onerror=onerror, **kwargs)
    try:
        get_db().delete_prefix(p)
    except Exception:
        if not ignore_errors:
            raise
    _close_dbs_under(p)
    if _raw_exists(p, follow_symlinks=False):
        # Windows' rmtree calls os.walk and os.unlink. Keep these operations
        # on disk so walking the tree cannot reopen a database we just closed.
        with _physical_tree():
            return _RAW_SHUTIL_RMTREE(path, ignore_errors=ignore_errors, onerror=onerror, **kwargs)
    if not ignore_errors and onerror is None:
        return


def _hook_shutil_copyfile(src, dst, *, follow_symlinks: bool = True):
    if getattr(_IN_RAW_CALL, "active", False):
        return _RAW_SHUTIL_COPYFILE(src, dst, follow_symlinks=follow_symlinks)
    src_p, dst_p = Path(src), Path(dst)
    if is_managed_json_path(src_p) and not _raw_is_symlink(src_p) and get_db().has_document(src_p):
        raw = get_db().read_bytes(src_p)
        if is_managed_json_path(dst_p):
            get_db().write_bytes(dst_p, raw)
        else:
            _raw_write_bytes(dst_p, raw)
        return dst
    return _RAW_SHUTIL_COPYFILE(src, dst, follow_symlinks=follow_symlinks)


def _hook_shutil_copy2(src, dst, *, follow_symlinks: bool = True):
    if getattr(_IN_RAW_CALL, "active", False):
        return _RAW_SHUTIL_COPY2(src, dst, follow_symlinks=follow_symlinks)
    src_p, dst_p = Path(src), Path(dst)
    if _raw_is_dir(dst_p):
        dst_p = dst_p / src_p.name
    if is_managed_json_path(src_p) and not _raw_is_symlink(src_p) and get_db().has_document(src_p):
        raw = get_db().read_bytes(src_p)
        st = get_db().stat_document(src_p)
        if is_managed_json_path(dst_p):
            get_db().write_bytes(dst_p, raw, mode=st.st_mode & 0o777)
        else:
            _raw_write_bytes(dst_p, raw)
        return str(dst_p)
    return _RAW_SHUTIL_COPY2(src, dst, follow_symlinks=follow_symlinks)


def install_virtual_json_hooks() -> None:
    """Install SQLite-backed hooks on pathlib.Path, os, and shutil."""
    Path.exists = _hook_path_exists  # type: ignore[assignment]
    Path.is_file = _hook_path_is_file  # type: ignore[assignment]
    Path.is_dir = _hook_path_is_dir  # type: ignore[assignment]
    Path.read_bytes = _hook_path_read_bytes  # type: ignore[assignment]
    Path.read_text = _hook_path_read_text  # type: ignore[assignment]
    Path.write_bytes = _hook_path_write_bytes  # type: ignore[assignment]
    Path.write_text = _hook_path_write_text  # type: ignore[assignment]
    Path.unlink = _hook_path_unlink  # type: ignore[assignment]
    Path.stat = _hook_path_stat  # type: ignore[assignment]
    Path.lstat = _hook_path_lstat  # type: ignore[assignment]
    Path.chmod = _hook_path_chmod  # type: ignore[assignment]
    Path.open = _hook_path_open  # type: ignore[assignment]
    Path.iterdir = _hook_path_iterdir  # type: ignore[assignment]
    Path.glob = _hook_path_glob  # type: ignore[assignment]
    Path.rglob = _hook_path_rglob  # type: ignore[assignment]
    Path.replace = _hook_path_replace  # type: ignore[assignment]
    Path.rename = _hook_path_rename  # type: ignore[assignment]
    Path.rmdir = _hook_path_rmdir  # type: ignore[assignment]

    os.stat = _hook_os_stat  # type: ignore[assignment]
    os.lstat = _hook_os_lstat  # type: ignore[assignment]
    os.chmod = _hook_os_chmod  # type: ignore[assignment]
    os.replace = _hook_os_replace  # type: ignore[assignment]
    os.rename = _hook_os_replace  # type: ignore[assignment]
    os.unlink = _hook_os_unlink  # type: ignore[assignment]
    os.remove = _hook_os_unlink  # type: ignore[assignment]
    os.walk = _hook_os_walk  # type: ignore[assignment]
    os.path.exists = _hook_os_path_exists  # type: ignore[assignment]
    os.path.lexists = _hook_os_path_lexists  # type: ignore[assignment]
    os.path.isfile = _hook_os_path_isfile  # type: ignore[assignment]
    os.path.isdir = _hook_os_path_isdir  # type: ignore[assignment]

    shutil.move = _hook_shutil_move  # type: ignore[assignment]
    shutil.rmtree = _hook_shutil_rmtree  # type: ignore[assignment]
    shutil.copyfile = _hook_shutil_copyfile  # type: ignore[assignment]
    shutil.copy2 = _hook_shutil_copy2  # type: ignore[assignment]


def migrate_all_json_to_sqlite(*roots: Path) -> int:
    """Bulk-import private state only. Mixed libraries are adopted on app writes."""
    db = get_db()
    count = 0
    for root in roots:
        if not root:
            continue
        p = Path(root)
        if _raw_is_file(p) and not _raw_is_symlink(p) and is_managed_json_path(p):
            if db.ensure_migrated_file(p):
                count += 1
        elif (_raw_is_dir(p) and not _raw_is_symlink(p)
              and Path(_norm_dir_str(p)).is_relative_to(Path(_norm_dir_str(db.db_path.parent)))):
            count += db.ensure_migrated_dir(p, recursive=True)
    return count


install_virtual_json_hooks()


def main() -> None:
    import argparse
    from .paths import PRIVATE_ROOT
    from .storage import LEGACY_RECORDINGS_DIR, SETTINGS_PATH, app_settings

    parser = argparse.ArgumentParser(description="SonaLore unified SQLite storage utility")
    parser.add_argument("action", choices=["stats", "migrate"], nargs="?", default="stats")
    args = parser.parse_args()
    if args.action == "migrate":
        migrated = migrate_all_json_to_sqlite(
            PRIVATE_ROOT, SETTINGS_PATH, app_settings.storage_root, LEGACY_RECORDINGS_DIR
        )
        print(json.dumps({"migrated_files": migrated, "db_path": str(get_db().db_path), "tables": get_db().stats_summary()}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps({"db_path": str(get_db().db_path), "tables": get_db().stats_summary()}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
