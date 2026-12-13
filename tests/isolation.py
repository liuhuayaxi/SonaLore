"""All tests use disposable settings, credentials, libraries and OAuth tokens."""
import atexit
from contextlib import contextmanager
from contextvars import ContextVar
import os
import sys
import tempfile

if "tests.isolation" in sys.modules and "isolation" not in sys.modules:
    sys.modules["isolation"] = sys.modules["tests.isolation"]
elif "isolation" in sys.modules and "tests.isolation" not in sys.modules:
    sys.modules["tests.isolation"] = sys.modules["isolation"]

if not os.environ.get("_SONALORE_ISOLATED_PID") == str(os.getpid()):
    _root = tempfile.TemporaryDirectory(prefix="sonalore-tests-")
    os.environ["SONALORE_DATA_DIR"] = _root.name
    os.environ["_SONALORE_ISOLATED_PID"] = str(os.getpid())
    atexit.register(_root.cleanup)
os.environ["SONALORE_TESTING"] = "1"
os.environ["SONALORE_AUTO_CONVERT"] = "0"
for key in (
    "SONALORE_STORAGE_ROOT",
    "SONALORE_SETTINGS_PATH",
    "SONALORE_LEGACY_RECORDINGS_DIR",
    "SONALORE_MODEL_PATH",
    "SONALORE_ASR_BACKEND",
):
    os.environ.pop(key, None)
for key in tuple(os.environ):
    if (key.startswith("AI_") or key.startswith("OPENAI_")) and ("KEY" in key or "TOKEN" in key):
        os.environ.pop(key, None)

if os.name == "nt":
    from pathlib import Path
    import unittest

    _orig_symlink = os.symlink
    _orig_path_symlink_to = Path.symlink_to

    def _safe_os_symlink(*args, **kwargs):
        try:
            return _orig_symlink(*args, **kwargs)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                raise unittest.SkipTest("Windows symlink requires Developer Mode or Admin privilege (WinError 1314)") from None
            raise

    def _safe_path_symlink_to(self, target, target_is_directory=False):
        try:
            return _orig_path_symlink_to(self, target, target_is_directory=target_is_directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                raise unittest.SkipTest("Windows symlink requires Developer Mode or Admin privilege (WinError 1314)") from None
            raise

    os.symlink = _safe_os_symlink
    Path.symlink_to = _safe_path_symlink_to

import socket
import threading
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_socketpair = socket.socketpair
_pairing = threading.local()
_test_server = ContextVar("test_server", default=None)


@contextmanager
def allow_test_server(server):
    """Allow this task to connect only to its own ephemeral IPv4 loopback listener."""
    address = server.socket.getsockname()
    if address[0] != "127.0.0.1" or not address[1]:
        raise ValueError("Expected a loopback test server")
    token = _test_server.set(address)
    try:
        yield
    finally:
        _test_server.reset(token)

def _blocked(sock):
    return sock.family in (socket.AF_INET, socket.AF_INET6) and not getattr(_pairing, "active", False)

def _require_mocked_network(sock, address):
    if _blocked(sock) and address != _test_server.get():
        raise RuntimeError("Tests must mock network access; real accounts are isolated")

def _isolated_connect(sock, address):
    _require_mocked_network(sock, address)
    return _connect(sock, address)

def _isolated_connect_ex(sock, address):
    _require_mocked_network(sock, address)
    return _connect_ex(sock, address)

def _isolated_socketpair(*args, **kwargs):
    # Windows builds socketpair (used by every asyncio loop) from a loopback TCP connect.
    _pairing.active = True
    try:
        return _socketpair(*args, **kwargs)
    finally:
        _pairing.active = False

socket.socketpair = _isolated_socketpair

socket.socket.connect = _isolated_connect
socket.socket.connect_ex = _isolated_connect_ex

if sys.platform == "win32":
    from asyncio.windows_events import IocpProactor

    _proactor_connect = IocpProactor.connect

    def _isolated_proactor_connect(self, sock, address):
        # Proactor asyncio uses ConnectEx rather than socket.connect.
        _require_mocked_network(sock, address)
        return _proactor_connect(self, sock, address)

    IocpProactor.connect = _isolated_proactor_connect
