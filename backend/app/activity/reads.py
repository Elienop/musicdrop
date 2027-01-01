"""The questions the Activity page asks the history.

Each function runs on the store's one connection, for a caller that holds its
lock: ``Recorder.read_*`` in ``app/activity/recorder.py``, and nobody else.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Final, NamedTuple

#: How many of its problems a run brings along.
PROBLEMS_SHOWN: Final = 50

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND: Final = timedelta(microseconds=1)
_SQLITE_MAX_INT: Final = 2**63 - 1

_PROBLEM: Final = "result IN ('attention', 'failed')"


class ItemRow(NamedTuple):
    """An item as it is stored. ``album_id`` may name another album by now."""

    at: datetime
    last_at: datetime | None
    id: int
    kind: str
    label: str
    result: str
    status: str
    detail: str | None
    hits: int
    album_id: int | None
    item_id: int | None


class RunRow(NamedTuple):
    """``finished_at`` and ``outcome`` are None while the run is open."""

    id: int
    kind: str
    trigger: str
    subject: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str | None
    error: str | None
    counts: dict[str, int]
    unlisted: int
    problem_total: int
    problems: tuple[ItemRow, ...]


class RunPage(NamedTuple):
    total: int
    runs: tuple[RunRow, ...]


class ItemPage(NamedTuple):
    total: int
    items: tuple[ItemRow, ...]


class Figures(NamedTuple):
    failed: int
    connection_problems: int


def run_page(conn: sqlite3.Connection, *, offset: int, limit: int, problems_only: bool) -> RunPage:
    """Runs newest first.

    ``problems_only``: those with a problem, failed as a whole, cut off by a
    restart, which may have left work half done without one line saying so, or
    past the limit of what they may list: a failure there has no line.
    """
    where = (
        " WHERE outcome IN ('failed', 'interrupted') OR unlisted > 0"
        f" OR EXISTS (SELECT 1 FROM item WHERE run_id = run.id AND {_PROBLEM})"
        if problems_only
        else ""
    )
    (total,) = conn.execute(f"SELECT count(*) FROM run{where}").fetchone()
    rows = conn.execute(
        "SELECT id, kind, trigger, subject, started_at, finished_at, outcome, error, counts_json,"
        f" unlisted FROM run{where} ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?",
        (limit, _bindable(offset)),
    ).fetchall()
    runs: list[RunRow] = []
    for run_id, kind, trigger, subject, started, finished, outcome, error, counts, unlisted in rows:
        problems = _items(conn, run_id, problems=True, offset=0, limit=PROBLEMS_SHOWN)
        runs.append(
            RunRow(
                id=run_id,
                kind=kind,
                trigger=trigger,
                subject=subject,
                started_at=_moment(started),
                finished_at=None if finished is None else _moment(finished),
                outcome=outcome,
                error=error,
                # Stored when the run ends; until then, what it listed so far.
                counts=status_counts(conn, run_id) if outcome is None else json.loads(counts),
                unlisted=unlisted,
                problem_total=problems.total,
                problems=problems.items,
            )
        )
    return RunPage(total, tuple(runs))


def item_page(
    conn: sqlite3.Connection, run_id: int, *, problems: bool, offset: int, limit: int
) -> ItemPage | None:
    """A run's problems, or else its successes. None when there is no such run."""
    run_id = _bindable(run_id)
    if conn.execute("SELECT 1 FROM run WHERE id = ?", (run_id,)).fetchone() is None:
        return None
    return _items(conn, run_id, problems=problems, offset=_bindable(offset), limit=limit)


def figures(conn: sqlite3.Connection, *, since: datetime) -> Figures:
    """What failed since then, and apart from that the connection lines.

    ``failed`` is every failed line that is no connection line, plus one for each
    job that ended as failed since then and lists no such line at all, however
    old: a crash writes none. A ``connection`` run is no job but one action by
    hand, and its connection line already says it failed.

    A connection line counts by when it LAST failed. Its first time can be older.
    """
    return Figures(
        *conn.execute(
            "SELECT count(*) FILTER (WHERE kind <> 'connection')"
            " + (SELECT count(*) FROM run WHERE outcome = 'failed' AND finished_at >= :since"
            " AND kind <> 'connection' AND NOT EXISTS (SELECT 1 FROM item"
            " WHERE run_id = run.id AND result = 'failed' AND kind <> 'connection')),"
            " count(*) FILTER (WHERE kind = 'connection')"
            " FROM item WHERE result = 'failed' AND ifnull(last_at, at) >= :since",
            {"since": micros(since)},
        ).fetchone()
    )


def status_counts(conn: sqlite3.Connection, run_id: int) -> dict[str, int]:
    """How many of the items a run lists ended in each status."""
    return dict(
        conn.execute(
            "SELECT status, count(*) FROM item WHERE run_id = ? GROUP BY status", (run_id,)
        )
    )


def micros(moment: datetime) -> int:
    """A moment as the store keeps it."""
    return (moment - _EPOCH) // _MICROSECOND


def _moment(stored: int) -> datetime:
    return _EPOCH + stored * _MICROSECOND


def _items(
    conn: sqlite3.Connection, run_id: int, *, problems: bool, offset: int, limit: int
) -> ItemPage:
    where = f" FROM item WHERE run_id = ? AND {'' if problems else 'NOT '}{_PROBLEM}"
    (total,) = conn.execute(f"SELECT count(*){where}", (run_id,)).fetchone()
    # In the order things happened. Not by id alone: an item reported again keeps
    # its row and takes the later time.
    rows = conn.execute(
        "SELECT at, last_at, id, kind, label, result, status, detail, hits, album_id, item_id"
        f"{where} ORDER BY at, id LIMIT ? OFFSET ?",
        (run_id, limit, offset),
    ).fetchall()
    return ItemPage(
        total,
        tuple(
            ItemRow(_moment(at), None if last_at is None else _moment(last_at), *rest)
            for at, last_at, *rest in rows
        ),
    )


def _bindable(number: int) -> int:
    """SQLite takes 64-bit integers only. Past them is no run, and past every row."""
    return max(-_SQLITE_MAX_INT, min(number, _SQLITE_MAX_INT))
