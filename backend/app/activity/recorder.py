"""Writes the history of every job, and never fails the job it records.

A job asks :func:`get_recorder` for a run, hands the :class:`RunHandle` to its
worker, and reports each outcome as it happens. Any thread may use a handle:
every statement runs under the store's one lock.

Nothing here raises into a job (:func:`_never_raises`), and two kinds of failure
are kept apart:

- A write that fails ends the history for the process, with one warning. Every
  handle then does nothing, so a full disk costs a job neither an error nor a
  retry per item. The page sees it as :meth:`Recorder.read_figures` answering None.
- Anything else, a wrong argument or a bug here, drops that one call and the
  history carries on. The first one is logged.

A read for the Activity page that fails answers as if nothing were kept, and the
history carries on too: whether a job can still record is for its next write to say.
"""

from __future__ import annotations

import json
import logging
import operator
import sqlite3
import threading
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import wraps
from pathlib import Path
from typing import Final, Literal, ParamSpec, Protocol, TypeVar, cast

from app.activity import reads, store
from app.activity.masking import mask
from app.activity.reads import micros as _micros
from app.config import ACTIVITY_STORE, settings, store_dir

operator_logger = logging.getLogger("uvicorn.error")

RunKind = Literal[
    "import",
    "sweep",
    "inbox",
    "review",
    "lyrics",
    "artist_art",
    "reorganize",
    "disk_sync",
    "plex_sync",
    "connection",
]
Trigger = Literal["manual", "automatic"]
#: ``connection`` is for the rows :meth:`RunHandle.connection` writes, nothing else.
ItemKind = Literal["album", "track", "artist", "folder", "account", "connection"]
ResultClass = Literal["ok", "attention", "failed"]
RunOutcome = Literal["done", "failed", "stopped", "interrupted"]

RETENTION_DAYS: Final = 90
#: Items kept over all runs. Past it the oldest finished runs go, each whole.
MAX_ITEMS: Final = 200_000
#: Items one run may list, so one huge job cannot fill the store by itself. Its
#: connection rows are listed past it: there is one per service at most.
MAX_ITEMS_PER_RUN: Final = 20_000
MAX_TEXT_LENGTH: Final = 500

#: What a write that reached the disk can raise. Not ``OverflowError``, the
#: binding's own for an integer past 64 bits: that is a wrong argument, and drops
#: one call.
_WRITE_FAILED: Final = (sqlite3.Error, OSError)

_P = ParamSpec("_P")
_T = TypeVar("_T")
_Row = dict[str, str | int | None]

_NO_RUNS: Final = reads.RunPage(0, ())
_NO_ITEMS: Final = reads.ItemPage(0, ())

#: Whether a dropped call was logged. Changed under its own lock: the warning can
#: come from inside :func:`reset_recorder`, which holds the other one.
_drop_logged = False
_drop_lock = threading.Lock()


def _never_raises(dropped: _T) -> Callable[[Callable[_P, _T]], Callable[_P, _T]]:
    """Put on every public method: an exception drops the call, which returns ``dropped``."""

    def guard(method: Callable[_P, _T]) -> Callable[_P, _T]:
        @wraps(method)
        def guarded(*args: _P.args, **kwargs: _P.kwargs) -> _T:
            try:
                return method(*args, **kwargs)
            except Exception as exc:
                _log_dropped(method.__name__, exc)
                return dropped

        return guarded

    return guard


def _log_dropped(method: str, exc: Exception) -> None:
    """One warning per process. The type only: the text can quote a credential."""
    global _drop_logged
    with _drop_lock:
        if _drop_logged:
            return
        _drop_logged = True
    operator_logger.warning(
        "the activity history dropped a call to %s (%s), so an entry may be missing or a"
        " finished job may read as running. This is a bug in MusicDrop; later ones are not logged.",
        method,
        type(exc).__name__,
    )


