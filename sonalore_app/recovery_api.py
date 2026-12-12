"""Local-only recovery center. Validate content before authorizing a profile switch."""
from __future__ import annotations

import json
from pathlib import Path
import os
import shutil
import sqlite3
import tempfile
import time
import uuid
import zipfile

from fastapi import APIRouter, HTTPException, Request

from . import database, paths, portable, recovery_start as offline, restore
from .media_retention import file_worker
from .request_security import service_header

RESERVE = 64 * 1024**2


def storage_report(root, db):
    schema = db.integrity()
    sizes = dict(documents=0, audio=0, notes=0, index=0, other=0, database=0, snapshots=0)
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(entry.path)):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                ext = Path(entry.name).suffix.lower()
                if entry.name.startswith(".knowledge.db"):
                    group = "index"
                elif ext in (".pdf", ".ppt", ".pptx", ".doc", ".docx", ".xlsx", ".xls"):
                    group = "documents"
                elif ext in (".mp3", ".m4a", ".aac", ".wav", ".flac", ".mp4", ".pcm"):
                    group = "audio"
                elif ext in (".md", ".txt"):
                    group = "notes"
                else:
                    group = "other"
                sizes[group] += entry.stat(follow_symlinks=False).st_size
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db.db_path) + suffix)
        if path.is_file():
            sizes["database"] += path.stat().st_size
    sizes["snapshots"] = sum(item["size"] for item in offline.snapshots(db.db_path.parent))
    return {"sizes": sizes, "free": shutil.disk_usage(root).free, "schema": schema}


def recovery_router(manager, settings, require_idle):
    router = APIRouter(prefix="/api/library/recovery")
    staged = {}

    def status():
        base = paths.BASE_PRIVATE_ROOT
        active = offline.current_profile(base)
        pending = offline.control(base) / "pending"
        folder = base.parent / "restores"
        profiles = []
        if folder.is_dir() and not folder.is_symlink():
            for p in folder.iterdir():
                if offline.PROFILE.fullmatch(p.name) and not p.is_symlink() and (p / ".complete").is_file():
                    profiles.append({"id": p.name, "time": int((p / ".complete").stat().st_mtime)})
        return {"active": active, "pending": json.loads(pending.read_bytes()) if pending.is_file() else None,
                "profiles": sorted(profiles, key=lambda item: -item["time"]),
                "snapshots": offline.snapshots(paths.PRIVATE_ROOT),
                "library_id": settings.library_id, "root": str(settings.storage_root)}

    def clear():
        if staged:
            staged.pop("directory").cleanup()
            staged.clear()

    def expire(token):
        if staged.get("token") == token and not staged.get("restoring"):
            clear()

    @router.get("")
    async def summary():
        return status()

    @router.post("/{action}")
    async def execute(action: str, request: Request):
        if service_header(request.headers, "client") != "library-backup":
            raise HTTPException(403, "请从本机备份与恢复中心操作")
        if action not in {"check", "catalog", "snapshot", "verify", "restore", "profile", "rollback", "cancel"}:
            raise HTTPException(404, "未知恢复操作")
        base = paths.BASE_PRIVATE_ROOT
        if manager.busy:
            raise HTTPException(409, "备份或恢复正在进行")
        require_idle()
        manager.busy = True
        try:
            db = database.get_db()
            if action == "check":
                return {**status(), "report": await file_worker(storage_report, settings.storage_root, db)}
            if action == "snapshot":
                await file_worker(db.snapshot)
            elif action == "catalog":
                return {**status(), "count": await file_worker(portable.write_catalog, settings, db)}
            elif action == "verify":
                import asyncio
                clear()
                temp = tempfile.TemporaryDirectory(prefix="sonalore-restore-")
                path = Path(temp.name) / "backup.zip"
                try:
                    limit = shutil.disk_usage(path.parent).free - RESERVE
                    with path.open("xb") as out:
                        os.chmod(path, 0o600)
                        async for chunk in request.stream():
                            limit -= len(chunk)
                            if limit < 0:
                                raise ValueError("临时磁盘空间不足")
                            out.write(chunk)
                    result = await file_worker(restore.inspect_zip, path)
                except BaseException:
                    temp.cleanup()
                    raise
                token = uuid.uuid4().hex
                staged.update(token=token, directory=temp, path=path, expiry=time.monotonic() + 900)
                asyncio.get_running_loop().call_later(900, expire, token)
                return {**status(), "verified": {**result, "token": token}}
            elif action == "cancel":
                (offline.control(base) / "pending").unlink(missing_ok=True)
                clear()
            else:
                body = await request.json()
                if not isinstance(body, dict) or body.get("confirm") is not True:
                    raise HTTPException(400, "请先确认恢复操作")
                if (offline.control(base) / "pending").exists():
                    raise HTTPException(409, "请先取消已有的恢复计划")
                if action == "rollback":
                    value = body.get("name")
                    await file_worker(offline.verify_snapshot, paths.PRIVATE_ROOT, value)
                    offline.queue(base, "rollback", value)
                else:
                    if any(os.environ.get("SONALORE_" + key) for key in
                           ("SETTINGS_PATH", "STORAGE_ROOT", "LEGACY_RECORDINGS_DIR")):
                        raise ValueError("请先移除单独的配置、资料库和录音路径覆盖后再切换")
                    value = body.get("id")
                    if action == "restore":
                        if (not staged or staged["token"] != body.get("token")
                                or time.monotonic() >= staged["expiry"]):
                            raise HTTPException(409, "备份未校验或已过期，请重新选择 ZIP")
                        staged["restoring"] = True
                        try:
                            value = await file_worker(restore.restore_zip, staged["path"], base,
                                                      preferences=body.get("preferences") is True)
                        finally:
                            clear()
                    elif value != "" and not (offline.profile_root(base, value) / ".complete").is_file():
                        raise ValueError("恢复副本不存在")
                    offline.queue(base, "profile", value)
            return status()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
            detail = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError) else "文件损坏、不可用或格式不支持"
            raise HTTPException(400, detail) from exc
        finally:
            manager.busy = False

    manager.clear_recovery = clear
    return router
