from tests import isolation  # noqa: F401

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

import app
from sonalore_app import database
from sonalore_app.ai_preferences import AIPreferences
from sonalore_app.ai_secrets import AISecretStore
from sonalore_app.database import _raw_exists, get_db, migrate_all_json_to_sqlite
from sonalore_app.desktop import (
    DialogBusyError,
    choose_folder_macos,
    dialog_slot,
)
from sonalore_app.ideashell_auto_push import AutoPushQueue
from sonalore_app.mineru_settings import MinerUSettings
from sonalore_app.pdf_ai import validate_pdf_sources
from sonalore_app.request_security import http_request_allowed, validate_local_input_path
from sonalore_app.storage import RecordingRecord
from sonalore_app.task_center import TaskHistory


class SecurityHardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_picker_endpoints_reject_get_and_untrusted_post(self):
        transport = httpx.ASGITransport(app=app.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as client:
            # GET is forbidden (prevents <img> / cross-site navigation dialog triggering)
            r1 = await client.get("/api/library/choose-root")
            r2 = await client.get("/api/pdf-ai/choose-files")
            self.assertEqual(r1.status_code, 405)
            self.assertEqual(r2.status_code, 405)

            # POST without Origin or X-SonaLore-Client is rejected with 403
            r3 = await client.post("/api/library/choose-root")
            r4 = await client.post("/api/pdf-ai/choose-files")
            self.assertEqual(r3.status_code, 403)
            self.assertEqual(r4.status_code, 403)

    async def test_native_picker_concurrency_lock_returns_409_when_busy(self):
        transport = httpx.ASGITransport(app=app.app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765", "X-SonaLore-Client": "task-center"},
        ) as client:
            with dialog_slot():
                r1 = await client.post("/api/pdf-ai/choose-files", json={})
                r2 = await client.post("/api/library/choose-root", json={})
                self.assertEqual(r1.status_code, 409)
                self.assertEqual(r2.status_code, 409)
                self.assertIn("已有系统文件选择窗口", r1.json()["detail"])

    def test_cross_site_subresource_get_to_api_is_blocked(self):
        def make_req(method, path, headers):
            return SimpleNamespace(
                method=method,
                base_url="http://127.0.0.1:8765/",
                url=SimpleNamespace(path=path),
                headers=headers,
            )

        # Cross-site subresource GET to /api/health or /api/library is blocked
        self.assertFalse(
            http_request_allowed(
                make_req("GET", "/api/library", {"sec-fetch-site": "cross-site", "sec-fetch-mode": "no-cors"})
            )
        )
        self.assertFalse(
            http_request_allowed(
                make_req("GET", "/course/api/status", {"sec-fetch-site": "cross-site", "sec-fetch-mode": "cors"})
            )
        )
        # OAuth top-level redirect callback remains allowed
        self.assertTrue(
            http_request_allowed(
                make_req(
                    "GET",
                    "/api/ideashell/oauth/callback",
                    {"sec-fetch-site": "cross-site", "sec-fetch-mode": "navigate"},
                )
            )
        )

    def test_macos_choose_folder_passes_arguments_via_argv_without_interpolation(self):
        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, stdout="/Users/test/Chosen\n", stderr="")

        tricky_default = '/Users/test/My "Quoted" & \\Folder'
        with patch("sonalore_app.desktop.subprocess.run", side_effect=fake_run):
            selected = choose_folder_macos("选择目录", tricky_default)
        self.assertEqual(selected, "/Users/test/Chosen")
        self.assertEqual(captured["cmd"][0], "osascript")
        # The script itself must not contain the interpolated path
        self.assertNotIn("Quoted", captured["cmd"][2])
        self.assertEqual(captured["cmd"][3], "选择目录")
        self.assertEqual(captured["cmd"][4], tricky_default)

    def test_validate_local_input_path_blocks_unc_device_and_control_chars(self):
        for malicious in (
            r"\\attacker.example.com\share\evil.pdf",
            r"\\?\UNC\attacker.example.com\share\evil.pdf",
            r"\\.\PhysicalDrive0",
            "http://127.0.0.1:8765/evil.pdf",
            "file:///etc/passwd",
            "/tmp/bad\x00name.pdf",
            r"C:\Users\test\CON.pdf",
            r"C:\Users\test\NUL",
            r"C:\Users\test\COM1.pdf",
        ):
            with self.subTest(malicious=malicious):
                with self.assertRaises(ValueError):
                    validate_local_input_path(malicious)
                with self.assertRaises(ValueError):
                    validate_pdf_sources([malicious])


