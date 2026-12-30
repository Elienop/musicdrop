"""Marking a track instrumental by hand: POST /api/albums/{id}/lyrics/instrumental.

Every test drives the route and then asks the readers the app already has: the
album page, the library coverage, both sweeps and the browse facet.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import requests
from beets.library import Item, Library
from beets.util.lyrics import Lyrics
from beetsplug.lyrics import LyricsPlugin
from fastapi.testclient import TestClient

from app.api.albums import get_library
from app.beets.library import LibraryHandle, _require_id
from app.beets.lyrics import collect_lyrics_units, fetch_item_lyrics
from app.main import app
from tests.conftest import beets_dir_for, make_test_handle


class _RecordingBroker:
    def __init__(self) -> None:
        self.events: list[str] = []

    def publish_library_changed(self) -> None:
        self.events.append("library:changed")

    def publish_art_changed(self, scope: str | None = None) -> None:
        self.events.append("art:changed")


class _Unreachable:
    """A lyrics backend that is down, so a searched track reports
    ``fetch_failed`` and the sweep stores nothing about it."""

    def fetch(self, *_a: object) -> Lyrics | None:
        raise requests.exceptions.ConnectionError("down")


class _Plugin:
    backends = (_Unreachable(),)


@pytest.fixture(params=["plugin off", "plugin loaded"])
def flag_shape(
    request: pytest.FixtureRequest, edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both shapes the flag reads back as: ``"0"``/``"1"``, and a ``bool`` once
    the lyrics plugin has registered it. Track 1 starts with beets' stored false,
    the others with no value at all."""
    if request.param == "plugin loaded":
        # What ``Item._types`` holds when plugins load before its first read; it
        # is computed once per process, so loading the plugin here is too late.
        flag = "lyrics_instrumental"
        monkeypatch.setitem(Item._types, flag, LyricsPlugin.item_types[flag])
    seed = _items(edit_lib)[0]
    seed["lyrics_instrumental"] = 0
    seed.store()
    read_back = _items(edit_lib)[0].get("lyrics_instrumental")
    assert read_back is False if request.param == "plugin loaded" else read_back == "0"


@pytest.fixture
def handle(edit_lib: Library, tmp_path: Path) -> Iterator[LibraryHandle]:
    built = make_test_handle(edit_lib, beets_dir_for(tmp_path))
    app.dependency_overrides[get_library] = lambda: built
    app.state.beets_library = built
    yield built
    app.dependency_overrides.clear()


@pytest.fixture
def client(handle: LibraryHandle) -> TestClient:
    return TestClient(app)


def _aid(lib: Library) -> int:
    return _require_id(next(iter(lib.albums())).id)


def _items(lib: Library) -> list[Item]:
    album = next(iter(lib.albums()))
    return sorted(album.items(), key=lambda it: int(it.track))


def _ids(lib: Library) -> list[int]:
    return [_require_id(it.id) for it in _items(lib)]


def _mark(client: TestClient, aid: int, instrumental: bool, ids: list[int] | None) -> Any:
    return client.post(
        f"/api/albums/{aid}/lyrics/instrumental",
        json={"instrumental": instrumental, "track_ids": ids},
    )


def _sweep_statuses(handle: LibraryHandle, album_id: int | None, recheck: bool) -> list[str]:
    units = sorted(collect_lyrics_units(handle, album_id), key=lambda u: int(u.item.track))
    return [
        fetch_item_lyrics(
            _Plugin(), u.item, force=False, write=False, recheck_misses=recheck
        ).status
        for u in units
    ]


def _readers(client: TestClient, handle: LibraryHandle) -> dict[str, Any]:
    """What every existing reader says about the album right now."""
    aid = _aid(handle.lib)
    return {
        "page": client.get(f"/api/albums/{aid}").json()["tracks"],
        "coverage": client.get("/api/lyrics/coverage").json(),
        "facet": client.get("/api/browse/facets").json()["lyrics"],
        "sweeps": {
            (scope, recheck): _sweep_statuses(handle, scope, recheck)
            for scope in (aid, None)
            for recheck in (False, True)
        },
    }


def _rows(lib: Library) -> tuple[list[Any], set[Any]]:
    """Every stored value about the tracks, without the flag itself."""
    with lib.transaction() as tx:
        fixed = [tuple(r) for r in tx.query("SELECT * FROM items ORDER BY id")]
        flex = {
            tuple(r)
            for r in tx.query(
                "SELECT entity_id, key, value FROM item_attributes"
                " WHERE key != 'lyrics_instrumental'"
            )
        }
    return fixed, flex


