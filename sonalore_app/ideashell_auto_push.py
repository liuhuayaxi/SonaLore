"""Server-owned, durable delivery of each generated note to IdeaShell."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from pathlib import Path

from .durable import atomic_json

PENDING = {'queued', 'waiting_retry'}
# Pause between two delivery attempts: a bulk course rename makes many quiet
# pushes due at once, and each push is several IdeaShell calls (429 otherwise).
DELIVERY_SPACING_SECONDS = 10


class PermanentPushError(ValueError):
    """The note cannot be pushed as it is; retrying would fail the same way."""


def _body(record):
    return str((record.metadata.get('ai_note_summary') or {}).get('summary') or '').strip()


class AutoPushQueue:
    def __init__(self, path: Path, find, busy, deliver, edit_enabled=lambda: True):
        self.path, self.find, self.busy, self.deliver = path, find, busy, deliver
        self.edit_enabled = edit_enabled
        self.spacing = DELIVERY_SPACING_SECONDS
        self.task = None
        # Due items whose recording is not finished. Waiting for the clock, or
        # waking the service for them, cannot help until the recording changes.
        self.stalled = set()
        self.wake = asyncio.Event()
        try:
            self.items = json.loads(path.read_text())
        except FileNotFoundError:
            self.items = []
        for item in self.items:
            if item['status'] == 'running':
                item['status'] = 'queued'

    def save(self):
        atomic_json(self.path, self.items)

    def enqueue(self, record, generation_id=''):
        if not _body(record):
            return
        # A generation retry reuses its receipt; a regeneration gets a new ID,
        # even if the resulting Markdown happens to be identical.
        generation_id = generation_id or uuid.uuid4().hex
        if any(i['recording_id'] == record.id and i['generation_id'] == generation_id for i in self.items):
            return
        item = dict(id=uuid.uuid4().hex, recording_id=record.id,
                               generation_id=generation_id, status='queued', attempts=0,
                               next_attempt=0, error='')
        self.items.append(item)
        self.save()
        record.metadata['ideashell_auto_push'] = {'status': 'queued', 'error': '', 'attempts': 0}
        record.save_metadata()
        self.wake.set()

    def pending_edit(self, ident):
        return next((i for i in self.items if i['recording_id'] == ident
                     and i.get('kind') == 'edit' and i['status'] in PENDING), None)

    def schedule_edit(self, record, quiet):
        """One durable push per recording, `quiet` seconds after the user's last edit."""
        if not _body(record):
            return None
        item = self.pending_edit(record.id)
        if item is None:
            # Only the newest edit receipt of a recording is worth keeping.
            self.items = [i for i in self.items if not (i['recording_id'] == record.id and i.get('kind') == 'edit')
                          or i['status'] == 'running']
            item = dict(id=uuid.uuid4().hex, recording_id=record.id, kind='edit',
                        generation_id='edit-' + uuid.uuid4().hex)
            self.items.append(item)
        # Each further edit moves the deadline and restarts the retry budget.
        item.update(status='queued', attempts=0, error='', next_attempt=time.time() + quiet,
                    quiet_seconds=quiet, updated_at=time.time())
        self.save()
        record.metadata['ideashell_auto_push'] = self.receipt(item)
        record.save_metadata()
        self.wake.set()
        return item

    def cancel_edits(self, record):
        """A push or pull already made IdeaShell current; drop the pending quiet push.

        The caller saves ``record``."""
        hits = [i for i in self.items if i['recording_id'] == record.id and i.get('kind') == 'edit' and i['status'] in PENDING]
        for item in hits:
            item.update(status='cancelled', updated_at=time.time())
        if hits:
            self.save()
            if (record.metadata.get('ideashell_auto_push') or {}).get('kind') == 'edit':
                record.metadata['ideashell_auto_push'] = self.receipt(hits[-1])  # 'cancelled' shows nothing
        return len(hits)

    def cancel_all_edits(self):
        """Quiet pushes were turned off: nothing already pending fires later."""
        for ident in {i['recording_id'] for i in self.items if i.get('kind') == 'edit' and i['status'] in PENDING}:
            record = self.find(ident)
            if record is not None and self.cancel_edits(record):
                record.save_metadata()

    @staticmethod
    def receipt(item):
        value = {key: item[key] for key in ('status', 'error', 'attempts', 'generation_id', 'updated_at') if key in item}
        if item.get('kind') == 'edit':
            value.update(kind='edit', due_at=item.get('next_attempt', 0), quiet_seconds=item.get('quiet_seconds', 0))
        return value

    async def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def report(self, item, status, error=''):
        item.update(status=status, error=error, updated_at=time.time())
        self.save()
        record = self.find(item['recording_id'])
        if record is not None:
            record.metadata['ideashell_auto_push'] = self.receipt(item)
            record.save_metadata()

    async def process(self, item):
        ident = item['recording_id']
        if self.busy(ident):
            return
        record = self.find(ident)
        if record is None:
            self.report(item, 'failed', '录音已移除，自动推送已停止')
            return
        if record.metadata.get('status') != 'completed':
            self.stalled.add(item['id'])
            return
        self.stalled.discard(item['id'])
        if item.get('kind') == 'edit':
            if not self.edit_enabled():
                self.report(item, 'cancelled')
                return
            # 'partial' is an unfinished push of this text: finish it.
            if (record.metadata.get('ideashell_sync') or {}).get('status') not in {'local_changes', 'partial'}:
                self.report(item, 'completed')  # already pushed manually or pulled
                return
            if not _body(record):
                self.report(item, 'failed', '笔记正文为空，未自动推送')
                return
        # Never guess whether an interrupted create succeeded. Manual
        # reconciliation remains available through the existing push button.
        operation = (record.metadata.get('ideashell_sync') or {}).get('create_operation') or {}
        if operation.get('status') in {'sending', 'unknown'}:
            self.report(item, 'failed', '上次闪念贝壳新建结果未知，请通过手动推送按钮核对关联')
            return
        item['attempts'] += 1
        self.report(item, 'running')
        try:
            result = await self.deliver(ident, item['generation_id'])
            if not result.get('synced'):
                raise RuntimeError('闪念贝壳没有确认推送成功')
        except asyncio.CancelledError:
            item['status'] = 'queued'
            self.save()
            raise
        except Exception as exc:
            detail = str(getattr(exc, 'detail', exc))[:500]
            record = self.find(ident)
            operation = ((record.metadata.get('ideashell_sync') or {}).get('create_operation') or {}) if record else {}
            # Content errors (e.g. no transcript for this mode) cannot heal by waiting;
            # network, rate-limit (429) and server (5xx) errors back off and retry.
            retry = (not isinstance(exc, PermanentPushError) and item['attempts'] < 4
                     and operation.get('status') not in {'sending', 'unknown'})
            item['next_attempt'] = time.time() + (30, 120, 600)[min(item['attempts'] - 1, 2)]
            self.report(item, 'waiting_retry' if retry else 'failed', detail)
        else:
            self.report(item, 'completed')

    async def run(self):
        while True:
            self.wake.clear()
            for item in list(self.items):
                if item['status'] in {'queued', 'waiting_retry'} and item.get('next_attempt', 0) <= time.time():
                    attempts = item.get('attempts', 0)
                    await self.process(item)
                    if item.get('attempts', 0) != attempts:  # a push was sent; space out the next one
                        await asyncio.sleep(self.spacing)
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=3)
            except asyncio.TimeoutError:
                pass
