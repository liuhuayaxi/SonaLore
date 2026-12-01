"""Continue work that a service restart interrupted, once per task, after startup."""
import asyncio
import json
import logging
import os
import time
from pathlib import Path

from fastapi import HTTPException

from .durable import atomic_json
from .paths import PRIVATE_ROOT

AUTO_TYPES = {'summary', 'refinement', 'upload', 'pdf', 'course_pdf'}
START_DELAY = 45
GAP_SECONDS = 4
RECHECK_SECONDS = 30
MAX_PASSES = 120
# Ledger value for tasks that were already interrupted when auto-resume first
# ran on this library: that backlog is left for the user, never resumed.
BASELINE = 'baseline'


def enabled():
    return os.getenv('SONALORE_AUTO_RESUME', '1').strip().lower() not in {'0', 'false', 'off', 'no'}


def ledger_path():
    return PRIVATE_ROOT / 'tasks' / 'auto-resume.json'


def read_ledger(path=None):
    return _load(path) or {}


def _load(path=None):
    """The ledger, or None when it is missing or unreadable (auto-resume never ran here)."""
    try:
        data = json.loads(Path(path or ledger_path()).read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def realtime_lease_active():
    """A live ASR session holds a realtime marker named after its process id."""
    try:
        for marker in (PRIVATE_ROOT / 'compute-leases').glob('realtime-*'):
            try:
                os.kill(int(marker.name.split('-')[1]), 0)
                return True
            except (ValueError, ProcessLookupError):
                continue
            except OSError:
                return True
    except OSError:
        pass
    return False


def eligible(task):
    """Only restart interruptions: user pauses/cancels and real failures never qualify."""
    if task.get('type') not in AUTO_TYPES or task.get('status') != 'interrupted':
        return False
    if 'continue' not in (task.get('actions') or []):
        return False
    if task.get('family') == 'ai' and task.get('error_kind') != 'service_restart':
        return False
    return True


class AutoResume:
    def __init__(self, snapshot, perform, busy=lambda: False, path=None, delay=START_DELAY, gap=GAP_SECONDS, recheck=RECHECK_SECONDS):
        self.snapshot, self.perform, self.busy = snapshot, perform, busy
        self.path, self.delay, self.gap, self.recheck = Path(path) if path else None, delay, gap, recheck
        self.resumed = []
        # Ids interrupted when this process first looked; later passes only
        # retry these, so nothing interrupted afterwards is resumed unasked.
        self.candidates = None

    def ledger(self):
        return read_ledger(self.path)

    def save(self, data):
        try:
            atomic_json(self.path or ledger_path(), data)
        except OSError:
            logging.exception('Cannot save auto-resume ledger')

    async def run(self):
        if not enabled():
            return
        await asyncio.sleep(self.delay)
        for _ in range(MAX_PASSES):
            if not await self.once():
                return
            await asyncio.sleep(self.recheck)

    async def once(self):
        """One pass; True when work remains for a later pass (busy or retryable)."""
        tasks = self.snapshot()['tasks']
        if self.candidates is None:
            self.candidates = {task['id'] for task in tasks if eligible(task)}
            ledger = _load(self.path)
            if ledger is None:
                # First run on this library: whatever is interrupted now may be
                # weeks old. Record it as a baseline instead of resuming it.
                self.save({ident: BASELINE for ident in self.candidates})
                self.candidates = set()
                return False
        ledger = self.ledger()
        live = {task['id'] for task in tasks if task.get('status') != 'completed'}
        pruned = {key: value for key, value in ledger.items() if key in live}
        if pruned != ledger:
            ledger = pruned
            self.save(ledger)
        pending = [task for task in tasks if eligible(task) and task['id'] in self.candidates and task['id'] not in ledger]
        retry = False
        for task in pending:
            if self.busy():
                return True
            ledger[task['id']] = time.strftime('%Y-%m-%dT%H:%M:%S')
            self.save(ledger)
            try:
                await self.perform({'id': task['id'], 'action': 'continue'}, self.snapshot()['tasks'])
                self.resumed.append(task['id'])
            except HTTPException as exc:
                if exc.status_code == 409:
                    # Owner is busy right now; leave it eligible for a later pass.
                    ledger.pop(task['id'], None)
                    self.save(ledger)
                    retry = True
                else:
                    logging.warning('Auto-resume of %s failed: %s', task['id'], exc.detail)
            except Exception:
                logging.exception('Auto-resume of %s failed', task['id'])
            await asyncio.sleep(self.gap)
        return retry
