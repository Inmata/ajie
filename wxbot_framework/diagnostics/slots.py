"""Global non-waiting diagnostic reader lease."""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _create = _kernel.CreateMutexW
    _create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    _create.restype = wintypes.HANDLE
    _close = _kernel.CloseHandle
    _close.argtypes = (wintypes.HANDLE,)
else:
    import fcntl


@contextmanager
def read_slot():
    """Process-independent try-acquire; no per-request lock file in the source tree."""
    if os.name == "nt":
        # The existence of this handle, not mutex ownership, is the lease.
        ctypes.set_last_error(0)
        handle = _create(None, False, "Global\\Helper.LocalTrace.Read.v1")
        acquired = bool(handle) and ctypes.get_last_error() != 183
        try:
            yield acquired
        finally:
            if handle:
                _close(handle)
        return

    path = Path(tempfile.gettempdir()) / "helper-localtrace-v1.read"
    fd = os.open(path, os.O_CREAT | os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)
