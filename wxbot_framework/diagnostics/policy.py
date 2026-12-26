"""Cold-start grants and query-time revalidation using indexed metadata only.

The config path is supplied by the operator, never a path from a trace row.
No business ORM, migration, WAL mode switch, backup, message or media read.
"""
import json
from pathlib import Path
import sqlite3
import time

from ..account import validate_account
from ..storage.diagnostic_sqlite import diagnostic_reader

from .schema import token

MAX_CONFIG_BYTES = 1024 * 1024
MAX_GROUPS = 128
UNMANAGED = "isolated"


def _local(path):
    path = Path(path)
    # Avoid UNC paths, reparse points and inadvertently following a sibling store.
    if str(path).startswith(("//", "\\\\")) or ".." in path.parts:
        raise PermissionError
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise PermissionError
    return path.resolve()


def _beneath(base, name):
    if type(name) is not str or not name or Path(name).is_absolute():
        raise PermissionError
    path = _local(base / name)
    if not path.is_relative_to(base):
        raise PermissionError
    return path


def _options(path):
    with path.open("rb") as handle:
        raw = handle.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise PermissionError
    value = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise PermissionError
    return value


def policy_tag(directory, key, policy_file):
    if policy_file is None:
        if directory.name == "local-trace" and directory.parent.name == ".runtime":
            raise PermissionError
        return UNMANAGED
    path = _local(policy_file)
    if path.parent != directory.parent.parent or directory.parent.name != ".runtime":
        raise PermissionError
    value = token(key, "policy-file", str(path))
    if value is None:
        raise PermissionError
    return value


def management_identity(key, account, owner):
    """Private metadata partition, never the request root or an output field."""
    return token(key, "management-owner-v1", account, owner)


def _settings(policy_file):
    path = _local(policy_file)
    config = _options(path)
    members = _beneath(path.parent, config.get("members_config_file"))
    # A 姐的群授权和账号在同一份配置里，单次核验使用同一版本。
    return config, config if members == path else _options(members), members


def management_owner(key, policy_file):
    """Return only the current bot/maintenance partition."""
    config, options, _ = _settings(policy_file)
    try:
        account = validate_account(config.get("wechat_account"))
        owner = validate_account(options.get("owner_wxid"))
    except ValueError:
        raise PermissionError from None
    ref = management_identity(key, account, owner)
    if owner == account or ref is None:
        raise PermissionError
    return ref


def authorization(key, policy_file, deadline):
    """Return opaque grants only. Caller must hold the shared host read slot."""
    config, options, members_path = _settings(policy_file)
    account = config.get("wechat_account")
    allow = config.get("chat_allowlist", [])
    rooms = options.get("groups")
    if (type(account) is not str or not account or len(account) > 256
            or type(allow) is not list or not all(type(x) is str for x in allow)
            or type(rooms) is not dict or len(rooms) > MAX_GROUPS
            or type(options.get("history_enabled", False)) is not bool
            or type(options.get("daily_clear", False)) is not bool):
        raise PermissionError
    if not options.get("history_enabled", False) or options.get("daily_clear", False):
        return {}
    allowed = frozenset(allow)
    database = _beneath(members_path.parent, options.get("database_file", ".runtime/member_data.sqlite3"))
    if time.monotonic() >= deadline:
        raise TimeoutError
    if not database.is_file():
        raise PermissionError
    lookup = "SELECT generation,context_floor FROM chat_buffers WHERE account=? AND room=?"
    result = {}
    with diagnostic_reader(database) as db:
        db.execute("PRAGMA cache_size=-128")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 65536)
        steps = 0

        def stop():
            nonlocal steps
            steps += 1
            return steps > 200 or time.monotonic() >= deadline

        db.set_progress_handler(stop, 100)
        db.execute("BEGIN")
        plan = db.execute("EXPLAIN QUERY PLAN " + lookup, (account, "")).fetchall()
        if len(plan) != 1 or not plan[0][-1].startswith("SEARCH chat_buffers") or "room=?" not in plan[0][-1]:
            raise PermissionError
        for room in rooms:
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not room.endswith("@chatroom") or len(room) > 256 or allowed and room not in allowed:
                continue
            matches = db.execute(lookup, (account, room)).fetchmany(2)
            if len(matches) != 1 or any(type(x) is not int or x < 0 for x in matches[0]):
                continue
            generation, floor = matches[0]
            key_ref = token(key, "room", account, room)
            grant = token(key, "scope-v1", account, room, generation, floor)
            if grant and key_ref:
                result[key_ref] = generation, grant
    return result


def effective_grants(key, grants, database, deadline, pending=frozenset()):
    """Layer a local diagnostic epoch over unchanged business generation/floor.

    A revoked token is a permanent tombstone, not a forever ban on its room.
    Only a positively revalidated business grant may advance this chain. Resolve
    it off the hot path using the same algorithm on writer, reader and restart.
    """
    if not grants or (not pending and not database.exists()):
        return grants
    result = {}
    remaining = 4096 + len(grants)
    with diagnostic_reader(database) as db:
        db.set_progress_handler(lambda: time.monotonic() >= deadline, 100)
        db.execute("BEGIN")
        for room, (generation, scope) in grants.items():
            while True:
                remaining -= 1
                if time.monotonic() >= deadline:
                    raise TimeoutError
                if remaining < 0:
                    raise PermissionError
                if scope not in pending and not db.execute(
                        "SELECT 1 FROM retired WHERE scope=?", (scope,)).fetchone():
                    break
                scope = token(key, "scope-renewal-v1", scope)
            result[room] = generation, scope
    return result
