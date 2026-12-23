"""Full ASGI runtime; its imported modules are released on idle re-exec."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import hashlib
import importlib
import json
import logging
import os
from pathlib import Path
import signal
import socket
import stat as stat_module
import sys
import time

import uvicorn

from .standby import inherited_connections
from .standby_state import ALWAYS_WARM,Activity,refreshable

logger = logging.getLogger('uvicorn.error')
# After someone opened a page the light host cannot serve, or files changed,
# stay awake this many times longer than after other work (5 s -> 60 s).
VISIT_FACTOR = 12
FAILED_STANDBY_RETRY_SECONDS = 60


class TrackedExecutor(ThreadPoolExecutor):
    """The default executor, aware of unfinished work.

    Cancelling a task does not stop its thread. Entering standby then waits for
    that thread inside asyncio.run while every new request hangs unanswered.
    """
    def __init__(self):
        super().__init__(thread_name_prefix='asyncio')
        self.unfinished = set()

    def submit(self, function, /, *args, **kwargs):
        future = super().submit(function, *args, **kwargs)
        self.unfinished.add(future)
        future.add_done_callback(self.unfinished.discard)
        return future


def _raw_fs():
    db_mod = sys.modules.get('sonalore_app.database')
    if db_mod is not None:
        return (
            getattr(db_mod, '_RAW_OS_STAT', os.stat),
            getattr(db_mod, '_RAW_OS_SCANDIR', os.scandir),
            getattr(db_mod, '_raw_is_dir', lambda p: Path(p).is_dir()),
            getattr(db_mod, '_raw_is_file', lambda p: Path(p).is_file()),
        )
    def is_dir(path):
        try:
            return stat_module.S_ISDIR(os.stat(os.fspath(path)).st_mode)
        except OSError:
            return False
    def is_file(path):
        try:
            return stat_module.S_ISREG(os.stat(os.fspath(path)).st_mode)
        except OSError:
            return False
    return os.stat, os.scandir, is_dir, is_file


def _refresh_standby_watch(standby_file):
    from .durable import atomic_json
    raw_stat, _, _, _ = _raw_fs()
    try:
        metadata = json.loads(Path(standby_file).read_text())
    except (OSError, ValueError):
        return
    refreshed = []
    for item in metadata.get('watch', []):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        path_str = item[0]
        try:
            st = raw_stat(path_str)
            refreshed.append([path_str, [st.st_ino, st.st_mtime_ns]])
        except OSError:
            pass
    metadata['watch'] = refreshed
    atomic_json(Path(standby_file), metadata)


class IdleServer(uvicorn.Server):
    def __init__(self, config):
        super().__init__(config)
        self.standby_sockets = []
        self.event_sockets = []
        self.idle_sockets = []
        self.standby_file = None
        self.activity = None
        self.executor = None
        self.standby_retry_at = 0
        self.standby_cancelled = False
        self.enabled = (sys.platform == 'darwin' and os.getenv('SONALORE_STANDBY') != '0'
                        and (os.getenv('SONALORE_TESTING') != '1' or os.getenv('SONALORE_STANDBY') == '1'))

    async def startup(self, sockets=None):
        if self.enabled:
            if not self.config.loaded:
                self.config.load()
            self.activity = Activity(self.config.loaded_app)
            self.executor = TrackedExecutor()
            asyncio.get_running_loop().set_default_executor(self.executor)
            with suppress(ValueError, AttributeError):
                if json.loads(os.environ.get('SONALORE_WAKE_DEADLINES') or '{}').get('library_changed'):
                    # Synced files arrive in bursts; do not restart once per burst.
                    self.activity.last_visit = time.monotonic()
            prior=os.environ.pop('SONALORE_PRIOR_CACHE','')
            if prior:
                try:
                    metadata=json.loads(Path(prior).read_text())
                    self.activity.urls.update(metadata.get('urls',[]))
                    restore=getattr(self.owner(),'restore_standby_context',None)
                    if restore:restore(metadata)
                except (OSError,ValueError):pass
            self.config.loaded_app = self.activity
        await super().startup(sockets)
        if self.enabled:
            self.activity.last_action = time.monotonic()
            loop = asyncio.get_running_loop()
            for accepted in inherited_connections('SONALORE_IDLE_FDS', 'SONALORE_ACCEPTED_FD'):
                try:
                    await loop.connect_accepted_socket(
                        lambda: self.config.http_protocol_class(
                            config=self.config,
                            server_state=self.server_state,
                            app_state=self.lifespan.state,
                            _loop=loop,
                        ),
                        accepted,
                    )
                except (OSError, ValueError) as error:
                    # A dropped browser connection must not abort startup.
                    logger.debug('Skipping inherited HTTP connection: %s', error)
                    with suppress(OSError):
                        accepted.close()
            for stream in inherited_connections('SONALORE_EVENT_FDS'):
                self.event_sockets.append(stream)
                asyncio.create_task(self.event_stream(stream))

    def owner(self):
        return importlib.import_module(str(self.config.app).split(':',1)[0])

    async def event_stream(self, stream):
        owner=self.owner();watcher=getattr(owner,'library_watch',None)
        channel=asyncio.Queue(maxsize=1)
        if watcher is not None:watcher.listeners.add(channel)
        try:
            while not self.activity.hibernating:
                payload=f'data: {getattr(watcher,"revision",time.time_ns())}\n\n'.encode()
                await asyncio.get_running_loop().sock_sendall(stream,f'{len(payload):x}\r\n'.encode()+payload+b'\r\n')
                try:await asyncio.wait_for(channel.get(),15)
                except asyncio.TimeoutError:pass
        except (OSError,asyncio.CancelledError):
            pass
        finally:
            if watcher is not None:watcher.listeners.discard(channel)
            stream.close()

    def can_standby(self):
        if not self.activity or self.activity.active or self.executor and self.executor.unfinished:
            return False
        for protocol in self.server_state.connections:
            cycle=getattr(protocol,'cycle',None)
            if cycle and not cycle.response_complete and cycle.scope.get('path')!='/api/library/events':
                return False
        predicate=getattr(self.owner(),'can_enter_standby',None)
        return bool(predicate and predicate())

    async def warm_cache(self, urls, cache):
        """Save current responses for the light host and return the URLs it can answer."""
        from .durable import atomic_json
        import httpx
        entries=[]
        async with httpx.AsyncClient(timeout=3,trust_env=False) as client:
            for url in urls:
                key=hashlib.sha256(url.encode()).hexdigest()
                if not refreshable(url.split('?',1)[0]):
                    if (cache/(key+'.json')).exists() and (cache/(key+'.body')).exists():entries.append(url)
                    continue
                try:
                    response=await client.get(f'http://127.0.0.1:{self.config.port}'+url,
                        headers={'X-SonaLore-Standby-Warm':os.getenv('SONALORE_INSTANCE',''),
                                 'Origin':f'http://127.0.0.1:{self.config.port}'})
                except (httpx.HTTPError,httpx.InvalidURL):
                    # One slow or broken page only loses its saved copy. Keeping
                    # it would make every later attempt fail in the same way.
                    self.activity.urls.discard(url)
                    continue
                if response.status_code not in {200,301,302,307,308} or len(response.content)>2*1024*1024:
                    continue
                (cache/(key+'.body')).write_bytes(response.content)
                headers=[(k,v) for k,v in response.headers.items() if k.lower() not in {'content-encoding','transfer-encoding','set-cookie'}]
                atomic_json(cache/(key+'.json'),{'status':response.status_code,'headers':headers})
                entries.append(url)
        return entries

    async def uninterrupted(self, work):
        """Finish work, or give up at once when a real request is waiting. None means given up."""
        task=asyncio.ensure_future(work)
        interruption=asyncio.create_task(self.activity.interruption.wait())
        try:
            await asyncio.wait({task,interruption},return_when=asyncio.FIRST_COMPLETED)
            return None if self.activity.interrupted else task.result()
        finally:
            for pending in (task,interruption):pending.cancel()
            await asyncio.gather(task,interruption,return_exceptions=True)

    def standby_delayed(self, delay):
        now=time.monotonic()
        return (now-self.activity.last_action<delay or now-self.activity.last_visit<delay*VISIT_FACTOR
                or now<self.standby_retry_at)

    async def prepare_standby(self):
        from .paths import PRIVATE_ROOT,ROOT
        from .durable import atomic_json
        directory=PRIVATE_ROOT/'services';cache=directory/'http-cache'
        cache.mkdir(parents=True,exist_ok=True);cache.chmod(0o700)
        urls=[*sorted(ALWAYS_WARM),*sorted(self.activity.urls-ALWAYS_WARM)][:128]
        self.activity.draining=True;self.activity.interruption.clear();self.activity.released.clear()
        source_revision=getattr(getattr(self.owner(),'library_watch',None),'revision',None)
        def superseded():
            return (self.activity.interrupted or not self.can_standby()
                    or getattr(getattr(self.owner(),'library_watch',None),'revision',None)!=source_revision)
        try:
            entries=await self.uninterrupted(self.warm_cache(urls,cache))
            if entries is None or superseded():
                return False
            if '/api/health' not in entries:
                self.standby_retry_at=time.monotonic()+FAILED_STANDBY_RETRY_SECONDS
                return False
            owner=self.owner()
            context=getattr(owner,'standby_context',lambda:{})()
            raw_stat, raw_scandir, raw_is_dir, raw_is_file = _raw_fs()
            watch_exts = {'.json', '.pdf', '.png', '.md', '.py', '.html'}
            watch=[]
            paths,folders=set(),set()
            for raw_dir in context.get('watch_dirs',[ROOT]):
                watch_directory = Path(raw_dir)
                if not raw_is_dir(watch_directory):
                    continue
                if watch_directory.name == 'services' or 'services' in watch_directory.parts:
                    continue
                paths.add(watch_directory);folders.add(watch_directory)
                # Watching an assets directory already catches new/removed images via
                # KQ_NOTE_WRITE without opening thousands of immutable PNG descriptors.
                if watch_directory.name == 'assets':
                    continue
                try:
                    with raw_scandir(os.fspath(watch_directory)) as dir_entries:
                        for entry in dir_entries:
                            name = entry.name
                            if name == 'services' or name.endswith(('-wal', '-shm')):
                                continue
                            try:
                                is_reg = entry.is_file()
                            except OSError:
                                continue
                            if is_reg and Path(name).suffix.lower() in watch_exts:
                                paths.add(watch_directory / name)
                except OSError:
                    pass
            db_mod = sys.modules.get('sonalore_app.database')
            db_path = db_mod._active_db_path() if db_mod is not None and hasattr(db_mod, '_active_db_path') else (PRIVATE_ROOT / 'sonalore.db')
            if raw_is_file(db_path):
                paths.add(db_path)
            # Folders first: they report new and replaced files even when the
            # light host runs out of descriptors for the files themselves.
            for path in sorted(paths,key=lambda item:(item not in folders,item)):
                try:
                    stat=raw_stat(os.fspath(path));watch.append([str(path),[stat.st_ino,stat.st_mtime_ns]])
                except OSError:pass
            self.standby_file=directory/'standby.json'
            atomic_json(self.standby_file,{'root':str(ROOT),'urls':entries,'watch':watch,
                        'revision':getattr(getattr(owner,'library_watch',None),'revision',time.time_ns()),
                        'wake_at':context.get('wake_at'),'deadlines':context.get('deadlines',{}),
                        'drive_changed':context.get('drive_changed',False),
                        'missed_deadlines':context.get('missed_deadlines',{}),
                        'knowledge_stamps':context.get('knowledge_stamps',{})})
            # Reading the library above blocked the loop. Let requests that came
            # in meanwhile stop this now rather than wait for a full restart.
            await asyncio.sleep(.01)
            if superseded():return False
            # Duplicate listeners and already-open SSE sockets. Uvicorn closes
            # its own descriptors; these copies survive the same-PID exec.
            for server in self.servers:
                for descriptor in server.sockets:
                    duplicate=descriptor.dup();os.set_inheritable(duplicate.fileno(),True)
                    self.standby_sockets.append(duplicate)
            self.activity.hibernating=True
            # Nothing is running, so only a connection accepted this very moment
            # could still be open. It must not hold up the handover for 10 s.
            self.config.timeout_graceful_shutdown=1
            for protocol in list(self.server_state.connections):
                cycle=getattr(protocol,'cycle',None)
                if protocol.transport.is_closing():continue
                try:duplicate=protocol.transport.get_extra_info('socket').dup()
                except OSError:continue
                os.set_inheritable(duplicate.fileno(),True)
                if cycle and cycle.scope.get('path')=='/api/library/events':self.event_sockets.append(duplicate)
                else:self.idle_sockets.append(duplicate)
                # End the ASGI owner without sending an HTTP end-of-message.
                if cycle:
                    cycle.response_complete=True;cycle.disconnected=True
                self.server_state.connections.discard(protocol)
                protocol.transport.close()
            inherited=[]
            for stream in self.event_sockets:
                if stream.fileno()<0:continue
                if stream.get_inheritable():inherited.append(stream)
                else:
                    try:duplicate=stream.dup()
                    except OSError:continue
                    os.set_inheritable(duplicate.fileno(),True);inherited.append(duplicate)
            self.event_sockets=inherited
            watcher=getattr(owner,'library_watch',None)
            if watcher is not None:
                watcher.draining=True
                for channel in tuple(watcher.listeners):
                    if channel.empty():channel.put_nowait(watcher.revision)
            self.should_exit=True
            return True
        finally:
            if self.activity.interrupted:
                # Someone is using the page; do not try again a second later.
                self.activity.last_action=time.monotonic()
            if not self.activity.hibernating:
                for stream in self.standby_sockets:stream.close()
                self.standby_sockets=[]
                self.activity.draining=False;self.activity.released.set()

    async def main_loop(self):
        self._exit_event=asyncio.Event();counter=0
        delay=float(os.getenv('SONALORE_STANDBY_SECONDS','5'))
        while not await self.on_tick(counter):
            if counter % 600 == 0:
                from .log_setup import maybe_rotate_runtime_log
                maybe_rotate_runtime_log(force=True)
            if self.enabled and self.started and not self.standby_delayed(delay):
                try:
                    if self.can_standby() and await self.prepare_standby():
                        break
                except Exception:
                    # launchd does not restart the service. Staying awake is the
                    # safe answer to any surprise while trying to save power.
                    logger.exception('Standby check failed')
                    if self.activity.hibernating:  # connections already moved on
                        self.should_exit=True
                        break
                    self.standby_retry_at=time.monotonic()+FAILED_STANDBY_RETRY_SECONDS
            try:await asyncio.wait_for(self._exit_event.wait(),1.0)
            except asyncio.TimeoutError:pass
            counter=(counter+10)%864000

    def drain_streams(self):
        """End long-lived SSE streams so graceful shutdown need not wait for the timeout."""
        watcher=getattr(sys.modules.get(str(self.config.app).split(':',1)[0]),'library_watch',None)
        if watcher is None:return
        watcher.draining=True
        for channel in tuple(watcher.listeners):
            if channel.empty():channel.put_nowait(watcher.revision)

    def handle_exit(self,sig,frame):
        self.standby_cancelled=True
        try:self.drain_streams()
        except Exception:pass
        super().handle_exit(sig,frame)
        event=getattr(self,'_exit_event',None)
        if event is not None:event.set()


def _rotate_server_log_if_needed():
    """Rotate server.log on standby exec transitions when stdout/stderr target it."""
    from .log_setup import configure_runtime_rotation, maybe_rotate_runtime_log
    from .paths import ROOT
    configure_runtime_rotation(ROOT / 'server.log')
    maybe_rotate_runtime_log(force=True)


def run(args):
    from .paths import PRIVATE_ROOT, ROOT
    from .standby import mode
    mode_path=PRIVATE_ROOT/'services/mode.json';mode_path.parent.mkdir(parents=True,exist_ok=True)
    mode(mode_path,'active')
    from .log_setup import configure_runtime_rotation, log_config, install_print_timestamps
    configure_runtime_rotation(ROOT / 'server.log')
    config=uvicorn.Config(args.app,host=args.host,port=args.port,http='h11',log_config=log_config(),
                          timeout_graceful_shutdown=args.timeout_graceful_shutdown)
    # After uvicorn bound its handlers to the raw streams: its lines carry the
    # formatter's timestamp, application prints get the wrapper's.
    install_print_timestamps()
    server=IdleServer(config)
    descriptor=os.environ.pop('SONALORE_LISTEN_FD','')
    sockets=[socket.socket(fileno=int(descriptor))] if descriptor else None
    if sockets:
        for stream in sockets:os.set_inheritable(stream.fileno(),False)
    server.run(sockets=sockets)
    if server.standby_file and server.standby_sockets and not server.standby_cancelled:
        for prepare in (_rotate_server_log_if_needed, lambda: _refresh_standby_watch(server.standby_file)):
            try:
                prepare()
            except Exception:
                # The server is already closed: only the exec below keeps the page alive.
                logger.exception('Standby housekeeping failed')
        environment=dict(os.environ,SONALORE_STANDBY_STATE=str(server.standby_file),
            SONALORE_LISTEN_FD=str(server.standby_sockets[0].fileno()),
            SONALORE_IDLE_FDS=','.join(str(s.fileno()) for s in server.idle_sockets if s.fileno()>=0),
            SONALORE_EVENT_FDS=','.join(str(s.fileno()) for s in server.event_sockets if s.fileno()>=0))
        os.execve(sys.executable,[sys.executable,'-m','sonalore_app.server',*sys.argv[1:]],environment)
    mode(mode_path,'stopped')
