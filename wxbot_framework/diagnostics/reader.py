"""Bounded one-page evidence queries. All callers, including CLI, share one host slot."""
import json
from hmac import compare_digest
from pathlib import Path
import sqlite3
import time

from ..storage.diagnostic_sqlite import diagnostic_reader

from .recorder import DB, LIVE, read_key
from .schema import identifier, token, valid
from .slots import read_slot
from .policy import authorization, effective_grants, management_owner, policy_tag
from .origins import DEFAULT_WINDOW_NS, MAX_WINDOW_NS, find_origins
from .comparison import projections

MAX_ROWS = 500
MAX_BYTES = 256 * 1024
DEADLINE_SECONDS = 0.075


def ref(directory, value):
    return token(read_key(directory), "ref", value)


def scope_ref(directory, account, room, generation=None, *, policy_file=None):
    key = read_key(directory)
    policy_tag(Path(directory).resolve(), key, policy_file)
    if policy_file is None:
        return token(key, "scope", account, room, generation if generation is not None else 0)
    with read_slot(directory) as acquired:
        if not acquired:
            return None
        deadline = time.monotonic() + DEADLINE_SECONDS
        grants = effective_grants(key, authorization(key, policy_file, deadline),
                                  Path(directory).resolve() / DB, deadline)
        value = grants.get(token(key, "room", account, room))
    return value[1] if value and generation in (None, value[0]) else None


def _permitted_scope(key, policy_file, requested, account, room, deadline, path):
    business = authorization(key, policy_file, deadline)
    grants = effective_grants(key, business, path, deadline)
    if account is not None or room is not None:
        selected = grants.get(token(key, "room", account, room))
        if not selected or requested not in (None, selected[1]):
            raise PermissionError
        return selected[1], business[token(key, "room", account, room)][1]
    if requested not in {scope for _, scope in grants.values()}:
        raise PermissionError
    return requested, None


def _health(db, now):
    page = _blank("ok", now)
    for row in db.execute("SELECT started_ns, updated_ns, closed, coverage_unknown, pruned "
                          "FROM runs ORDER BY rowid DESC LIMIT 4"):
        page["watermarks"].append(dict(row))
    return page


def _blank(status, as_of):
    return dict(status=status, rows=[], gaps=[], watermarks=[], as_of_ns=as_of,
                next_after=None, next_cursor=None, truncated=False, schema_version=1,
                stable_snapshot=False, as_of_policy="per_page_only")


