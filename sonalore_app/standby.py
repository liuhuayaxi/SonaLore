"""Small stdlib-only idle host. Re-exec the full workbench on real work.

The same PID, listening socket and instance token survive the transition.
Cached reads and static assets do not load FastAPI, inference or PDF modules.
"""
from contextlib import suppress
import errno
import hashlib
import json
import os
import select
import signal
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

from .request_security import http_request_allowed, service_header

TYPES = {'.html':'text/html; charset=utf-8', '.js':'text/javascript', '.mjs':'text/javascript',
         '.css':'text/css', '.json':'application/json', '.png':'image/png', '.webp':'image/webp',
         '.svg':'image/svg+xml', '.woff':'font/woff', '.woff2':'font/woff2', '.ttf':'font/ttf',
         '.wasm':'application/wasm', '.ico':'image/x-icon'}


COURSE_CACHE_TTL = 120
COURSE_LISTS = {'/course/api/pending', '/course/api/lessons'}


def volatile_response(path):
    path = unquote(path)
    return path in COURSE_LISTS or path == '/api/ideashell/status' or path.endswith('/models')


def cached_response(cache, url):
    """A miss must leave the request on the socket for the restored server."""
    parsed = urlsplit(url)
    volatile = volatile_response(parsed.path)
    if 'refresh' in parse_qs(parsed.query, keep_blank_values=True):
        return None
    key = hashlib.sha256(url.encode()).hexdigest()
    try:
        entry = json.loads((cache / (key + '.json')).read_text())
        if not isinstance(entry, dict) or not (cache / (key + '.body')).is_file():
            return None
        if volatile:
            created = float(entry['generated_at'])
            now = time.time()
            # The pending window rolls over at midnight in China (UTC+8).
            if not 0 <= now - created < COURSE_CACHE_TTL:
                return None
            if unquote(parsed.path) in COURSE_LISTS and (created + 8 * 3600) // 86400 != (now + 8 * 3600) // 86400:
                return None
        return key, entry
    except (OSError, ValueError, KeyError, TypeError):
        return None


def mode(path, value):
    # Diagnostics for the publisher and scripts. A full disk must not stop the service.
    with suppress(OSError):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'mode':value, 'pid':os.getpid(), 'at':time.time()}))
        temporary.replace(path)


def inherited_connections(*variables):
    """Take ownership of optional client sockets left open across exec."""
    seen = set()
    for variable in variables:
        for value in filter(None, os.environ.pop(variable, '').split(',')):
            connection = None
            try:
                descriptor = int(value)
                if descriptor < 0 or descriptor in seen:
                    continue
                seen.add(descriptor)
                connection = socket.socket(fileno=descriptor)
                connection.set_inheritable(False)
                connection.setblocking(False)
            except (OSError, ValueError, OverflowError):
                if connection is not None:
                    with suppress(OSError):
                        connection.close()
                continue
            yield connection


def register_client(queue, connections, connection):
    descriptor = connection.fileno()
    try:
        queue.control([select.kevent(descriptor, filter=select.KQ_FILTER_READ, flags=select.KQ_EV_ADD)], 0, 0)
    except OSError:
        with suppress(OSError):
            connection.close()
        return
    connections[descriptor] = connection


class RestoreRuntime(Exception):
    """Only the full service can continue; nothing was consumed from the socket."""


def accept_clients(listener):
    """Yield waiting connections. One that is already gone must not stop the service."""
    while True:
        try:
            connection, _ = listener.accept()
        except BlockingIOError:
            return
        except ConnectionAbortedError:
            continue
        except OSError as error:
            if error.errno == errno.EMFILE:
                # The full service holds no watch descriptors, so it can accept this one.
                raise RestoreRuntime from error
            time.sleep(.1)  # The backlog keeps the connection for the next round.
            return
        try:
            connection.setblocking(False)
        except OSError:
            connection.close()
            continue
        yield connection


