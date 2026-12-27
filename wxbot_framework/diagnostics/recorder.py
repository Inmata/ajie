"""A single logical, bounded producer stream per installation and one daemon writer."""
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections import deque
from contextlib import ExitStack
from pathlib import Path

from .policy import UNMANAGED, authorization, effective_grants, policy_tag
from .reply_archive import SceneBuffer, clear_scopes
from .schema import token, valid
from .slots import read_slot
from .store import Store
from .stations import DETAIL, SCOPED_STATIONS

KEY = "local-trace.key"
DB = "local-trace.sqlite3"
MAX_REVOKED = 4096
_MAX_BATCH_AGE_NS = 40_000_000
_BATCH_SLICE = 64
_MAX_BATCH_ROWS = 128
# Small stores retain the prior maximum working set to avoid a batch that
# cannot fit even after bounded rolling deletion.
_LARGE_BATCH_MIN_BYTES = 4 * 1024 * 1024
LIVE = {}
# At most one global read lease exists. An unrecoverable close must not silently
# release an observed withdrawal; the OS reclaims this lease at process exit.
_FAILED_RETIREMENTS = []


def read_key(directory):
    with (Path(directory) / KEY).open("rb") as handle:
        key = handle.read(33)
    if len(key) != 32:
        raise ValueError("invalid key")
    return key


