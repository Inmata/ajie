"""SQLite connection boundary for local diagnostics.

No opening, migrating or changing the journal mode of the business writer.
The caller owns deadline, page/statement limits and the connection's lifetime.
"""
from contextlib import closing, contextmanager
import sqlite3

SCENE_FILE = "reply-scenes.sqlite3"


@contextmanager
def diagnostic_reader(path):
    """Open an existing SQLite file read-only, with no SQLite lock wait."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        yield db


def scene_writer(directory):
    return sqlite3.connect(directory / SCENE_FILE, timeout=0.1)


def diagnostic_writer(directory):
    """Open only the dedicated evidence store, never a business filename."""
    return sqlite3.connect(directory / "local-trace.sqlite3", timeout=0.05)
