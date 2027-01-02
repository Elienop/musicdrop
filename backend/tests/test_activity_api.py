"""The activity history over HTTP: what the Settings -> Activity page reads.

Every row is written through the recorder, as a job writes it. SQL only makes a
row older, which no job can do.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from beets import plugins
from beets.library import Album, Item
from fastapi.testclient import TestClient

import app.api.activity as activity_api
from app.activity import masking, store
from app.activity.log_file import LOG_DIR_NAME, LOG_FILE_NAME, LogFile, log_file, open_log_file
from app.activity.log_reads import LogPage, read_log
from app.activity.recorder import (
    ItemKind,
    Recorder,
    ResultClass,
    RunHandle,
    RunKind,
    RunOutcome,
    get_recorder,
)
from app.bank import store as bank
from app.beets.library import LibraryHandle, albums_added_at
from app.config import settings
from app.main import app as real_app
from app.models.bank import BankStatus

_RUNS = "/api/activity/runs"
_SUMMARY = "/api/activity/summary"
_LOG = "/api/activity/log"

Json = dict[str, Any]  # Any: a decoded response body


@pytest.fixture(autouse=True)
def bank_dir(inbox_bank_dir: Path) -> Path:
    return inbox_bank_dir


def _open(subject: str = "A folder", kind: RunKind = "import") -> RunHandle:
    return get_recorder().open_run(kind, trigger="manual", subject=subject)


def _item(
    run: RunHandle,
    key: str,
    result: ResultClass = "ok",
    *,
    kind: ItemKind = "album",
    album_id: int | None = None,
) -> None:
    run.item(key, kind=kind, label=key, result=result, status=f"was_{result}", album_id=album_id)


def _sql(statement: str, *params: object) -> list[tuple[Any, ...]]:  # Any: a stored value
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with store._LOCK:
        return conn.execute(statement, params).fetchall()


def _ago(**span: float) -> int:
    """A moment in the past, as the store keeps one."""
    return int((datetime.now(UTC) - timedelta(**span)).timestamp() * 1_000_000)


def _get(client: TestClient, url: str, **params: object) -> Json:
    response = client.get(url, params={k: str(v) for k, v in params.items()} or None)
    assert response.status_code == 200, response.text
    body: Json = response.json()
    return body


def _subjects(page: Json) -> list[str]:
    return [run["subject"] for run in page["runs"]]


def _labels(items: list[Json]) -> list[str]:
    return [item["label"] for item in items]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


# --- the list of runs ---------------------------------------------------------


def test_runs_come_newest_first_thirty_at_a_time(client: TestClient) -> None:
    for n in range(35):
        _open(f"run {n}").close("done")

    first = _get(client, _RUNS)
    rest = _get(client, _RUNS, offset=30)

    assert _subjects(first) == [f"run {n}" for n in range(34, 4, -1)]
    assert _subjects(rest) == [f"run {n}" for n in range(4, -1, -1)]
    assert (first["total"], rest["total"]) == (35, 35)
    assert _subjects(_get(client, _RUNS, limit=2, offset=1)) == ["run 33", "run 32"]


def test_newest_is_by_when_a_run_started_not_by_its_id(client: TestClient) -> None:
    _open("first stored")
    _open("second stored")
    _sql("UPDATE run SET started_at = ? WHERE subject = 'second stored'", _ago(hours=1))

    assert _subjects(_get(client, _RUNS)) == ["first stored", "second stored"]


def test_two_runs_started_together_show_the_later_one_first(client: TestClient) -> None:
    _open("first")
    _open("second")
    _sql("UPDATE run SET started_at = ?", _ago(hours=1))

    assert _subjects(_get(client, _RUNS)) == ["second", "first"]


def test_a_run_and_its_items_have_exactly_these_fields(client: TestClient) -> None:
    run = _open("Whole library", kind="lyrics")
    run.item(
        "track:7",
        kind="track",
        label="Artist - Album - Title",
        result="failed",
        status="fetch_failed",
        detail="HTTP 503",
        item_id=7,
    )
    run.connection("LRCLib", "ConnectTimeout")
    run.connection("LRCLib", "HTTP 503")
    run.count("skipped_has_lyrics", 12)
    run.close("failed", error="It broke")
    times = {key: [at, last_at] for key, at, last_at in _sql("SELECT key, at, last_at FROM item")}
    ((started, finished),) = _sql("SELECT started_at, finished_at FROM run")

    def moment(micros: int) -> str:
        return (
            (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros))
            .isoformat()
            .replace("+00:00", "Z")
        )

    page = _get(client, _RUNS)

    assert page == {
        "total": 1,
        "runs": [
            {
                "id": 1,
                "kind": "lyrics",
                "trigger": "manual",
                "subject": "Whole library",
                "started_at": moment(started),
                "finished_at": moment(finished),
                "outcome": "failed",
                "error": "It broke",
                "counts": {"skipped_has_lyrics": 12, "fetch_failed": 1, "connection_failed": 1},
                "unlisted": 0,
                "problem_total": 2,
                "problems": [
                    {
                        "id": 1,
                        "at": moment(times["track:7"][0]),
                        "kind": "track",
                        "label": "Artist - Album - Title",
                        "result": "failed",
                        "status": "fetch_failed",
                        "detail": "HTTP 503",
                        "hits": 1,
                        "last_at": None,
                        "album_id": None,
                        "item_id": 7,
                    },
                    {
                        "id": 2,
                        "at": moment(times["conn:LRCLib"][0]),
                        "kind": "connection",
                        "label": "LRCLib",
                        "result": "failed",
                        "status": "connection_failed",
                        "detail": "HTTP 503",
                        "hits": 2,
                        "last_at": moment(times["conn:LRCLib"][1]),
                        "album_id": None,
                        "item_id": None,
                    },
                ],
            }
        ],
    }
    assert (
        _get(client, f"{_RUNS}/1/items", result="problem")["items"] == page["runs"][0]["problems"]
    )


def test_a_run_carries_its_first_fifty_problems_and_the_full_count(client: TestClient) -> None:
    other = _open("another run")
    run = _open("many problems")
    for n in range(60):
        _item(other, f"other {n}", "failed")
        _item(run, f"fine {n}")
        _item(run, f"problem {n}", "failed" if n % 2 else "attention")
    for handle in (run, other):
        handle.close("done")

    newest = _get(client, _RUNS)["runs"][0]

    assert newest["problem_total"] == 60
    assert _labels(newest["problems"]) == [f"problem {n}" for n in range(50)]
    rest = _get(client, f"{_RUNS}/{newest['id']}/items", result="problem", offset=50)
    assert rest["total"] == 60
    assert _labels(rest["items"]) == [f"problem {n}" for n in range(50, 60)]


def test_problems_come_in_the_order_they_happened(client: TestClient) -> None:
    """An album reported again keeps its row and takes the later time."""
    run = _open()
    _item(run, "settled later", "attention")
    _item(run, "in between", "failed")
    _item(run, "settled later", "failed")

    (shown,) = _get(client, _RUNS)["runs"]

    assert _labels(shown["problems"]) == ["in between", "settled later"]


def test_problems_only_hides_clean_runs(client: TestClient) -> None:
    ended: list[tuple[str, ResultClass, RunOutcome]] = [
        ("clean", "ok", "done"),
        ("needs attention", "attention", "done"),
        ("failed item", "failed", "done"),
        ("stopped clean", "ok", "stopped"),
        ("failed as a whole", "ok", "failed"),
        ("cut off by a restart", "ok", "interrupted"),
    ]
    for subject, result, outcome in ended:
        run = _open(subject)
        _item(run, "album", result)
        run.close(outcome)
    _open("still running, clean")
    connection = _open("connection", kind="connection")
    connection.connection("Plex", "ConnectTimeout")

    page = _get(client, _RUNS, problems_only="true")

    assert _subjects(page) == [
        "connection",
        "cut off by a restart",
        "failed as a whole",
        "failed item",
        "needs attention",
    ]
    assert page["total"] == 5
    assert _subjects(_get(client, _RUNS, problems_only="true", limit=1, offset=1)) == [
        "cut off by a restart"
    ]
    assert _get(client, _RUNS)["total"] == 8


def test_an_open_run_reads_running(client: TestClient) -> None:
    """With the counts of what it listed so far; its plain totals come at the end."""
    run = _open()
    _item(run, "one")
    _item(run, "two")
    _item(run, "three", "failed")
    run.count("skipped", 5)

    (shown,) = _get(client, _RUNS)["runs"]
    assert (shown["outcome"], shown["finished_at"]) == ("running", None)
    assert shown["counts"] == {"was_ok": 2, "was_failed": 1}

    run.close("done")
    (shown,) = _get(client, _RUNS)["runs"]
    assert shown["outcome"] == "done"
    assert shown["counts"] == {"was_ok": 2, "was_failed": 1, "skipped": 5}


def test_items_past_the_cap_are_only_a_number(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.activity.recorder.MAX_ITEMS_PER_RUN", 1)
    run = _open()
    for n in range(3):
        _item(run, f"album {n}")

    (shown,) = _get(client, _RUNS)["runs"]

    assert shown["unlisted"] == 2


def test_problems_only_lists_a_run_that_could_not_list_everything(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure is past the cap, so no line of the run says it is there."""
    monkeypatch.setattr("app.activity.recorder.MAX_ITEMS_PER_RUN", 2)
    for subject, albums in (("cut short", 3), ("listed whole", 2)):
        run = _open(subject)
        for n in range(albums):
            _item(run, f"album {n}", "failed" if n == 2 else "ok")
        run.close("done")

    page = _get(client, _RUNS, problems_only="true")

    assert _subjects(page) == ["cut short"]
    assert page["total"] == 1
    (shown,) = page["runs"]
    assert (shown["unlisted"], shown["problem_total"]) == (1, 0)