class RunHandle(Protocol):
    """One run, as the job doing the work sees it.

    No method raises, whatever it is given: a call with a wrong argument records
    nothing. So pass text, never ``exc`` itself; a dropped ``close`` leaves the run
    reading as running until the next boot.

    The text of a failure, in ``detail`` and ``error``:

    - a NETWORK failure is ``failure_reason(exc)`` (``app/activity/reasons.py``),
      because an HTTP client's own text quotes the address it called, with any
      credential in it;
    - ``str(exc)`` is for everything else.

    Both are masked as well. The other fields are stored as given, so never put
    an exception's text in one.

    A run the app restarts under is closed as interrupted. It keeps the counts
    of its items and loses its :meth:`count` totals, which are only in memory.
    """

    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        """Record what happened to one thing.

        The same ``key`` again replaces the WHOLE row, so pass everything each
        time: leaving out ``album_id`` clears the link to the album.

        Past :data:`MAX_ITEMS_PER_RUN` a new key is counted but not listed, and
        one reported twice counts twice.
        """

    def connection(self, service: str, detail: str) -> None:
        """Record that ``service`` did not answer: one row per service, counting.

        Listed past :data:`MAX_ITEMS_PER_RUN` too, or a service that goes down
        late in a huge run would show nowhere.

        ``detail`` is the failure's class or HTTP status (see the class docstring).
        """

    def count(self, name: str, n: int = 1) -> None:
        """Add to a total for things the run does not list."""

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        """End the run. Only the first call counts; nothing is recorded after it."""


class _NullRun:
    @_never_raises(None)
    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        return

    @_never_raises(None)
    def connection(self, service: str, detail: str) -> None:
        return

    @_never_raises(None)
    def count(self, name: str, n: int = 1) -> None:
        return

    @_never_raises(None)
    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        return


#: The run of work that is not recorded.
NULL_RUN: Final[RunHandle] = _NullRun()


class _Run:
    """A run in the store. ``_listed`` and ``_tallies`` are only touched under the lock."""

    def __init__(self, recorder: Recorder, run_id: int) -> None:
        self._recorder = recorder
        self._id = run_id
        self._listed = 0
        self._tallies: Counter[str] = Counter()

    @_never_raises(None)
    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        row: _Row = {
            "run_id": self._id,
            "key": _key(key),
            "at": _micros(datetime.now(UTC)),
            "kind": _text(kind),
            "label": _text(label),
            "result": _text(result),
            "status": _text(status),
            "detail": None if detail is None else _reason(detail),
            "album_id": None if album_id is None else operator.index(album_id),
            "item_id": None if item_id is None else operator.index(item_id),
            "last_at": None,
        }
        self._recorder._use(
            lambda conn: self._upsert(
                conn,
                row,
                "UPDATE item SET at = :at, kind = :kind, label = :label, result = :result,"
                " status = :status, detail = :detail, album_id = :album_id, item_id = :item_id"
                " WHERE run_id = :run_id AND key = :key",
            )
        )

    @_never_raises(None)
    def connection(self, service: str, detail: str) -> None:
        now = _micros(datetime.now(UTC))
        row: _Row = {
            "run_id": self._id,
            "key": _key(f"conn:{service}"),
            "at": now,
            "kind": "connection",
            "label": _text(service),
            "result": "failed",
            "status": "connection_failed",
            "detail": _reason(detail),
            "album_id": None,
            "item_id": None,
            "last_at": now,
        }
        self._recorder._use(
            lambda conn: self._upsert(
                conn,
                row,
                "UPDATE item SET hits = hits + 1, last_at = :last_at, detail = :detail"
                " WHERE run_id = :run_id AND key = :key",
            )
        )

    @_never_raises(None)
    def count(self, name: str, n: int = 1) -> None:
        tally, more = _text(name), operator.index(n)
        with store._LOCK:
            self._tallies[tally] += more

    @_never_raises(None)
    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        ended, reason = _text(outcome), None if error is None else _reason(error)

        def write(conn: sqlite3.Connection) -> bool:
            if not _is_open(conn, self._id):
                return False
            now = _micros(datetime.now(UTC))
            _close(conn, self._id, ended, finished_at=now, error=reason, tallies=self._tallies)
            return True

        if self._recorder._use(write):
            self._recorder.prune()

    def _upsert(self, conn: sqlite3.Connection, row: _Row, update: str) -> None:
        if not _is_open(conn, self._id) or conn.execute(update, row).rowcount:
            return
        if self._listed >= MAX_ITEMS_PER_RUN and row["kind"] != "connection":
            conn.execute("UPDATE run SET unlisted = unlisted + 1 WHERE id = ?", (self._id,))
            # Not listed, but still part of the run's totals.
            self._tallies[str(row["status"])] += 1
            return
        conn.execute(
            "INSERT INTO item (run_id, key, at, kind, label, result, status, detail,"
            " album_id, item_id, last_at)"
            " VALUES (:run_id, :key, :at, :kind, :label, :result, :status, :detail,"
            " :album_id, :item_id, :last_at)",
            row,
        )
        self._listed += 1


