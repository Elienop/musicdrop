"""The recorder every job writes its history through, which must never fail the job."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.activity import masking, recorder, store
from app.activity.recorder import (
    NULL_RUN,
    Recorder,
    ResultClass,
    RunHandle,
    get_recorder,
    reset_recorder,
)
from app.config import settings
from app.main import app


def _sql(statement: str, *params: object) -> list[tuple[object, ...]]:
    """Run one statement on the recorder's own connection; the store allows no second."""
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with store._LOCK:
        return conn.execute(statement, params).fetchall()


def _open(subject: str = "A folder") -> RunHandle:
    return get_recorder().open_run("import", trigger="manual", subject=subject)


def _album(run: RunHandle, key: str, status: str = "imported", result: ResultClass = "ok") -> None:
    run.item(key, kind="album", label="Artist · Album", result=result, status=status)


def _counts(run_id: int = 1) -> dict[str, int]:
    ((text,),) = _sql("SELECT counts_json FROM run WHERE id = ?", run_id)
    counts: dict[str, int] = json.loads(str(text))
    return counts


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _restart() -> None:
    """What a killed process leaves behind: the file, and no recorder or connection."""
    reset_recorder()
    store.close_connections()


def test_an_open_run_is_stored_as_running() -> None:
    get_recorder().open_run("lyrics", trigger="automatic", subject="Whole library")

    assert _sql("SELECT kind, trigger, subject, finished_at, outcome, error FROM run") == [
        ("lyrics", "automatic", "Whole library", None, None, None)
    ]
    ((started,),) = _sql("SELECT started_at FROM run")
    assert isinstance(started, int)
    age = datetime.now(UTC) - datetime.fromtimestamp(started / 1_000_000, UTC)
    assert timedelta(0) <= age < timedelta(minutes=1)


def test_item_upserts_on_its_key() -> None:
    run = _open()
    run.item("album:1", kind="folder", label="A folder", result="attention", status="parked")
    _album(run, "album:2")
    ((first_at,),) = _sql("SELECT at FROM item WHERE key = 'album:1'")

    run.item(
        "album:1",
        kind="album",
        label="Artist · Album",
        result="failed",
        status="did_not_land",
        detail="No files",
        album_id=7,
        item_id=8,
    )

    assert _sql(
        "SELECT key, kind, label, result, status, detail, album_id, item_id, hits"
        " FROM item ORDER BY id"
    ) == [
        ("album:1", "album", "Artist · Album", "failed", "did_not_land", "No files", 7, 8, 1),
        ("album:2", "album", "Artist · Album", "ok", "imported", None, None, None, 1),
    ]
    ((settled_at,),) = _sql("SELECT at FROM item WHERE key = 'album:1'")
    assert isinstance(first_at, int)
    assert isinstance(settled_at, int)
    assert settled_at > first_at


def test_the_same_key_in_two_runs_is_two_items() -> None:
    first, second = _open(), _open()
    _album(first, "album:1", "imported")
    _album(second, "album:1", "no_match")

    assert _sql("SELECT run_id, status FROM item ORDER BY id") == [
        (1, "imported"),
        (2, "no_match"),
    ]


def test_connection_is_one_row_counting_hits() -> None:
    run = _open()
    run.connection("LRCLib", "timed out")
    ((first_at, first_last_at),) = _sql("SELECT at, last_at FROM item")
    run.connection("LRCLib", "refused")
    run.connection("Genius", "timed out")
    run.connection("LRCLib", "reset")

    assert _sql("SELECT key, kind, label, result, status, detail, hits FROM item ORDER BY id") == [
        ("conn:LRCLib", "connection", "LRCLib", "failed", "connection_failed", "reset", 3),
        ("conn:Genius", "connection", "Genius", "failed", "connection_failed", "timed out", 1),
    ]
    assert first_last_at == first_at
    ((at, last_at),) = _sql("SELECT at, last_at FROM item WHERE label = 'LRCLib'")
    assert at == first_at
    assert isinstance(at, int)
    assert isinstance(last_at, int)
    assert last_at > at


