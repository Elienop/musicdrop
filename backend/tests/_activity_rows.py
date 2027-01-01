"""Read back what a job wrote to the activity history."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import NamedTuple

from app.activity import store
from app.config import settings


class RunRow(NamedTuple):
    kind: str
    trigger: str
    subject: str
    outcome: str | None
    error: str | None
    counts: dict[str, int]


class ItemRow(NamedTuple):
    key: str
    kind: str
    label: str
    result: str
    status: str
    detail: str | None
    album_id: int | None
    item_id: int | None
    hits: int


def the_run() -> RunRow:
    """The only run in this test's store. One still open has no outcome and no counts."""
    [(kind, trigger, subject, outcome, error, counts)] = _query(
        "SELECT kind, trigger, subject, outcome, error, counts_json FROM run"
    )
    return RunRow(kind, trigger, subject, outcome, error, json.loads(counts) if counts else {})


def run_count() -> int:
    [(n,)] = _query("SELECT count(*) FROM run")
    return int(n)


def item_rows() -> list[ItemRow]:
    """Every item, in the order it was first recorded."""
    return [
        ItemRow(*row)
        for row in _query(
            "SELECT key, kind, label, result, status, detail, album_id, item_id, hits"
            " FROM item ORDER BY id"
        )
    ]


def _query(statement: str) -> list[sqlite3.Row]:
    # On the recorder's own connection: the store allows no second one.
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with store._LOCK:
        return conn.execute(statement).fetchall()
