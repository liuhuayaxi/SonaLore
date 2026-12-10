"""Operating-system primitives that differ between macOS/Linux and Windows."""
from __future__ import annotations

import contextlib
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

WINDOWS = sys.platform == 'win32'

if WINDOWS:
    import msvcrt
else:
    import fcntl

KILL_SIGNAL = getattr(signal, 'SIGKILL', signal.SIGTERM)


def register_web_mime_types():
    """Serve scripts with their web types; Windows registry associations may say text/plain."""
    import mimetypes
    for suffix in ('.js', '.mjs'):
        mimetypes.add_type('text/javascript', suffix)
    mimetypes.add_type('text/css', '.css')
    mimetypes.add_type('application/wasm', '.wasm')


def _descriptor(handle):
    return handle if isinstance(handle, int) else handle.fileno()


def lock_file(handle, *, blocking=True):
    """Take an exclusive lock on an open file; BlockingIOError when it is held."""
    if not WINDOWS:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        return
    fd = _descriptor(handle)
    while True:
        # msvcrt locks a byte range from the current position; always byte 0.
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not blocking:
                raise BlockingIOError('file is locked by another process') from None
            time.sleep(.05)


def unlock_file(handle):
    if not WINDOWS:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return
    fd = _descriptor(handle)
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


@contextlib.contextmanager
def exclusive_lock(path, *, blocking=True):
    """Hold an inter-process lock file for the duration of the block."""
    with Path(path).open('a') as handle:
        lock_file(handle, blocking=blocking)
        try:
            yield handle
        finally:
            unlock_file(handle)


def fsync_directory(path):
    """Flush a directory entry after a rename; Windows has no directory handles for this."""
    if WINDOWS:
        return
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def process_group_options():
    """Popen options that give a child its own process group (signalled as one)."""
    if WINDOWS:
        return {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP}
    return {'start_new_session': True}


def background_service_options():
    """Popen options for a service that outlives the launcher window."""
    if WINDOWS:
        # A hidden console (not DETACHED_PROCESS) keeps console children such
        # as MinerU from opening their own windows.
        return {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {'start_new_session': True}


def signal_process_group(process, *, force=False):
    """Stop a child started with process_group_options and its descendants."""
    if not WINDOWS:
        os.killpg(process.pid, KILL_SIGNAL if force else signal.SIGTERM)
        return
    if process.poll() is not None:
        raise ProcessLookupError(process.pid)
    if force:
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)],
                       capture_output=True, timeout=10, check=False)
        return
    try:
        os.kill(process.pid, signal.CTRL_BREAK_EVENT)
    except OSError:
        if process.poll() is not None:
            raise ProcessLookupError(process.pid) from None
        raise


_CONSOLE_BREAK = """
import ctypes, signal, sys
# The broadcast also reaches this helper; survive it to report success.
signal.signal(signal.SIGBREAK, signal.SIG_IGN)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
kernel32.FreeConsole()
if not kernel32.AttachConsole(int(sys.argv[1])):
    sys.exit(1)
kernel32.SetConsoleCtrlHandler(None, True)
sys.exit(0 if kernel32.GenerateConsoleCtrlEvent(1, 0) else 1)
"""


def request_console_break(pid):
    """Send Ctrl+Break to every process on pid's hidden console (uvicorn exits gracefully).

    A helper does it because attaching to another console detaches the caller
    from its own.
    """
    if not WINDOWS:
        return False
    result = subprocess.run([sys.executable, '-c', _CONSOLE_BREAK, str(pid)], capture_output=True,
                            timeout=10, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
    return result.returncode == 0


def share_descriptor(fd):
    """Return (token, Popen options) that hand a writable descriptor to a child."""
    if WINDOWS:
        handle = msvcrt.get_osfhandle(fd)
        os.set_handle_inheritable(handle, True)
        startupinfo = subprocess.STARTUPINFO(lpAttributeList={'handle_list': [handle]})
        return handle, {'startupinfo': startupinfo, 'close_fds': True}
    return fd, {'pass_fds': (fd,)}


def release_shared_descriptor(fd):
    if WINDOWS:
        os.set_handle_inheritable(msvcrt.get_osfhandle(fd), False)


def open_shared_descriptor(token):
    """Turn a share_descriptor token into a descriptor inside the child."""
    if WINDOWS:
        return msvcrt.open_osfhandle(int(token), os.O_WRONLY | os.O_BINARY)
    return int(token)


def peak_rss_bytes():
    try:
        import resource
    except ImportError:
        try:
            import psutil
            info = psutil.Process().memory_info()
            return getattr(info, 'peak_wset', info.rss)
        except (ImportError, OSError):
            return 0
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


_POSITIONED_IO = threading.Lock()


def pwrite(fd, data, offset):
    if hasattr(os, 'pwrite'):
        return os.pwrite(fd, data, offset)
    with _POSITIONED_IO:
        os.lseek(fd, offset, os.SEEK_SET)
        return os.write(fd, data)


def pread(fd, size, offset):
    if hasattr(os, 'pread'):
        return os.pread(fd, size, offset)
    with _POSITIONED_IO:
        os.lseek(fd, offset, os.SEEK_SET)
        return os.read(fd, size)
