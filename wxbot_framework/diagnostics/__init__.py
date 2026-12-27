"""Opt-in, local-only, bounded tracing; never read a business configuration here.

Only install/uninstall may do cold setup. Producers supply static station labels,
closed scalar fields and opaque references. Optional scene text travels separately.
A failed diagnostic operation has no authority over a business operation.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count
import json
from secrets import token_hex

from .policy import management_identity
from .recorder import Recorder
from .schema import identifier, token

_current = ContextVar("diagnostic_context", default=(None, None))
_INHERIT = object()
_session = None
_prefix = token_hex(8)
_ids = count(1)


def install(directory, **options):
    """Cold, explicit opt-in. Check active() before enabling expensive probes."""
    global _session
    uninstall()
    recorder = Recorder(directory, **options)
    _session = recorder
    return recorder


def uninstall(*, timeout=1):
    global _session
    old, _session = _session, None
    if old is not None:
        old.close(timeout=timeout)


def active():
    session = _session
    return session is not None and session.active


def new_ref():
    return f"{_prefix}{next(_ids):016x}"


def ref(value):
    session = _session
    return token(session.key, "ref", value) if session is not None and session.active else None


def scope_ref(account, room, generation=None):
    session = _session
    return session.scope(account, room, generation) if session is not None and session.active else None


def management_ref(account, owner):
    session = _session
    return management_identity(session.key, account, owner) if session is not None and session.active else None


def revoke(scope):
    session = _session
    if session is not None and identifier(scope):
        session.revoke(scope)


def request_scope_refresh():
    """After a committed policy/epoch transition; the writer does the I/O."""
    session = _session
    if session is not None and session.active:
        session.request_refresh()


def current_root():
    return _current.get()[0]


def current_scope():
    return _current.get()[1]


@contextmanager
def bound(root, *, scope=_INHERIT):
    previous = _current.set((root, current_scope() if scope is _INHERIT else scope))
    try:
        yield
    finally:
        _current.reset(previous)


def capturing():
    session = _session
    return (session is not None and session.active and session.scenes is not None
            and current_scope() in session.authorized)


def scene_text(value):
    """仅用于调用者已挑选的工具结果和判据，保留当时的输入顺序。"""
    if not capturing():
        return None
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return None


def emit(kind, *, root=None, parent=None, subject=None, scope=None, scene=None, **fields):
    session = _session
    if session is None or not session.active:
        return None
    try:
        inherited_root, inherited_scope = _current.get()
        event_id = new_ref()
        return session.publish(kind, event_id, root if root is not None else inherited_root,
                               parent, subject, scope if scope is not None else inherited_scope,
                               fields, scene)
    except Exception:
        session.coverage_unknown = True
        return None
