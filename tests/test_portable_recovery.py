"""Exercise real SQLite files and cold boots without touching any installed SonaLore instance."""
from tests import isolation  # noqa: F401

import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sonalore_app import database, paths, portable, recovery_api, recovery_start as offline, restore, storage
from sonalore_app import library_backup, note_library
from sonalore_app.library_backup import BackupManager, BackupSource, build_backup
from sonalore_app.platform_support import exclusive_lock


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "data"
        self.private = self.data / "private"
        self.library = self.data / "library"
        self.settings = self.data / "app-settings.json"
        self.enterContext(patch.multiple(paths, DATA_ROOT=self.data, PRIVATE_ROOT=self.private,
                                         BASE_PRIVATE_ROOT=self.private))
        self.enterContext(patch.multiple(storage, DATA_ROOT=self.data, PRIVATE_ROOT=self.private,
                                         DEFAULT_STORAGE_ROOT=self.library, SETTINGS_PATH=self.settings))
        self.db = database.get_db()
        self.addCleanup(self.db.close)
        self.config = storage.AppSettings()
        self.config.library_layout = "shared-courses-v1"
        self.config.add_category("光学")
        self.folder = self.library / "光学" / "上课录音" / "第一课"
        self.pdf = self.library / "光学" / "文本.pdf"
        self.pdf.write_bytes(b"%PDF-1.7")
        self.db.write_recording(self.folder, {
            "id": "rec-100", "kind": "upload", "title": "光学", "status": "completed", "category": "光学",
            "source_path": str(self.pdf), "description": str(self.pdf),
        }, [{"id": 1, "start": 0, "end": 1, "raw": "测试"}])
        (self.folder / "recording.aac").write_bytes(b"synthetic")
        self.db.write_json(self.folder / ".review-notes" / "abc" / "task.json", {"id": "abc"})
        self.db.write_json(self.private / "ai-provider-secrets.json", {"key": "synthetic"})
        self.archive = self.root / "backup.zip"

    def backup(self):
        sources = [BackupSource(self.library, "资料库"), BackupSource(self.settings, "配置/app-settings.json"),
                   BackupSource(self.private, "配置/private", ("sonalore.db", "sonalore.db-wal",
                                "sonalore.db-shm", "backups"))]
        return build_backup(sources, self.archive, lambda **kw: None)

    def boot(self, root, *, active=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SONALORE_", "QWEN_ASR_"))}
        env.update(SONALORE_DATA_DIR=str(root), SONALORE_TESTING="1", PYTHONUTF8="1")
        code = '''
import json
from pathlib import Path
from sonalore_app import storage, database, paths
s = storage.app_settings
r, = storage.recording_store.list_records()
pdf = s.storage_root / "光学" / "文本.pdf"
assert r.metadata["source_path"] == str(pdf)
assert pdf.read_bytes() == b"%PDF-1.7"
assert (r.directory / "recording.aac").read_bytes() == b"synthetic"
assert json.loads((r.directory / ".review-notes/abc/task.json").read_bytes())["id"] == "abc"
assert r.segments[0]["raw"] == "测试"
assert s.known_roots == [str(s.storage_root)]
assert database.get_db().integrity() == database.SCHEMA_VERSION
print(json.dumps([s.library_id, str(s.storage_root), paths.ACTIVE_PROFILE, r.metadata["description"]]))
'''
        result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, encoding="utf-8",
                                timeout=40)
        self.assertEqual(result.returncode, 0, result.stderr)
        identity, actual, profile, prose = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(identity, self.config.library_id)
        self.assertEqual(prose, str(self.pdf))
        self.assertEqual(bool(profile), active)
        self.assertEqual(Path(actual), (root / "restores" / profile if active else root) / "library")

    def test_full_copy_rebinds_without_writing_the_old_location(self):
        self.db.close()
        new = self.root / "新电脑"
        shutil.copytree(self.data, new)
        before = offline.digest(self.private / "sonalore.db")
        self.boot(new)
        self.boot(new)
        self.assertEqual(offline.digest(self.private / "sonalore.db"), before)

    def test_folder_catalog_does_not_copy_provider_credentials(self):
        self.assertGreater(portable.write_catalog(self.config, self.db), 2)
        new = self.root / "新电脑"
        with database._physical_tree():
            shutil.copytree(self.library, new / "library")
        with zipfile.ZipFile(new / "library" / portable.CATALOG) as archive:
            self.assertNotIn("ai-provider-secrets.json", " ".join(archive.namelist()))
        self.boot(new)
        self.boot(new)

    def test_id_relative_paths_survive_migration_and_deletion(self):
        def refs():
            return list(map(tuple, self.db._connect().execute(
                "SELECT library_id,relative_path FROM library_documents ORDER BY relative_path")))
        original = refs()
        self.assertIn((self.config.library_id, "光学/上课录音/第一课/session.json"), original)
        new = self.root / "迁移"
        self.config.migrate_storage_root(str(new))
        self.assertEqual(refs(), original)
        self.assertEqual(self.db.read_json(new / "光学/上课录音/第一课/session.json")["source_path"],
                         str(new / "光学/文本.pdf"))
        self.assertEqual(portable.read_id(new), self.config.library_id)
        (new / "光学/上课录音/第一课/transcript.json").unlink()
        self.assertEqual(len(refs()), len(original) - 1)
        self.assertEqual(self.db.integrity(), database.SCHEMA_VERSION)

    def test_zip_restore_and_switch_back_across_processes(self):
        with patch.multiple(library_backup, ROOT=self.root, PRIVATE_ROOT=self.private, SETTINGS_PATH=self.settings), \
             patch.multiple(storage, app_settings=self.config, LEGACY_RECORDINGS_DIR=self.data / "legacy"), \
             patch.object(note_library, "NOTE_STATE_PATH", self.private / "note-library.json"):
            recordings = storage.RecordingStore()
            notes = note_library.NoteLibrary(self.config, recordings)
            (self.library / ".knowledge.db-journal").write_bytes(b"derived")
            sources = library_backup.backup_sources(self.config, recordings, notes)
            build_backup(sources, self.archive, lambda **kw: None)
        self.assertTrue(restore.inspect_zip(self.archive)["credentials"])
        ident = restore.restore_zip(self.archive, self.private)
        target = offline.profile_root(self.private, ident)
        self.assertFalse((target / "library/.knowledge.db-journal").exists())
        self.assertFalse((target / "private/ai-provider-secrets.json").exists())
        self.assertTrue((target / "inactive/private/ai-provider-secrets.json").is_file())
        offline.queue(self.private, "profile", ident)
        self.assertEqual(offline.current_profile(self.private), "")
        offline.apply_pending(self.private)
        self.boot(self.data, active=True)
        offline.queue(self.private, "profile", "")
        offline.apply_pending(self.private)
        self.boot(self.data)

    def test_legacy_daily_zip_and_explicit_preferences(self):
        self.backup()
        old = self.root / "legacy.zip"
        with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(old, "w") as target:
            for entry in source.infolist():
                raw = source.read(entry)
                if entry.filename == restore.MANIFEST:
                    payload = json.loads(raw)
                    payload["version"] = 1
                    for row in payload["files"]:
                        row.pop("virtual", None)
                    raw = json.dumps(payload).encode()
                target.writestr(entry, raw)
        ident = restore.restore_zip(old, self.private, preferences=True)
        target = offline.profile_root(self.private, ident)
        self.assertTrue((target / "private/ai-provider-secrets.json").exists())
        self.boot(target)

    def test_reject_invalid_integrity_links_traversal_duplicates_and_wrong_format(self):
        self.backup()
        for filename in ("资料库/../../escape", "资料库/C:/file", "资料库/CON", "资料库/a\\b",
                         "资料库/光学/文本.PDF", "资料库/额外", "资料库/./unsafe"):
            bad = self.root / "bad.zip"
            shutil.copyfile(self.archive, bad)
            with zipfile.ZipFile(bad, "a") as z:
                z.writestr(filename, b"invalid")
            with self.assertRaises(ValueError):
                restore.inspect_zip(bad)
        self.assertFalse((self.root / "escape").exists())
        for kind in ("hash", "link", "future", "missing"):
            with zipfile.ZipFile(self.archive) as source, zipfile.ZipFile(bad, "w") as target:
                for entry in source.infolist():
                    raw = source.read(entry)
                    if entry.filename == restore.MANIFEST:
                        payload = json.loads(raw)
                        if kind == "hash":
                            payload["files"][0]["sha256"] = "0" * 64
                        if kind == "link":
                            payload["files"][0]["kind"] = "symlink"
                        if kind == "future":
                            payload["version"] = 99
                        if kind == "missing":
                            payload["files"].pop()
                        raw = json.dumps(payload).encode()
                    target.writestr(entry, raw)
            with self.assertRaises(ValueError):
                restore.restore_zip(bad, self.private)
        self.assertEqual(list((self.data / "restores").iterdir()), [])
        self.assertEqual(self.pdf.read_bytes(), b"%PDF-1.7")

    def test_no_space_removes_staging_only(self):
        self.backup()
        with patch("shutil.disk_usage") as usage:
            usage.return_value.free = 1
            with self.assertRaisesRegex(ValueError, "空间"):
                restore.restore_zip(self.archive, self.private)
        self.assertEqual(list((self.data / "restores").iterdir()), [])
        self.assertTrue(self.pdf.exists())

    def test_snapshot_restores_committed_wal_and_keeps_a_safety_copy(self):
        name = self.db.snapshot()
        self.db.write_json(self.folder / "transcript.json", [{"raw": "changed"}])
        self.db.close()
        offline.queue(self.private, "rollback", name)
        services = self.private / "services"
        services.mkdir(exist_ok=True)
        with exclusive_lock(services / "recording-owner.lock"):
            with self.assertRaises(BlockingIOError):
                offline.apply_pending(self.private)
        offline.apply_pending(self.private)
        self.assertEqual(self.db.read_json(self.folder / "transcript.json")[0]["raw"], "测试")
        self.assertEqual(len(offline.snapshots(self.private)), 2)
        with open(self.private / "backups" / "database" / name, "ab") as stream:
            stream.write(b"broken")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            offline.rollback(self.private, name)
        with self.assertRaises(ValueError):
            offline.rollback(self.private, "../bad.sqlite")

    def test_upgrade_snapshot_is_valid_and_retains_original_schema_version(self):
        with self.db._connect() as conn:
            conn.execute("PRAGMA user_version=2")
        self.db.close()
        self.assertEqual(self.db.integrity(), database.SCHEMA_VERSION)
        name = offline.snapshots(self.private)[0]["name"]
        with contextlib.closing(sqlite3.connect(offline.verify_snapshot(self.private, name))) as old:
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(old.execute("SELECT count(*) FROM recordings").fetchone()[0], 1)

    def test_recovery_api_needs_verified_token_explicit_consent_and_idle_service(self):
        self.backup()
        app = FastAPI()
        manager = BackupManager()
        app.include_router(recovery_api.recovery_router(manager, self.config, lambda: None))
        with TestClient(app) as client:
            url = "/api/library/recovery"
            self.assertEqual(client.post(url + "/snapshot").status_code, 403)
            client.headers.update({"X-SonaLore-Client": "library-backup"})
            manager.busy = True
            self.assertEqual(client.post(url + "/snapshot").status_code, 409)
            manager.busy = False
            self.assertEqual(client.post(url + "/snapshot").status_code, 200)
            report = client.post(url + "/check").json()["report"]
            self.assertEqual(report["sizes"]["documents"], len(self.pdf.read_bytes()))
            self.assertGreater(report["sizes"]["snapshots"], 0)
            result = client.post(url + "/verify", content=self.archive.read_bytes()).json()
            token = result["verified"]["token"]
            self.assertEqual(client.post(url + "/restore", json={"token": token}).status_code, 400)
            self.assertEqual(client.post(url + "/restore", json={"token":"other","confirm":True}).status_code, 409)
            response = client.post(url + "/restore", json={"token":token, "confirm":True})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["pending"]["action"], "profile")
            self.assertIsNone(client.post(url + "/cancel").json()["pending"])
            self.assertFalse(manager.busy)
        self.assertEqual(offline.current_profile(self.private), "")