@pytest.mark.usefixtures("flag_shape")
def test_a_marked_album_reads_instrumental_everywhere(
    client: TestClient, handle: LibraryHandle
) -> None:
    aid = _aid(handle.lib)
    before = _readers(client, handle)  # also fills the browse facts cache
    assert before["facet"] == [{"value": "Missing", "count": 1}]

    r = _mark(client, aid, True, None)

    assert r.status_code == 200
    body = r.json()
    assert (body["changed"], body["skipped_with_lyrics"]) == (3, 0)
    after = _readers(client, handle)
    assert body["album"]["tracks"] == after["page"]
    assert [t["instrumental"] for t in after["page"]] == [True, True, True]
    assert after["coverage"]["instrumental"] == 3
    assert after["coverage"]["checked_no_lyrics"] == 0
    assert after["facet"] == [{"value": "Complete", "count": 1}]
    assert set(map(tuple, after["sweeps"].values())) == {("skipped_instrumental",) * 3}


@pytest.mark.usefixtures("flag_shape")
def test_unmarking_puts_every_reader_back(client: TestClient, handle: LibraryHandle) -> None:
    """A recorded miss is a miss again, a never-searched track is searched again."""
    aid = _aid(handle.lib)
    miss = _items(handle.lib)[1]
    miss["lyrics_checked"] = 1
    miss.store()
    before = _readers(client, handle)
    assert before["sweeps"][(None, False)] == ["fetch_failed", "skipped_checked", "fetch_failed"]
    assert before["sweeps"][(None, True)] == ["fetch_failed"] * 3
    stored = _rows(handle.lib)

    assert _mark(client, aid, True, None).json()["changed"] == 3
    assert _rows(handle.lib) == stored  # only the flag moved
    assert _readers(client, handle) != before
    undone = _mark(client, aid, False, None)

    assert undone.status_code == 200
    assert undone.json()["changed"] == 3
    assert undone.json()["album"]["tracks"] == before["page"]
    assert _readers(client, handle) == before
    assert _rows(handle.lib) == stored


@pytest.mark.usefixtures("flag_shape")
def test_only_the_named_track_changes(client: TestClient, handle: LibraryHandle) -> None:
    aid, ids = _aid(handle.lib), _ids(handle.lib)

    marked = _mark(client, aid, True, [ids[1]]).json()
    assert marked["changed"] == 1
    assert [t["instrumental"] for t in marked["album"]["tracks"]] == [False, True, False]

    again = _mark(client, aid, True, [ids[1]]).json()
    assert again["changed"] == 0  # already marked

    _mark(client, aid, True, [ids[2]])
    undone = _mark(client, aid, False, [ids[1]]).json()
    assert undone["changed"] == 1
    assert [t["instrumental"] for t in undone["album"]["tracks"]] == [False, False, True]


@pytest.mark.parametrize("named", [True, False], ids=["named", "whole album"])
def test_a_track_with_lyrics_is_not_marked(
    client: TestClient, handle: LibraryHandle, named: bool
) -> None:
    aid, ids = _aid(handle.lib), _ids(handle.lib)
    sung = _items(handle.lib)[0]
    sung.lyrics = "la la"
    sung.store()

    r = _mark(client, aid, True, ids if named else None)

    assert r.status_code == 200
    body = r.json()
    assert body["changed"] == 2
    # Only a track the request named was refused something.
    assert body["skipped_with_lyrics"] == (1 if named else 0)
    assert [t["has_lyrics"] for t in body["album"]["tracks"]] == [True, False, False]
    # Asked of the flag, not the page: the page hides a flag behind lyrics.
    assert _sweep_statuses(handle, aid, True)[0] == "fetch_failed"
    reloaded = _items(handle.lib)[0]
    assert reloaded.lyrics == "la la"


@pytest.mark.usefixtures("flag_shape")
def test_unmark_clears_a_flag_someone_else_set(client: TestClient, handle: LibraryHandle) -> None:
    """beets' migration flags a track with nothing else, LRCLib's verdict adds
    ``lyrics_checked`` and the source, and a flag can outlive found lyrics."""
    aid = _aid(handle.lib)
    migrated, verdict, stale = _items(handle.lib)
    verdict["lyrics_checked"] = 1
    verdict["lyrics_backend"] = "lrclib"
    stale.lyrics = "la la"
    for item in (migrated, verdict, stale):
        item["lyrics_instrumental"] = 1
        item.store()

    assert _mark(client, aid, False, None).json()["changed"] == 3

    # The sung track has no sidecar, so its lyrics are fetched again.
    assert _sweep_statuses(handle, aid, False) == [
        "fetch_failed",
        "skipped_checked",
        "fetch_failed",
    ]
    assert _items(handle.lib)[1].get("lyrics_backend") == "lrclib"
    assert _items(handle.lib)[2].lyrics == "la la"


