from tests import isolation  # Must precede application imports.

import tempfile
import threading
import unittest
from pathlib import Path

from qwen_asr_app.yuketang.service import YuketangService
from qwen_asr_app.yuketang.store import BankStore, now_iso

HOUR = 3600


class Clock:
    value = 1_800_000_000.0

    def __call__(self):
        return self.value


class AutoSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = BankStore(Path(self.tmp.name))
        self.store.ensure()
        self.store.bindings_path.write_text('{"courses": {"高数": [{"classroom_id": "123", "name": "x"}]}}')
        self.service = YuketangService(self.store)
        self.clock = Clock()
        self.auto = self.service.auto_sync
        self.auto.clock = self.clock
        self.started = []
        self.service.start_sync = lambda category: self.started.append(category) or self._fake_job()

    def _fake_job(self):
        self.service._thread = threading.Thread(target=lambda: None)
        self.service._thread.start()
        self.service._thread.join()
        return {}

    def test_starts_once_per_interval_and_ignores_unbound(self):
        self.assertFalse(self.auto.on_import_completed("物理"))
        self.assertTrue(self.auto.on_import_completed("高数"))
        self.assertFalse(self.auto.on_import_completed("高数"))
        self.clock.value += 7 * HOUR
        self.assertTrue(self.auto.on_import_completed("高数"))
        self.assertEqual(self.started, ["高数", "高数"])

    def test_recent_successful_sync_skips(self):
        self.store.save_classroom("123", {"last_sync": now_iso()})
        self.clock.value = __import__("time").time()
        self.assertFalse(self.auto.on_import_completed("高数"))
        self.assertEqual(self.started, [])

    def test_busy_service_does_not_record_attempt(self):
        def busy(category):
            raise RuntimeError("busy")
        self.service.start_sync = busy
        self.assertFalse(self.auto.on_import_completed("高数"))
        self.service.start_sync = lambda category: self.started.append(category) or self._fake_job()
        self.assertTrue(self.auto.on_import_completed("高数"))

    def test_expired_login_sets_banner_flag_then_login_triggers_sync(self):
        self.service.job["login_state"] = {"logged_in": False}
        self.assertTrue(self.auto.on_import_completed("高数"))
        self.assertEqual(self.started, [])
        self.assertEqual(self.service.status()["auto_sync"]["login_pending"], ["高数"])
        self.service.job["login_state"] = {"logged_in": True}
        self.auto.after_job("login", "completed")
        for _ in range(100):
            if self.started and not self.auto.public()["login_pending"]:
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.started, ["高数"])
        self.assertEqual(self.auto.public()["login_pending"], [])

    def test_sync_login_required_flags_pending(self):
        self.auto._category = "高数"
        self.auto.after_job("sync", "login_required")
        self.assertEqual(self.auto.public()["login_pending"], ["高数"])
        self.auto._category = "高数"
        self.auto.after_job("sync", "completed")
        self.assertEqual(self.auto.public()["login_pending"], [])


if __name__ == "__main__":
    unittest.main()