def test_note_connection_is_one_closed_run_with_one_line() -> None:
    get_recorder().note_connection("slskd", "Soulseek search", "HTTP 503")

    assert _sql("SELECT kind, trigger, subject, outcome, error FROM run") == [
        ("connection", "manual", "Soulseek search", "failed", None)
    ]
    assert _sql("SELECT finished_at >= started_at FROM run") == [(1,)]
    assert _sql("SELECT key, kind, label, result, status, detail, hits FROM item") == [
        ("conn:slskd", "connection", "slskd", "failed", "connection_failed", "HTTP 503", 1)
    ]
    assert _counts() == {"connection_failed": 1}


def test_each_note_connection_is_a_run_of_its_own() -> None:
    for _click in range(2):
        get_recorder().note_connection("slskd", "Soulseek search", "HTTP 503")

    assert _sql("SELECT run_id, hits FROM item ORDER BY id") == [(1, 1), (2, 1)]


def test_counts_are_status_totals_plus_tallies() -> None:
    run = _open()
    other = _open()
    _album(other, "album:9", "imported")
    _album(run, "album:1", "no_match")
    _album(run, "album:1", "imported")  # settled: counts once, as what it became
    _album(run, "album:2", "imported")
    _album(run, "album:3", "skipped")
    run.count("skipped", 4)
    run.count("already_imported")
    run.count("already_imported")
    run.close("done")

    assert _counts() == {"imported": 2, "skipped": 5, "already_imported": 2}


def test_closing_stores_how_it_ended() -> None:
    _open().close("failed", error="beets stopped")

    ((outcome, error, started, finished),) = _sql(
        "SELECT outcome, error, started_at, finished_at FROM run"
    )
    assert (outcome, error) == ("failed", "beets stopped")
    assert isinstance(started, int)
    assert isinstance(finished, int)
    assert finished >= started


def test_close_twice_keeps_the_first_outcome() -> None:
    run = _open()
    run.close("done")
    assert _sql("SELECT outcome, error FROM run") == [("done", None)]
    before = _sql("SELECT * FROM run")

    run.count("late")
    run.close("failed", error="too late")

    assert _sql("SELECT * FROM run") == before


def test_a_closed_run_takes_no_more_items() -> None:
    run = _open()
    _album(run, "album:1")
    run.connection("Plex", "timed out")
    run.close("done")
    before = _sql("SELECT * FROM item")

    _album(run, "album:1", "failed", "failed")
    _album(run, "album:2")
    run.connection("Plex", "again")

    assert _sql("SELECT * FROM item") == before
    assert _sql("SELECT unlisted FROM run") == [(0,)]


def test_a_run_open_at_boot_becomes_interrupted() -> None:
    finished = _open("Finished")
    finished.close("done")
    open_run = _open("Cut short")
    _album(open_run, "album:1")
    _album(open_run, "album:2")
    open_run.connection("MusicBrainz", "timed out")
    _open("Cut short before anything happened")
    _restart()

    assert get_recorder().close_interrupted() == 2

    assert _sql("SELECT subject, outcome FROM run ORDER BY id") == [
        ("Finished", "done"),
        ("Cut short", "interrupted"),
        ("Cut short before anything happened", "interrupted"),
    ]
    assert _counts(2) == {"imported": 2, "connection_failed": 1}
    # It ended when it was last heard from, not whenever the app came back.
    assert _sql(
        "SELECT finished_at = (SELECT max(last_at) FROM item WHERE run_id = run.id)"
        " FROM run WHERE id = 2"
    ) == [(1,)]
    assert _sql("SELECT finished_at = started_at FROM run WHERE id = 3") == [(1,)]
    assert get_recorder().close_interrupted() == 0


def test_a_handle_closed_as_interrupted_stays_interrupted() -> None:
    run = _open()
    get_recorder().close_interrupted()

    _album(run, "album:1")
    run.close("done")

    assert _sql("SELECT outcome, counts_json FROM run") == [("interrupted", "{}")]
    assert _sql("SELECT * FROM item") == []


