"""Atomic, flushed checkpoints for acknowledged work."""
import json
import os
import tempfile
from pathlib import Path

from .database import _hook_os_replace, get_db, is_managed_json_path
from .platform_support import fsync_directory


def atomic_bytes(path: Path, value: bytes):
    path = Path(path)
    if is_managed_json_path(path, internal=True):
        if os.replace is not _hook_os_replace:
            os.replace(str(path) + ".db-atomic-check.tmp", path)
        get_db().write_bytes(path, value)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix="." + path.name, suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(value)
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
        fsync_directory(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def atomic_json(path: Path, value):
    atomic_bytes(path, json.dumps(value, ensure_ascii=False, indent=2).encode())
