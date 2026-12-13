"""Automatic MinerU conversion of newly arrived courseware PDFs, and lesson suggestions."""
import asyncio
import json
import os
from datetime import datetime, timedelta

from .durable import atomic_json
from .paths import PRIVATE_ROOT

SUGGESTION_DAYS = 14
# A folder scan (startup, folder change) converts only PDFs added this recently;
# older unconverted files (textbooks, past exams) wait for an explicit click.
NEW_ARRIVAL_DAYS = 3
IDLE_BLOCKERS = {'recording', 'recording_operation', 'batch', 'classroom_chat', 'inference', 'pdf'}


class AutoSettings:
    def __init__(self, path=None):
        self.path = path or PRIVATE_ROOT / 'courseware-auto.json'

    def read(self):
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            value = {}
        return {'auto_convert_new_materials': value.get('auto_convert_new_materials', True) is not False}

    def save(self, raw):
        if not isinstance(raw, dict) or type(raw.get('auto_convert_new_materials')) is not bool:
            raise ValueError('自动转换开关必须是 true 或 false')
        value = {'auto_convert_new_materials': raw['auto_convert_new_materials']}
        atomic_json(self.path, value)
        return value


def env_disabled():
    return os.getenv('SONALORE_AUTO_CONVERT', '1').strip() == '0'


class CoursewareAuto:
    """Serial, deferred auto-conversion. Only local MinerU is started unattended:
    a remote provider keeps requiring the user's explicit convert click."""

    def __init__(self, api, busy=lambda: False, settings=None, interval=15):
        self.api, self.busy, self.interval = api, busy, interval
        self.settings = settings or AutoSettings()
        self.queue, self.seen, self.worker = [], set(), None

    def enabled(self):
        return not env_disabled() and self.settings.read()['auto_convert_new_materials']

    def status(self):
        return {**self.settings.read(), 'env_disabled': env_disabled(), 'enabled': self.enabled(), 'pending': len(self.queue)}

    def request(self, category, asset_id, *, force=False):
        key = (category, asset_id)
        if force:
            self.seen.discard(key)
        if self.enabled() and key not in self.queue and key not in self.seen and key not in self.api.tasks:
            self.queue.append(key)
            self.wake()

    def wake(self):
        if self.queue and (self.worker is None or self.worker.done()):
            try:
                self.worker = asyncio.get_running_loop().create_task(self.drain())
            except RuntimeError:
                pass

    async def scan(self):
        """Queue newly added unconverted PDFs; called after folder changes and at startup."""
        if not self.enabled():
            return
        store = self.api.store
        now = datetime.now()
        for category in list(store.settings.categories):
            try:
                items = await asyncio.to_thread(store.list, category)
            except (ValueError, OSError):
                continue
            for item in reversed(items):
                if self.eligible_item(item) and not item.get('missing') and self.arrived_recently(item, now):
                    self.request(category, item['id'])

    @staticmethod
    def arrived_recently(item, now=None):
        added = _parse(item.get('created_at'))
        return added is not None and (now or datetime.now()) - added <= timedelta(days=NEW_ARRIVAL_DAYS)

    def schedule_scan(self):
        try:
            asyncio.get_running_loop().create_task(self.scan())
        except RuntimeError:
            pass

    @staticmethod
    def eligible_item(item):
        return (str(item.get('name', '')).lower().endswith('.pdf')
                and (item.get('conversion') or {}).get('status', 'none') == 'none')

    def local_provider(self):
        from .inference_providers import inference_settings
        try:
            return inference_settings.for_task('mineru').get('mineru_provider', 'local') == 'local'
        except (ValueError, OSError):
            return False

    async def drain(self):
        while self.queue and self.enabled():
            if self.busy():
                await asyncio.sleep(self.interval)
                continue
            category, asset_id = key = self.queue[0]
            self.seen.add(key)
            try:
                item, _ = self.api.store.get(category, asset_id)
                if self.eligible_item(item) and self.local_provider():
                    await self.api.start_conversion(category, asset_id)
            except Exception as exc:
                print(f'课件自动转换未能开始：{exc}', flush=True)
            if key in self.queue: self.queue.remove(key)
            task = self.api.tasks.get(key)
            if task is not None:
                await asyncio.wait([task])


def _parse(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment


def suggest_lessons(store, recordings, category, asset_id, now=None):
    """Recent same-course lessons whose note did not use this finished material."""
    from .review_materials import active_file_ids
    now = now or datetime.now()
    item, _ = store.get(category, asset_id)
    state = item.get('conversion') or {}
    result = {'asset_id': asset_id, 'name': item.get('name', ''), 'category': category, 'lessons': []}
    done = _parse(state.get('updated_at'))
    if state.get('status') != 'completed' or done is None or now - done > timedelta(days=SUGGESTION_DAYS):
        return result
    active = active_file_ids(store.list(category))
    if asset_id not in active:
        return result
    for record in recordings.list_records():
        meta = record.metadata
        started = _parse(meta.get('started_at'))
        if meta.get('category') != category or meta.get('status') != 'completed' or started is None:
            continue
        if not timedelta(0) <= now - started <= timedelta(days=SUGGESTION_DAYS):
            continue
        if (meta.get('summary_job') or {}).get('status') in {'queued', 'running'}:
            continue
        note = meta.get('ai_note_summary') if isinstance(meta.get('ai_note_summary'), dict) else {}
        used = list(((note.get('material_version') or {}).get('course_files') or {}))
        pinned_ids = meta.get('review_material_ids') if isinstance(meta.get('review_material_ids'), list) else None
        selection = meta.get('review_material_selection')
        manual = bool(pinned_ids) and isinstance(selection, dict) and selection.get('source') == 'manual'
        if asset_id in used or asset_id in (pinned_ids or []):
            continue
        # A manual pin is extended, never replaced.
        base = pinned_ids if manual else used
        proposed = [i for i in dict.fromkeys(base) if i in active] + [asset_id]
        result['lessons'].append({'id': record.id, 'title': meta.get('title') or '课堂记录',
            'started_at': meta.get('started_at', ''), 'pinned': manual,
            'has_note': bool(note.get('summary')), 'proposed_material_ids': proposed})
    result['lessons'].sort(key=lambda row: row['started_at'], reverse=True)
    return result