def test_past_the_per_run_cap_only_connection_rows_are_still_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert recorder.MAX_ITEMS_PER_RUN == 20_000
    monkeypatch.setattr(recorder, "MAX_ITEMS_PER_RUN", 3)
    run = _open()
    run.connection("Plex", "timed out")
    for n in range(4):
        _album(run, f"album:{n}")
    run.connection("LRCLib", "timed out")
    _album(run, "album:0", "no_match")  # already listed: still updates
    run.connection("Plex", "again")
    _album(_open(), "album:0")  # another run has its own cap

    assert _sql("SELECT key, status, hits FROM item WHERE run_id = 1 ORDER BY id") == [
        ("conn:Plex", "connection_failed", 2),
        ("album:0", "no_match", 1),
        ("album:1", "imported", 1),
        ("conn:LRCLib", "connection_failed", 1),
    ]
    assert _sql("SELECT unlisted FROM run ORDER BY id") == [(2,), (0,)]

    run.close("done")
    assert _counts() == {"connection_failed": 2, "no_match": 1, "imported": 3}


def test_prune_drops_runs_older_than_90_days_whole() -> None:
    now = datetime.now(UTC)
    for subject in ("Old", "Old and still open", "Recent"):
        _album(_open(subject), "album:1")
    _sql("UPDATE run SET outcome = 'done' WHERE id != 2")
    day = 24 * 60 * 60 * 1_000_000
    midnight = int(now.timestamp()) * 1_000_000
    _sql("UPDATE run SET started_at = ?", midnight - 90 * day - 1_000_000)
    _sql("UPDATE run SET started_at = ? WHERE id = 3", midnight - 90 * day + 60_000_000)

    get_recorder().prune(now=now)

    assert _sql("SELECT subject FROM run") == [("Recent",)]
    assert _sql("SELECT run_id FROM item") == [(3,)]


def test_prune_drops_oldest_closed_runs_past_200000_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert recorder.MAX_ITEMS == 200_000
    runs = [_open(subject) for subject in ("Open", "Third", "First", "Second")]
    for run in runs:
        for n in range(4):
            _album(run, f"album:{n}")
    for run in runs[1:]:
        run.close("done")
    # Oldest by start time, which is not the order of the ids.
    ((now,),) = _sql("SELECT max(started_at) FROM run")
    assert isinstance(now, int)
    for age, run_id in enumerate((2, 4, 3, 1)):
        _sql("UPDATE run SET started_at = ? WHERE id = ?", now - age, run_id)
    monkeypatch.setattr(recorder, "MAX_ITEMS", 8)

    get_recorder().prune()

    assert _sql("SELECT subject FROM run ORDER BY id") == [("Open",), ("Third",)]
    assert _sql("SELECT run_id, count(*) FROM item GROUP BY run_id") == [(1, 4), (2, 4)]


def test_closing_a_run_prunes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder, "MAX_ITEMS", 1)
    for subject in ("Older", "Newer"):
        run = _open(subject)
        _album(run, "album:1")
        run.close("done")

    assert _sql("SELECT subject FROM run") == [("Newer",)]


def test_a_handle_whose_run_was_pruned_writes_to_no_other_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """SQLite hands a deleted run's id to the next one."""
    pruned = _open("Pruned")
    get_recorder().prune(now=datetime.now(UTC) + timedelta(days=91))
    _open("Next")

    _album(pruned, "album:1")
    pruned.connection("Plex", "timed out")
    pruned.close("failed")

    assert _sql("SELECT subject, outcome FROM run") == [("Next", None)]
    assert _sql("SELECT * FROM item") == []
    assert get_recorder().available
    assert _warnings(caplog) == []


