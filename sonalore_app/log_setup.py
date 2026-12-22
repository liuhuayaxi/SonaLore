"""Timestamps and runtime size-based rotation for server.log."""
import copy
import logging
import os
from pathlib import Path
import shutil
import sys
import threading
import time

STAMP = '%(asctime)s '
DATE_FORMAT = '%Y-%m-%d %H:%M:%S'


def _env_int(name, default, *, minimum=1, maximum=None):
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    return value


LOG_LIMIT = _env_int('SONALORE_LOG_MAX_BYTES', 20 * 1024 * 1024, minimum=64 * 1024)
LOG_BACKUPS = _env_int('SONALORE_LOG_BACKUP_COUNT', 2, minimum=1, maximum=10)
_CHECK_EVERY_BYTES = 64 * 1024


def stamp():
    return time.strftime(DATE_FORMAT)


def _backup_path(path: Path, index: int) -> Path:
    return path.with_name(f'{path.name}.{index}')


def _prune_extra_backups(path: Path, backups: int) -> None:
    parent = path.parent
    prefix = path.name + '.'
    try:
        for entry in parent.iterdir():
            name = entry.name
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix):]
            if suffix.isdigit() and int(suffix) > backups:
                try:
                    entry.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def _shift_backups(path: Path, backups: int) -> None:
    for index in range(backups, 1, -1):
        older = _backup_path(path, index)
        newer = _backup_path(path, index - 1)
        if newer.exists():
            os.replace(newer, older)
    _prune_extra_backups(path, backups)


def rotate_log(path=None, limit=LOG_LIMIT, backups=LOG_BACKUPS):
    """Rotate server.log -> .1 -> .2 (up to ``backups`` generations)."""
    if path is None:
        from .paths import ROOT
        path = ROOT / 'server.log'
    else:
        path = Path(path)
    backups = max(1, int(backups))
    try:
        if path.stat().st_size <= limit:
            return False
        _shift_backups(path, backups)
        os.replace(path, _backup_path(path, 1))
        return True
    except OSError:
        return False


def _rotate_copytruncate(path: Path, backups: int, target_fds: tuple[int, ...] = ()) -> bool:
    """Windows-safe fallback when an open stdout/stderr handle blocks os.replace."""
    backups = max(1, int(backups))
    tmp = path.with_name(f'{path.name}.rotating')
    try:
        shutil.copyfile(path, tmp)
        _shift_backups(path, backups)
        os.replace(tmp, _backup_path(path, 1))
        truncated = False
        for fd in target_fds:
            try:
                os.ftruncate(fd, 0)
                truncated = True
                break
            except OSError:
                continue
        if not truncated:
            with path.open('r+b') as handle:
                handle.truncate(0)
        # A handle inherited on Windows has no append flag. Without a rewind the
        # next write lands at the old offset and fills the gap with NUL bytes.
        for fd in target_fds:
            try:
                os.lseek(fd, 0, os.SEEK_SET)
            except OSError:
                continue
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


class RuntimeLogRotator:
    """Thread-safe runtime size-based rotator for stdout/stderr attached to server.log."""

    def __init__(self, path: Path, limit: int = LOG_LIMIT, backups: int = LOG_BACKUPS,
                 check_every_bytes: int = _CHECK_EVERY_BYTES):
        self.path = Path(path)
        self.limit = int(limit)
        self.backups = max(1, int(backups))
        self.check_every_bytes = max(1, int(check_every_bytes))
        self._lock = threading.Lock()
        self._written = 0

    def note_write(self, byte_count: int) -> bool:
        if byte_count <= 0:
            return False
        with self._lock:
            self._written += byte_count
            if self._written < self.check_every_bytes:
                return False
            self._written = 0
        return self.rotate_if_needed()

    def _matching_fds(self, log_stat) -> list[int]:
        matched = []
        for fd in (1, 2):
            try:
                fd_stat = os.fstat(fd)
            except OSError:
                continue
            if fd_stat.st_ino == log_stat.st_ino and fd_stat.st_dev == log_stat.st_dev:
                matched.append(fd)
        return matched

    def rotate_if_needed(self) -> bool:
        with self._lock:
            try:
                log_stat = self.path.stat()
            except OSError:
                return False
            if log_stat.st_size <= self.limit:
                return False
            matched = self._matching_fds(log_stat)
            if not matched:
                return False
            for stream in (sys.stdout, sys.stderr):
                try:
                    stream.flush()
                except Exception:
                    pass
            if os.name == 'nt':
                return _rotate_copytruncate(self.path, self.backups, tuple(matched))
            if not rotate_log(self.path, limit=self.limit, backups=self.backups):
                return False
            try:
                fd = os.open(os.fspath(self.path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            except OSError:
                return False
            try:
                for target_fd in matched:
                    os.dup2(fd, target_fd)
            finally:
                os.close(fd)
            return True


_runtime_rotator: RuntimeLogRotator | None = None


def configure_runtime_rotation(path=None, limit=None, backups=None) -> RuntimeLogRotator:
    global _runtime_rotator
    if path is None:
        from .paths import ROOT
        path = ROOT / 'server.log'
    _runtime_rotator = RuntimeLogRotator(
        Path(path),
        limit=LOG_LIMIT if limit is None else limit,
        backups=LOG_BACKUPS if backups is None else backups,
    )
    return _runtime_rotator


def maybe_rotate_runtime_log(*, force: bool = False, byte_count: int = 0) -> bool:
    rotator = _runtime_rotator
    if rotator is None:
        return False
    if force:
        return rotator.rotate_if_needed()
    return rotator.note_write(byte_count)


class RotatingStreamHandler(logging.StreamHandler):
    """StreamHandler that triggers runtime server.log rotation after writes."""

    def emit(self, record):
        super().emit(record)
        try:
            maybe_rotate_runtime_log(byte_count=len(str(record.msg)) + 64)
        except Exception:
            pass


def log_config():
    from uvicorn.config import LOGGING_CONFIG
    config = copy.deepcopy(LOGGING_CONFIG)
    for formatter in config['formatters'].values():
        formatter['fmt'] = STAMP + formatter['fmt']
        formatter['datefmt'] = DATE_FORMAT
        # Timestamps make ANSI colours pointless in a file.
        formatter['use_colors'] = False
    for handler in config.get('handlers', {}).values():
        if handler.get('class') == 'logging.StreamHandler':
            handler['class'] = 'sonalore_app.log_setup.RotatingStreamHandler'
    return config


class TimestampedStream:
    """Prefix each new line with a timestamp; everything else passes through."""
    def __init__(self, stream, on_write=None):
        self._stream, self._at_start = stream, True
        self._on_write, self._unreported = on_write, 0

    def write(self, text):
        if not text:
            return 0
        out = []
        for part in text.splitlines(True):
            if self._at_start and part.strip():
                out.append(stamp() + ' ')
            out.append(part)
            self._at_start = part.endswith('\n')
        rendered = ''.join(out)
        self._stream.write(rendered)
        self._unreported += len(rendered)
        # print() writes the text and its newline separately; rotating between
        # them would start the new log with a stray unstamped line.
        if self._on_write is not None and self._at_start:
            count, self._unreported = self._unreported, 0
            try:
                self._on_write(count)
            except Exception:
                pass
        return len(text)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def install_print_timestamps():
    callback = lambda count: maybe_rotate_runtime_log(byte_count=count)
    for name in ('stdout', 'stderr'):
        stream = getattr(sys, name)
        if not isinstance(stream, TimestampedStream):
            setattr(sys, name, TimestampedStream(stream, on_write=callback))
        elif stream._on_write is None:
            stream._on_write = callback
