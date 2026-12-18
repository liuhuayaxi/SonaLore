"""Launch the local SonaLore workbench and its course page as one service."""
import argparse
import contextlib
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

from .durable import atomic_json
from .paths import PRIVATE_ROOT, ROOT
from .platform_support import (KILL_SIGNAL, WINDOWS, background_service_options, exclusive_lock,
                               request_console_break)

PORT = int(os.getenv('SONALORE_PORT', '8765'))
BASE_URL = f'http://127.0.0.1:{PORT}'
# The course service is mounted inside app:app.  Keeping both logical
# endpoints here lets status/stop remain backwards compatible with the old
# two-process launcher while only one process owns the port.
ENDPOINTS = {'workbench': BASE_URL, 'courses': BASE_URL + '/course'}


LOG_LIMIT = 20 * 1024 * 1024


def rotate_log(path=None, limit=LOG_LIMIT):
    """Rotate server.log -> .1 -> .2 before the service starts (never while it runs)."""
    path = path or ROOT / 'server.log'
    try:
        if path.stat().st_size <= limit:
            return False
        older = path.with_name(path.name + '.2')
        newer = path.with_name(path.name + '.1')
        if newer.exists():
            os.replace(newer, older)
        os.replace(path, newer)
        return True
    except OSError:
        return False