def test_a_lone_surrogate_and_an_ansi_escape_are_stored_as_text() -> None:
    hostile = "Bj\udcf6rk\n\x1b[31mred"
    stored = "Bj?rk\n\x1b[31mred"
    run = _open(hostile)
    run.item("album:1", kind="album", label=hostile, result="failed", status="x", detail=hostile)
    run.connection(hostile, hostile)
    run.count(hostile)
    run.close("failed", error=hostile)

    assert _sql("SELECT subject, error FROM run") == [(stored, stored)]
    assert _sql("SELECT label, detail FROM item") == [(stored, stored), (stored, stored)]
    assert get_recorder().available


def test_two_folders_sqlite_cannot_spell_stay_two_items() -> None:
    """A key carries a folder's name, and both bytes would become the same ``?``."""
    run = _open()
    _album(run, "folder:/music/Bj\udcf6rk")
    _album(run, "folder:/music/Bj\udcf7rk")

    assert _sql("SELECT count(*) FROM item") == [(2,)]


def test_long_text_is_cut_to_500_characters() -> None:
    run = _open("s" * 501)
    run.item("k" * 600, kind="album", label="l" * 501, result="ok", status="x", detail="d" * 501)
    assert _sql("SELECT key, label, detail FROM item") == [("k" * 500, "l" * 500, "d" * 500)]
    run.item("k" * 601, kind="album", label="other", result="ok", status="x")
    run.close("failed", error="e" * 501)

    assert _sql("SELECT subject, error FROM run") == [("s" * 500, "e" * 500)]
    # Two keys that share their first 500 characters are one row.
    assert _sql("SELECT key, label, detail FROM item") == [("k" * 500, "other", None)]


def test_a_key_is_cut_after_an_undecodable_name_is_spelled_out() -> None:
    run = _open()
    _album(run, "\udcf6" * 500)

    assert _sql("SELECT length(key) FROM item") == [(500,)]


def test_a_noted_token_is_masked_in_a_reason_and_nowhere_else() -> None:
    """Only a reason quotes an exception. A name blanked elsewhere would give the
    credential away: what is missing from ``*** · OK Computer`` is no secret."""
    token = "fake-plex-token"
    masking.note(token)
    url = f"GET http://plex/photo?X-Plex-Token={token} failed"
    run = _open(f"subject {url}")
    run.item(
        f"track:{url}",
        kind="track",
        label=f"label {url}",
        result="failed",
        status=f"status {token}",
        # The cut lands inside the token: cut first, half of it would be stored.
        detail="x" * 490 + token,
    )
    run.connection(f"service {token}", f"detail {url}")
    run.count(f"tally {token}")
    run.close("failed", error=f"error {url}")
    _restart()

    masked = "GET http://plex/photo?X-Plex-Token=*** failed"
    assert _sql("SELECT subject, error FROM run") == [(f"subject {url}", f"error {masked}")]
    assert _sql("SELECT key, label, status, detail FROM item ORDER BY id") == [
        (f"track:{url}", f"label {url}", f"status {token}", "x" * 490 + "***"),
        (
            f"conn:service {token}",
            f"service {token}",
            "connection_failed",
            f"detail {masked}",
        ),
    ]
    assert _counts() == {f"status {token}": 1, "connection_failed": 1, f"tally {token}": 1}


def test_a_secret_spelled_like_our_own_words_does_not_blank_them() -> None:
    for word in ("import", "manual", "imported", "failed", "connection", "skipped"):
        masking.note(word)
    run = _open()
    run.item("album:1", kind="album", label="A", result="failed", status="imported")
    run.connection("LRCLib", "x")
    run.count("skipped")
    run.close("failed")

    assert _sql("SELECT kind, trigger, outcome FROM run") == [("import", "manual", "failed")]
    assert _sql("SELECT kind, result, status FROM item ORDER BY id") == [
        ("album", "failed", "imported"),
        ("connection", "failed", "connection_failed"),
    ]
    assert _counts() == {"imported": 1, "connection_failed": 1, "skipped": 1}