class Recorder:
    """The history in one activity folder. Use :func:`get_recorder`, not this."""

    def __init__(self, activity_dir: Path) -> None:
        self._activity_dir = activity_dir
        # None once a write failed, and from the start when the store did not
        # open (it logs that itself). Only changed under the store's lock.
        self._conn = store.open_store(activity_dir)
        self._last_run_id = 0
        self._read_failure_logged = False

    @property
    def available(self) -> bool:
        return self._conn is not None

    @_never_raises(NULL_RUN)
    def open_run(self, kind: RunKind, *, trigger: Trigger, subject: str) -> RunHandle:
        """Start a run. The caller must ``close`` it on every way out."""
        row = (_text(kind), _text(trigger), _text(subject))

        def write(conn: sqlite3.Connection) -> int:
            (newest,) = conn.execute("SELECT ifnull(max(id), 0) FROM run").fetchone()
            # SQLite gives a deleted run's id to the next one, and a handle on
            # the deleted run would then write into it.
            self._last_run_id = max(self._last_run_id, newest) + 1
            conn.execute(
                "INSERT INTO run (id, kind, trigger, subject, started_at) VALUES (?, ?, ?, ?, ?)",
                (self._last_run_id, *row, _micros(datetime.now(UTC))),
            )
            return self._last_run_id

        run_id = self._use(write)
        return NULL_RUN if run_id is None else _Run(self, run_id)

    @_never_raises(None)
    def note_connection(self, service: str, action: str, detail: str) -> None:
        """Record that something the owner did by hand, outside any job, failed on ``service``.

        One closed run per call, named after ``action``, with one connection line.
        Both are stored as given, so they are our own fixed words; ``detail`` is as
        in :meth:`RunHandle.connection`. Not for a request the page makes by
        itself: a poll would write a run every few seconds.
        """
        for given in (service, action, detail):
            _text(given)  # a wrong argument drops the call before any of it is written
        run = self.open_run("connection", trigger="manual", subject=action)
        run.connection(service, detail)
        run.close("failed")

    @_never_raises(0)
    def close_interrupted(self) -> int:
        """Close every run still open, and return how many. For boot, before any job."""

        def write(conn: sqlite3.Connection) -> int:
            # Ended when last heard from: the app may have been down for days.
            rows = conn.execute(
                "SELECT id, max(started_at, ifnull("
                "(SELECT max(ifnull(last_at, at)) FROM item WHERE run_id = run.id), 0))"
                " FROM run WHERE outcome IS NULL"
            ).fetchall()
            for run_id, last_heard in rows:
                _close(conn, run_id, "interrupted", finished_at=last_heard)
            return len(rows)

        return self._use(write) or 0

    @_never_raises(None)
    def prune(self, *, now: datetime | None = None) -> None:
        """Delete the runs past the age limit, then the oldest past the size limit."""

        def write(conn: sqlite3.Connection) -> None:
            oldest_kept = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
            conn.execute("DELETE FROM run WHERE started_at < ?", (_micros(oldest_kept),))
            (items,) = conn.execute("SELECT count(*) FROM item").fetchone()
            if items <= MAX_ITEMS:
                return
            closed = conn.execute(
                "SELECT id FROM run WHERE outcome IS NOT NULL ORDER BY started_at, id"
            ).fetchall()
            for (run_id,) in closed:
                if items <= MAX_ITEMS:
                    return
                (held,) = conn.execute(
                    "SELECT count(*) FROM item WHERE run_id = ?", (run_id,)
                ).fetchone()
                conn.execute("DELETE FROM run WHERE id = ?", (run_id,))
                items -= held

        self._use(write)

    @_never_raises(None)
    def stop(self) -> None:
        """Record nothing more, without a warning."""
        with store._LOCK:
            self._conn = None

    @_never_raises(_NO_RUNS)
    def read_runs(self, *, offset: int, limit: int, problems_only: bool = False) -> reads.RunPage:
        """A page of runs, newest first. Empty when the history cannot be read."""
        page = self._read(
            lambda conn: reads.run_page(
                conn, offset=offset, limit=limit, problems_only=problems_only
            )
        )
        return _NO_RUNS if page is None else page

    @_never_raises(cast("reads.ItemPage | None", _NO_ITEMS))
    def read_items(
        self, run_id: int, *, problems: bool, offset: int, limit: int
    ) -> reads.ItemPage | None:
        """A page of one run's problems, or else of its successes.

        None when there is no such run; empty when the history cannot be read.
        """
        found = self._read(
            lambda conn: (
                reads.item_page(conn, run_id, problems=problems, offset=offset, limit=limit),
            )
        )
        return _NO_ITEMS if found is None else found[0]

    @_never_raises(cast("reads.Figures | None", None))
    def read_figures(self, *, since: datetime) -> reads.Figures | None:
        """What went wrong since a moment; None when the history cannot be read."""
        return self._read(lambda conn: reads.figures(conn, since=since))

    def _read(self, work: Callable[[sqlite3.Connection], _T]) -> _T | None:
        """Run ``work`` under the store's lock; None when it failed or there is no store.

        Any failure, not only the store's: the page asks again and again, so one
        warning per recorder says it, and the history is not ended for the jobs.
        """
        with store._LOCK:
            if self._conn is None:
                return None
            try:
                return work(self._conn)
            except Exception as exc:
                failure, logged = exc, self._read_failure_logged
                self._read_failure_logged = True
        if not logged:
            operator_logger.warning(
                "the activity history in %r could not be read (%r), so the Activity page"
                " shows none. Later failures to read it are not logged.",
                str(self._activity_dir),
                failure,
            )
        return None

    def _use(self, work: Callable[[sqlite3.Connection], _T]) -> _T | None:
        """Run ``work`` under the store's lock; None when it failed or there is no store."""
        with store._LOCK:
            if self._conn is None:
                return None
            try:
                return work(self._conn)
            except _WRITE_FAILED as exc:
                # Before the lock is released: a second thread waiting here must
                # find no store, not fail and warn again.
                self._conn = None
                failure = exc
        operator_logger.warning(
            "the activity history in %r could not be written (%r), so no more is kept"
            " until MusicDrop restarts. Check the folder's free space and permissions.",
            str(self._activity_dir),
            failure,
        )
        return None


