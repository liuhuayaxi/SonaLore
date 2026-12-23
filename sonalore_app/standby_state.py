"""Live request bookkeeping used only by the full ASGI workbench."""
import asyncio
import os
import time
from urllib.parse import unquote

from .standby import volatile_response

SAFE_GETS = {'/api/health', '/api/config', '/api/library', '/api/session', '/api/tasks',
            '/api/ai-tasks', '/api/ai/settings', '/api/ai/secrets',
            '/api/mineru/settings', '/api/course-files', '/api/notes', '/course/api/status'}
SAFE_PAGES = {'/', '/workspace', '/library', '/tasks', '/course-files', '/course/'}
# Every page needs these, so each standby entry saves a fresh copy.
ALWAYS_WARM = {'/api/health', '/course/api/status', '/api/session', '/api/tasks', '/api/config', '/api/library'}
OVERDUE_RETRY_SECONDS = 30
OVERDUE_RETRY_LIMIT = 3600


def cacheable(path):
    if path in SAFE_GETS or path in SAFE_PAGES:
        return True
    parts = path.strip('/').split('/')
    if (len(parts) in {3, 4} and parts[:2] == ['api', 'recordings']
            and (len(parts) == 3 or parts[-1] in {'summary-status', 'chat'})):
        return True
    return (path.startswith('/api/') or path.startswith('/course/api/')) and not any(
        token in path for token in ('choose-', '/oauth/', '/download', '/playback',
                                   '/events', '/reveal', '/clipboard', '/open-pdf'))


def refreshable(path):
    # A passive page must not make a fresh external model/OAuth/smartclass probe
    # just because the local workbench is preparing to release its runtime.
    return cacheable(path) and not volatile_response(path)


def save_response(url,status,headers,body):
    import hashlib
    from .paths import PRIVATE_ROOT
    from .durable import atomic_bytes,atomic_json
    encoding=next((v for k,v in headers if k.lower()=='content-encoding'),'')
    if encoding=='gzip':
        import zlib
        body=zlib.decompressobj(16+zlib.MAX_WBITS).decompress(body,2*1024*1024+1)
    elif encoding:
        return False
    if len(body)>2*1024*1024:return False
    directory=PRIVATE_ROOT/'services/http-cache';directory.mkdir(parents=True,exist_ok=True);directory.chmod(0o700)
    key=hashlib.sha256(url.encode()).hexdigest()
    fields=[(k,v) for k,v in headers if k.lower() not in {'content-encoding','transfer-encoding','set-cookie'}]
    entry = {'status': status, 'headers': fields}
    path = url.partition('?')[0]
    if volatile_response(path):
        entry['generated_at'] = time.time()
        if unquote(path) == '/course/api/pending':
            # A hit in the live service's own cache must not restart the TTL.
            import json
            from datetime import datetime
            result = json.loads(body)
            if not isinstance(result, dict) or not isinstance(result.get('generated_at'), str):
                return False
            entry['generated_at'] = datetime.fromisoformat(result['generated_at']).timestamp()
    atomic_bytes(directory/(key+'.body'),body)
    atomic_json(directory/(key+'.json'),entry)
    return True


