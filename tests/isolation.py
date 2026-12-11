"""All tests use disposable settings, credentials, libraries and OAuth tokens."""
import atexit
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
for key in ("SONALORE_STORAGE_ROOT", "SONALORE_SETTINGS_PATH", "SONALORE_LEGACY_RECORDINGS_DIR"):
    os.environ.pop(key, None)
for key in tuple(os.environ):
    if (key.startswith("AI_") or key.startswith("OPENAI_")) and ("KEY" in key or "TOKEN" in key):
        os.environ.pop(key, None)

import socket
import threading
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_socketpair = socket.socketpair
_pairing = threading.local()

def _blocked(sock):
    return sock.family in (socket.AF_INET, socket.AF_INET6) and not getattr(_pairing, "active", False)

def _isolated_connect(sock, address):
    if _blocked(sock):
        raise RuntimeError("Tests must mock network access; real accounts are isolated")
    return _connect(sock, address)

def _isolated_connect_ex(sock, address):
    if _blocked(sock):
        raise RuntimeError("Tests must mock network access; real accounts are isolated")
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
