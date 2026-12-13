"""Verify and restore daily exports into a new, inactive profile. Never extract over live files."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import stat
import unicodedata
import uuid
import zipfile

from . import portable
from .recovery_start import atomic_file, profile_root

MANIFEST = "备份清单.json"
MAX_MANIFEST = 64 * 1024**2
MAX_ENTRIES = 250_000
MAX_DOCUMENT = 256 * 1024**2
BUFFER = 1024**2
# Device state, executable paths, outstanding tasks and accounts are never activated by a ZIP.
PREFERENCES = {"ai-settings.json", "knowledge-settings.json", "intelligence-settings.json",
               "ideashell-preferences.json", "mineru-settings.json", "asr-settings.json",
               "ai-provider-secrets.json", "intelligence-secrets.json", "asr-secrets.json"}


def parts(name):
    names = name.split("/")
    if (len(names) > 96 or any(not n or n in (".", "..") or n.rstrip(" .") != n
            or any(c in n for c in '\\:<>"|?*') or any(ord(c) < 32 for c in n)
            or PureWindowsPath(n).is_reserved() for n in names)):
        raise ValueError("备份含有不安全或不兼容的文件路径")
    return names


def validate_backup_entries(entries):
    """Validate source inventory against restore rules before packing a daily backup ZIP."""
    if len(entries) + 2 > MAX_ENTRIES:
        raise ValueError(f"备份文件数量超出上限（{MAX_ENTRIES}）")
    seen = {}
    problems = []
    forbidden_library_roots = {
        ".knowledge.db", ".knowledge.db-wal", ".knowledge.db-shm",
        ".knowledge.db-journal", portable.CATALOG.casefold(),
    }
    for _path, name, stamp in entries:
        mode = stamp[2]
        if stat.S_ISLNK(mode):
            problems.append(f"{name}（符号链接，恢复不支持）")
            continue
        try:
            names = parts(name)
        except ValueError:
            problems.append(f"{name}（路径包含不兼容字符或保留名）")
            continue
        if names[0] == "资料库" and len(names) >= 2 and names[1].casefold() in forbidden_library_roots:
            problems.append(f"{name}（运行索引或嵌套迁移包不应纳入备份）")
            continue
        key = unicodedata.normalize("NFC", name).casefold()
        if key in seen:
            problems.append(f"{name}（与 {seen[key]} 路径冲突）")
            continue
        seen[key] = name
    if problems:
        preview = "；".join(problems[:5])
        suffix = f" 等共 {len(problems)} 项" if len(problems) > 5 else ""
        raise ValueError(f"存在无法通过恢复校验的文件，请先移除或重命名后重试：{preview}{suffix}")


def manifest(archive):
    entries = archive.infolist()
    if len(entries) > MAX_ENTRIES or MANIFEST not in archive.namelist():
        raise ValueError("缺少备份清单或文件数量超限")
    if archive.getinfo(MANIFEST).file_size > MAX_MANIFEST:
        raise ValueError("备份清单过大")
    data = json.loads(archive.read(MANIFEST))
    if (not isinstance(data, dict) or data.get("format") != "sonalore-daily-backup"
            or data.get("version") not in (1, 2) or not isinstance(data.get("files"), list)):
        raise ValueError("不支持的备份格式或版本")
    expected = {}
    for row in data["files"]:
        if (not isinstance(row, dict) or not isinstance(row.get("path"), str)
                or not isinstance(row.get("bytes"), int) or not isinstance(row.get("sha256"), str)):
            raise ValueError("备份清单格式错误")
        if row["path"] in expected or row.get("kind") != "file":
            raise ValueError("清单存在重复项目或符号链接，请移除链接后重新备份")
        expected[row["path"]] = row
    seen, actual = set(), set()
    for entry in entries:
        name = entry.filename.removesuffix("/")
        key = unicodedata.normalize("NFC", name).casefold()
        names = parts(name)
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (entry.orig_filename != entry.filename or key in seen or entry.flag_bits & 1
                or mode not in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG)):
            raise ValueError("压缩包包含重复路径、链接、加密项或特殊文件")
        seen.add(key)
        if name in (MANIFEST, "恢复说明.txt") and not entry.is_dir():
            continue
        if names[0] not in ("资料库", "配置", "其他资料"):
            raise ValueError("备份包含未知区域")
        if entry.is_dir():
            if entry.file_size:
                raise ValueError("目录记录异常")
            continue
        if len(names) < 2 or name not in expected or expected[name]["bytes"] != entry.file_size:
            raise ValueError("文件与清单不匹配")
        actual.add(name)
    if actual != expected.keys() or not any(key == "资料库" or key.startswith("资料库/") for key in seen):
        raise ValueError("备份缺少资料库或清单中的文件")
    return data, expected


def copy_checked(archive, name, row, writer, progress):
    h = hashlib.sha256()
    size = 0
    with archive.open(name) as source:
        while chunk := source.read(BUFFER):
            size += len(chunk)
            if size > row["bytes"]:
                raise ValueError("解压大小超出清单")
            h.update(chunk)
            if writer:
                writer.write(chunk)
            progress(len(chunk))
    if h.hexdigest() != row["sha256"] or size != row["bytes"]:
        raise ValueError("文件 SHA-256 校验失败，已停止恢复")


def inspect_zip(path, progress=lambda n: None):
    with zipfile.ZipFile(path) as archive:
        data, expected = manifest(archive)
        for name, row in expected.items():
            copy_checked(archive, name, row, None, progress)
        return {"files": len(expected), "bytes": sum(row["bytes"] for row in expected.values()),
                "created": str(data.get("created_at", ""))[:40],
                "version": data["version"], "credentials": bool(data.get("contains_secrets", True))}


def note_catalog(raw, library):
    data = json.loads(raw)
    data["storage_root"] = str(library)
    for note in data.get("notes", []):
        value = note.get("path", "")
        if value:
            path = Path(value)
            if path.is_absolute():
                if not path.resolve().is_relative_to(library):
                    raise ValueError("笔记引用了资料库外的文件")
                value = path.relative_to(library).as_posix()
            parts(value.replace(chr(92), "/"))
            note["path"] = value.replace(chr(92), "/")
    return json.dumps(data, ensure_ascii=False).encode()


def destination(root, name, preferences):
    group, *tail = parts(name)
    if group == "资料库":
        if tail and tail[0].casefold() in {".knowledge.db", ".knowledge.db-wal", ".knowledge.db-shm",
                                           portable.CATALOG, ".knowledge.db-journal"}:
            raise ValueError("备份中不应包含运行索引或嵌套迁移包")
        return root.joinpath("library", *tail)
    if group == "其他资料":
        if len(tail) >= 2 and tail[0] == "外部录音":
            return root.joinpath("recordings", *tail[1:])
        return root.joinpath("extras", *tail)
    if tail == ["app-settings.json"]:
        return root / "app-settings.json"
    if (len(tail) == 2 and tail[0] == "private" and
            (tail[1] == "note-library.json" or (preferences and tail[1] in PREFERENCES))):
        return root / "private" / tail[1]
    return root.joinpath("inactive", *tail)


def restore_zip(path, base, *, preferences=False, progress=lambda n: None):
    from .database import UnifiedDatabase
    from .settings_recovery import validate
    ident = uuid.uuid4().hex
    root = profile_root(base, ident)
    root.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.mkdir(mode=0o700)
    db = UnifiedDatabase(root / "private" / "sonalore.db")
    try:
        library = root / "library"
        library.mkdir(mode=0o700)
        with zipfile.ZipFile(path) as archive:
            data, expected = manifest(archive)
            total = sum(row["bytes"] for row in expected.values())
            if shutil.disk_usage(root).free < total + 64 * 1024**2:
                raise ValueError("恢复空间不足")
            moves = []
            for item in data.get("sources", []):
                if not isinstance(item, dict) or not isinstance(item.get("archive"), str):
                    raise ValueError("备份来源格式无效")
                old, prefix = item["source"], item["archive"]
                if isinstance(old, str) and (Path(old).is_absolute() or PureWindowsPath(old).is_absolute()):
                    moves.append((old, destination(root, prefix, preferences)))
            moves.sort(key=lambda pair: -len(pair[0]))
            for entry in archive.infolist():
                if entry.is_dir():
                    destination(root, entry.filename[:-1], preferences).mkdir(parents=True, exist_ok=True, mode=0o700)
            for name, row in expected.items():
                target = destination(root, name, preferences)
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with open(target, "xb") as out:
                    os.chmod(target, 0o600)
                    copy_checked(archive, name, row, out, progress)
                if target.suffix == ".json" and not target.is_relative_to(root / "inactive"):
                    if row["bytes"] > MAX_DOCUMENT:
                        raise ValueError("单个 JSON 文档过大")
                    if target.is_relative_to(library) and not row.get("virtual") and target.name not in (
                            "session.json", "课程来源.json", "asset.json"):
                        continue  # Do not rewrite third-party documents.
                    raw = target.read_bytes()
                    new = portable.rebase_json(raw, moves)
                    if target == root / "private" / "note-library.json":
                        new = note_catalog(new, library)
                    if row.get("virtual") and target.is_relative_to(library):
                        db.write_bytes(target, new)
                    elif new != raw:
                        atomic_file(target, new)
        settings = root / "app-settings.json"
        payload = json.loads(settings.read_bytes()) if settings.exists() else {}
        if not isinstance(payload, dict):
            raise ValueError("资料库配置错误")
        payload.update(storage_root=str(library), known_roots=[str(library)],
                       library_id=portable.ensure_id(library, payload.get("library_id") or ""))
        validate(payload)
        db.write_json(settings, payload)
        db.write_json(settings.with_name("app-settings.json.last-good"), payload)
        db.bind_library(settings, payload["library_id"], library)
        db.integrity()
        db.close()
        atomic_file(root / ".complete", b"1")
        return ident
    except BaseException:
        db.close()
        shutil.rmtree(root, ignore_errors=True)
        raise
