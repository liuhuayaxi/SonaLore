"""A new portable install must not depend on a developer's Desktop or move old files."""
from tests import isolation  # noqa: F401

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sonalore_app import database, storage
from sonalore_app.course_files import CourseFiles
from sonalore_app.library_layout import SHARED_LAYOUT, default_library_root, program_library_root


class ProgramLibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.program = self.home / "SonaLore"
        self.program.mkdir()
        self.folder = self.program / "library"
        self.private = self.program / "local-data"
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("SONALORE_DATA_DIR", None)
        os.environ.pop("SONALORE_STORAGE_ROOT", None)
        self.enterContext(patch.multiple(storage, ROOT=self.program, DATA_ROOT=None,
                                         DEFAULT_STORAGE_ROOT=self.folder, PRIVATE_ROOT=self.private,
                                         SETTINGS_PATH=self.program / "app-settings.json"))
        self.enterContext(patch.object(database, "_active_db_path", return_value=self.private / "sonalore.db"))
        self.db = database.get_db()
        self.addCleanup(self.db.close)

    def test_clean_install_uses_course_folders_beside_private_database(self):
        self.assertEqual(default_library_root(self.program), self.folder)
        settings = storage.AppSettings()
        self.assertEqual(settings.library_layout, SHARED_LAYOUT)
        self.assertEqual(settings.public()["local_library_root"], str(self.folder))
        self.assertFalse(settings.public()["isolated_library"])
        settings.add_category("光学")
        incoming = self.home / "input.pdf"
        incoming.write_bytes(b"%PDF-1.7\n")
        files = CourseFiles(settings)
        item, duplicate = files.import_file("光学", incoming, "讲义.pdf", "讲义")
        self.assertFalse(duplicate)
        pdf = self.folder / "光学" / "讲义.pdf"
        self.assertEqual(files.file("光学", item["id"])[1], pdf)
        self.assertEqual(files.shared_store.output_path("光学", item),
                         self.folder / "光学" / "AI友好型" / "讲义(AI).pdf")
        self.assertEqual(database._raw_read_bytes(pdf), incoming.read_bytes())
        self.assertFalse(self.db.contains_key(str(pdf)))
        self.assertTrue(self.db.contains_key(str(storage.SETTINGS_PATH)))
        self.assertFalse((self.home / "Desktop").exists())

    def test_saved_location_wins_until_explicit_migration_then_survives_restart(self):
        old = self.home / "Desktop" / "资料"
        course = old / "光学"
        course.mkdir(parents=True)
        (course / "讲义.pdf").write_bytes(b"%PDF-1.7")
        (old / "私人文件.txt").write_bytes(b"other")
        storage.save_settings(storage.SETTINGS_PATH, {
            "storage_root": str(old), "library_layout": SHARED_LAYOUT, "categories": ["光学"],
        })
        settings = storage.AppSettings()
        self.assertEqual(settings.storage_root, old)
        self.assertFalse(self.folder.exists())
        self.db.write_recording(course / "上课录音" / "第一课",
                                {"id": "rec-100", "kind": "upload", "title": "课"}, [{"raw": "你好"}])
        result = settings.migrate_storage_root(settings.public()["local_library_root"])
        self.assertEqual(result["migrated_records"], 1)
        self.db.close()
        fresh = storage.AppSettings()
        self.assertEqual(fresh.storage_root, self.folder)
        self.assertEqual(fresh.library_layout, SHARED_LAYOUT)
        self.assertEqual((self.folder / "光学" / "讲义.pdf").read_bytes(), b"%PDF-1.7")
        self.assertEqual((old / "私人文件.txt").read_bytes(), b"other")
        restored = storage.RecordingRecord.load(self.folder / "光学" / "上课录音" / "第一课")
        self.assertEqual(restored.segments, [{"raw": "你好"}])

    def test_data_override_and_existing_documents_locations_take_priority(self):
        documents = self.home / "Documents"
        for name in ("QwenASR资料库", "SonaLore资料库"):
            (documents / name).mkdir(parents=True)
            self.assertEqual(default_library_root(self.program), documents / name)
        sandbox = self.home / "isolated"
        with patch.dict(os.environ, SONALORE_DATA_DIR=str(sandbox)), patch.object(storage, "DATA_ROOT", sandbox):
            self.assertEqual(default_library_root(self.program), sandbox / "library")
            with patch.object(storage, "DEFAULT_STORAGE_ROOT", sandbox / "library"):
                settings = storage.AppSettings()
            self.assertEqual(settings.public()["local_library_root"], str(sandbox / "library"))
            self.assertTrue(settings.public()["isolated_library"])
            self.assertFalse(self.folder.exists())

    def test_signed_bundle_read_only_or_blocked_target_falls_back_to_documents(self):
        expected = self.home / "Documents" / "SonaLore资料库"
        bundle = self.home / "SonaLore.app" / "Contents"
        bundle.mkdir(parents=True)
        self.assertEqual(default_library_root(bundle), expected)
        with patch("sonalore_app.library_layout.os.access", return_value=False):
            self.assertEqual(default_library_root(self.program), expected)
        self.folder.write_bytes(b"unrelated")
        self.assertIsNone(program_library_root(self.program))
        self.assertEqual(default_library_root(self.program), expected)
        self.assertEqual(self.folder.read_bytes(), b"unrelated")

    def test_protects_private_state_and_rolls_back_on_settings_failure(self):
        settings = storage.AppSettings()
        settings.add_category("光学")
        original = self.folder / "光学" / "讲义.pdf"
        original.write_bytes(b"original")
        for path in (self.private, self.private / "library", self.program):
            with self.assertRaisesRegex(ValueError, "私有数据库"):
                settings.migrate_storage_root(str(path))
            with self.assertRaisesRegex(ValueError, "私有数据库"):
                settings.set_storage_root(str(path))
        with patch.object(settings, "save", side_effect=ValueError("failed")):
            with self.assertRaisesRegex(ValueError, "failed"):
                settings.migrate_storage_root(str(self.home / "new"))
        self.assertEqual(settings.storage_root, self.folder)
        self.assertEqual(original.read_bytes(), b"original")
        self.assertFalse((self.home / "new" / "光学").exists())