def _read(db, live, result, deadline, view, filters, limit, after, start_ns, end_ns, native_refs,
          *, manager=None):
    now = result["as_of_ns"]
    scope = filters["scope"]
    if scope and (db.execute("SELECT 1 FROM retired WHERE scope=?", (scope,)).fetchone()
                  or (live is not None and scope in live.revoked)):
        return _blank("cleared", now)

    # All column and index names here come from the internal fixed filters.
    terms = ["position>?", "position<=?", "expires_ns>?",
             "NOT EXISTS(SELECT 1 FROM retired WHERE retired.scope=events.scope)"]
    args = [after, result["cutoff_position"], now]
    if manager is not None:
        args.append(manager)
        terms.append("""subject=? AND scope IS NULL AND
                     json_extract(fields,'$.source')='maintenance_private' AND
                     json_extract(fields,'$.is_group')=0 AND
                     (kind IN ('management.command','management.queue','management.send') OR
                      (kind='ingress.decision' AND json_extract(fields,'$.reason')='maintenance_private'))""")
    for name, value in filters.items():
        if value is not None:
            terms.append(name + "=?")
            args.append(value)
    if start_ns is not None:
        terms.append("occurred_ns>=?")
        args.append(start_ns)
    if end_ns is not None:
        terms.append("occurred_ns<?")
        args.append(end_ns)
    if native_refs:
        placeholders = ",".join("?" * len(native_refs))
        terms.append(f"""position IN (
            SELECT position FROM events INDEXED BY e_subject WHERE subject IN ({placeholders})
            UNION SELECT position FROM events INDEXED BY e_native
            WHERE json_extract(fields,'$.native_ref') IS NOT NULL
            AND json_extract(fields,'$.native_ref') IN ({placeholders}))""")
        args.extend(native_refs)
        args.extend(native_refs)
    elif native_refs is not None:
        terms.append("0")
    index = next((k for k in ("parent", "root", "subject", "scope") if filters[k]),
                 "subject" if manager is not None else None)
    source = ("events NOT INDEXED" if native_refs is not None else
              "events INDEXED BY e_" + index if index else "events")
    sql = ("SELECT * FROM " + source + " WHERE " + " AND ".join(terms)
           + " ORDER BY position LIMIT ?")
    cursor = db.execute(sql, (*args, limit + 1))
    size = 0
    run_ids = set()
    for record in cursor:
        if (len(result["rows"]) >= limit or time.monotonic() >= deadline
                or len(run_ids) >= 16 and record["run"] not in run_ids):
            result["truncated"] = True
            break
        if live is not None and record["scope"] in live.revoked:
            continue
        row = dict(record)
        row["fields"] = json.loads(row["fields"])
        if not valid(row["kind"], (row["event_id"], row["root"], row["parent"], row["subject"],
                                   row["scope"]), row["fields"]):
            raise ValueError("bad evidence")
        if manager is not None:
            row["subject"] = None
        if view == "impact":
            row["relation"] = ("consumed" if row["fields"].get("edge") == "consumes"
                               else "reference_only")
        size += len(json.dumps(row))
        if size > MAX_BYTES:
            result["truncated"] = True
            break
        result["rows"].append(row)
        run_ids.add(row["run"])
    cursor.close()
    if result["rows"] and result["truncated"]:
        result["next_after"] = result["rows"][-1]["position"]

    if not run_ids:
        runs = db.execute("SELECT * FROM runs ORDER BY rowid DESC LIMIT 4")
    else:
        marks = ",".join("?" * len(run_ids))
        runs = db.execute("SELECT * FROM runs WHERE run IN (" + marks + ")", tuple(run_ids))
    for item in runs:
        mark = dict(item)
        gaps = json.loads(mark.pop("gaps"))
        for gap in gaps:
            if manager is not None:
                if gap["scope"] is None and gap["kind"] in (
                        "ingress.decision", "management.command", "management.queue", "management.send"):
                    mark["coverage_unknown"] = 1  # Keep generic uncertainty, not another owner's counts.
                continue
            if gap["scope"] is not None:
                if scope and gap["scope"] != scope:
                    continue
                if live is not None and gap["scope"] in live.revoked:
                    continue
                if db.execute("SELECT 1 FROM retired WHERE scope=?", (gap["scope"],)).fetchone():
                    continue
            result["gaps"].append(dict(run=mark["run"], **gap))
        if live is not None and mark["run"] == live.run:
            mark["allocated"] = live._published
            mark["problem"] = live.problem
            mark["coverage_unknown"] |= int(live.coverage_unknown)
            mark["tail"] = "pending_write" if mark["allocated"] > mark["committed"] else "current"
        elif mark["closed"]:
            mark["tail"] = "closed"
        else:
            mark["tail"] = "unknown"
        result["watermarks"].append(mark)

    # An evidence-limit marker is different from an incomplete page. It cannot
    # be removed by asking for a larger page, and is not a business truncation.
    markers = {"delivery.link_set", "learning.commit", "writer.memory_input", "front.coverage"}
    result["coverage_limits"] = [
        r["event_id"] for r in result["rows"] if r["kind"] in markers and (
            r["fields"].get("truncated") is True or r["fields"].get("complete") is False
            or (r["fields"].get("queued") is not None and r["fields"].get("queued") != r["fields"].get("selected")))
    ]
    if result["truncated"] or result["coverage_limits"]:
        result["status"] = "partial"
    elif any(m["tail"] == "pending_write" for m in result["watermarks"]):
        result["status"] = "pending_write"
    elif (result["gaps"] or any(m["coverage_unknown"] or m.get("problem")
                                or m["tail"] == "unknown" or m["pruned"]
                                for m in result["watermarks"])):
        result["status"] = "partial"
    elif not result["rows"]:
        result["status"] = "not_observed"
    result["ambiguous"] = len({r["root"] for r in result["rows"]}) > 1
    return result