def test_a_reason_is_masked_before_it_is_made_storable() -> None:
    """Once its odd character is replaced, the value is no longer the known one."""
    secret = "fake-\udcf6-token"
    masking.note(secret)
    run = _open()
    run.item("album:1", kind="album", label="A", result="failed", status="x", detail=secret)
    run.connection("Plex", secret)
    run.close("failed", error=secret)

    assert _sql("SELECT detail FROM item") == [("***",), ("***",)]
    assert _sql("SELECT error FROM run") == [("***",)]


@pytest.mark.parametrize(
    "write",
    [
        lambda run: _album(run, "album:2"),
        lambda run: run.connection("Plex", "timed out"),
        lambda run: run.close("done"),
        lambda _run: _open(),
        lambda _run: get_recorder().close_interrupted(),
        lambda _run: get_recorder().prune(),
        lambda _run: get_recorder().note_connection("Plex", "Plex test", "HTTP 503"),
    ],
    ids=[
        "item",
        "connection",
        "close",
        "open_run",
        "close_interrupted",
        "prune",
        "note_connection",
    ],
)
def test_a_failing_write_never_raises(
    write: Callable[[RunHandle], object], caplog: pytest.LogCaptureFixture
) -> None:
    """Each public method as the one that meets the failure first."""
    run, other = _open(), _open()
    _album(run, "album:1")
    assert get_recorder().available
    store.close_connections()

    write(run)

    (warning,) = _warnings(caplog)
    assert repr(settings.activity_dir) in warning
    assert not get_recorder().available
    for handle in (run, other):
        _album(handle, "album:3")
        handle.connection("Plex", "timed out")
        handle.count("skipped")
        handle.close("done")
    assert _open() is NULL_RUN
    assert get_recorder().close_interrupted() == 0
    get_recorder().prune()
    assert len(_warnings(caplog)) == 1


def test_a_disk_that_fills_mid_run_keeps_what_was_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _open()
    ((pages,),) = _sql("PRAGMA page_count")
    _sql(f"PRAGMA max_page_count = {pages}")

    for n in range(200):
        _album(run, f"album:{n}")
    run.close("done")

    (warning,) = _warnings(caplog)
    assert "disk is full" in warning
    assert not get_recorder().available
    ((kept,),) = _sql("SELECT count(*) FROM item")
    assert isinstance(kept, int)
    assert 0 < kept < 200


