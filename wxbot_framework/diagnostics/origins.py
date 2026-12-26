"""Bounded evidence from existing message index. Never return text or issue writes."""
from datetime import datetime, timedelta, timezone
import sqlite3
import time

from ..storage.diagnostic_sqlite import diagnostic_reader

from ..conversation.outbound import native_key
from ..timeutil import iso_utc, parse_utc
from .policy import _beneath, _local, _options
from .schema import token

MAX_SCANNED = 256
MAX_MATCHES = 24
MAX_WINDOW_NS = 6 * 3600 * 10**9
DEFAULT_WINDOW_NS = 30 * 60 * 10**9
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

# Matching is literal, not LIKE, FTS or user-provided SQL. The row cap is
# applied BEFORE looking for a match, including old or malformed rows.
_ORIGINS = """
SELECT id,received_at,context_message_id,is_self,bot_generated,
       CASE WHEN context_kind='voice' THEN 'voice' ELSE 'text' END,
       CASE WHEN replace(received_at,'+00:00','Z')<? OR replace(received_at,'+00:00','Z')>=? THEN 0
            WHEN typeof(text)='text' AND length(CAST(text AS BLOB))<=16384
            THEN instr(text,?)>0 END AS hit
FROM messages INDEXED BY messages_by_room
WHERE account=? AND room=? AND id>?
ORDER BY id DESC LIMIT ?
"""


def find_origins(key, policy_file, scope, business_scope, account, room, phrase, start, end, deadline):
    config_path = _local(policy_file)
    config = _options(config_path)
    members_path = _beneath(config_path.parent, config.get("members_config_file"))
    options = _options(members_path)
    database = _beneath(members_path.parent, options.get("database_file", ".runtime/member_data.sqlite3"))
    matches = []
    partial = False
    started = time.time_ns()
    scanned = 0
    with diagnostic_reader(database) as db:
        db.execute("PRAGMA cache_size=-128")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        steps = 0

        def stop():
            nonlocal steps
            steps += 1
            return steps > 500 or time.monotonic() > deadline

        db.set_progress_handler(stop, 100)
        db.execute("BEGIN")
        state = db.execute("SELECT generation,context_floor FROM chat_buffers "
                           "WHERE account=? AND room=?", (account, room)).fetchone()
        if not state or token(key, "scope-v1", account, room, *state) != business_scope:
            raise PermissionError
        args = (iso_utc(_EPOCH + timedelta(microseconds=start // 1000)),
                iso_utc(_EPOCH + timedelta(microseconds=(end + 999) // 1000)),
                phrase, account, room, state[1], MAX_SCANNED + 1)
        plan = db.execute("EXPLAIN QUERY PLAN " + _ORIGINS, args).fetchall()
        if len(plan) != 1 or not plan[0][-1].startswith("SEARCH messages USING INDEX messages_by_room"):
            raise PermissionError
        for row_id, stamp, native, own, bot, kind, hit in db.execute(_ORIGINS, args):
            if scanned == MAX_SCANNED or time.monotonic() >= deadline:
                partial = True
                break
            scanned += 1
            if hit is None:
                partial = True
            if not hit:
                continue
            try:
                received = parse_utc(stamp)
                elapsed = received - _EPOCH
                received_ns = (elapsed.days * 86400 + elapsed.seconds) * 10**9 + elapsed.microseconds * 1000
            except (ValueError, TypeError, OverflowError):
                partial = True
                continue
            if not start <= received_ns < end:
                continue
            if len(matches) == MAX_MATCHES:
                partial = True
                break
            number = native_key(native)
            matches.append(dict(row_ref=token(key, "row", scope, row_id),
                                subject=token(key, "ref", f"native:{scope}:{number}") if number else None,
                                received_utc=received.isoformat(), kind=kind,
                                local_self=bool(own), classified_bot=bool(bot)))
    return matches, dict(source="messages_by_room", as_of_ns=started, scanned=scanned,
                         scan_limit=MAX_SCANNED, partial=partial, start_ns=start, end_ns=end)
