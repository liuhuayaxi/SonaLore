"""Offline profile switch and SQLite recovery. Never import the application's path hooks here."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

from .platform_support import exclusive_lock, fsync_directory

SNAPSHOT = re.compile(r"\d{8}T\d{6}Z-v\d+-(?:upgrade|manual|rollback)-[a-f0-9]{12}\.sqlite")
PROFILE = re.compile(r"[0-9a-f]{32}")


def atomic_file(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name("." + uuid.uuid4().hex + ".tmp")
    try:
        with open(temp, "xb") as out:
            os.chmod(temp, 0o600)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
        fsync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_database(conn):
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or conn.execute(
            "PRAGMA foreign_key_check").fetchone():
        raise ValueError("数据库完整性检查失败")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kv_documents'").fetchone():
        raise ValueError("快照缺少 SonaLore 文档表")


def snapshot(conn, private, reason):
    """SQLite backup includes committed WAL transactions. Publish the digest last."""
    directory = private / "backups" / "database"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-v{version}-{reason}-{uuid.uuid4().hex[:12]}.sqlite"
    target = directory / name
    temp = target.with_suffix(".partial")
    try:
        temp.touch(mode=0o600, exist_ok=False)
        with contextlib.closing(sqlite3.connect(temp)) as dest:
            conn.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
            check_database(dest)
        checksum = digest(temp)
        os.replace(temp, target)
        atomic_file(target.with_suffix(".sha256"), checksum.encode())
        return name
    finally:
        temp.unlink(missing_ok=True)


def snapshots(private):
    folder = private / "backups" / "database"
    return [{"name": p.name, "size": p.stat().st_size} for p in sorted(folder.glob("*.sqlite"), reverse=True)
            if SNAPSHOT.fullmatch(p.name) and not p.is_symlink() and p.with_suffix(".sha256").is_file()]


def verify_snapshot(private, name):
    if not isinstance(name, str) or not SNAPSHOT.fullmatch(name):
        raise ValueError("快照编号无效")
    path = private / "backups" / "database" / name
    checksum = path.with_suffix(".sha256")
    if path.is_symlink() or checksum.is_symlink() or digest(path) != checksum.read_text().strip():
        raise ValueError("快照校验失败")
    return path


def rollback(private, name):
    path = verify_snapshot(private, name)
    db = private / "sonalore.db"
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        check_database(source)
        with contextlib.closing(sqlite3.connect(db)) as dest:
            if dest.execute("SELECT 1 FROM sqlite_master WHERE name='kv_documents'").fetchone():
                snapshot(dest, private, "rollback")
            source.backup(dest)
            check_database(dest)


def control(base):
    return base / "backups" / "recovery"


def profile_root(base, ident):
    if not isinstance(ident, str) or not PROFILE.fullmatch(ident):
        raise ValueError("恢复目录编号无效")
    root = base.parent / "restores" / ident
    if root.parent.is_symlink() or root.is_symlink():
        raise ValueError("恢复目录不能是符号链接")
    return root


def current_profile(base, *, require_complete=True):
    selector = control(base) / "active"
    try:
        ident = selector.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return ""
    if ident:
        root = profile_root(base, ident)
        if require_complete and not (root / ".complete").is_file():
            raise ValueError("恢复数据目录不完整，请使用 recovery_start --original 切回原资料库")
    return ident


def queue(base, action, value):
    folder = control(base)
    pending = folder / "pending"
    if pending.exists():
        raise ValueError("已有待执行的恢复操作，请先取消或重启")
    previous = current_profile(base, require_complete=not (action == "profile" and value == ""))
    atomic_file(pending, json.dumps({"from": previous, "action": action, "value": value}).encode())


def apply_pending(base):
    folder = control(base)
    pending = folder / "pending"
    if not pending.exists():
        return
    with exclusive_lock(folder / "switch.lock", blocking=False):
        if not pending.exists():
            return
        plan = json.loads(pending.read_bytes())
        active = current_profile(base, require_complete=not (plan["action"] == "profile" and plan["value"] == ""))
        private = profile_root(base, active) / "private" if active else base
        services = private / "services"
        services.mkdir(mode=0o700, parents=True, exist_ok=True)
        with exclusive_lock(services / "controller.lock", blocking=False), \
                exclusive_lock(services / "recording-owner.lock", blocking=False):
            if (services / "instances.json").exists():
                raise RuntimeError("请先使用停止脚本关闭旧服务，再启动以完成恢复")
            action, value = plan["action"], plan["value"]
            if plan["from"] != active:
                if action == "profile" and value == active:
                    pending.unlink()
                    return
                raise ValueError("资料库已切换，请取消过期的恢复计划")
            if action == "profile":
                if value and not (profile_root(base, value) / ".complete").is_file():
                    raise ValueError("恢复文件不完整")
                atomic_file(folder / "active", value.encode("ascii"))
            elif action == "rollback":
                rollback(private, value)
            else:
                raise ValueError("未知恢复操作")
            pending.unlink()
            fsync_directory(folder)


def main():
    parser = argparse.ArgumentParser(description="停止 SonaLore 后切换资料库或回退到指定数据库快照")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true")
    group.add_argument("--original", action="store_true")
    group.add_argument("--cancel", action="store_true")
    group.add_argument("--rollback", metavar="SNAPSHOT")
    args = parser.parse_args()
    data = os.getenv("SONALORE_DATA_DIR")
    base = Path(os.getenv("SONALORE_PRIVATE_DIR") or
                (Path(data) / "private" if data else Path(__file__).resolve().parents[1] / "local-data")).expanduser().resolve()
    if args.cancel:
        (control(base) / "pending").unlink(missing_ok=True)
        return
    if args.list:
        active = current_profile(base)
        for item in snapshots(profile_root(base, active) / "private" if active else base):
            print(item["name"], item["size"])
        return
    if args.original:
        queue(base, "profile", "")
    if args.rollback:
        queue(base, "rollback", args.rollback)
    apply_pending(base)


if __name__ == "__main__":
    main()
