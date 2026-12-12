"""Regression tests for upgrades, real filesystem handoffs and recording checkpoints."""
from tests import isolation  # noqa: F401

import asyncio
import errno
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sonalore_app import database, storage
from sonalore_app.durable import atomic_json


class DatabaseIntegrityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.private = self.root / "private"
        self.library = self.root / "library"
        self.library.mkdir()
        self.enterContext(patch.object(database, "_active_db_path",
                                       return_value=self.private / "sonalore.db"))
        self.db = database.get_db()
        self.addCleanup(self.db.close)
        self.folder = self.library / "光学" / "上课录音" / "第一课"
        self.folder.mkdir(parents=True)
        self.meta = self.folder / "session.json"
        self.text = self.folder / "transcript.json"
        self.source = self.folder / "课程来源.json"
        self.session = {"id": "record-001", "kind": "microphone", "status": "completed",
                        "category": "光学", "title": "第一课"}
        self.segments = [{"id": 1, "start": 0, "end": 1, "raw": "光学"}]

    def projection(self):
        row = self.db._connect().execute(
            "SELECT segments_json, source_manifest_json FROM recordings WHERE recording_id=?",
            (self.session["id"],)).fetchone()
        return json.loads(row[0]), json.loads(row[1]) if row[1] else None

    def test_scans_leave_unrelated_json_and_dependency_resources_on_disk(self):
        for path in (self.library / "实验" / "settings.json", self.library / "data.json",
                     self.root / "venv" / "site-packages" / "draft3" / "metaschema.json"):
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "wb") as f:
                f.write(b'{"sample":1}')
            self.assertIn(path, list(path.parent.iterdir()))
            self.assertIn(path, list(path.parent.glob("*.json")))
            self.assertEqual(path.read_bytes(), b'{"sample":1}')
            list(os.walk(path.parent))
            database.migrate_all_json_to_sqlite(self.library)
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b'{"sample":1}')
            self.assertFalse(self.db.contains_key(str(path)))

    def test_new_disk_session_is_visible_after_a_warm_recursive_scan(self):
        with patch.dict(os.environ):
            os.environ.pop("SONALORE_TESTING", None)
            database.migrate_all_json_to_sqlite(self.library)
            self.assertEqual(list(self.library.rglob("session.json")), [])
            with open(self.meta, "w", encoding="utf-8") as f:
                json.dump(self.session, f)
            self.assertEqual(list(self.library.rglob("session.json")), [self.meta])

    def test_projection_survives_out_of_order_import_edit_delete_and_reopen(self):
        self.db.write_json(self.text, self.segments)
        self.db.write_json(self.source, {"sources": [1]})
        self.db.write_json(self.meta, self.session)
        self.assertEqual(self.projection(), (self.segments, {"sources": [1]}))
        atomic_json(self.meta, {**self.session, "title": "第二版"})
        self.assertEqual(self.projection(), (self.segments, {"sources": [1]}))
        self.source.unlink()
        self.text.unlink()
        self.db.close()
        self.assertEqual(self.projection(), ([], None))

    def test_upgrade_repairs_v0_once_without_changing_original_bytes(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        atomic_json(self.source, {"sources": [2]})
        raw = self.text.read_bytes()
        with self.db._connect() as c:
            c.execute("UPDATE recordings SET segments_json='[]', source_manifest_json=NULL")
            c.execute("PRAGMA user_version = 0")
        self.db.close()
        self.assertEqual(self.projection(), (self.segments, {"sources": [2]}))
        self.assertEqual(self.db._connect().execute("PRAGMA user_version").fetchone()[0],
                         database.SCHEMA_VERSION)
        self.db.close()
        self.assertEqual(self.text.read_bytes(), raw)
        self.assertEqual(self.db._connect().execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_future_schema_refuses_writes(self):
        self.db._connect().execute(f"PRAGMA user_version = {database.SCHEMA_VERSION + 1}")
        self.db.close()
        with self.assertRaisesRegex(RuntimeError, "版本"):
            self.db.write_json(self.meta, self.session)

    def test_cursor_and_transcript_roll_back_together(self):
        before = {**self.session, "pending_segments": {"1": {"id": 1}}}
        self.db.write_recording(self.folder, before, [])
        self.db._connect().execute("""
            CREATE TRIGGER stop_transcript BEFORE INSERT ON kv_documents
            WHEN NEW.filename='transcript.json' BEGIN SELECT RAISE(ABORT,'simulate full disk'); END
        """)
        record = storage.RecordingRecord.load(self.folder)
        record.metadata.update(pending_segments={}, transcribed_until_sample=16000)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "full disk"):
            record.upsert_segment(self.segments[0])
        self.db.close()
        self.assertEqual(self.db.read_json(self.meta), before)
        self.assertEqual(self.db.read_json(self.text), [])

    def test_live_write_error_keeps_pending_audio_through_next_heartbeat(self):
        import numpy as np
        from sonalore_app.live_session import TranscriptionSession, SAMPLE_RATE

        before = {**self.session, "pending_segments": {"1": {"id": 1, "start": 0, "end": 1}}}
        self.db.write_recording(self.folder, before, [])
        record = storage.RecordingRecord.load(self.folder)
        model = AsyncMock()
        model.transcribe.return_value = ("光学", "zh", 0.1)
        live = TranscriptionSession(AsyncMock(), model, None)
        with patch.object(self.db, "write_recording", side_effect=OSError("full disk")):
            asyncio.run(live.run_final(np.zeros(SAMPLE_RATE), 1, live.config, "silence", record, 0, 1))
        record.save_metadata()
        self.assertEqual(self.db.read_json(self.meta)["pending_segments"]["1"]["state"], "pending")
        self.assertEqual(self.db.read_json(self.text), [])

    def test_copy_failure_leaves_only_the_source(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        (self.folder / "audio.aac").write_bytes(b"sound")
        target = self.root / "partial"

        def fail_copy(src, dst):
            raise OSError("full disk")

        with patch.object(database, "_RAW_OS_RENAME", side_effect=OSError(errno.EXDEV, "other volume")):
            with self.assertRaisesRegex(shutil.Error, "full disk"):
                shutil.move(self.folder, target, copy_function=fail_copy)
        self.assertFalse(target.exists())
        self.assertEqual(self.db.read_json(self.text), self.segments)
        self.assertEqual((self.folder / "audio.aac").read_bytes(), b"sound")

    def test_cross_device_move_preserves_sibling_and_recording(self):
        sibling = self.folder.with_name(self.folder.name + "补充") / "session.json"
        self.db.write_json(sibling, {**self.session, "id": "record-002"})
        self.db.write_recording(self.folder, self.session, self.segments)
        (self.folder / "音频.aac").write_bytes(b"sound")
        target = self.root / "new"
        with patch.object(database, "_RAW_OS_RENAME", side_effect=OSError(errno.EXDEV, "other volume")):
            shutil.move(self.folder, target)
        self.assertEqual((target / "音频.aac").read_bytes(), b"sound")
        self.assertEqual(storage.RecordingRecord.load(target).segments, self.segments)
        self.assertTrue(sibling.exists())
        self.assertFalse(self.meta.exists())

    def test_failed_tree_relocation_rolls_back_every_document(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        target = self.root / "new"
        self.db._connect().execute("""
            CREATE TRIGGER stop_move BEFORE INSERT ON kv_documents
            WHEN NEW.filename='transcript.json' BEGIN SELECT RAISE(ABORT,'stop move'); END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "stop move"):
            shutil.move(self.folder, target)
        self.assertEqual(self.db.read_json(self.meta), self.session)
        self.assertEqual(self.db.read_json(self.text), self.segments)
        self.assertFalse(target.exists())

    def test_trash_is_portable_without_python_hooks(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        self.db.write_json(self.folder / ".recording-discard.json", {"operation_id": "op1"})
        store = storage.RecordingStore.__new__(storage.RecordingStore)
        store.paths = {self.session["id"]: self.folder}
        store.active = None
        with patch.object(storage, "TRASH_ROOT", self.root / "trash"):
            target = store.delete(self.session["id"])
        for filename in ("session.json", "transcript.json", ".recording-discard.json"):
            self.assertTrue(database._raw_is_file(target / filename))
        database._RAW_OS_RENAME(target, self.folder)
        self.assertEqual(storage.RecordingRecord.load(self.folder).segments, self.segments)
        self.assertTrue(self.db.contains_key(str(self.meta)))
        self.assertFalse(database._raw_is_file(self.meta))

    def test_restored_recording_reclaims_only_its_own_files_on_first_load(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        files = {
            "课程来源.json": "recording", "classroom-chat.json": "chat",
            "classroom-notes.json": "chat", ".recording-discard.json": "recording_aux",
            ".note-history/1.json": "note_history", ".correction-decisions/1.json": "refinement",
            ".refinement-checkpoints/2.json": "refinement", ".course-chunks/00001.json": "course_chunks",
        }
        for name in ("task", "materials", "history", "learning-scope", "images", "proposed-note",
                     "image-bindings", "transcript", "coverage-part-1", "markdown-batches/plan"):
            files[f".review-notes/abc/{name}.json"] = "review_notes"
        for name, namespace in files.items():
            path = self.folder / name
            atomic_json(path, {"name": name})
            self.assertFalse(database._raw_is_file(path), name)
            row = self.db._connect().execute("SELECT namespace, owner_id FROM kv_documents WHERE doc_path=?",
                                             (str(path),)).fetchone()
            self.assertEqual(tuple(row), (namespace, str(self.folder)))
        attachments = ("settings.json", ".review-notes/abc/other.json", ".course-chunks/other.json")
        for filename in attachments:
            with open(self.folder / filename, "wb") as stream:
                stream.write(b'{"third_party":true}')
        self.db.export_tree(self.folder)
        self.db.close()
        self.assertEqual(list(self.library.rglob("session.json")), [self.meta])
        self.assertTrue(database._raw_is_file(self.meta))
        record = storage.RecordingRecord.load(self.folder)
        self.assertEqual(record.segments, self.segments)
        for name in (*files, "session.json", "transcript.json"):
            path = self.folder / name
            self.assertTrue(self.db.contains_key(str(path)), name)
            self.assertFalse(database._raw_is_file(path), name)
        for filename in attachments:
            path = self.folder / filename
            self.assertFalse(self.db.contains_key(str(path)))
            self.assertEqual(database._raw_read_bytes(path), b'{"third_party":true}')
        (self.folder / ".review-notes/abc/transcript.json").unlink()
        self.assertEqual(self.projection(), (self.segments, {"name": "课程来源.json"}))

    def test_restore_failure_leaves_complete_physical_session_and_no_partial_projection(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        chat = self.folder / "classroom-chat.json"
        atomic_json(chat, {"messages": []})
        self.db.export_tree(self.folder)
        self.db._connect().execute("""
            CREATE TRIGGER stop_restore BEFORE INSERT ON kv_documents
            WHEN NEW.filename='classroom-chat.json' BEGIN SELECT RAISE(ABORT,'stop restore'); END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "stop restore"):
            storage.RecordingRecord.load(self.folder)
        for path in (self.meta, self.text, chat):
            self.assertTrue(database._raw_is_file(path))
            self.assertFalse(self.db.contains_key(str(path)))
        self.assertEqual(self.db._connect().execute("SELECT count(*) FROM recordings").fetchone()[0], 0)

    def test_non_recording_and_linked_sidecars_stay_on_disk(self):
        for path in (self.meta, self.text):
            with open(path, "wb") as stream:
                stream.write(b'{"id":"web-session","kind":"browser"}')
        storage.RecordingRecord.load(self.folder)
        self.assertTrue(database._raw_is_file(self.meta))
        self.assertTrue(database._raw_is_file(self.text))
        other = self.root / "outside"
        other.mkdir()
        with open(other / "1.json", "wb") as stream:
            stream.write(b'{}')
        try:
            (self.folder / ".note-history").symlink_to(other, target_is_directory=True)
        except OSError:
            self.skipTest("directory symlinks unavailable")
        with open(self.meta, "w") as stream:
            json.dump(self.session, stream)
        storage.RecordingRecord.load(self.folder)
        self.assertTrue(database._raw_is_file(other / "1.json"))

    def test_export_and_reopen_keep_mode_and_modification_time(self):
        self.db.write_json(self.meta, self.session, mode=0o640)
        stamp = 1700000000123456000
        with self.db._connect() as conn:
            conn.execute("UPDATE kv_documents SET mtime_ns=? WHERE doc_path=?", (stamp, str(self.meta)))
        self.db.export_tree(self.folder)
        st = database._RAW_OS_STAT(self.meta)
        self.assertEqual(st.st_mtime_ns, stamp)
        if os.name != "nt":
            self.assertEqual(st.st_mode & 0o777, 0o640)
        storage.RecordingRecord.load(self.folder)
        self.assertEqual(self.meta.stat().st_mtime_ns, stamp)
        if os.name != "nt":
            self.assertEqual(self.meta.stat().st_mode & 0o777, 0o640)

    def test_v1_review_transcript_is_reclassified_without_touching_asr(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        snapshot = self.folder / ".review-notes" / "abc" / "transcript.json"
        atomic_json(snapshot, {"blocks": []})
        with self.db._connect() as conn:
            conn.execute("UPDATE kv_documents SET namespace='recording', owner_id=parent_dir WHERE doc_path=?",
                         (str(snapshot),))
            conn.execute("PRAGMA user_version = 1")
        self.db.close()
        row = self.db._connect().execute("SELECT namespace, owner_id FROM kv_documents WHERE doc_path=?",
                                         (str(snapshot),)).fetchone()
        self.assertEqual(tuple(row), ("review_notes", str(self.folder)))
        snapshot.unlink()
        self.assertEqual(self.projection(), (self.segments, None))

    def test_cross_device_move_of_ancestor_carries_nested_and_unscanned_files(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        with open(self.folder / "classroom-notes.json", "wb") as stream:
            stream.write(b'{"notes":[]}')
        target = self.root / "other" / "new" / "library"
        with patch.object(database, "_RAW_OS_RENAME", side_effect=OSError(errno.EXDEV, "other volume")):
            shutil.move(self.library, target)
        moved = target / self.folder.relative_to(self.library)
        self.assertTrue(self.db.contains_key(str(moved / "session.json")))
        self.assertEqual(storage.RecordingRecord.load(moved).segments, self.segments)
        notes = moved / "classroom-notes.json"
        self.assertEqual(json.loads(notes.read_bytes()), {"notes": []})
        self.assertTrue(self.db.contains_key(str(notes)))
        self.assertFalse(self.library.exists())

    def test_restore_conflict_keeps_database_and_external_copy(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        with open(self.meta, "w") as stream:
            json.dump({**self.session, "title": "other"}, stream)
        with self.assertRaises(FileExistsError):
            storage.RecordingRecord.load(self.folder)
        self.assertEqual(json.loads(database._raw_read_bytes(self.meta))["title"], "other")
        row = self.db._connect().execute("SELECT raw_bytes FROM kv_documents WHERE doc_path=?",
                                         (str(self.meta),)).fetchone()
        self.assertEqual(json.loads(row[0]), self.session)

    def test_immediate_finder_restore_bypasses_warm_cache_even_with_identical_mtime(self):
        self.db.write_recording(self.folder, self.session, self.segments)
        chat = self.folder / "classroom-chat.json"
        atomic_json(chat, {"history": []})
        with patch.object(storage, "TRASH_ROOT", self.root / "trash"), \
                patch.object(storage.app_settings, "known_roots", [str(self.library)]):
            store = storage.RecordingStore()
            self.assertIn(self.meta, store._read_cache)
            target = store.delete(self.session["id"])
            database._RAW_OS_RENAME(target, self.folder)
            store.refresh()
        self.assertTrue(self.db.contains_key(str(chat)))
        self.assertFalse(database._raw_is_file(self.meta))

    def test_covering_indexes_and_v3_schema_upgrade(self):
        conn = self.db._connect()
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], database.SCHEMA_VERSION)
        plans = [
            conn.execute(
                "EXPLAIN QUERY PLAN SELECT rowid, mode, mtime_ns, size_bytes FROM kv_documents INDEXED BY idx_kv_stat WHERE doc_path = ?",
                (str(self.meta),),
            ).fetchall(),
            conn.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM kv_documents WHERE parent_dir = ? UNION ALL SELECT 1 FROM kv_documents WHERE parent_dir >= ? AND parent_dir < ? LIMIT 1",
                ("a", "b", "c"),
            ).fetchall(),
            conn.execute(
                "EXPLAIN QUERY PLAN SELECT doc_path FROM kv_documents WHERE filename = ? AND parent_dir = ? UNION ALL SELECT doc_path FROM kv_documents WHERE filename = ? AND parent_dir >= ? AND parent_dir < ? ORDER BY doc_path",
                ("session.json", "a", "session.json", "b", "c"),
            ).fetchall(),
        ]
        for plan in plans:
            text = " ".join(str(row[-1]) for row in plan)
            self.assertIn("USING COVERING INDEX", text)
            self.assertNotIn("TABLE kv_documents", text)

        # Simulate upgrading an existing v3 database with old 1-col / 2-col indexes.
        with conn:
            conn.execute("DROP INDEX IF EXISTS idx_kv_stat")
            conn.execute("DROP INDEX IF EXISTS idx_kv_parent_dir")
            conn.execute("DROP INDEX IF EXISTS idx_kv_filename_parent")
            conn.execute("CREATE INDEX idx_kv_parent_dir ON kv_documents(parent_dir)")
            conn.execute("CREATE INDEX idx_kv_filename_parent ON kv_documents(filename, parent_dir)")
            conn.execute("PRAGMA user_version = 3")
        database._upgrade_schema(conn)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], database.SCHEMA_VERSION)
        idx_names = {row[1] for row in conn.execute("PRAGMA index_list(kv_documents)").fetchall()}
        self.assertIn("idx_kv_stat", idx_names)
        self.assertIn("idx_kv_parent_dir", idx_names)
        self.assertIn("idx_kv_filename_parent", idx_names)