def test_an_id_too_large_for_sqlite_drops_that_call_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The binding raises ``OverflowError`` here: a wrong argument, not a failed write."""
    run = _open()
    run.item("album:1", kind="album", label="A", result="ok", status="x", album_id=2**63)
    _album(run, "album:2")

    (warning,) = _warnings(caplog)
    assert "dropped a call to item (OverflowError)" in warning
    assert get_recorder().available
    assert _sql("SELECT key FROM item") == [("album:2",)]


#: Not known to the masker, as a token inside a stray exception would not be.
_STRAY_TOKEN = "fake-stray-token"

_ITEM = {"kind": "album", "label": "A", "result": "ok", "status": "imported"}


def _item_with(run: RunHandle, **bad: Any) -> None:  # Any: a wrong type is the point
    fields: dict[str, Any] = {**_ITEM, **bad}  # Any: the same
    run.item("album:2", **fields)


#: One call per argument: the public method it is on, and the call given a bad value.
_BAD_CALLS: list[tuple[str, Callable[[RunHandle, Any], object]]] = [  # Any: the same
    ("item", lambda run, bad: run.item(bad, kind="album", label="A", result="ok", status="x")),
    ("item", lambda run, bad: _item_with(run, kind=bad)),
    ("item", lambda run, bad: _item_with(run, label=bad)),
    ("item", lambda run, bad: _item_with(run, result=bad)),
    ("item", lambda run, bad: _item_with(run, status=bad)),
    ("item", lambda run, bad: _item_with(run, detail=bad)),
    ("item", lambda run, bad: _item_with(run, album_id=bad)),
    ("item", lambda run, bad: _item_with(run, item_id=bad)),
    ("item", lambda run, bad: _item_with(run, no_such_field=bad)),
    ("connection", lambda run, bad: run.connection(bad, "timed out")),
    ("connection", lambda run, bad: run.connection("LRCLib", bad)),
    ("count", lambda run, bad: run.count(bad)),
    ("count", lambda run, bad: run.count("skipped", bad)),
    ("close", lambda run, bad: run.close(bad)),
    ("close", lambda run, bad: run.close("failed", error=bad)),
    ("open_run", lambda _run, bad: get_recorder().open_run(bad, trigger="manual", subject="S")),
    ("open_run", lambda _run, bad: get_recorder().open_run("import", trigger=bad, subject="S")),
    ("open_run", lambda _run, bad: _open(bad)),
    ("prune", lambda _run, bad: get_recorder().prune(now=bad)),
    ("note_connection", lambda _run, bad: get_recorder().note_connection(bad, "Plex test", "x")),
    ("note_connection", lambda _run, bad: get_recorder().note_connection("Plex", bad, "x")),
    ("note_connection", lambda _run, bad: get_recorder().note_connection("Plex", "Plex test", bad)),
]


def _all_rows() -> list[list[tuple[object, ...]]]:
    return [_sql("SELECT * FROM run ORDER BY id"), _sql("SELECT * FROM item ORDER BY id")]


def _assert_still_recording(run: RunHandle) -> None:
    """A following correct call to every method is stored: the history is not off."""
    assert get_recorder().available
    _album(run, "album:9")
    run.connection("Genius", "timed out")
    run.count("skipped")
    run.close("done")
    assert _counts() == {"imported": 2, "connection_failed": 1, "skipped": 1}
    assert _sql("SELECT outcome FROM run WHERE id = 1") == [("done",)]
    _open("After")
    assert _sql("SELECT subject FROM run ORDER BY id DESC LIMIT 1") == [("After",)]


@pytest.mark.parametrize("masker_knows_a_secret", [False, True])
@pytest.mark.parametrize(
    "bad", [ValueError(f"url?token={_STRAY_TOKEN}"), Path(f"/{_STRAY_TOKEN}"), 1.5, b"x"], ids=repr
)
@pytest.mark.parametrize(("method", "call"), _BAD_CALLS)
def test_a_wrong_argument_drops_only_that_call(
    method: str,
    call: Callable[[RunHandle, Any], object],  # Any: a wrong type is the point
    bad: object,
    masker_knows_a_secret: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    if masker_knows_a_secret:  # with none, the masker hands any object back untouched
        masking.note("fake-known-secret")
    run = _open()
    _album(run, "album:1")
    before = _all_rows()

    returned = call(run, bad)

    assert returned is (NULL_RUN if method == "open_run" else None)
    assert _all_rows() == before
    (record,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert record.name == "uvicorn.error"
    assert method in record.getMessage().split()
    assert "Error" in record.getMessage()
    assert _STRAY_TOKEN not in logging.Formatter().format(record)
    assert _STRAY_TOKEN not in repr(record.__dict__)
    _assert_still_recording(run)


@pytest.mark.parametrize("field", ["kind", "label", "result", "status"])
def test_none_for_a_required_field_drops_the_call(field: str) -> None:
    run = _open()
    _album(run, "album:1")
    before = _all_rows()

    _item_with(run, **{field: None})

    assert _all_rows() == before
    _assert_still_recording(run)


def test_closing_with_no_outcome_drops_the_call() -> None:
    """Stored as it is, None would leave a run both finished and running."""
    run = _open()
    outcome: Any = None  # Any: a wrong type is the point
    run.close(outcome)

    assert _sql("SELECT finished_at FROM run") == [(None,)]


def test_an_id_that_is_text_drops_the_call() -> None:
    """SQLite would take it, and store text in an integer column."""
    run = _open()
    _item_with(run, album_id="seven")

    assert _sql("SELECT * FROM item") == []
    assert get_recorder().available


@pytest.mark.parametrize(
    ("method", "call", "breaks"),
    [
        ("item", lambda run: _album(run, "album:2"), "_is_open"),
        ("connection", lambda run: run.connection("LRCLib", "x"), "_is_open"),
        ("close", lambda run: run.close("failed"), "_close"),
        ("open_run", lambda _run: _open(), "_micros"),
        ("close_interrupted", lambda _run: get_recorder().close_interrupted(), "_close"),
        ("prune", lambda _run: get_recorder().prune(), "_micros"),
    ],
)
def test_a_bug_inside_the_write_drops_only_that_call(
    method: str,
    call: Callable[[RunHandle], object],
    breaks: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = _open()
    _album(run, "album:1")
    before = _all_rows()
    raised: list[bool] = []

    def broken(*_args: object, **_kwargs: object) -> None:
        raised.append(store._LOCK.locked())
        raise ValueError(_STRAY_TOKEN)

    with monkeypatch.context() as patched:
        patched.setattr(recorder, breaks, broken)
        returned = call(run)

    assert raised == [True]  # the control: it failed inside the write, under the lock
    assert returned == {"open_run": NULL_RUN, "close_interrupted": 0}.get(method)
    assert _all_rows() == before
    (record,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert method in record.getMessage().split()
    assert "ValueError" in record.getMessage()
    # Formatted whole: a traceback would quote the exception's text too.
    assert _STRAY_TOKEN not in logging.Formatter().format(record)
    _assert_still_recording(run)


def test_dropped_calls_warn_once_and_a_write_failure_still_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    run, other = _open(), _open()
    for _method, call in _BAD_CALLS:
        call(run, ValueError("bad"))
        call(other, ValueError("bad"))
    assert len(_warnings(caplog)) == 1

    store.close_connections()
    _album(run, "album:1")

    (_dropped, failed) = _warnings(caplog)
    assert "could not be written" in failed
    assert not get_recorder().available


def test_the_null_run_takes_anything() -> None:
    for method, call in _BAD_CALLS:
        if method in ("item", "connection", "count", "close"):
            call(NULL_RUN, ValueError("bad"))


@pytest.mark.parametrize("handle", [recorder._Run, recorder._NullRun, Recorder])
def test_no_public_method_is_without_its_guard(handle: type) -> None:
    """For the method added later: the guard has to be written on each one."""
    public = {n: f for n, f in vars(handle).items() if callable(f) and not n.startswith("_")}

    assert {"item", "connection", "count", "close"} <= set(public) or "open_run" in public
    assert [n for n, f in public.items() if not hasattr(f, "__wrapped__")] == []


def test_two_threads_failing_at_once_warn_once(caplog: pytest.LogCaptureFixture) -> None:
    runs = [_open(), _open()]
    start = threading.Barrier(2)
    store.close_connections()

    def record(run: RunHandle) -> None:
        start.wait()
        for n in range(50):
            _album(run, f"album:{n}")

    _in_threads([partial(record, run) for run in runs])

    assert len(_warnings(caplog)) == 1


def test_two_threads_recording_lose_nothing() -> None:
    runs = [_open(), _open()]
    shared = _open()
    start = threading.Barrier(2)

    def record(run: RunHandle) -> None:
        start.wait()
        for n in range(500):
            _album(run, f"album:{n}")
            shared.connection("LRCLib", "timed out")
            shared.count("skipped")
        run.close("done")

    _in_threads([partial(record, run) for run in runs])
    shared.close("done")

    assert get_recorder().available
    assert _sql("SELECT run_id, count(*) FROM item GROUP BY run_id") == [(1, 500), (2, 500), (3, 1)]
    assert _sql("SELECT hits FROM item WHERE run_id = 3") == [(1000,)]
    assert _counts(1) == _counts(2) == {"imported": 500}
    assert _counts(3) == {"connection_failed": 1, "skipped": 1000}


def _in_threads(jobs: list[Callable[[], None]]) -> None:
    errors: list[BaseException] = []

    def run(job: Callable[[], None]) -> None:
        try:
            job()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []


def test_an_unavailable_store_hands_out_null_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_dir = tmp_path / "activity"
    not_a_dir.write_bytes(b"")
    monkeypatch.setattr(settings, "activity_dir", str(not_a_dir))

    assert not get_recorder().available
    runs = [_open(), _open()]

    assert runs == [NULL_RUN, NULL_RUN]
    assert get_recorder().close_interrupted() == 0
    get_recorder().prune()
    assert len(_warnings(caplog)) == 1


def test_the_null_run_does_nothing() -> None:
    _album(NULL_RUN, "album:1")
    NULL_RUN.connection("Plex", "timed out")
    NULL_RUN.count("skipped")
    NULL_RUN.close("done")

    assert not Path(settings.activity_dir).exists()


def test_the_recorder_is_shared_until_reset() -> None:
    first = get_recorder()
    assert isinstance(first, Recorder)
    assert get_recorder() is first

    reset_recorder()

    assert get_recorder() is not first
    assert not first.available


def test_a_handle_outliving_its_recorder_is_silent(caplog: pytest.LogCaptureFixture) -> None:
    """A beets import thread cannot be joined, so one can still record at shutdown."""
    run = _open()
    _restart()

    _album(run, "album:1")
    run.close("done")

    assert _warnings(caplog) == []
    assert _sql("SELECT outcome FROM run") == [(None,)]
    assert _sql("SELECT * FROM item") == []


@pytest.fixture
def bootable(tmp_path: Path, beets_dir_in_tmp: Path) -> None:
    (tmp_path / "music").mkdir()
    beets_dir_in_tmp.mkdir()
    (beets_dir_in_tmp / "config.yaml").write_text(
        f"directory: {tmp_path / 'music'}\nlibrary: library.db\nplugins: []\n", encoding="utf-8"
    )


@pytest.mark.usefixtures("bootable")
def test_boot_closes_interrupted_runs_then_prunes() -> None:
    _open("Old")
    _sql("UPDATE run SET started_at = 1")
    _open("Cut short")
    _restart()

    with TestClient(app):
        assert _sql("SELECT subject, outcome FROM run") == [("Cut short", "interrupted")]
        served = get_recorder()
        assert served.available

    # Shutdown released the file, so the next start can take it.
    assert not served.available
    assert store._CONNECTIONS == {}


@pytest.mark.usefixtures("bootable")
def test_boot_closes_interrupted_runs_before_the_size_limit_is_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The limit never drops an open run, so pruning first would keep this one."""
    monkeypatch.setattr(recorder, "MAX_ITEMS", 1)
    for subject in ("Older", "Newer"):
        _album(_open(subject), "album:1")
    _restart()

    with TestClient(app):
        assert _sql("SELECT subject, outcome FROM run") == [("Newer", "interrupted")]


@pytest.mark.usefixtures("bootable")
def test_shutdown_drops_the_recorder_before_it_closes_the_file(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A worker still running then records nothing. On a closed file it would warn."""
    runs: list[RunHandle] = []

    def close_while_a_worker_records() -> None:
        store.close_connections()
        _album(runs[0], "album:late")

    monkeypatch.setattr("app.main.close_connections", close_while_a_worker_records)
    with TestClient(app):
        runs.append(_open())

    assert [w for w in _warnings(caplog) if "activity history" in w] == []
    assert _sql("SELECT * FROM item") == []


@pytest.mark.usefixtures("bootable")
def test_an_unusable_store_does_not_refuse_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_dir = tmp_path / "activity"
    not_a_dir.write_bytes(b"")
    monkeypatch.setattr(settings, "activity_dir", str(not_a_dir))

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert not get_recorder().available

    lost = [w.split(" at ")[0] for w in _warnings(caplog) if "MUSICDROP_ACTIVITY_DIR" in w]
    assert sorted(lost) == ["the activity history", "the activity log"]