def query(directory, *, view="find", root=None, scope=None, subject=None, parent=None,
          limit=50, after=0, cursor=None, start_ns=None, end_ns=None, policy_file=None,
          account=None, room=None, native_number=None, phrase=None, require_policy=False, management=False,
          budget=DEADLINE_SECONDS):
    """Return one page and evidence watermarks. Missing data never proves no action."""
    started = time.monotonic()
    now = time.time_ns()
    filters = dict(root=root, parent=parent, subject=subject, scope=scope)
    if cursor is not None and (type(cursor) is not str or len(cursor) > 110 or after):
        return _blank("invalid", now)
    if (view not in ("find", "trace", "impact", "health") or (view == "trace" and not root)
            or (view == "impact" and not (parent or subject))
            or any(v is not None and not identifier(v) for v in filters.values())
            or type(limit) is not int or not 1 <= limit <= MAX_ROWS
            or any(v is not None and (type(v) is not int or not 0 <= v < 2**63)
                   for v in (start_ns, end_ns, after))):
        return _blank("invalid", now)
    if management and (view not in ("find", "trace") or any(v is not None for v in (
            scope, subject, parent, account, room, native_number, phrase))):
        return _blank("invalid", now)
    if management and policy_file is None:
        return _blank("forbidden", now)
    if phrase is not None:
        start_ns = now - DEFAULT_WINDOW_NS if start_ns is None else start_ns
        end_ns = now if end_ns is None else end_ns
        if (view != "find" or not policy_file or not account or not room or native_number is not None
                or not 0 < end_ns - start_ns <= MAX_WINDOW_NS
                or type(phrase) is not str or not 0 < len(phrase) <= 128 or not phrase.strip()
                or any((root, subject, parent))):
            return _blank("invalid", now)
    if native_number is not None and view != "health":
        from ..conversation.outbound import native_key
        number = native_key(native_number)
        if not number or subject is not None:
            return _blank("invalid", now)
    try:
        directory = Path(directory).resolve()
        missing_policy = require_policy and view != "health" and policy_file is None
        if not directory.is_dir():
            return _blank("forbidden" if missing_policy else "missing", now)
        with read_slot(directory) as acquired:
            if not acquired:
                return _blank("busy", now)
            if missing_policy:
                return _blank("forbidden", now)
            path = directory / DB
            live = LIVE.get(directory)
            if live is not None and live.problem == "forbidden":
                return _blank("forbidden", now)
            if not path.is_file():
                return _blank("pending_write" if live and live.active else "missing", now)
            deadline = started + budget
            native_refs = None
            owner = None
            if view != "health":
                key = read_key(directory)
                tag = policy_tag(directory, key, policy_file)
                if management:
                    owner = management_owner(key, policy_file)
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                elif policy_file is not None:
                    scope, base = _permitted_scope(key, policy_file, scope, account, room, deadline, path)
                    filters["scope"] = scope
                elif account is not None or room is not None:
                    return _blank("forbidden", now)
                if native_number is not None:
                    if not scope:
                        return _blank("invalid", now)
                    native_refs = [token(key, "ref", f"native:{scope}:{number}")]
            if phrase is not None:
                if live is not None and scope in live.revoked:
                    return _blank("cleared", now)
                with diagnostic_reader(path) as gate:
                    gate.set_progress_handler(lambda: time.monotonic() >= deadline, 100)
                    if gate.execute("SELECT 1 FROM retired WHERE scope=?", (scope,)).fetchone():
                        return _blank("cleared", now)
                    if gate.execute("SELECT tag FROM policy WHERE id=1").fetchone() != (tag,):
                        return _blank("forbidden", now)
                    # A renewed policy is not permission to rediscover rows
                    # retained by the business database before withdrawal.
                    origin_start = start_ns
                    if scope != base:
                        first = gate.execute("SELECT occurred_ns FROM events INDEXED BY e_scope "
                                             "WHERE scope=? AND expires_ns>? ORDER BY position LIMIT 1",
                                             (scope, now)).fetchone()
                        origin_start = max(start_ns, first[0] if first else end_ns)
                origins, visibility = find_origins(key, policy_file, scope, base, account, room, phrase,
                                                  origin_start, end_ns, deadline)
                native_refs = [x["subject"] for x in origins if x["subject"]]
                # The time bounds select business rows. Diagnostic collection has
                # its own clock, and late evidence must not be silently excluded.
                start_ns = end_ns = None
            with diagnostic_reader(path) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA temp_store=MEMORY")
                db.execute("PRAGMA cache_size=-256")
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
                steps = 0

                def stop():
                    nonlocal steps
                    steps += 1
                    return steps > 1500 or time.monotonic() > deadline

                db.set_progress_handler(stop, 100)
                db.execute("BEGIN")
                if view == "health":
                    return _health(db, now)
                row = db.execute("SELECT tag FROM policy WHERE id=1").fetchone()
                if not row or row[0] != tag:
                    return _blank("forbidden", now)
                cutoff = db.execute("SELECT COALESCE(MAX(position),0) FROM events").fetchone()[0]
                expires = now + 60 * 10**9
                binding = ("cursor", view, root or "-", scope or "-", subject or "-", parent or "-",
                           start_ns or 0, end_ns or 0, phrase or "-", owner if management else "-",
                           *(native_refs or ()))
                legacy = bool(after)
                if cursor is not None:
                    try:
                        pos, high, until, signature = cursor.split(":")
                        after, cutoff, expires = int(pos), int(high), int(until)
                        signed = token(key, *binding, after, cutoff, expires)
                        if not (0 < after <= cutoff < 2**63 and now <= expires < 2**63 and signed
                                and compare_digest(signature, signed)):
                            return _blank("invalid", now)
                    except (ValueError, TypeError):
                        return _blank("invalid", now)
                page = _blank("ok", now)
                page["cutoff_position"] = cutoff
                result = _read(db, live, page, deadline, view, filters, limit,
                               after, start_ns, end_ns, native_refs, manager=owner)
            if management:
                if not compare_digest(owner, management_owner(key, policy_file)):
                    return _blank("forbidden", now)
                if time.monotonic() >= deadline:
                    raise TimeoutError
            elif policy_file is not None:
                _permitted_scope(key, policy_file, scope, account, room, deadline, path)
            if live is not None and any(r["scope"] in live.revoked for r in result["rows"]):
                return _blank("cleared", now)
            if live is not None and scope and scope in live.revoked:
                return _blank("cleared", now)
            if phrase is not None and result["status"] != "cleared":
                if scope != base:
                    visible = {r["subject"] for r in result["rows"] if r["subject"]
                               and r["kind"] in ("ingress.received", "ingress.bridge_media",
                                                 "delivery.observation")}
                    origins = [o for o in origins if o["subject"] in visible]
                    visibility.update(renewed_scope_only=True, partial=True)
                result["origins"] = origins
                result["origin_window"] = visibility
                result["ambiguous"] = result["ambiguous"] or len(origins) > 1
                if visibility["partial"]:
                    result["status"] = "partial"
                elif origins and result["status"] == "not_observed":
                    result["status"] = "origin_only"
            # A fixed append cutoff excludes new arrivals, but each page
            # still rechecks expiry and authorization. It is not a frozen DB.
            if not legacy:
                result["as_of_policy"] = "fixed_append_cutoff"
            elif result["status"] not in ("cleared", "forbidden"):
                result["status"] = "partial"
            if result["next_after"]:
                pos = result["next_after"]
                signed = token(key, *binding, pos, cutoff, expires)
                result["next_cursor"] = f"{pos}:{cutoff}:{expires}:{signed}"
            if view == "trace":
                result["projections"] = projections(result["rows"])
            result["elapsed_ms"] = (time.monotonic() - started) * 1000
            return result
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", None)
        status = {5: "busy", 6: "busy", 9: "partial", 14: "forbidden"}.get(code, "unavailable")
        page = _blank(status, now)
        if code == sqlite3.SQLITE_INTERRUPT and time.monotonic() >= started + budget:
            page["timed_out"] = True
        return page
    except TimeoutError:
        return {**_blank("busy", now), "timed_out": True}
    except (PermissionError, OSError):
        return _blank("forbidden", now)
    except (KeyError, TypeError, ValueError, RecursionError):
        return _blank("unavailable", now)
