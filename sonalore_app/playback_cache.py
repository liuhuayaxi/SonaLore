"""Reuse a seekable M4A while playback range requests are active."""
import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

from .media_retention import file_worker
from .recording_catalog import file_stamp


@dataclass
class Playback:
    directory: tempfile.TemporaryDirectory
    conversion: asyncio.Task
    users: int = 0
    expiry: asyncio.TimerHandle | None = None


class PlaybackResponse(FileResponse):
    def __init__(self, path, release):
        super().__init__(path, media_type='audio/mp4', headers={'Cache-Control': 'no-store'})
        self.release = release

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


class PlaybackCache:
    def __init__(self, convert, idle_seconds=300):
        self.convert = convert
        self.idle_seconds = idle_seconds
        self.entries = {}

    async def response(self, source):
        source = source.resolve()
        stamp = file_stamp(source)
        if stamp is None or not source.is_file():
            raise HTTPException(404, '录音文件已不存在')
        key = (source, stamp)
        for old_key, old in tuple(self.entries.items()):
            if old_key[0] == source and old_key != key and not old.users and old.conversion.done():
                self._remove(old_key)
        entry = self.entries.get(key)
        if entry is None:
            directory = tempfile.TemporaryDirectory(prefix='sonalore-playback-')
            output = Path(directory.name) / 'playback.m4a'
            task = asyncio.create_task(file_worker(self.convert, source, output))
            self.entries[key] = entry = Playback(directory, task)
            task.add_done_callback(lambda done: self._converted(key, done))
        if entry.expiry is not None:
            entry.expiry.cancel()
            entry.expiry = None
        entry.users += 1
        try:
            await asyncio.shield(entry.conversion)
            if file_stamp(source) != stamp:
                raise HTTPException(409, '录音文件已更新，请重新回听')
            return PlaybackResponse(Path(entry.directory.name) / 'playback.m4a',
                                    lambda: self._release(key))
        except BaseException:
            self._release(key)
            raise

    def _converted(self, key, task):
        # Retrieve the exception even if every waiting request disconnected.
        if not task.cancelled():
            task.exception()
        self._expire_when_idle(key)

    def _release(self, key):
        self.entries[key].users -= 1
        self._expire_when_idle(key)

    def _expire_when_idle(self, key):
        entry = self.entries.get(key)
        if entry is None or entry.users or not entry.conversion.done() or entry.expiry is not None:
            return
        if entry.conversion.cancelled() or entry.conversion.exception() is not None:
            self._remove(key)
            return
        entry.expiry = asyncio.get_running_loop().call_later(self.idle_seconds, self._remove, key)

    def _remove(self, key):
        entry = self.entries.pop(key)
        if entry.expiry is not None:
            entry.expiry.cancel()
        entry.directory.cleanup()

    async def close(self):
        await asyncio.gather(*(entry.conversion for entry in self.entries.values()), return_exceptions=True)
        for key in tuple(self.entries):
            self._remove(key)
