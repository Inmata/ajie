"""Global non-waiting diagnostic reader lease."""
from contextlib import contextmanager
import os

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
def read_slot(directory):
    """同一追踪目录的跨进程读操作互斥，不阻塞其他实例。"""
    if os.name == "nt":
        # The existence of this handle, not mutex ownership, is the lease.
        identity = os.stat(directory)
        name = f"Global\\Ajie.Trace.Read.{identity.st_dev:x}.{identity.st_ino:x}"
        ctypes.set_last_error(0)
        handle = _create(None, False, name)
        acquired = bool(handle) and ctypes.get_last_error() != 183
        try:
            yield acquired
        finally:
            if handle:
                _close(handle)
        return

    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)
