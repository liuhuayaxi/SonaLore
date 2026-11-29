"""Push a user's own note edits to IdeaShell once they stop editing.

A body save, rename, course move or chapter change marks a linked note
'local_changes'. Each such edit moves one durable pending push per recording
QUIET seconds into the future (AutoPushQueue.schedule_edit); generation,
regeneration and adoption still push immediately. Pulling from IdeaShell
never schedules a push.
"""
import json
import os

from fastapi import APIRouter, Body, HTTPException

from .durable import atomic_json
from .paths import PRIVATE_ROOT

PREFERENCES = PRIVATE_ROOT / 'ideashell-preferences.json'
DEFAULT_QUIET_SECONDS = 1800
_queue = None


def quiet_seconds() -> float:
    try:
        return max(0.0, float(os.getenv('QWEN_ASR_EDIT_AUTOPUSH_QUIET_SECONDS') or DEFAULT_QUIET_SECONDS))
    except ValueError:
        return float(DEFAULT_QUIET_SECONDS)


def _read() -> dict:
    try:
        value = json.loads(PREFERENCES.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def enabled() -> bool:
    return _read().get('edit_auto_push') is not False  # default on


def public() -> dict:
    return {'enabled': enabled(), 'quiet_seconds': quiet_seconds()}


def note_edited(record) -> None:
    """Call after a user's own change; schedules only for a linked note with local changes."""
    if _queue is None or record is None or record.metadata.get('status') != 'completed' or not enabled():
        return
    if (record.metadata.get('ideashell_sync') or {}).get('status') == 'local_changes':
        _queue.schedule_edit(record, quiet_seconds())


def edit_push_router(queue) -> APIRouter:
    global _queue
    _queue = queue
    queue.edit_enabled = enabled
    router = APIRouter()

    @router.get('/api/ideashell/edit-auto-push')
    async def read_preference():
        return public()

    @router.put('/api/ideashell/edit-auto-push')
    async def save_preference(payload: dict = Body(...)):
        if type(payload.get('enabled')) is not bool:
            raise HTTPException(400, '编辑后自动推送开关必须是布尔值')
        atomic_json(PREFERENCES, {**_read(), 'edit_auto_push': payload['enabled']})
        if not payload['enabled']:
            queue.cancel_all_edits()
        return public()

    return router