@pytest.mark.usefixtures("flag_shape")
def test_unmark_wins_over_a_flag_on_the_album_row(
    client: TestClient, handle: LibraryHandle
) -> None:
    """``beet modify -a lyrics_instrumental=1`` flags the album too, and a track
    without its own value reads the album's: unmark must leave a false behind."""
    aid = _aid(handle.lib)
    album = handle.lib.get_album(aid)
    assert album is not None
    album["lyrics_instrumental"] = 1
    album.store()

    body = _mark(client, aid, False, None).json()

    assert body["changed"] == 3
    assert [t["instrumental"] for t in body["album"]["tracks"]] == [False] * 3


def test_nothing_on_disk_moves(
    client: TestClient, handle: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tag writes on, a real-lyrics sidecar and a marker sidecar beside the track."""
    import beets

    beets.config["import"]["write"].set(True)
    aid = _aid(handle.lib)
    track = Path(os.fsdecode(_items(handle.lib)[0].path))
    track.with_suffix(".lrc").write_text("[00:01.00] a real line\n", encoding="utf-8")
    track.with_suffix(".txt").write_text("[Instrumental]\n", encoding="utf-8")

    def on_disk() -> dict[str, tuple[bytes, int]]:
        return {
            p.name: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in track.parent.iterdir()
            if p.is_file()
        }

    before = on_disk()
    assert len(before) == 5

    assert _mark(client, aid, True, None).json()["changed"] == 3
    assert on_disk() == before
    assert _mark(client, aid, False, None).json()["changed"] == 3
    assert on_disk() == before


@pytest.mark.parametrize("instrumental", [True, False])
def test_unknown_album_404(client: TestClient, instrumental: bool) -> None:
    r = _mark(client, 999999, instrumental, None)
    assert r.status_code == 404
    assert r.json() == {"detail": "album 999999 not found"}


def test_a_foreign_track_refuses_the_whole_request(
    client: TestClient, handle: LibraryHandle, tmp_path: Path
) -> None:
    """The stranger is a real track of another album, named last."""
    aid, ids = _aid(handle.lib), _ids(handle.lib)
    path = os.fsencode(tmp_path / "music" / "other.flac")
    other = handle.lib.add_album([Item(album="Other", title="x", track=1, path=path)])
    stranger = _require_id(next(iter(other.items())).id)

    r = _mark(client, aid, True, [*ids, stranger])

    assert r.status_code == 422
    assert r.json() == {"detail": f"track {stranger} is not in album"}
    assert client.get("/api/lyrics/coverage").json()["instrumental"] == 0


def test_track_ids_must_be_said(client: TestClient, handle: LibraryHandle) -> None:
    """Leaving the key out must not mean "the whole album"; naming none is none."""
    aid = _aid(handle.lib)
    url = f"/api/albums/{aid}/lyrics/instrumental"
    assert client.post(url, json={"instrumental": True}).status_code == 422
    assert client.post(url, json={"track_ids": None}).status_code == 422
    assert _mark(client, aid, True, []).json()["changed"] == 0


@pytest.mark.parametrize("job", ["import", "lyrics", "artist_art", "reorganize", "disk_sync"])
def test_409_while_a_job_holds_the_library(
    client: TestClient, handle: LibraryHandle, monkeypatch: pytest.MonkeyPatch, job: str
) -> None:
    from app.import_jobs.registry import get_registry

    if job == "import":
        monkeypatch.setattr(get_registry(), "has_active_job", lambda: True)
    else:
        module, name = {
            "lyrics": ("app.lyrics_jobs.registry", "lyrics_backfill_active"),
            "artist_art": ("app.artist_art_jobs.registry", "artist_art_backfill_active"),
            "reorganize": ("app.reorganize_jobs.registry", "reorganize_backfill_active"),
            "disk_sync": ("app.disk_sync_jobs.registry", "disk_sync_active"),
        }[job]
        monkeypatch.setattr(f"{module}.{name}", lambda: True)

    r = _mark(client, _aid(handle.lib), True, None)

    assert r.status_code == 409
    assert r.json() == {
        "detail": "A library operation is in progress; marking available when it finishes"
    }
    assert client.get("/api/lyrics/coverage").json()["instrumental"] == 0


def test_a_database_failure_answers_the_structured_500(
    client: TestClient, handle: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    aid = _aid(handle.lib)

    def _locked(*_a: object, **_k: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Item, "store", _locked)
    r = _mark(client, aid, True, None)

    assert r.status_code == 500
    assert r.json() == {
        "detail": {
            "message": "Couldn’t change the instrumental mark: database is locked",
            "recovery": "Some tracks may have changed. Check the list, then try again.",
        }
    }


def test_open_tabs_are_told(
    client: TestClient, handle: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    broker = _RecordingBroker()
    monkeypatch.setattr(app.state, "event_broker", broker, raising=False)
    assert _mark(client, _aid(handle.lib), True, None).status_code == 200
    assert broker.events == ["library:changed"]