def raise_descriptor_limit(needed):
    """Watching a large library needs one descriptor per file; launchd starts with 256."""
    import resource  # POSIX only; the idle host never runs on Windows.
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    # macOS refuses values above kern.maxfilesperproc even when hard is unlimited.
    for limit in (needed, min(needed, 10240)):
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        if soft == resource.RLIM_INFINITY or limit <= soft:
            break
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
            break
        except (OSError, ValueError):
            continue
    return resource.getrlimit(resource.RLIMIT_NOFILE)[0]


def watch_files(queue, watch, limit):
    """Watch saved paths. Return their descriptors and whether any changed meanwhile."""
    watched, changed = [], False
    for path, stamp in watch:
        if limit >= 0 and len(watched) >= limit - 128:
            break  # keep descriptors for clients; folders are listed first
        try:
            descriptor = os.open(path, getattr(os, 'O_EVTONLY', os.O_RDONLY))
        except (FileNotFoundError, NotADirectoryError):
            changed = True
            continue
        except OSError:
            # Not readable is not a change: waking for it would repeat forever.
            continue
        watched.append(descriptor)
        try:
            stat = os.fstat(descriptor)
            changed |= [stat.st_ino, stat.st_mtime_ns] != stamp
            queue.control([select.kevent(descriptor, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD|select.KQ_EV_CLEAR,
                fflags=select.KQ_NOTE_WRITE|select.KQ_NOTE_RENAME|select.KQ_NOTE_DELETE)], 0, 0)
        except OSError:
            continue
    return watched, changed


def wake(listener, state, metadata, accepted=None, streams=(), idle=(), changed=False):
    descriptor = listener.fileno()
    os.set_inheritable(descriptor, True)
    environment = dict(os.environ)
    environment.pop('SONALORE_STANDBY_STATE', None)
    environment['SONALORE_PRIOR_CACHE']=str(state)
    environment['SONALORE_LISTEN_FD'] = str(descriptor)
    environment['SONALORE_WAKE_DEADLINES']=json.dumps({**metadata.get('deadlines',{}),
        'drive_changed':bool(changed or metadata.get('drive_changed')), 'library_changed':bool(changed)})
    environment['SONALORE_EVENT_FDS'] = ','.join(str(s.fileno()) for s in streams)
    for stream in streams:
        os.set_inheritable(stream.fileno(), True)
    idle=[s for s in idle if accepted is None or s.fileno()!=accepted.fileno()]
    for stream in idle:os.set_inheritable(stream.fileno(),True)
    environment['SONALORE_IDLE_FDS']=','.join(str(s.fileno()) for s in idle)
    if accepted is not None:
        os.set_inheritable(accepted.fileno(), True)
        environment['SONALORE_ACCEPTED_FD'] = str(accepted.fileno())
    else:
        environment.pop('SONALORE_ACCEPTED_FD', None)
    os.execve(sys.executable, [sys.executable, '-m', 'sonalore_app.server', *sys.argv[1:]], environment)


def reply(connection, status, headers, body=b'', file=None, head=False):
    reasons = {200:'OK', 206:'Partial Content', 304:'Not Modified', 400:'Bad Request', 403:'Forbidden', 404:'Not Found', 503:'Service Unavailable'}
    prefix = f'HTTP/1.1 {status} {reasons.get(status,"Response")}\r\n'
    excluded = {'connection','transfer-encoding','content-length','content-encoding'}
    pairs = [(k,v) for k,v in headers if k.lower() not in excluded]
    length = file.stat().st_size if file is not None else len(body)
    pairs += [('Content-Length',str(0 if status == 304 else length)), ('Connection','close')]
    connection.settimeout(2)
    connection.sendall((prefix+''.join(k+': '+v+'\r\n' for k,v in pairs)+'\r\n').encode('latin-1'))
    if head or status == 304:
        return
    if file is not None:
        with file.open('rb') as source:
            while data := source.read(16384):
                connection.sendall(data)
    else:
        connection.sendall(body)