class UnifiedSqliteStorageTests(unittest.TestCase):
    def test_os_path_predicates_keep_empty_paths_distinct_from_current_directory(self):
        for path in ("", b""):
            with self.subTest(path=path):
                self.assertFalse(os.path.exists(path))
                self.assertFalse(os.path.lexists(path))
                self.assertFalse(os.path.isfile(path))
                self.assertFalse(os.path.isdir(path))
        self.assertTrue(os.path.isdir("."))

    def test_rmtree_removes_a_tree_containing_its_open_database(self):
        with tempfile.TemporaryDirectory() as directory:
            tree = Path(directory) / "data"
            tree.mkdir()
            db_path = tree / "private" / "sonalore.db"
            settings = tree / "app-settings.json"
            with patch.object(database, "_active_db_path", return_value=db_path), \
                    patch.dict(os.environ, SONALORE_SETTINGS_PATH=str(settings)):
                settings.write_text('{"example": true}', encoding="utf-8")
                self.assertTrue(_raw_exists(db_path))
                self.assertTrue(settings.is_file())
                with open(tree / "legacy.json", "w", encoding="utf-8") as legacy:
                    legacy.write("{}")
                shutil.rmtree(tree)
                self.assertFalse(_raw_exists(tree))
                other = Path(directory) / "other"
                other.mkdir()
                shutil.rmtree(other)
                self.assertFalse(_raw_exists(other))
                self.assertFalse(_raw_exists(tree))

    def test_settings_secrets_queues_and_recordings_persist_in_sqlite_without_disk_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ai_path = root / "ai-settings.json"
            sec_path = root / "ai-provider-secrets.json"
            mineru_path = root / "mineru-settings.json"
            push_path = root / "ideashell-auto-push.json"
            hist_path = root / "tasks" / "completed-history.json"

            prefs = AIPreferences(ai_path)
            secrets = AISecretStore(sec_path)
            prefs.save(
                {
                    "function_providers": {
                        "summary": {
                            "base_url": "https://api.example.com/v1",
                            "model": "test-model",
                            "api_key": "sk-test-secret",
                        }
                    }
                },
                secrets,
            )
            ms = MinerUSettings(mineru_path)
            ms.save({"tier": "flash"})

            queue = AutoPushQueue(push_path, lambda _: None, lambda _: False, lambda _: None)
            queue.items.append({"id": "p1", "recording_id": "rec1", "generation_id": "g1", "status": "queued"})
            queue.save()

            hist = TaskHistory(hist_path)
            hist.clear([{"id": "t1", "status": "completed", "updated_at": "2026-12-11"}])

            rec = RecordingRecord.create_live("微机原理", "微机原理", root / "library")
            rec.upsert_segment({"id": 1, "start": 0.0, "end": 2.5, "raw": "第一句", "corrected": "第一句修正"})
            rec.update_note_summary("# 课堂笔记\n\n正文内容")

            # Verify zero physical .json files were created on the OS filesystem
            for p in (ai_path, sec_path, mineru_path, push_path, hist_path, rec.meta_path, rec.transcript_json_path):
                self.assertFalse(_raw_exists(p), f"Physical JSON file should not exist on disk: {p}")
                self.assertTrue(p.exists(), f"Virtual SQLite document should exist: {p}")

            # Verify relational tables inside sonalore.db
            db = get_db()
            summary = db.stats_summary()
            self.assertGreaterEqual(summary["settings_store"], 2)
            self.assertGreaterEqual(summary["secrets_store"], 1)
            self.assertGreaterEqual(summary["task_queues"], 2)
            self.assertGreaterEqual(summary["recordings"], 1)

            loaded_rec = RecordingRecord.load(rec.directory)
            self.assertEqual(loaded_rec.id, rec.id)
            self.assertEqual(len(loaded_rec.segments), 1)
            self.assertEqual(loaded_rec.segments[0]["corrected"], "第一句修正")
            self.assertIn("正文内容", loaded_rec.metadata["ai_note_summary"]["summary"])

    def test_legacy_physical_json_files_migrate_into_sqlite_and_unlink_from_disk(self):
        # Only the private state directory is eligible for bulk adoption.
        private = get_db().db_path.parent
        private.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=private) as tmp:
            root = Path(tmp)
            legacy_file = root / "smartclass" / "options.json"
            legacy_file.parent.mkdir(parents=True, exist_ok=True)
            # Write directly using raw OS file I/O to simulate a pre-existing legacy JSON file on disk
            with open(str(legacy_file), "w", encoding="utf-8") as f:
                json.dump({"vga_extract": True, "import_mode": "video_direct_no_asr"}, f)
            self.assertTrue(_raw_exists(legacy_file))

            migrated = migrate_all_json_to_sqlite(root)
            self.assertGreaterEqual(migrated, 1)
            # Physical file is gone from disk, but readable through SQLite
            self.assertFalse(_raw_exists(legacy_file))
            self.assertTrue(legacy_file.exists())
            data = json.loads(legacy_file.read_text(encoding="utf-8"))
            self.assertEqual(data["import_mode"], "video_direct_no_asr")

            # Verify Yuketang activities/<id>.json and questions/<id>.json with identical stem do not collide
            act_file = root / "yuketang" / "classrooms" / "26260946" / "activities" / "999.json"
            q_file = root / "yuketang" / "classrooms" / "26260946" / "questions" / "999.json"
            act_file.parent.mkdir(parents=True, exist_ok=True)
            q_file.parent.mkdir(parents=True, exist_ok=True)
            act_file.write_text('{"status": "done"}', encoding="utf-8")
            q_file.write_text('[{"id": "q1"}]', encoding="utf-8")
            self.assertEqual(json.loads(act_file.read_text(encoding="utf-8"))["status"], "done")
            self.assertEqual(json.loads(q_file.read_text(encoding="utf-8"))[0]["id"], "q1")


class WindowsReportRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pr35_issue9_unconfigured_chat_models_never_503_even_after_saving_sentence_model(self):
        from fastapi import FastAPI
        from sonalore_app.classroom_chat import classroom_chat_router

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prefs = AIPreferences(root / "ai-settings.json")
            secrets = AISecretStore(root / "ai-secrets.json")
            # Simulate item #11: user saves sentence model without configuring chat key
            prefs.save(
                {
                    "function_providers": {
                        "sentence": {
                            "base_url": "https://api.example.com/v1",
                            "model": "sonalore-windows-qa-20261211",
                        }
                    }
                },
                secrets,
            )
            test_app = FastAPI()
            test_app.include_router(classroom_chat_router(SimpleNamespace(find=lambda _: None), prefs, secrets, {}))
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=test_app), base_url="http://test") as client:
                resp = await client.get("/api/ai/classroom-chat/models")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json(), {"models": [], "source": "unconfigured"})

        chat_js = (Path(__file__).resolve().parent.parent / "static/js/classroom-chat.js").read_text(encoding="utf-8")
        self.assertIn("if (!explicit && (!settings || settings.saved_key === false)) return;", chat_js)
        self.assertIn("refreshModels: () => { if (settings?.saved_key !== false) void loadModels(true, false); }", chat_js)

    def test_pr35_issue16_prepare_model_automatically_resumes_after_transient_drop(self):
        from sonalore_app import model_setup

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            calls = []

            def flaky_download(repo_id, local_dir, max_workers=2):
                calls.append(local_dir)
                folder = Path(local_dir)
                folder.mkdir(parents=True, exist_ok=True)
                if len(calls) < 3:
                    # Simulate incomplete download interrupted by ChunkedEncodingError / TLS EOF
                    (folder / "model.safetensors.index.json").write_text(
                        json.dumps({"weight_map": {"w1": "part1.safetensors", "w2": "part2.safetensors"}}),
                        encoding="utf-8",
                    )
                    (folder / "part1.safetensors").write_bytes(b"partial")
                    raise OSError("Connection broken: IncompleteRead")
                (folder / "part2.safetensors").write_bytes(b"complete")

            with patch.dict("os.environ", {"SONALORE_MODEL_PATH": str(root / "model")}):
                plan = model_setup.prepare_model(flaky_download)
                self.assertTrue(plan["ready"])
                self.assertEqual(len(calls), 3)

    def test_pr35_issue18_recognition_status_updates_synchronously_on_session_shown(self):
        app_js = (Path(__file__).resolve().parent.parent / "static/app.js").read_text(encoding="utf-8")
        self.assertIn('$("#recognitionStatus").textContent = recognitionText(lastHealth, session?.inference);', app_js)
        with tempfile.TemporaryDirectory() as tmp:
            rec = RecordingRecord.create_live("导论", "机器学习", Path(tmp))
            rec.metadata["inference"] = {"provider": "local", "fallback": False, "dtype": "bfloat16"}
            item = rec.list_item()
            self.assertEqual(item["inference"]["provider"], "local")
            self.assertEqual(item["inference"]["dtype"], "bfloat16")


if __name__ == "__main__":
    unittest.main()
