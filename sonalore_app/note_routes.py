"""Recording search, note history and seekable audio routes."""
import asyncio
import re
from contextlib import asynccontextmanager
from fastapi import APIRouter, Body, HTTPException
from .library_search import LibrarySearch
from . import note_history
from .audio import make_playback_audio
from .course_replay import replay_target
from .playback_cache import PlaybackCache


def note_router(store, recording_operation):
    search_index = LibrarySearch(store)
    playback_cache = PlaybackCache(make_playback_audio)

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            await playback_cache.close()

    router = APIRouter(lifespan=lifespan)

    def record_for(ident):
        record = store.find(ident)
        if record is None:
            raise HTTPException(404, '没有找到录音')
        return record

    @router.get('/api/library/search')
    async def search(q: str = '', category: str = '', offset: int = 0, limit: int = 30, chapter: str = '', date: str = ''):
        if len(q) > 200 or len(chapter) > 120 or offset < 0 or not 1 <= limit <= 100 or (date and not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date)):
            raise HTTPException(400, '搜索参数无效')
        return await asyncio.to_thread(search_index.search, q, category, offset, limit, chapter, date)

    @router.get('/api/recordings/{session_id}/versions')
    async def versions(session_id: str):
        return {'versions': note_history.versions(record_for(session_id))}

    @router.get('/api/recordings/{session_id}/replay-target')
    async def course_replay_target(session_id: str, seconds: float = 0):
        record = record_for(session_id)
        try:
            return replay_target(record, seconds)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get('/api/recordings/{session_id}/versions/{version_id}')
    async def version(session_id: str, version_id: str):
        record = record_for(session_id)
        try:
            note = note_history.read_version(record, version_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        current_note = record.metadata.get('ai_note_summary') or {}
        current = str(current_note.get('summary') or '')
        current_id = note_history.version_id(current_note)
        diff = await asyncio.to_thread(note_history.difference, note['summary'], current)
        return {'version': note, 'diff': diff, 'current_summary': current,
                'current_review_package': current_note.get('review_package'),
                'current_version_id': current_id, 'can_restore': note_history.version_id(note) != current_id}

    @router.post('/api/recordings/{session_id}/versions/{version_id}/restore')
    @recording_operation
    async def restore(session_id: str, version_id: str, payload: dict = Body(...)):
        record = record_for(session_id)
        current = record.metadata.get('ai_note_summary') or {}
        if (payload.get('expected_summary') != str(current.get('summary') or '')
                or ('expected_version_id' in payload
                    and payload['expected_version_id'] != note_history.version_id(current))):
            raise HTTPException(409, '笔记已经更新，请重新比较版本')
        try:
            previous = note_history.read_version(record, version_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from exc
        # Restore the version's asset/provenance root with its text. History
        # keeps the displaced current version through _persisted_note.
        record.metadata['ai_note_summary'] = dict(previous)
        summary = record.update_note_summary(previous['summary'], source='restored')
        from .ideashell_edit_push import note_edited
        note_edited(record)
        return {'summary': summary, 'session': record.public()}

    @router.get('/api/recordings/{session_id}/playback')
    async def playback(session_id: str):
        record = await asyncio.to_thread(record_for, session_id)
        if record.metadata.get('status') != 'completed':
            raise HTTPException(409, '结束并保存录音后可以回听')
        return await playback_cache.response(record.audio_path)

    return router