# --- one run's items ----------------------------------------------------------


def test_ok_items_page_by_fifty(client: TestClient) -> None:
    before, run, after = _open("the run before"), _open(), _open("the run after")
    for n in range(60):
        _item(before, f"before {n}")
        _item(after, f"after {n}")
        _item(run, f"fine {n}")
        _item(run, f"problem {n}", "failed")

    url = f"{_RUNS}/2/items"
    first = _get(client, url, result="ok")
    rest = _get(client, url, result="ok", offset=50)

    assert _labels(first["items"]) == [f"fine {n}" for n in range(50)]
    assert _labels(rest["items"]) == [f"fine {n}" for n in range(50, 60)]
    assert (first["total"], rest["total"]) == (60, 60)
    assert _labels(_get(client, url, result="ok", limit=1, offset=3)["items"]) == ["fine 3"]


@pytest.mark.parametrize("run_id", [2, 0, -1, 2**63, -(2**63) - 1])
def test_an_unknown_run_is_404(
    run_id: int, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Also an id SQLite cannot hold, which is not a failed read."""
    _item(_open(), "album")

    response = client.get(f"{_RUNS}/{run_id}/items", params={"result": "ok"})

    assert response.status_code == 404
    assert response.json() == {"detail": "Run not found"}
    assert _warnings(caplog) == []


def test_a_page_past_the_end_is_empty(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    _item(_open(), "album")

    runs = _get(client, _RUNS, offset=2**64)
    items = _get(client, f"{_RUNS}/1/items", result="ok", offset=2**64)

    assert runs == {"total": 1, "runs": []}
    assert items == {"total": 1, "items": []}
    assert _warnings(caplog) == []


@pytest.mark.parametrize(
    "query",
    [
        "/runs?limit=201",
        "/runs?limit=0",
        "/runs?offset=-1",
        "/runs/1/items",
        "/runs/1/items?result=failed",
        "/runs/1/items?result=ok&limit=201",
        "/runs/1/items?result=ok&limit=0",
        "/runs/1/items?result=ok&offset=-1",
    ],
)
def test_a_wrong_parameter_is_422(query: str, client: TestClient) -> None:
    _item(_open(), "album")

    assert client.get(f"/api/activity{query}").status_code == 422


def test_two_hundred_is_the_largest_page(client: TestClient) -> None:
    _item(_open(), "album")

    _get(client, _RUNS, limit=200)
    _get(client, f"{_RUNS}/1/items", result="ok", limit=200)


# --- the link to an album -----------------------------------------------------


def _add_album(handle: LibraryHandle, name: str) -> Album:
    return handle.lib.add_album([Item(albumartist="Artist", album=name, title="One", path=b"x")])


def _id(album: Album) -> int:
    assert album.id is not None
    return album.id


def _links(client: TestClient) -> dict[str, int | None]:
    """Each line's link, which must be the same wherever the line is shown."""
    (run,) = _get(client, _RUNS)["runs"]
    url = f"{_RUNS}/{run['id']}/items"
    problems = _get(client, url, result="problem")["items"]
    assert problems == run["problems"]
    return {
        item["label"]: item["album_id"]
        for item in [*problems, *_get(client, url, result="ok")["items"]]
    }


def test_a_line_links_to_its_album(client: TestClient, beets_library: LibraryHandle) -> None:
    run = _open()
    album_id = _id(_add_album(beets_library, "First"))
    _item(run, "imported", album_id=album_id)
    _item(run, "moved", "failed", album_id=album_id)
    _item(run, "no album", "failed")
    _item(run, "never existed", "failed", album_id=album_id + 50)

    assert _links(client) == {
        "imported": album_id,
        "moved": album_id,
        "no album": None,
        "never existed": None,
    }


def test_an_album_link_is_dropped_when_the_id_now_names_another_album(
    client: TestClient, beets_library: LibraryHandle
) -> None:
    """Import, remove, import again: SQLite gives the removed album's id to the next."""
    run = _open()
    first = _add_album(beets_library, "First")
    _item(run, "first", album_id=first.id)
    _item(run, "first, failed", "failed", album_id=first.id)
    first.remove()
    assert _links(client) == {"first": None, "first, failed": None}

    second = _add_album(beets_library, "Second")
    assert second.id == first.id  # the control: the id was reused
    _item(run, "second", album_id=second.id)

    assert _links(client) == {"first": None, "first, failed": None, "second": second.id}


def test_no_line_links_while_importadded_sets_the_added_time(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plugin dates an album by its files, so a later album reads as older."""
    from beetsplug.importadded import ImportAddedPlugin

    run = _open()
    first = _add_album(beets_library, "First")
    _item(run, "first", album_id=first.id)
    assert _links(client) == {"first": first.id}
    first.remove()
    second = _add_album(beets_library, "Second")
    second.added = time.time() - 3600
    second.store()
    assert _links(client) == {"first": second.id}  # the control: the time alone is fooled

    monkeypatch.setattr(plugins, "_instances", [*plugins._instances, ImportAddedPlugin()])

    assert _links(client) == {"first": None}


def test_the_added_times_are_of_the_albums_asked_for(beets_library: LibraryHandle) -> None:
    before = time.time()
    albums = [_add_album(beets_library, name) for name in ("One", "Two", "Three")]
    wanted = {_id(albums[0]), _id(albums[2])}

    added = albums_added_at(beets_library, wanted | {999})

    assert set(added) == wanted
    assert all(before <= moment <= time.time() for moment in added.values())

    with beets_library.lib.transaction() as tx:
        tx.mutate("UPDATE albums SET added = NULL WHERE id = ?", (albums[0].id,))
    assert set(albums_added_at(beets_library, wanted)) == {albums[2].id}


def test_a_page_asks_the_library_once_and_only_when_a_line_has_an_album(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[set[int]] = []
    locked: list[bool] = []

    def counted(handle: LibraryHandle, album_ids: set[int]) -> dict[int, float]:
        asked.append(set(album_ids))
        locked.append(store._LOCK.locked())
        return albums_added_at(handle, album_ids)

    monkeypatch.setattr(activity_api, "albums_added_at", counted)
    for subject in ("one", "two"):
        run = _open(subject)
        for n in range(3):
            _item(run, f"{subject} {n}", "failed", album_id=n + 1)

    _get(client, _RUNS)
    assert asked == [{1, 2, 3}]
    _get(client, f"{_RUNS}/1/items", result="problem")
    assert asked == [{1, 2, 3}] * 2
    _get(client, f"{_RUNS}/1/items", result="ok")
    assert len(asked) == 2
    # A library busy with an import must not hold up the job's next line.
    assert locked == [False, False]


def test_a_library_that_cannot_be_read_costs_only_the_links(
    client: TestClient,
    beets_library: LibraryHandle,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _item(_open(), "first", "failed", album_id=_add_album(beets_library, "First").id)

    def broken(*_args: object) -> dict[int, float]:
        raise OSError("disk gone")

    monkeypatch.setattr(activity_api, "albums_added_at", broken)
    (run,) = _get(client, _RUNS)["runs"]

    assert _labels(run["problems"]) == ["first"]
    assert run["problems"][0]["album_id"] is None
    (warning,) = _warnings(caplog)
    assert "album links" in warning
    assert "disk gone" in warning
    # An open page asks every few seconds, so no traceback each time.
    assert [r.exc_info for r in caplog.records if "album links" in r.getMessage()] == [None]


# --- the three figures --------------------------------------------------------


def test_summary_counts_the_last_24_hours(client: TestClient, bank_dir: Path) -> None:
    run = _open("items")
    for key in ("recent failure", "recent failure 2", "edge failure", "old failure"):
        _item(run, key, "failed")
    run.item("account:1", kind="account", label="A", result="failed", status="account_failed")
    _item(run, "sent to review", "attention")
    _item(run, "fine")
    _sql("UPDATE item SET at = ? WHERE key = 'edge failure'", _ago(hours=23, minutes=59))
    _sql("UPDATE item SET at = ? WHERE key = 'old failure'", _ago(hours=24, minutes=1))
    for service in ("Plex", "LRCLib"):
        run.connection(service, "ConnectTimeout")
        run.connection(service, "ConnectTimeout")
    run.connection("Genius", "ConnectTimeout")
    # Plex first failed last week and again just now; Genius not since last week.
    _sql("UPDATE item SET at = ? WHERE key = 'conn:Plex'", _ago(days=7))
    _sql("UPDATE item SET at = ?1, last_at = ?1 WHERE key = 'conn:Genius'", _ago(days=7))
    statuses: list[BankStatus] = ["needs_review", "failed", "stale", "ignored"]
    for n, status in enumerate(statuses):
        row = bank.create_item(
            bank_dir, folder=f"/m/{n}", source="sweep", reason="no_match", fingerprint="f" * 64
        )
        bank.set_status(bank_dir, row.id, status)

    assert _get(client, _SUMMARY) == {
        "available": True,
        "failed_24h": 4,
        "connection_problems_24h": 2,
        "waiting_for_review": 3,
    }


def _failed(client: TestClient) -> int:
    failed: int = _get(client, _SUMMARY)["failed_24h"]
    return failed


def test_a_run_that_crashed_without_a_failed_line_counts_as_one_failure(
    client: TestClient,
) -> None:
    _item(_open("another run"), "its failure", "failed")
    run = _open("crashed")
    _item(run, "fine")
    _item(run, "sent to review", "attention")
    assert _failed(client) == 1

    run.close("failed", error="It broke")

    assert _failed(client) == 2


def test_a_failed_run_with_failed_lines_counts_only_its_lines(client: TestClient) -> None:
    run = _open("crashed after two failures")
    _item(run, "one", "failed")
    _item(run, "two", "failed")
    run.close("failed", error="It broke")
    assert _failed(client) == 2

    # Also once those lines are older than a day.
    _sql("UPDATE item SET at = ?", _ago(hours=25))
    assert _failed(client) == 0


def test_a_failed_runs_connection_line_is_no_failed_line_of_its_own(client: TestClient) -> None:
    """A Plex sync that could not reach Plex: the job failed, and the service did not answer."""
    run = _open("A playlist", kind="plex_sync")
    run.connection("Plex", "ConnectTimeout")
    run.close("failed", error="Plex sync failed.")

    summary = _get(client, _SUMMARY)

    assert (summary["failed_24h"], summary["connection_problems_24h"]) == (1, 1)


def test_a_by_hand_action_is_a_connection_problem_and_no_failed_job(client: TestClient) -> None:
    get_recorder().note_connection("slskd", "Soulseek search", "ConnectError")

    summary = _get(client, _SUMMARY)

    assert (summary["failed_24h"], summary["connection_problems_24h"]) == (0, 1)


def test_a_failed_run_counts_by_when_it_ended(client: TestClient) -> None:
    for subject in ("long", "old"):
        _open(subject).close("failed")
    _sql("UPDATE run SET started_at = ?", _ago(days=3))
    _sql("UPDATE run SET finished_at = ? WHERE subject = 'long'", _ago(hours=23, minutes=59))
    _sql("UPDATE run SET finished_at = ? WHERE subject = 'old'", _ago(hours=24, minutes=1))

    assert _failed(client) == 1


@pytest.mark.parametrize("outcome", ["done", "stopped", "interrupted"])
def test_only_a_run_that_failed_counts_as_a_failure(
    outcome: RunOutcome, client: TestClient
) -> None:
    _open().close(outcome)
    _open("still running")

    assert _failed(client) == 0


def test_an_empty_history_is_available(client: TestClient) -> None:
    assert _get(client, _SUMMARY) == {
        "available": True,
        "failed_24h": 0,
        "connection_problems_24h": 0,
        "waiting_for_review": 0,
    }
    assert _get(client, _RUNS) == {"total": 0, "runs": []}


# --- what a newer version stored -----------------------------------------------


def test_words_this_version_does_not_know_are_read_as_they_are(client: TestClient) -> None:
    """After going back to an older version, the newer one's rows stay for up to 90 days."""
    new: Any = "from_a_newer_version"  # Any: not one of this version's words, on purpose
    run = get_recorder().open_run(new, trigger=new, subject="A new job")
    run.item("one", kind=new, label="Known result", result="failed", status=new)
    run.item("two", kind=new, label="New result", result=new, status=new)
    run.close(new)

    (shown,) = _get(client, _RUNS)["runs"]
    assert (shown["kind"], shown["trigger"], shown["outcome"]) == (new, new, new)
    assert [(item["kind"], item["result"]) for item in shown["problems"]] == [(new, "failed")]
    # Not one of the two problem words, so it is listed with the rest.
    (other,) = _get(client, f"{_RUNS}/1/items", result="ok")["items"]
    assert (other["kind"], other["result"]) == (new, new)
    assert _get(client, _SUMMARY)["failed_24h"] == 1


# --- when the history cannot be read ------------------------------------------


def _assert_unavailable(client: TestClient) -> None:
    """With the review count, which is not the history's."""
    assert _get(client, _SUMMARY) == {
        "available": False,
        "failed_24h": 0,
        "connection_problems_24h": 0,
        "waiting_for_review": 1,
    }
    assert _get(client, _RUNS) == {"total": 0, "runs": []}
    assert _get(client, f"{_RUNS}/1/items", result="ok") == {"total": 0, "items": []}


@pytest.fixture
def one_to_review(bank_dir: Path) -> None:
    bank.create_item(
        bank_dir, folder="/m/1", source="sweep", reason="no_match", fingerprint="f" * 64
    )


@pytest.mark.usefixtures("one_to_review")
def test_an_unavailable_store_answers_200_unavailable(
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    not_a_dir = tmp_path / "not-a-folder"
    not_a_dir.write_bytes(b"")
    monkeypatch.setattr(settings, "activity_dir", str(not_a_dir))

    _assert_unavailable(client)

    (warning,) = _warnings(caplog)
    assert "MUSICDROP_ACTIVITY_DIR" in warning


@pytest.mark.usefixtures("one_to_review")
def test_a_history_ended_by_a_failed_write_is_unavailable(client: TestClient) -> None:
    run = _open()
    store.close_connections()
    _item(run, "album")
    assert not get_recorder().available

    _assert_unavailable(client)


@pytest.fixture
def unreadable() -> Iterator[RunHandle]:
    """A run whose ``item`` table every read fails on, while writes to it still work."""
    run = _open()
    _item(run, "before")
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None

    def refuse(action: int, table: str | None, column: str | None, *_: object) -> int:
        reads_label = action == sqlite3.SQLITE_READ and (table, column) == ("item", "result")
        return sqlite3.SQLITE_DENY if reads_label else sqlite3.SQLITE_OK

    with store._LOCK:
        conn.set_authorizer(refuse)
    yield run
    with store._LOCK:
        conn.set_authorizer(None)


@pytest.mark.usefixtures("one_to_review")
def test_a_failed_read_answers_empty_and_the_history_carries_on(
    unreadable: RunHandle, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    _assert_unavailable(client)
    _assert_unavailable(client)

    (warning,) = _warnings(caplog)
    assert "could not be read" in warning
    assert repr(settings.activity_dir) in warning
    # Only the read failed: a job still records.
    assert get_recorder().available
    _item(unreadable, "after")
    assert get_recorder().available
    assert _sql("SELECT key FROM item ORDER BY id") == [("before",), ("after",)]


def test_a_bug_in_a_read_answers_empty(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Totals that are not JSON: not a database error, and not the job's either."""
    _open().close("done")
    _sql("UPDATE run SET counts_json = '{'")

    assert _get(client, _RUNS) == {"total": 0, "runs": []}
    (warning,) = _warnings(caplog)
    assert "could not be read" in warning
    assert get_recorder().available


@pytest.mark.parametrize("url", [_SUMMARY, _RUNS, f"{_RUNS}/1/items?result=ok"])
def test_every_read_holds_the_stores_lock(url: str, client: TestClient) -> None:
    """Jobs write on the same connection, from their own threads."""
    _item(_open(), "album")
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    held: list[bool] = []

    with store._LOCK:
        conn.set_trace_callback(lambda _statement: held.append(store._LOCK.locked()))
    _get(client, url)
    with store._LOCK:
        conn.set_trace_callback(None)

    assert set(held) == {True}


# --- the log --------------------------------------------------------------------


@pytest.fixture
def log(caplog: pytest.LogCaptureFixture) -> LogFile:
    """An open log that also gets ``app``'s INFO lines, as under uvicorn."""
    caplog.set_level(logging.INFO, "app")
    open_log_file(Path(settings.activity_dir))
    handler = log_file()
    assert handler is not None
    return handler


def _log_texts(page: Json) -> list[str]:
    return [line["text"] for line in page["lines"]]


@pytest.mark.usefixtures("log")
def test_a_log_page_has_exactly_these_fields(client: TestClient) -> None:
    before = datetime.now(UTC)
    logging.getLogger("app.x").error("it failed\nwith two lines")
    after = datetime.now(UTC)

    page = _get(client, _LOG)

    (line,) = page["lines"]
    line_id, at = line["id"], datetime.fromisoformat(line["at"])
    assert page == {
        "available": True,
        "write_failed": False,
        "lines": [
            {
                "id": line_id,
                "at": line["at"],
                "level": "ERROR",
                "logger": "app.x",
                "text": "it failed\nwith two lines",
            }
        ],
        "older": None,
    }
    assert before <= at <= after
    # The id has three digits more than a time on the wire can hold.
    assert at == datetime.fromisoformat(f"{line_id[:-4]}Z")


@pytest.mark.usefixtures("log")
def test_the_log_pages_and_filters(client: TestClient) -> None:
    for n in range(120):
        logging.getLogger("app.x").log(logging.INFO if n % 2 else logging.WARNING, "line %d", n)

    first = _get(client, _LOG)
    second = _get(client, _LOG, before=first["older"])
    last = _get(client, _LOG, before=second["older"])
    assert _log_texts(first) == [f"line {n}" for n in range(119, 69, -1)]
    assert _log_texts(second) == [f"line {n}" for n in range(69, 19, -1)]
    assert _log_texts(last) == [f"line {n}" for n in range(19, -1, -1)]
    assert last["older"] is None

    problems = _get(client, _LOG, problems_only="true", limit=2)
    assert _log_texts(problems) == ["line 118", "line 116"]
    more = _get(client, _LOG, problems_only="true", limit=2, before=problems["older"])
    assert _log_texts(more) == ["line 114", "line 112"]
    assert len(_get(client, _LOG, limit=200)["lines"]) == 120


@pytest.mark.parametrize(
    "query",
    [
        "limit=201",
        "limit=0",
        "before=",
        "before=junk",
        "before=2027-01-02T03:04:05Z",
        "before=2027-01-02T03:04:05.000000001Zjunk",
        "before=junk2027-01-02T03:04:05.000000001Z",
    ],
)
@pytest.mark.usefixtures("log")
def test_a_wrong_log_parameter_is_422(query: str, client: TestClient) -> None:
    assert client.get(f"{_LOG}?{query}").status_code == 422


_NO_LOG: Json = {"available": False, "write_failed": False, "lines": [], "older": None}


def test_no_open_log_answers_200_unavailable(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    assert _get(client, _LOG) == _NO_LOG
    assert _warnings(caplog) == []


def test_a_log_that_cannot_be_read_answers_200_unavailable(
    client: TestClient, log: LogFile, caplog: pytest.LogCaptureFixture
) -> None:
    logging.getLogger("app.x").info("a line")
    (Path(settings.activity_dir) / LOG_DIR_NAME / f"{LOG_FILE_NAME}.1").mkdir()

    assert _get(client, _LOG) == _NO_LOG

    log.write_failed = True
    assert _get(client, _LOG) == {**_NO_LOG, "write_failed": True}
    warnings = _warnings(caplog)
    assert len(warnings) == 2
    assert "log could not be read" in warnings[0]
    assert "IsADirectoryError" in warnings[0]


def test_a_line_with_a_time_no_clock_gave_answers_200_unavailable(
    client: TestClient, log: LogFile, caplog: pytest.LogCaptureFixture
) -> None:
    """Only a file changed by hand holds one."""
    logging.getLogger("app.x").info("a line")
    live = Path(settings.activity_dir) / LOG_DIR_NAME / LOG_FILE_NAME
    with live.open("a", encoding="utf-8") as by_hand:
        by_hand.write("2027-13-01T00:00:00.000000000Z INFO app.x: month thirteen\n")

    assert _get(client, _LOG) == _NO_LOG

    warnings = _warnings(caplog)
    assert len(warnings) == 1
    assert "log could not be read" in warnings[0]


def test_a_failed_write_shows_on_the_page(
    client: TestClient, log: LogFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    logging.getLogger("app.x").warning("kept")
    with monkeypatch.context() as broken:
        # A name that cannot be encoded fails as any write does.
        broken.setattr(log, "format", lambda _record: "\ud800")
        logging.getLogger("app.x").warning("lost")

    page = _get(client, _LOG)

    assert (page["available"], page["write_failed"]) == (True, True)
    assert _log_texts(page) == ["kept"]


@pytest.mark.usefixtures("log")
def test_the_log_is_read_outside_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It waits for a lock that every line being logged takes, and reads up to 10 MB."""
    on_the_loop: list[bool] = []

    def spied(handler: LogFile, **asked: Any) -> LogPage:  # Any: passed on as it came
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_the_loop.append(False)
        else:
            on_the_loop.append(True)
        return read_log(handler, **asked)

    monkeypatch.setattr(activity_api, "read_log", spied)
    _get(client, _LOG)

    assert on_the_loop == [False]


# --- who may read it, and what it never says ----------------------------------


@pytest.mark.parametrize("url", [_SUMMARY, _RUNS, f"{_RUNS}/1/items?result=ok", _LOG])
def test_the_routes_need_a_session(url: str, client: TestClient) -> None:
    _item(_open(), "album")
    assert client.get(url).status_code == 200

    anonymous = TestClient(real_app)
    anonymous.cookies.clear()
    response = anonymous.get(url)

    assert response.status_code == 401
    assert response.json() == {"detail": "authentication required"}


def test_a_stored_plex_token_comes_back_masked(client: TestClient) -> None:
    token = "fake-plex-token-0001"
    masking.note(token)
    quoted = f"no answer from http://plex.invalid/library?X-Plex-Token={token}"
    run = _open("A playlist", kind="plex_sync")
    run.connection("Plex", quoted)
    run.item(
        "account:1", kind="account", label="A", result="failed", status="account_failed",
        detail=quoted,
    )  # fmt: skip
    run.close("failed", error=quoted)

    runs = client.get(_RUNS)
    items = client.get(f"{_RUNS}/1/items", params={"result": "problem"})

    masked = quoted.replace(token, masking.MASK)
    (shown,) = runs.json()["runs"]
    assert shown["error"] == masked
    assert [item["detail"] for item in items.json()["items"]] == [masked, masked]
    assert token not in runs.text + items.text


def test_the_recorder_reads_are_guarded() -> None:
    """They are public methods, so a wrong argument must not raise either."""
    bad: Any = object()  # Any: a wrong type is the point
    _open()
    recorder = get_recorder()

    assert recorder.read_runs(offset=bad, limit=1).total == 0
    empty = recorder.read_items(1, problems=True, offset=bad, limit=1)
    assert empty is not None
    assert empty.items == ()
    assert recorder.read_figures(since=bad) is None
    assert {"read_runs", "read_items", "read_figures"} <= set(vars(Recorder))
