"""The activity store: the history of every job, in ``<activity_dir>/activity.db``.

Opened the way the bank opens ``bank.db`` (``app/bank/store.py``): one
connection per file, shared by every thread, and every statement on it run under
``_LOCK``. Three things differ on purpose:

- A write-ahead log with ``synchronous=NORMAL``, not a rollback journal: one job
  can write 10,000 items, each its own transaction, and only this pair commits
  without waiting for the disk. A power cut may cost a history its last lines,
  which the bank's pending decisions could not afford.
- The file is held exclusively, so SQLite keeps the log's index in memory and
  never makes the shared-memory ``-shm`` file some network and desktop mounts
  cannot map (https://www.sqlite.org/wal.html, "Use of WAL Without
  Shared-Memory"). Any second connection is refused while the app runs.
- A store that cannot be opened is a warning and None, never an exception: the
  history is a record of the work, so losing it must not stop the app.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from pathlib import Path
from typing import Final

operator_logger = logging.getLogger("uvicorn.error")

#: The database's file name inside the activity folder.
DB_NAME: Final = "activity.db"

# One lock for every use of every connection (see the module docstring).
_LOCK = threading.Lock()

# Open connections, by resolved database path. Only touched under ``_LOCK``.
_CONNECTIONS: dict[str, sqlite3.Connection] = {}

# ``started_at``, ``finished_at``, ``at`` and ``last_at`` are microseconds since
# the epoch, UTC, as in the bank: an ISO string mis-orders a whole second after a
# fractional one. ``finished_at`` and ``outcome`` are NULL while a run is open.
# ``album_id`` and ``item_id`` are ids in beets' library, which this file cannot
# reference and which beets may reuse.
# ``UNIQUE (run_id, key)`` is also the index the cascade finds a run's items by.
_SCHEMA: Final = (
    """CREATE TABLE run (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL,
        trigger TEXT NOT NULL,
        subject TEXT NOT NULL,
        started_at INTEGER NOT NULL,
        finished_at INTEGER,
        outcome TEXT,
        error TEXT,
        unlisted INTEGER NOT NULL DEFAULT 0,
        counts_json TEXT NOT NULL DEFAULT '{}'
    )""",
    """CREATE TABLE item (
        id INTEGER PRIMARY KEY,
        run_id INTEGER NOT NULL REFERENCES run (id) ON DELETE CASCADE,
        key TEXT NOT NULL,
        at INTEGER NOT NULL,
        kind TEXT NOT NULL,
        label TEXT NOT NULL,
        result TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT,
        album_id INTEGER,
        item_id INTEGER,
        hits INTEGER NOT NULL DEFAULT 1,
        last_at INTEGER,
        UNIQUE (run_id, key)
    )""",
)


def _create_schema(conn: sqlite3.Connection) -> None:
    """Create the tables and mark them created, in one transaction.

    A failure is undone by :func:`_open`, which closes the connection.
    """
    conn.execute("BEGIN IMMEDIATE")
    for statement in _SCHEMA:
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 1")
    conn.execute("COMMIT")


def _open(activity_dir: Path) -> sqlite3.Connection:
    # For the owner only, like the settings files that hold credentials. The mode
    # is this folder's, not its parents', and an existing folder keeps its own.
    activity_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # ``isolation_level=None``: each statement commits by itself.
    conn = sqlite3.connect(activity_dir / DB_NAME, isolation_level=None, check_same_thread=False)
    try:
        # First: taken after a file already in WAL mode was read, it is too late
        # to avoid ``-shm``.
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        # Answers with the mode in use, which is the old one when SQLite will not
        # switch: slower, and still a working store.
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        (version,) = conn.execute("PRAGMA user_version").fetchone()
        if version == 0:
            _create_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def open_store(activity_dir: Path) -> sqlite3.Connection | None:
    """The open connection for ``activity_dir``, or None when it cannot be used.

    Creates the folder and the tables on first use. Each failed call logs one
    warning. Callers must not hold ``_LOCK``, and must take it around every
    statement they run on the result.
    """
    try:
        with _LOCK:
            key = str(activity_dir.resolve() / DB_NAME)
            conn = _CONNECTIONS.get(key)
            if conn is None:
                conn = _CONNECTIONS[key] = _open(activity_dir)
            return conn
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        # ``Path.resolve`` raises ``RuntimeError`` on a symlink loop and ``ValueError``
        # on a NUL. ``%r`` keeps a newline in the setting from forging a second log
        # line.
        operator_logger.warning(
            "the activity history at %r could not be opened (%r), so none is kept."
            " Set MUSICDROP_ACTIVITY_DIR to a folder MusicDrop can read and write,"
            " or move a damaged activity.db out of it.",
            str(activity_dir),
            exc,
        )
        return None


def close_connections() -> None:
    """Close every open activity database; the next call reopens on demand.

    For tests (each uses its own folder) and to stand in for a restart.
    """
    with _LOCK:
        while _CONNECTIONS:
            _key, conn = _CONNECTIONS.popitem()
            conn.close()