def _prepare(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        return read_key(directory)
    except FileNotFoundError:
        if (directory / DB).exists():
            raise ValueError("key missing") from None
        with os.fdopen(os.open(directory / KEY, os.O_CREAT | os.O_WRONLY | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as handle:
            key = secrets.token_bytes(32)
            handle.write(key)
        return key


class Recorder:
    """Use install() at cold start, close() at shutdown. sync() is test-only."""

    def __init__(self, directory, *, build="unknown", capacity=4096, max_bytes=33554432,
                 retention_seconds=604800, reserve_bytes=268435456, batch_size=_MAX_BATCH_ROWS,
                 interval=0.02, policy_file=None, capture_scene=False):
        self.active = False
        self._stopping = False
        self._thread = None
        self.problem = None
        self.coverage_unknown = False
        self._dirty = False
        self._published = self._settled = self._erased = 0
        self._gaps = {}
        self._queue = deque()
        self._slot = threading.Lock()
        self.revoked = set()
        self.run = secrets.token_hex(16)
        self.build = build if type(build) is str and re.fullmatch(
            r"[0-9a-f]{7,64}|[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-rc\.[0-9]{1,4})?", build) else "unknown"
        try:
            self.directory = Path(directory).resolve()
            if not (1 <= capacity <= 65536 and 1 <= batch_size <= 256
                    and 0.001 <= interval <= 1 and 524288 <= max_bytes <= 2**32
                    and 0 < retention_seconds <= 31536000 and reserve_bytes >= 0):
                raise ValueError("unsafe recorder bounds")
            self.capacity = int(capacity)
            ceiling = _MAX_BATCH_ROWS if max_bytes >= _LARGE_BATCH_MIN_BYTES else _BATCH_SLICE
            self.batch_size = min(ceiling, int(batch_size))
            self._fill_watermark = max(1, min(self.batch_size, self.capacity // 2))
            self.max_bytes = int(max_bytes)
            self.retention_ns = int(retention_seconds * 1e9)
            self.reserve_bytes = int(reserve_bytes)
            self.interval = interval
            self.key = _prepare(self.directory)
            self.policy_tag = policy_tag(self.directory, self.key, policy_file)
            self.policy_file = policy_file
            self.scenes = SceneBuffer() if capture_scene and self.policy_tag != UNMANAGED else None
            self.scene_problem = False
            self._refresh = self._applied = None
            self._retry_at = None
            self._retiring = None
            self._backoff = 1
            self.grants = {}
            if self.policy_tag != UNMANAGED:
                self._refresh = object()
                try:
                    with read_slot(self.directory) as acquired:
                        if acquired:
                            self.grants = self._load_grants()
                            self._applied = self._refresh
                except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
                    pass  # A missing permission source never enables a room.
            self.authorized = frozenset(scope for _, scope in self.grants.values())
            self._confirmed = self.authorized
            self.active = True
            LIVE[self.directory] = self
            self._thread = threading.Thread(target=self._write, daemon=True, name="local-trace")
            self._thread.start()
        except Exception:
            self.active = False
            self.problem = "setup"

    def _load_grants(self):
        deadline = time.monotonic() + 0.075
        base = authorization(self.key, self.policy_file, deadline)
        return effective_grants(self.key, base, self.directory / DB, deadline, self.revoked)

    def request_refresh(self):
        if self.policy_tag != UNMANAGED:
            self._refresh = object()

    def _apply_refresh(self):
        if self._retiring is not None:
            return
        ticket = self._refresh
        if ticket is self._applied and (self._retry_at is None or time.monotonic() < self._retry_at):
            return
        if ticket is not self._applied:
            self._backoff = 1
        grants = None
        try:
            with ExitStack() as lease:
                if lease.enter_context(read_slot(self.directory)):
                    grants = self._load_grants()
                    permitted = frozenset(scope for _, scope in grants.values())
                    if self._confirmed - permitted:
                        # Hold the existing non-waiting read lease across only
                        # an observed withdrawal until its tombstone is durable.
                        self._retiring = lease.pop_all()
        except (OSError, sqlite3.Error, ValueError, TypeError, RecursionError):
            pass
        if grants is None:
            # No sleeping in the drain loop. A failed probe is not a revocation:
            # stop admission, preserve the last *confirmed* permissions and retry
            # at most once per second, then exponentially back off to 30 s.
            self._retry_at = time.monotonic() + self._backoff
            self._backoff = min(self._backoff * 2, 30)
            self.coverage_unknown = True
            self.grants = {}
            self.authorized = frozenset()
        else:
            self._retry_at = None
            for old in self._confirmed - permitted:
                self.revoke(old)
            self.grants = grants
            self._confirmed = self.authorized = permitted
        self._applied = ticket

    def scope(self, account, room, generation):
        if self._refresh is not self._applied:
            self.coverage_unknown = True
            return None
        if self.policy_tag == UNMANAGED:
            scope = token(self.key, "scope", account, room, generation if generation is not None else 0)
        else:
            grant = self.grants.get(token(self.key, "room", account, room))
            if not grant or (generation is not None and (
                    type(generation) is not int or generation != grant[0])):
                return None
            scope = grant[1]
        return None if scope in self.revoked else scope

    def revoke(self, scope):
        # No lock taken in a producer. An overfull deny set closes the whole stream.
        if len(self.revoked) >= MAX_REVOKED:
            self.active = False
            self.problem = "forbidden"
            return
        self.revoked.add(scope)

    def publish(self, kind, event, root, parent, subject, scope, fields, scene=None):
        ok = valid(kind, (root, parent, subject, scope), fields)
        if ok:
            if kind == "management.send" and (scope is not None or fields.get("is_group") is not False or
                                              fields.get("source") != "maintenance_private" or subject is None):
                return None
            if scope is None and kind in SCOPED_STATIONS:
                return None
            if self.policy_tag != UNMANAGED:
                if scope is None and kind not in {"app.lifecycle", "ingress.decision", "management.command", "management.queue", "management.send"}:
                    return None
                if scope is not None and self._refresh is not self._applied:
                    self.coverage_unknown = True
                    return None
                if scope is not None and scope not in self.authorized:
                    return None
        if not self._slot.acquire(False):
            self.coverage_unknown = True
            return None
        try:
            if not self.active or (ok and scope in self.revoked):
                return None
            self._published += 1
            seq = self._published
            if not ok:
                self._gap(None, "schema", seq, "rejected")
                return None
            detail = kind in DETAIL or kind.endswith((".candidate", ".detail", ".item"))
            limit = self.capacity - (self.capacity // 4 if detail else 0)
            if len(self._queue) >= limit:
                self._gap(scope, kind, seq, "detail_full" if detail else "queue_full")
                return None
            # kwargs is a fresh dictionary, all its entries are exact built-in scalars.
            self._queue.append((seq, event, time.time_ns(), time.monotonic_ns(), kind,
                                root or event, parent, subject, scope, fields))
            if self.scenes and scene and scope in self.authorized:
                fields["scene_expected"] = True
                if not self.scenes.put(event, scene):
                    self.scene_problem = True
            return event
        finally:
            self._slot.release()

    def _gap(self, scope, kind, seq, reason):
        # Lower and upper bounds enclose losses; intervening events may be intact.
        key = scope, kind, reason
        if len(self._gaps) >= 32 and key not in self._gaps:
            self.coverage_unknown = True
            return
        first, _, count = self._gaps.get(key, (seq, seq, 0))
        self._gaps[key] = first, seq, count + 1

    def _coalesce_delay_ns(self, now_ns):
        # The worker is the sole popper. Producers append only; looking at the
        # existing oldest event never copies diagnostic payload or takes _slot.
        if (not self._queue or len(self._queue) >= self._fill_watermark or self._stopping
                or self.problem or self._retiring is not None
                or self._erased != len(self.revoked) or self._refresh is not self._applied
                or self._dirty != self.coverage_unknown
                or self._retry_at is not None and time.monotonic() >= self._retry_at):
            return 0
        return max(0, self._queue[0][3] + _MAX_BATCH_AGE_NS - now_ns)

    def _take(self):
        batch = []
        while True:
            with self._slot:
                # No more removals in any single critical section than before.
                # Between slices, producers can still acquire (or try once and
                # receive a visible gap). Only the one writer materializes rows.
                take = min(len(self._queue), self.batch_size - len(batch), _BATCH_SLICE)
                for _ in range(take):
                    batch.append(self._queue.popleft())
                if not self._queue or len(batch) == self.batch_size:
                    through = self._queue[0][0] - 1 if self._queue else self._published
                    return batch, through, self._published, self._gaps.copy()

    def _write(self):
        store = None
        pending = tail = None
        maintenance = scene_maintenance = 0
        try:
            while True:
                try:
                    if (not self._stopping and pending is None and time.monotonic() < maintenance
                            and self._published == self._settled and self._erased == len(self.revoked)
                            and self._refresh is self._applied and self._dirty == self.coverage_unknown
                            and (self._retry_at is None or time.monotonic() < self._retry_at)):
                        time.sleep(self.interval)
                        continue
                    if pending is None and store is not None:
                        delay_ns = self._coalesce_delay_ns(time.monotonic_ns())
                        if delay_ns:
                            # Intentional wait from the *oldest* arrival, not
                            # a sliding debounce. Urgent changes are evaluated
                            # on the next ordinary worker poll, never at the
                            # end of the full coalescing window.
                            time.sleep(min(self.interval, delay_ns / 1e9))
                            continue
                    free = shutil.disk_usage(self.directory).free
                    guard = self.reserve_bytes + self.max_bytes
                    if free < guard + (self.max_bytes // 4 if self.problem == "low_space" else 0):
                        self.problem = "low_space"
                        if self._stopping:
                            return
                        time.sleep(0.25)
                        continue
                    if store is None:
                        store = Store(self)
                        self.revoked.update(store.revoked())
                    self._apply_refresh()
                    if pending is None:
                        pending = self._take()
                    retired = self.revoked.copy()
                    final = False
                    if self._stopping:
                        # close() disables admission before setting _stopping.
                        # A producer already beyond its admission check can
                        # still advance _published while holding _slot. Seal
                        # only after that one in-flight admission finishes.
                        with self._slot:
                            final = pending[1] == self._published
                    if (final or self._retiring is not None or pending[1] != self._settled
                            or self._erased != len(retired)
                            or time.monotonic() >= maintenance or self._dirty != self.coverage_unknown):
                        store.commit(pending, retired, final)
                        try:
                            if final or self._erased != len(retired) or time.monotonic() >= scene_maintenance:
                                clear_scopes(self.directory, retired=retired)
                                self._erased = len(retired)
                                scene_maintenance = time.monotonic() + 60
                            if self.scenes and self.scenes.pending:
                                self.scenes.flush(self, pending[0], retired)
                        except Exception:
                            # An unavailable user profile or full scene store must not stop anonymous tracing.
                            self.scene_problem = True
                        if self._retiring is not None:
                            self._retiring.close()
                            self._retiring = None
                        self._settled = pending[1]
                        self._dirty = self.coverage_unknown
                        maintenance = time.monotonic() + 1
                    pending, tail = tail, None
                    if self.problem != "forbidden":
                        self.problem = None
                    if final:
                        return
                    time.sleep(self.interval)
                except (OSError, sqlite3.Error) as exc:
                    code = getattr(exc, "sqlite_errorcode", None)
                    self.problem = "locked" if code in (5, 6) else "storage"
                    if code == sqlite3.SQLITE_FULL and pending is not None and len(pending[0]) > _BATCH_SLICE:
                        # Store.commit is one transaction. SQLite has rolled
                        # the failed batch back before raising. Split only
                        # once at the old size; a committed prefix is
                        # never returned to the queue or replayed with its tail.
                        batch, through, allocated, drops = pending
                        split = len(batch) // 2
                        tail = batch[split:], through, allocated, drops
                        pending = batch[:split], batch[split][0] - 1, allocated, drops
                        del batch
                        # Avoid repeating expensive known-failing large
                        # batches for the rest of this process run.
                        self.batch_size = _BATCH_SLICE
                        self._fill_watermark = min(self._fill_watermark, _BATCH_SLICE)
                        continue
                    if self._stopping:
                        return
                    time.sleep(0.1)
        except Exception:
            self.problem = "writer"
            self.active = False
        finally:
            if self._retiring is not None:
                _FAILED_RETIREMENTS.append(self._retiring)
            if store is not None:
                store.close()

    def sync(self, timeout=5):
        """Wait for previously allocated events and revocations. Never used by producers."""
        until = time.monotonic() + timeout
        target = self._published
        while self.active and time.monotonic() < until:
            if (self._settled >= target and self._erased >= len(self.revoked)
                    and self._applied is self._refresh
                    and self._dirty == self.coverage_unknown and not self.problem
                    and (self.directory / DB).is_file() and self._ready()):
                return True
            time.sleep(0.005)
        return False

    def _ready(self):
        return self.__dict__.get("_initialized", False)

    def close(self, timeout=1):
        self.active = False
        self._stopping = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(max(0.0, min(1.0, timeout)))
        if (hasattr(self, "directory") and LIVE.get(self.directory) is self
                and not self.problem and not self._thread.is_alive()):
            LIVE.pop(self.directory, None)