class Activity:
    def __init__(self, application):
        self.application = application
        self.last_action = time.monotonic()
        self.last_visit = float('-inf')
        self.urls = set()
        self.active = 0
        self.draining = False
        self.hibernating = False
        self.interruption = asyncio.Event()
        self.released = asyncio.Event()
        self.released.set()

    @property
    def interrupted(self):
        return self.interruption.is_set()

    async def __call__(self, scope, receive, send):
        kind = scope['type']
        path = scope.get('path', '')
        if kind not in {'http', 'websocket'}:
            return await self.application(scope, receive, send)
        headers = dict(scope.get('headers', []))
        token = os.getenv('SONALORE_INSTANCE', '')
        warm = bool(token) and headers.get(b'x-sonalore-standby-warm', b'').decode() == token
        if self.draining and not warm:
            if self.hibernating:
                return await reconnect(scope, send)
            self.interruption.set()
            await self.released.wait()
        events = kind == 'http' and path == '/api/library/events'
        if kind == 'websocket' or (scope.get('method') not in {'GET', 'HEAD', 'OPTIONS'} and not path.startswith('/api/service/')):
            self.last_action = self.last_visit = time.monotonic()
        candidate=kind=='http' and scope.get('method')=='GET' and cacheable(path) and not warm
        url=None
        if candidate:
            query = scope.get('query_string', b'').decode('ascii', errors='replace')
            url=scope.get('raw_path', path.encode()).decode('ascii', errors='replace') + ('?' + query if query else '')
        if not events and not warm:
            self.active += 1
            if (kind == 'http' and scope.get('method') == 'GET' and not path.startswith('/static/')
                    and url not in self.urls and url not in ALWAYS_WARM):
                # The light host cannot answer this one: someone is opening new
                # pages, and sleeping now would make the next click wait again.
                self.last_visit = time.monotonic()

        response={};chunks=[];size=0
        async def forwarded(message):
            nonlocal size
            # The TCP stream is handed to the light host without ending its
            # chunked event response. Clients retain the same EventSource.
            if events and self.hibernating and message['type'] == 'http.response.body':
                return
            await send(message)
            if candidate and message['type']=='http.response.start':
                response.update(status=message['status'],headers=[(k.decode('latin-1'),v.decode('latin-1')) for k,v in message.get('headers',[])])
            if candidate and message['type']=='http.response.body':
                block=message.get('body',b'');size+=len(block)
                if size<=2*1024*1024:chunks.append(block)
                if not message.get('more_body',False) and response.get('status')==304:
                    # A browser may retain an ETag from before this runtime.
                    # Warm this URL without conditional headers before sleep,
                    # even when its first observed response has no body.
                    self.urls.add(url)
                if not message.get('more_body',False) and size<=2*1024*1024 and response.get('status')==200:
                    content_type=next((v for k,v in response['headers'] if k.lower()=='content-type'),'')
                    if 'application/json' in content_type or path in SAFE_PAGES:
                        try:
                            if save_response(url,response['status'],response['headers'],b''.join(chunks)):
                                self.urls.add(url)
                        except (OSError,ValueError):pass
        try:
            await self.application(scope, receive, forwarded)
        finally:
            if not events and not warm:
                self.active -= 1


async def reconnect(scope, send):
    """Send a request that arrived during the handover to the light host's new connection."""
    if scope['type'] == 'websocket':
        await send({'type': 'websocket.close', 'code': 1012})
        return
    query = scope.get('query_string', b'')
    # A leading // would name another host.
    target = b'/' + (scope.get('raw_path') or scope['path'].encode()).lstrip(b'/')
    await send({'type': 'http.response.start', 'status': 307, 'headers': [
        (b'location', target + (b'?' + query if query else b'')), (b'cache-control', b'no-store'),
        (b'connection', b'close'), (b'content-length', b'0')]})
    await send({'type': 'http.response.body', 'body': b''})


def next_wake(deadlines, retries, now):
    """When to wake next, and how often each deadline was already missed.

    A deadline that is still due while the full service is idle is one it could
    not settle. Waking for it at once would restart the service every few
    seconds, so each further attempt waits twice as long.
    """
    missed, times = {}, []
    for key, at in deadlines.items():
        if at <= now:
            missed[key] = min(OVERDUE_RETRY_LIMIT, max(OVERDUE_RETRY_SECONDS, 2 * retries.get(key, 0)))
            at = now + missed[key]
        times.append(at)
    return min(times, default=None), missed


def restore_deadlines(drive):
    import json
    saved=json.loads(os.environ.pop('SONALORE_WAKE_DEADLINES','{}'))
    if 'drive_changed' in saved:
        drive.changed=saved['drive_changed']
    if saved.get('drive') is not None:
        drive.next_run=time.monotonic()+max(0,saved['drive']-time.time())


def companion_ready(status_path, mode_path, pid):
    """Do not sleep before the publisher acknowledges this particular wake."""
    import json
    try:
        status=json.loads(status_path.read_text())
        mode=json.loads(mode_path.read_text())
    except (OSError,ValueError):
        return False
    return (mode.get('pid')==pid and mode.get('mode')=='active'
            and status.get('qwenPid')==pid and status.get('qwenGeneration')==mode.get('at')
            and status.get('status') in {'waiting_for_change','failed','retry_on_next_change'})
