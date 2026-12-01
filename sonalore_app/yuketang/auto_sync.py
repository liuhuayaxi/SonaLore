"""Background Yuketang sync after a SmartClass import (at most once per 6 h per course).

Runs on the service's single job slot, so it never overlaps a login/sync and never
blocks note generation. When the login has expired the course is remembered in
``auto_sync.json`` (shown as a banner); once a login succeeds the pending courses
are synced automatically.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from typing import Any

from ..durable import atomic_json

SYNC_INTERVAL = 6 * 3600
SYNC_TIMEOUT = 30 * 60


def _epoch(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value)).timestamp()
    except (TypeError, ValueError):
        return 0.0


class AutoSync:
    def __init__(self, service, clock=time.time, interval: float = SYNC_INTERVAL, timeout: float = SYNC_TIMEOUT) -> None:
        self.service, self.clock, self.interval, self.timeout = service, clock, interval, timeout
        self._mutex = threading.Lock()
        self._category = ""
        service.after_job = self.after_job

    @property
    def path(self):
        return self.service.store.root / "auto_sync.json"

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data.setdefault("attempts", {})
        data.setdefault("login_pending", [])
        return data

    def _save(self, data: dict[str, Any]) -> None:
        try:
            self.service.store.ensure()
            atomic_json(self.path, data)
        except OSError:
            pass

    def public(self) -> dict[str, Any]:
        return {"login_pending": list(self._load()["login_pending"])}

    def _last_sync(self, category: str) -> float:
        times = []
        for item in self.service.store.classrooms_for(category):
            try:
                times.append(_epoch(self.service.store.classroom(item["classroom_id"]).get("last_sync")))
            except RuntimeError:
                pass
        return max(times, default=0.0)

    def _set_pending(self, category: str, pending: bool) -> None:
        with self._mutex:
            data = self._load()
            items = [c for c in data["login_pending"] if c != category]
            data["login_pending"] = items + [category] if pending else items
            self._save(data)

    def _start(self, category: str) -> bool:
        try:
            self.service.start_sync(category)
        except (RuntimeError, ValueError):
            return False
        self._category = category
        thread = self.service._thread
        timer = threading.Timer(self.timeout, lambda: self.service.stop() if self.service._thread is thread and thread.is_alive() else None)
        timer.daemon = True
        timer.start()
        return True

    def on_import_completed(self, category: str) -> bool:
        """Called after a SmartClass import finished; True when a sync was started or login flagged."""
        category = str(category or "")
        try:
            if not category or not self.service.store.classrooms_for(category):
                return False
            now = self.clock()
            data = self._load()
            if now - max(self._last_sync(category), float(data["attempts"].get(category, 0))) < self.interval:
                return False
            if self.service.job.get("login_state", {}).get("logged_in") is False:
                self._set_pending(category, True)
                return True
            if not self._start(category):
                return False
            with self._mutex:
                data = self._load()
                data["attempts"][category] = now
                self._save(data)
            return True
        except Exception:  # never let a sync problem affect note generation
            return False

    def after_job(self, kind: str, status: str) -> None:
        if kind == "sync":
            category, self._category = self._category, ""
            if category and status == "login_required":
                self._set_pending(category, True)
            elif category and status in {"completed", "partial"}:
                self._set_pending(category, False)
        elif kind == "login" and status == "completed":
            pending = self._load()["login_pending"]
            if pending:
                threading.Thread(target=self._sync_pending, args=(list(pending),), name="yuketang-auto-sync", daemon=True).start()

    def _sync_pending(self, categories: list[str]) -> None:
        for category in categories:
            thread = self.service._thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(self.timeout)
            if self._start(category):
                self._set_pending(category, False)
                data = self._load()
                data["attempts"][category] = self.clock()
                self._save(data)
                thread = self.service._thread
                if thread is not None:
                    thread.join(self.timeout)