def _is_open(conn: sqlite3.Connection, run_id: int) -> bool:
    """False once the run is closed or pruned. The caller holds the lock."""
    row = conn.execute("SELECT 1 FROM run WHERE id = ? AND outcome IS NULL", (run_id,)).fetchone()
    return row is not None


def _close(
    conn: sqlite3.Connection,
    run_id: int,
    outcome: str,
    *,
    finished_at: int,
    error: str | None = None,
    tallies: Counter[str] | None = None,
) -> None:
    """Store how an open run ended, with its totals. The caller holds the lock."""
    counts = Counter(tallies)
    counts.update(reads.status_counts(conn, run_id))
    conn.execute(
        "UPDATE run SET finished_at = ?, outcome = ?, error = ?, counts_json = ? WHERE id = ?",
        (finished_at, outcome, error, json.dumps(counts), run_id),
    )


def _text(value: str) -> str:
    """A name or a fixed word as it is stored. Not masked: blanking a name that
    matches a credential would say what the credential is.

    Raises on anything but a ``str``, which is why the fixed words go through it
    too: SQLite refuses other types with an error that looks like a failed write.
    """
    return _storable(value, "replace")[:MAX_TEXT_LENGTH]


def _reason(value: str) -> str:
    """The text of a failure as it is stored. Masked first: the masker knows whole
    values only, and storing replaces characters and cuts."""
    return _text(mask(value))


def _key(value: str) -> str:
    """Like :func:`_text`, but two undecodable folder names stay two keys.

    Two keys are still one row when they share their first
    :data:`MAX_TEXT_LENGTH` characters, or when one is spelled as the other's
    escape (a lone surrogate and its backslash form).
    """
    return _storable(value, "backslashreplace")[:MAX_TEXT_LENGTH]


def _storable(value: str, errors: Literal["replace", "backslashreplace"]) -> str:
    """SQLite takes UTF-8 only, and an undecodable file name holds lone surrogates."""
    return value.encode("utf-8", errors).decode()


_recorder: Recorder | None = None
_recorder_lock = threading.Lock()


def get_recorder() -> Recorder:
    """The process's recorder, built from the current settings on first use."""
    global _recorder
    with _recorder_lock:
        if _recorder is None:
            _recorder = Recorder(store_dir(settings, ACTIVITY_STORE, Path(settings.beets_dir)))
        return _recorder


def reset_recorder() -> None:
    """Drop the recorder: its handles go quiet and the next call builds a new one."""
    global _recorder, _drop_logged
    with _recorder_lock:
        if _recorder is not None:
            _recorder.stop()
        _recorder = None
    with _drop_lock:
        _drop_logged = False
