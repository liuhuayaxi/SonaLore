"""Stable library identities and relative document addresses over the legacy path API."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import uuid

MARKER = ".sonalore-library-id"
CATALOG = ".sonalore-portable.zip"
ID = re.compile(r"[0-9a-f]{32}")


def read_id(root):
    path = Path(root) / MARKER
    if path.is_symlink():
        raise ValueError("资料库标识不能是符号链接")
    try:
        with open(path, "rb") as stream:
            value = stream.read(64).decode("ascii").strip()
    except FileNotFoundError:
        return ""
    if not ID.fullmatch(value):
        raise ValueError("资料库标识损坏，请检查资料库位置")
    return value


def ensure_id(root, expected=""):
    found = read_id(root)
    if expected and (not ID.fullmatch(expected) or (found and found != expected)):
        raise ValueError("该目录属于另一个资料库，已停止操作")
    if found:
        return found
    ident = expected or uuid.uuid4().hex
    with open(root / MARKER, "xb") as stream:
        stream.write(ident.encode("ascii"))
    return ident


def relative(value, base):
    """Paths written on either supported OS. Never match a same-prefix sibling."""
    cls = PureWindowsPath if PureWindowsPath(base).drive else PurePosixPath
    try:
        tail = cls(value).relative_to(cls(base))
    except ValueError:
        return None
    if ".." in tail.parts:
        return None
    return tail.parts


def remap(value, moves):
    for old, new in moves:
        parts = relative(value, old)
        if parts is not None:
            return str(new.joinpath(*parts))
    return value


def rebase_json(raw, moves):
    """Only path-valued fields change. Preserve prose, identifiers and untouched bytes."""
    if not moves:
        return raw
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        return raw

    def rewrite(item, key=""):
        if isinstance(item, dict):
            return {k: rewrite(v, k) for k, v in item.items()}
        if isinstance(item, list):
            return [rewrite(v, key) for v in item]
        if isinstance(item, str) and (key in {"directory", "path", "root", "known_roots", "folder",
                                               "paths", "files", "source", "destination", "output"}
                                     or key.endswith(("_path", "_root", "_dir", "_directory", "_paths"))):
            return remap(item, moves)
        return item

    changed = rewrite(data)
    return raw if data == changed else json.dumps(changed, ensure_ascii=False, indent=2).encode()


def register(db, conn, settings, library_id, root, private):
    """Update the root row once. Existing callers may still query absolute paths."""
    row = conn.execute("SELECT library_id, root FROM library_locations WHERE settings_path=?",
                       (str(settings),)).fetchone()
    if row and tuple(row) == (library_id, str(root)):
        return
    with conn:
        conn.execute("DELETE FROM library_locations WHERE settings_path=?", (str(settings),))
        conn.execute("INSERT INTO library_locations VALUES (?,?,?,?)",
                     (library_id, str(root), str(settings), str(private)))
        prefix = str(root).rstrip("/\\") + os.sep
        upper = prefix[:-1] + chr(ord(os.sep) + 1)
        conn.execute("""INSERT INTO library_documents
                         SELECT ?, replace(substr(doc_path, ?), char(92), '/'), doc_path
                         FROM kv_documents WHERE doc_path>=? AND doc_path<?""",
                     (library_id, len(prefix) + 1, prefix, upper))
        if row and row[0] == library_id and row[1] != str(root):
            # Legacy consumers still carry absolute references inside their own JSON.
            # Do not rewrite arbitrary text or third-party files just because they moved.
            docs = conn.execute("""SELECT doc_path FROM library_documents WHERE library_id=?
                                   UNION SELECT doc_path FROM kv_documents WHERE parent_dir=? AND filename='note-library.json'""",
                                (library_id, str(private))).fetchall()
            for (key,) in docs:
                raw, mode, stamp = conn.execute("SELECT raw_bytes, mode,mtime_ns FROM kv_documents WHERE doc_path=?",
                                               (key,)).fetchone()
                changed = rebase_json(raw, [(row[1], root)])
                if changed != raw:
                    db._write_raw_locked(key, changed, mode=mode, mtime_ns=stamp,
                                         preserve_mtime=True, commit=False)


def rebind_copy(db, conn):
    """Re-home a complete installation before anything can load old settings."""
    private = db.db_path.parent
    rows = conn.execute("SELECT * FROM library_locations WHERE private_dir<>?", (str(private),)).fetchall()
    if not rows:
        return
    if len(rows) != 1:
        raise ValueError("无法自动选择多个资料库，请使用单独的资料备份恢复")
    loc = rows[0]
    folder = private.parent
    candidate = folder / "library"
    if candidate.is_symlink() or read_id(candidate) != loc["library_id"]:
        raise ValueError("资料库与数据库未一起迁移，请将同一份资料库放入数据目录的 library 文件夹")
    old_settings = loc["settings_path"]
    settings = folder / "app-settings.json"
    moves = [(loc["root"], candidate), (loc["private_dir"], private)]
    old_base = str(PureWindowsPath(old_settings).parent if PureWindowsPath(old_settings).drive
                   else PurePosixPath(old_settings).parent)
    moves.append((old_base.rstrip("/\\") + "/recordings", folder / "recordings"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM library_locations")
        conn.execute("""CREATE TEMP TABLE relocating AS SELECT doc_path,raw_bytes,mode,mtime_ns
                         FROM kv_documents""")
        for table in ("settings_store", "secrets_store", "recordings", "course_assets", "task_queues",
                      "yuketang_store", "kv_documents"):
            conn.execute("DELETE FROM " + table)
        for old, raw, mode, mtime in conn.execute("SELECT * FROM relocating"):
            new = remap(old, moves)
            if old in (old_settings, old_settings + ".last-good"):
                new = str(settings) + old[len(old_settings):]
                data = json.loads(rebase_json(raw, moves))
                data.update(storage_root=str(candidate), known_roots=[str(candidate)])
                raw = json.dumps(data, ensure_ascii=False, indent=2).encode()
            elif new != old:
                raw = rebase_json(raw, moves)
            if conn.execute("SELECT 1 FROM kv_documents WHERE doc_path=?", (new,)).fetchone():
                raise ValueError("重新关联后的文档路径冲突，原数据库已保留")
            db._write_raw_locked(new, raw, mode=mode, mtime_ns=mtime, preserve_mtime=True, commit=False)
        conn.execute("DROP TABLE relocating")
        # Rebuild the relative index in the same transaction.
        conn.execute("INSERT INTO library_locations VALUES (?,?,?,?)",
                     (loc["library_id"], str(candidate), str(settings), str(private)))
        prefix = str(candidate) + os.sep
        conn.execute("""INSERT INTO library_documents SELECT ?, replace(substr(doc_path, ?),char(92),'/'), doc_path
                        FROM kv_documents WHERE substr(doc_path,1,?)=?""",
                     (loc["library_id"], len(prefix) + 1, len(prefix), prefix))


def write_catalog(settings, db):
    """A deliberate metadata-only export. Large media stay in their ordinary folders."""
    import hashlib
    import zipfile
    from .restore import MANIFEST, parts
    root = settings.storage_root
    if read_id(root) != settings.library_id:
        raise ValueError("当前资料库标识不匹配")
    target = root / CATALOG
    temp = root / (".catalog-" + uuid.uuid4().hex + ".tmp")
    doc = {"format": "sonalore-folder", "version": 1, "library_id": settings.library_id,
           "library_layout": settings.library_layout, "source": str(root),
           "categories": settings.categories, "files": []}
    try:
        with db._lock, zipfile.ZipFile(temp, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            os.chmod(temp, 0o600)
            conn = db._connect()
            docs = conn.execute("""SELECT l.relative_path, k.raw_bytes, k.mode, k.mtime_ns
                FROM library_documents l JOIN kv_documents k USING(doc_path)
                WHERE l.library_id=? AND k.namespace NOT IN ('secrets','queue','yuketang')
                ORDER BY l.relative_path""", (settings.library_id,))

            def add(name, raw, mode, stamp):
                parts(name)
                z.writestr(name, raw)
                doc["files"].append({"name": name, "sha256": hashlib.sha256(raw).hexdigest(),
                                     "mode": mode, "mtime_ns": stamp})

            for rel, raw, mode, stamp in docs:
                if rel.endswith(".json"):
                    add("library/" + rel, raw, mode, stamp)
            note = conn.execute("SELECT raw_bytes,mode,mtime_ns FROM kv_documents WHERE doc_path=?",
                                (str(db.db_path.parent / "note-library.json"),)).fetchone()
            if note:
                add("notes.json", *note)
            z.writestr(MANIFEST, json.dumps(doc, ensure_ascii=False).encode())
        os.replace(temp, target)
        return len(doc["files"])
    finally:
        temp.unlink(missing_ok=True)


def import_catalog(root, db, settings_path):
    """Only bootstrap a fresh instance. Never silently overlay an existing catalog."""
    import hashlib
    import zipfile
    from .restore import MANIFEST, MAX_DOCUMENT, MAX_MANIFEST, parts, note_catalog
    from .database import _classify_document, _raw_exists
    archive = root / CATALOG
    if not archive.is_file():
        return {}
    if archive.is_symlink() or root.is_symlink() or not read_id(root):
        raise ValueError("无法确认迁移目录的来源")
    with db._lock, zipfile.ZipFile(archive) as z:
        if z.getinfo(MANIFEST).file_size > MAX_MANIFEST:
            raise ValueError("迁移清单过大")
        doc = json.loads(z.read(MANIFEST))
        if (doc.get("format") != "sonalore-folder" or doc.get("version") != 1
                or doc.get("library_id") != read_id(root)
                or doc.get("library_layout") not in {"legacy", "shared-courses-v1", ""}
                or not isinstance(doc.get("source"), str)):
            raise ValueError("迁移文件与资料库标识不一致")
        settings = {"library_id": doc["library_id"], "categories": doc["categories"],
                    "library_layout": doc["library_layout"], "storage_root": str(root),
                    "known_roots": [str(root)]}
        from .settings_recovery import validate
        validate(settings)
        conn = db._connect()
        if conn.execute("SELECT 1 FROM library_locations LIMIT 1").fetchone():
            raise ValueError("当前数据库已有资料库，不能覆盖")
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            for entry in doc["files"]:
                name = entry["name"]
                area, *tail = parts(name)
                if name == "notes.json":
                    path = db.db_path.parent / "note-library.json"
                elif area == "library" and tail and name.endswith(".json"):
                    path = root.joinpath(*tail)
                    if (_classify_document(str(path), path.name)[0] in {"secrets", "queue", "yuketang"}
                            or path.parent.resolve() != path.parent or not path.parent.is_dir()):
                        raise ValueError("迁移文件的目标目录不匹配")
                else:
                    raise ValueError("未知迁移文件")
                if (_raw_exists(path, follow_symlinks=False) or db.contains_key(str(path))
                        or z.getinfo(name).file_size > MAX_DOCUMENT):
                    raise ValueError("迁移文件已存在或过大，无法覆盖")
                raw = z.read(name)
                if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                    raise ValueError("迁移文件校验失败")
                raw = rebase_json(raw, [(doc["source"], root)])
                if name == "notes.json":
                    raw = note_catalog(raw, root)
                db._write_raw_locked(str(path), raw, mode=int(entry["mode"]) & 0o777,
                                     mtime_ns=int(entry["mtime_ns"]), preserve_mtime=True, commit=False)
            db._write_raw_locked(str(settings_path), json.dumps(settings, ensure_ascii=False).encode(), commit=False)
        return settings