def cleanup_legacy_course_listener():
    """Remove only the old SonaLore standalone 8766 listener.

    Earlier versions launched ``uvicorn app:app`` on 8766 for the course page.
    A process from that version can survive an app update, so clear it once
    before starting the unified 8765 service. The cwd and command checks keep
    unrelated Python services untouched.
    """
    import socket
    probe = socket.socket()
    probe.settimeout(1)
    try:
        if probe.connect_ex(('127.0.0.1', 8766)) != 0:
            return  # nothing listening: skip lsof, which can hang on macOS
    finally:
        probe.close()
    try:
        # lsof can hang indefinitely on macOS; never let it block startup.
        raw = subprocess.check_output(['/usr/sbin/lsof', '-ti', 'tcp:8766'], text=True, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return
    for value in raw.splitlines():
        try:
            pid = int(value.strip())
            command = subprocess.check_output(['/bin/ps', '-p', str(pid), '-o', 'command='], text=True).strip()
            cwd = subprocess.check_output(['/usr/sbin/lsof', '-a', '-p', str(pid), '-d', 'cwd', '-Fn'], text=True, timeout=5).strip()
            if ('uvicorn' in command and '--port 8766' in command
                    and str(ROOT) in cwd):
                os.kill(pid, signal.SIGTERM)
                for _ in range(20):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    except PermissionError:
                        break
                    time.sleep(.1)
        except (OSError, ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
            continue


def request(name, path, method='GET', token=None, timeout=3):
    # Origin is scheme + host only; the mounted course path is not part of an
    # HTTP origin and would be rejected by the service's request guard.
    headers = {'X-SonaLore-Control': token or '', 'X-SonaLore-Client': 'smartclass', 'Origin': BASE_URL}
    req = urllib.request.Request(ENDPOINTS[name] + path, method=method, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as response:
        return json.load(response)


def _windows_process_snapshot():
    import psutil
    rows = {}
    for process in psutil.process_iter(['pid', 'ppid', 'status', 'create_time']):
        info = process.info
        rows[info['pid']] = {'parent': info.get('ppid') or 0,
                             'state': 'Z' if info.get('status') == psutil.STATUS_ZOMBIE else 'S',
                             'started': f"{info.get('create_time') or 0:.3f}"}
    return rows


def process_snapshot():
    """OS evidence remains available even when the HTTP event loop is stuck."""
    if WINDOWS:
        return _windows_process_snapshot()
    # lstart follows the caller's locale ("日 11月/29 …" in a Chinese
    # terminal); the saved identity is always the C-locale form.
    output = subprocess.check_output(
        ['/bin/ps', '-axo', 'pid=,ppid=,stat=,lstart=,command='], text=True, timeout=2,
        env={**os.environ, 'LC_ALL': 'C', 'LANG': 'C'})
    rows = {}
    for line in output.splitlines():
        fields = line.split(None, 8)
        if len(fields) == 9:
            rows[int(fields[0])] = {'parent': int(fields[1]), 'state': fields[2],
                                   'started': ' '.join(fields[3:8]), 'command': fields[8]}
    return rows


def _same_python_runtime(command_path):
    """Accept macOS's Python.app launcher for the same framework install."""
    actual = os.path.realpath(command_path)
    expected = os.path.realpath(sys.executable)
    if actual == expected:
        return True
    if WINDOWS:
        # A Windows venv python.exe is a launcher; the server runs as its
        # child under the base interpreter.
        base = getattr(sys, '_base_executable', sys.executable)
        return os.path.normcase(actual) in {os.path.normcase(expected), os.path.normcase(os.path.realpath(base))}
    marker = '/Python.framework/Versions/'
    if marker not in actual or marker not in expected:
        return False
    actual_root, actual_version = actual.split(marker, 1)
    expected_root, expected_version = expected.split(marker, 1)
    return (actual_root, actual_version.split('/', 1)[0]) == (expected_root, expected_version.split('/', 1)[0])


def owned_process(saved, snapshot):
    pid, token = saved.get('pid'), saved.get('token')
    row = snapshot.get(pid)
    if not row or row['state'].startswith('Z'):
        return False
    if not token or (saved.get('started') and saved['started'] != row['started']):
        raise RuntimeError('服务进程标识已变化，已拒绝停止其他程序')
    if 'argv' in row:
        argv = row['argv']
        separator = '-m' in argv
        executable = row.get('exe') or (argv[0] if argv else '')
        arguments = argv[argv.index('-m') + 1:] if separator else []
    elif WINDOWS and 'command' not in row:
        import psutil
        try:
            proc = psutil.Process(pid)
            argv = proc.cmdline() or []
            executable = proc.exe() or (argv[0] if argv else '')
        except (psutil.Error, OSError):
            return False
        separator = '-m' in argv
        arguments = argv[argv.index('-m') + 1:] if separator else []
    else:
        # ps prints argv as a string without quoting spaces in the executable path.
        executable, separator, rest = row['command'].rpartition(' -m ')
        try:
            arguments = shlex.split(rest) if separator else []
        except ValueError:
            arguments = []
    expected_tails = {
        (module, 'app:app', '--host', '127.0.0.1', '--port', str(PORT))
        for module in ('uvicorn', 'sonalore_app.server', 'qwen_asr_app.server')
    }
    executable_matches = False
    if tuple(arguments[:6]) in expected_tails:
        try:
            executable_matches = _same_python_runtime(executable)
        except (OSError, TypeError):
            executable_matches = executable == sys.executable
    if not executable_matches:
        raise RuntimeError('服务进程路径不匹配，已拒绝停止其他程序')
    # Check the launch token without printing environment variables or secrets.
    if WINDOWS:
        import psutil
        try:
            variables = psutil.Process(pid).environ()
        except (psutil.Error, OSError):
            return False
        environment = [f'{name}={variables.get(name)}' for name in ('SONALORE_INSTANCE', 'QWEN_ASR_INSTANCE')]
    else:
        environment = subprocess.check_output(
            ['/bin/ps', 'eww', '-p', str(pid), '-o', 'command='], text=True, timeout=2).split()
    if not {f'SONALORE_INSTANCE={token}', f'QWEN_ASR_INSTANCE={token}'}.intersection(environment):
        raise RuntimeError('服务启动标识不匹配，已拒绝停止未知进程')
    return True


# uvicorn waits up to --timeout-graceful-shutdown (10 s) for open connections
# and the lifespan to finish; leave headroom before SIGKILL.
GRACEFUL_SHUTDOWN_SECONDS = 10
GRACE_SECONDS = GRACEFUL_SHUTDOWN_SECONDS + 2


def terminate_processes(roots, snapshot, grace_seconds=GRACE_SECONDS):
    """Stop owned roots and their children, including detached worker sessions."""
    targets = set(roots)
    while True:
        children = {pid for pid, row in snapshot.items() if row['parent'] in targets}
        if children <= targets:
            break
        targets.update(children)
    def alive():
        current = process_snapshot()
        living = {pid for pid in targets if pid in current
                and current[pid]['started'] == snapshot[pid]['started']
                and not current[pid]['state'].startswith('Z')}
        # Include workers created while the stop request was in flight.
        while True:
            children = {pid for pid, row in current.items() if row['parent'] in living
                        and pid not in targets and not row['state'].startswith('Z')}
            if not children:
                break
            for pid in children:
                snapshot[pid] = current[pid]
            targets.update(children)
            living.update(children)
        return living
    def send(pids, sig):
        for pid in pids:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                # TerminateProcess refuses a process that is already exiting;
                # alive() below still confirms that it is gone.
                if not WINDOWS:
                    raise
            except OSError as exc:
                # On Windows, os.kill raises WinError 87 (ERROR_INVALID_PARAMETER)
                # when the target PID has already exited between alive() and kill().
                if not (WINDOWS and getattr(exc, 'winerror', None) == 87):
                    raise
    # Signal immediately; neither API readiness nor running work is a veto.
    # On Windows SIGTERM is TerminateProcess, so ask the server's console first.
    if not (WINDOWS and any(request_console_break(pid) for pid in alive() & set(roots))):
        send(alive(), signal.SIGTERM)
    deadline = time.monotonic() + grace_seconds
    remaining = alive()
    while remaining and time.monotonic() < deadline:
        time.sleep(.05)
        remaining = alive()
    forced = bool(remaining)
    if remaining:
        send(remaining, KILL_SIGNAL)
        deadline = time.monotonic() + 1
        while remaining and time.monotonic() < deadline:
            time.sleep(.05)
            remaining = alive()
    if remaining:
        raise RuntimeError('系统尚未结束服务进程：' + ', '.join(map(str, sorted(remaining))))
    return forced


class StartupCancelled(RuntimeError):
    """Raised when a concurrent stop request cancels an in-progress start."""


def _launch_epoch():
    now = time.time()
    raw = os.getenv('SONALORE_START_EPOCH')
    if raw:
        with contextlib.suppress(ValueError):
            return min(now, float(raw))
    epochs = [now]
    if WINDOWS:
        with contextlib.suppress(Exception):
            import psutil
            proc = psutil.Process(os.getpid())
            epochs.append(proc.create_time())
            for parent in proc.parents():
                cmdline = ' '.join(parent.cmdline()).lower()
                if 'start_sonalore' in cmdline or 'service_control' in cmdline:
                    epochs.append(parent.create_time())
                else:
                    break
    return min(epochs)


def _record_stop_request(run):
    atomic_json(run / 'stop.json', {'stopped_at': time.time()})


def _stop_requested_since(run, since_epoch):
    try:
        data = json.loads((run / 'stop.json').read_text())
        return float(data.get('stopped_at', 0)) >= since_epoch
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def _read_instances(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def stop_services(instances, *, quiet=False):
    snapshot = process_snapshot()
    owned = {}
    extra_roots = set()
    for name, saved in instances.items():
        if name in ENDPOINTS and owned_process(saved, snapshot):
            owned.setdefault(saved['pid'], (name, saved))
            launcher_pid = saved.get('launcher_pid')
            if (isinstance(launcher_pid, int) and launcher_pid in snapshot
                    and not snapshot[launcher_pid]['state'].startswith('Z')
                    and (not saved.get('launcher_started')
                         or snapshot[launcher_pid]['started'] == saved.get('launcher_started'))):
                extra_roots.add(launcher_pid)
    if not owned:
        if not quiet:
            print('SonaLore 已停止。')
        return False
    # Best-effort persistence is bounded and cannot prevent process termination.
    responsive = False
    for name, saved in owned.values():
        try:
            request(name, '/api/service/request-stop', 'POST', saved['token'], timeout=.5)
            responsive = True
        except (OSError, ValueError):
            pass
    # Only a server that answered can use uvicorn's graceful window; a stuck
    # one gets the short window before SIGKILL.
    forced = terminate_processes(set(owned) | extra_roots, snapshot, GRACE_SECONDS if responsive else 2)
    # The event loop may have been too stuck to persist /request-stop. Only
    # touch this journal after all owned writers are gone, retaining all items.
    queue_path = PRIVATE_ROOT / 'smartclass' / 'queue.json'
    if queue_path.exists():
        try:
            queue = json.loads(queue_path.read_text())
            # Keep an existing pause (and its reason): a user's pause must
            # survive the restart instead of being auto-resumed as 'service'.
            if not queue.get('paused'):
                queue['paused_reason'] = 'service'
            queue['paused'] = True
            for item in queue['items']:
                if item.get('state') in {'queued', 'running', 'interrupted'}:
                    item['state'] = 'paused'
            atomic_json(queue_path, queue)
        except (OSError, ValueError, KeyError, TypeError):
            print('服务已退出，但未能更新课程暂停标记；下次启动请检查队列。', file=sys.stderr)
    if not quiet:
        print('SonaLore 已停止（超时任务已强制结束）。' if forced else 'SonaLore 已停止。')
    return forced


def launched_by(pid, root):
    """The server is the launched process, or on Windows the venv launcher's child."""
    if pid == root:
        return True
    if not WINDOWS or not isinstance(pid, int):
        return False
    row = process_snapshot().get(pid)
    return bool(row) and row['parent'] == root


def health(name):
    try:
        return request(name, '/api/health' if name == 'workbench' else '/api/status')
    except (OSError, ValueError):
        return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['start', 'status', 'stop', 'restart'])
    args = parser.parse_args()
    run = PRIVATE_ROOT / 'services'
    run.mkdir(parents=True, exist_ok=True)
    path = run / 'instances.json'
    if args.action == 'status':
        for name in ENDPOINTS:
            value = health(name)
            print(name + ': ' + ('运行中' if value else '已停止'))
        return
    if args.action == 'stop':
        _record_stop_request(run)
        forced = False
        initial = _read_instances(path)
        if initial:
            forced = bool(stop_services(initial, quiet=True))
        with exclusive_lock(run / 'controller.lock'):
            forced = bool(stop_services(_read_instances(path), quiet=True)) or forced
            path.unlink(missing_ok=True)
        print('SonaLore 已停止（超时任务已强制结束）。' if forced else 'SonaLore 已停止。')
        return
    launch_epoch = _launch_epoch()
    with exclusive_lock(run / 'controller.lock'):
        instances = _read_instances(path)
        if args.action == 'restart':
            # Programmatic restart: the launcher must not open another browser tab.
            stop_services(instances)
            path.unlink(missing_ok=True)
            instances, args.action = {}, 'start'
            os.environ['WTP_NO_OPEN'] = '1'
            launch_epoch = time.time()
        if args.action == 'start':
            if _stop_requested_since(run, launch_epoch):
                raise StartupCancelled('SonaLore 启动已由停止命令取消。')
            cleanup_legacy_course_listener()
            current = {name: health(name) for name in ENDPOINTS}
            running = [name for name, value in current.items() if value]
            if running:
                # A healthy workbench with a missing course endpoint usually
                # means an older binary is still serving the port.  Refuse to
                # silently mix the old two-process setup with the new one.
                if not all(current[name].get('pid') == current['workbench'].get('pid') for name in running):
                    raise RuntimeError('旧版双服务仍在运行，请先停止 SonaLore 后再启动新版')
                if len(running) == len(ENDPOINTS):
                    if _stop_requested_since(run, launch_epoch):
                        stop_services(_read_instances(path), quiet=True)
                        path.unlink(missing_ok=True)
                        raise StartupCancelled('SonaLore 启动已由停止命令取消。')
                    print('SonaLore 已在运行。')
                    return
                raise RuntimeError('SonaLore 主服务已运行但课程页面未挂载，请先停止后再启动新版')

            if _stop_requested_since(run, launch_epoch):
                raise StartupCancelled('SonaLore 启动已由停止命令取消。')
            rotate_log()
            token = uuid.uuid4().hex
            command = [sys.executable, '-m', 'sonalore_app.server', 'app:app', '--host', '127.0.0.1', '--port', str(PORT), '--timeout-graceful-shutdown', str(GRACEFUL_SHUTDOWN_SECONDS)]
            from .launch_memory import service_environment
            env = {**service_environment(), 'SONALORE_INSTANCE': token}
            if sys.platform == 'darwin':
                from .launch_agent import start
                process = start(command, root=ROOT, run=run, env=env, port=PORT)
            else:
                with (ROOT / 'server.log').open('ab') as output:
                    process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                               stdout=output, stderr=subprocess.STDOUT,
                                               **background_service_options())
            launcher_started = process_snapshot().get(process.pid, {}).get('started')
            instances = {
                name: {
                    'pid': process.pid,
                    'launcher_pid': process.pid,
                    'launcher_started': launcher_started,
                    'token': token,
                    'started': launcher_started,
                }
                for name in ENDPOINTS
            }
            atomic_json(path, instances)

            def abort_started():
                stop_services(_read_instances(path) or instances, quiet=True)
                path.unlink(missing_ok=True)

            for _ in range(450):
                if _stop_requested_since(run, launch_epoch):
                    abort_started()
                    raise StartupCancelled('SonaLore 启动已由停止命令取消。')
                if process.poll() is not None:
                    abort_started()
                    if _stop_requested_since(run, launch_epoch):
                        raise StartupCancelled('SonaLore 启动已由停止命令取消。')
                    raise RuntimeError('SonaLore 启动失败，请查看 server.log')
                current = {name: health(name) for name in ENDPOINTS}
                if all(value and value.get('instance') == token and launched_by(value.get('pid'), process.pid)
                       for value in current.values()):
                    break
                time.sleep(.05)
            else:
                abort_started()
                raise RuntimeError('SonaLore 启动超时，请查看 server.log')
            server_pid = current['workbench']['pid']
            if server_pid != process.pid:
                started = process_snapshot().get(server_pid, {}).get('started')
                instances = {
                    name: {
                        'pid': server_pid,
                        'launcher_pid': process.pid,
                        'launcher_started': launcher_started,
                        'token': token,
                        'started': started,
                    }
                    for name in ENDPOINTS
                }
                atomic_json(path, instances)
            if _stop_requested_since(run, launch_epoch):
                abort_started()
                raise StartupCancelled('SonaLore 启动已由停止命令取消。')
            print('SonaLore 已就绪（工作台和课程回放共用一个端口）。')
            return


if __name__ == '__main__':
    try:
        main()
    except StartupCancelled as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(130)
    except (OSError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