def health_body(path):
    data = json.loads(path.read_text())
    data.update(pid=os.getpid(), status='idle', detail='Qwen3-ASR 已待命 · 操作时自动恢复',
                local_model_loaded=False, asr_worker_pid=None,
                cpu_seconds=time.process_time(),
                standby={'mode':'standby','blockers':[]})
    # proc_pidinfo reports current resident bytes without importing the full
    # runtime-memory module (which intentionally imports asyncio).
    try:
        import ctypes
        buffer = ctypes.create_string_buffer(96)
        library = ctypes.CDLL('/usr/lib/libproc.dylib')
        if library.proc_pidinfo(os.getpid(),4,0,buffer,96) == 96:
            import struct
            resident = struct.unpack_from('Q',buffer.raw,8)[0]
            data['memory'] = {'rss_bytes':resident, 'asr_worker_rss_bytes':0}
    except (OSError,AttributeError):
        pass
    return json.dumps(data,ensure_ascii=False).encode()


def run(args):
    state = Path(os.environ['SONALORE_STANDBY_STATE'])
    metadata = json.loads(state.read_text())
    root = Path(metadata['root'])
    cache = state.parent/'http-cache'
    listener = socket.socket(fileno=int(os.environ.pop('SONALORE_LISTEN_FD')))
    listener.setblocking(False)
    os.set_inheritable(listener.fileno(), False)
    queue = select.kqueue()
    clients, events = {}, {}
    stopped = False
    def stop(*_):
        nonlocal stopped
        stopped = True
        raise SystemExit(0)
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,stop)
    queue.control([select.kevent(listener.fileno(),filter=select.KQ_FILTER_READ,flags=select.KQ_EV_ADD)],0,0)
    for connection in inherited_connections('SONALORE_IDLE_FDS'):
        register_client(queue, clients, connection)
    # Existing chunked SSE connections retain their TCP and HTTP state.
    for stream in inherited_connections('SONALORE_EVENT_FDS'):
        register_client(queue, events, stream)
    watch = metadata.get('watch', [])
    watched, changed = watch_files(queue, watch, raise_descriptor_limit(len(watch)+256))
    mode(state.parent/'mode.json','standby')
    if changed:
        wake(listener,state,metadata,streams=events.values(),idle=clients.values(),changed=True)
    last_heartbeat = time.monotonic()
    try:
        while not stopped:
            deadline=metadata.get('wake_at')
            if deadline is not None and time.time()>=deadline:
                wake(listener,state,metadata,streams=events.values(),idle=clients.values())
            timeout=max(.1,15-(time.monotonic()-last_heartbeat)) if events else None
            if deadline is not None:
                timeout=min(timeout,max(.1,deadline-time.time())) if timeout is not None else max(.1,deadline-time.time())
            try:
                notices = queue.control(None,256,timeout)
            except InterruptedError:
                continue
            if any(event.filter == select.KQ_FILTER_VNODE for event in notices):
                wake(listener,state,metadata,streams=events.values(),idle=clients.values(),changed=True)
            for event in notices:
                descriptor = event.ident
                if descriptor == listener.fileno():
                    try:
                        for connection in accept_clients(listener):
                            register_client(queue, clients, connection)
                    except RestoreRuntime:
                        wake(listener,state,metadata,streams=events.values(),idle=clients.values())
                    continue
                if descriptor in events:
                    stream = events[descriptor]
                    # EventSource clients never send more request data. Any
                    # readable EOF or pipelined input closes this stream.
                    events.pop(descriptor).close()
                    continue
                connection = clients.get(descriptor)
                if connection is None:continue
                try:
                    try:
                        raw = connection.recv(65536, socket.MSG_PEEK)
                    except BlockingIOError:
                        continue
                    if not raw:raise OSError('closed')
                    if b'\r\n\r\n' not in raw:raise RestoreRuntime
                    first,*lines = raw.split(b'\r\n\r\n',1)[0].decode('latin-1').split('\r\n')
                    method,url,_ = first.split(' ',2)
                    headers = {k.lower():v.strip() for line in lines if ':' in line for k,v in [line.split(':',1)]}
                    path = urlsplit(url).path
                    request=SimpleNamespace(base_url='http://'+headers.get('host',''),headers=headers,
                                            method=method,url=SimpleNamespace(path=path))
                    allowed=http_request_allowed(request,os.getenv('SONALORE_ALLOWED_ORIGINS',''),
                                                 testing=bool(os.getenv('SONALORE_DATA_DIR')) and os.getenv('SONALORE_PACKAGED') != '1')
                    control=(bool(os.getenv('SONALORE_INSTANCE')) and path.startswith('/api/service/') and method=='POST'
                             and service_header(headers, 'control')==os.getenv('SONALORE_INSTANCE'))
                    cached = None
                    if allowed and method in {'GET', 'HEAD'} and url in metadata['urls']:
                        cached = cached_response(cache, url)
                    handled=(not allowed or control or
                             (method in {'GET','HEAD'} and (path=='/api/library/events' or
                              path.startswith('/static/') or cached is not None)))
                    if handled:
                        # A TCP close with unread request bytes can reset the
                        # connection and discard an otherwise valid response.
                        remaining=raw.index(b'\r\n\r\n')+4+min(4096,int(headers.get('content-length','0')))
                        connection.settimeout(2)
                        while remaining:
                            data=connection.recv(min(remaining,16384))
                            if not data:raise OSError('incomplete request')
                            remaining-=len(data)
                    if not allowed:
                        reply(connection,403,[('Content-Type','application/json')],b'{"detail":"Untrusted request origin"}')
                    elif control:
                        reply(connection,200,[('Content-Type','application/json')],b'{"ready":true}')
                        if path.endswith('/request-stop'):stopped = True
                    elif path == '/api/library/events' and method == 'GET':
                        connection.settimeout(2)
                        payload=f'data: {metadata["revision"]}\n\n'.encode()
                        connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nTransfer-Encoding: chunked\r\n\r\n'+f'{len(payload):x}\r\n'.encode()+payload+b'\r\n')
                        connection.setblocking(False);events[descriptor] = clients.pop(descriptor)
                        continue
                    elif method in {'GET','HEAD'} and path.startswith('/static/'):
                        file = (root/unquote(path).lstrip('/')).resolve()
                        if not file.is_relative_to(root/'static') or not file.is_file():
                            reply(connection,404,[],b'Not found')
                        else:
                            stat=file.stat();etag=f'W/"{stat.st_size}-{stat.st_mtime_ns}"'
                            status=304 if headers.get('if-none-match') == etag else 200
                            reply(connection,status,[('Content-Type',TYPES.get(file.suffix,'application/octet-stream')),('ETag',etag)],file=file,head=method=='HEAD')
                    elif cached is not None:
                        key, entry = cached
                        fields=entry['headers'];etag=next((v for k,v in fields if k.lower()=='etag'),None)
                        status=304 if etag and headers.get('if-none-match')==etag else entry['status']
                        if path=='/api/health':reply(connection,200,fields,health_body(cache/(key+'.body')),head=method=='HEAD')
                        else:reply(connection,status,fields,file=cache/(key+'.body'),head=method=='HEAD')
                    else:
                        # No bytes were consumed: HTTP bodies and WebSocket
                        # handshakes continue in the fully restored ASGI host.
                        raise RestoreRuntime
                except RestoreRuntime:
                    # Not inside the try block: a failed exec must reach the log.
                    wake(listener,state,metadata,accepted=connection,streams=events.values(),idle=clients.values())
                except (OSError,ValueError,KeyError):
                    pass
                except Exception as error:
                    # One malformed request or cache entry must not end the only service process.
                    print(f'待机服务未能处理一次请求：{type(error).__name__}: {error}', file=sys.stderr, flush=True)
                clients.pop(descriptor,None)
                connection.close()
            if events and time.monotonic()-last_heartbeat>=15:
                for descriptor,stream in list(events.items()):
                    try:stream.sendall(b'd\r\n: keepalive\n\n\r\n')
                    except OSError:events.pop(descriptor).close()
                last_heartbeat=time.monotonic()
    finally:
        for stream in [*clients.values(),*events.values()]:stream.close()
        for descriptor in watched:os.close(descriptor)
        listener.close();queue.close()
        mode(state.parent/'mode.json','stopped')
