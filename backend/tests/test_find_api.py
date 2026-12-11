"""``GET /api/find/youtube-music``: the route over the search (ytmusicapi faked)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.youtube_music import album, search
from app.youtube_music.search import SEARCH_FAILED


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


class _FakeYTMusic:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.queries: list[str] = []
        self.on_loop: list[bool] = []

    def search(
        self, query: str, filter: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        self.queries.append(query)
        self.on_loop.append(_has_running_loop())
        if self.error is not None:
            raise self.error
        if filter == "songs":
            return [{"videoId": "v1", "title": "Linger", "artists": [{"name": "Royel Otis"}]}]
        return [
            {
                "title": "Linger",
                "type": "Single",
                "year": "2024",
                "browseId": "MPREb_1",
                "playlistId": "OLAK5uy_1",
            }
        ]


def _use(monkeypatch: pytest.MonkeyPatch, fake: _FakeYTMusic) -> _FakeYTMusic:
    monkeypatch.setattr(search, "get_client", lambda: fake)
    return fake


def test_search_returns_songs_and_albums(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use(monkeypatch, _FakeYTMusic())
    r = client.get("/api/find/youtube-music", params={"q": "  Royel Otis  "})
    assert r.status_code == 200
    body = r.json()
    assert [s["url"] for s in body["songs"]] == ["https://music.youtube.com/watch?v=v1"]
    assert body["albums"] == [
        {
            "title": "Linger",
            "artists": [],
            "year": 2024,
            "kind": "Single",
            "explicit": False,
            "thumbnail_url": None,
            "playlist_id": "OLAK5uy_1",
            "url": "https://music.youtube.com/playlist?list=OLAK5uy_1",
            # No artist to check by: not checked, while the check itself ran.
            "library": None,
        }
    ]
    assert body["library_checked"] is True
    # The query reaches ytmusicapi trimmed.
    assert set(fake.queries) == {"Royel Otis"}


def test_search_works_without_yubal(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic())
    assert client.get("/api/yubal/settings").json()["configured"] is False
    r = client.get("/api/find/youtube-music", params={"q": "x"})
    assert r.status_code == 200
    assert len(r.json()["songs"]) == 1


def test_search_runs_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use(monkeypatch, _FakeYTMusic())
    client.get("/api/find/youtube-music", params={"q": "x"})
    # Every ytmusicapi call ran in a thread with no running event loop.
    assert fake.on_loop == [False, False]


@pytest.mark.parametrize("q", ["", "   ", "x" * 201])
def test_the_query_is_bounded(client: TestClient, monkeypatch: pytest.MonkeyPatch, q: str) -> None:
    fake = _use(monkeypatch, _FakeYTMusic())
    r = client.get("/api/find/youtube-music", params={"q": q})
    assert r.status_code == 422
    assert fake.queries == []


def test_a_query_of_exactly_200_after_trimming_is_accepted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _FakeYTMusic())
    r = client.get("/api/find/youtube-music", params={"q": " " + "x" * 200 + " "})
    assert r.status_code == 200


def test_a_missing_query_is_422(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic())
    assert client.get("/api/find/youtube-music").status_code == 422


def test_a_search_failure_is_502_with_one_line(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use(monkeypatch, _FakeYTMusic(error=RuntimeError("Server returned HTTP 500: secret body")))
    r = client.get("/api/find/youtube-music", params={"q": "x"})
    assert r.status_code == 502
    assert r.json() == {"detail": SEARCH_FAILED}


# --- an album's tracks ------------------------------------------------------

_TRACKS_PATH = "/api/find/youtube-music/albums/{}/tracks"


class _FakeAlbumReader:
    def __init__(
        self, *, browse_id: str | None = "MPREb_1", error: Exception | None = None
    ) -> None:
        self.browse_id = browse_id
        self.error = error
        self.asked: list[str] = []
        self.on_loop: list[bool] = []

    def get_album_browse_id(self, audio_playlist_id: str) -> str | None:
        self.asked.append(audio_playlist_id)
        self.on_loop.append(_has_running_loop())
        if self.error is not None:
            raise self.error
        return self.browse_id

    def get_album(self, browse_id: str) -> dict[str, Any]:
        self.asked.append(browse_id)
        self.on_loop.append(_has_running_loop())
        return {
            "artists": [{"name": "Artist A", "id": "UC1"}],
            "duration_seconds": 186,
            "tracks": [
                {
                    "title": "Track One",
                    "artists": [{"name": "Artist A", "id": "UC1"}],
                    "duration_seconds": 186,
                    "trackNumber": 1,
                    "isExplicit": False,
                    "isAvailable": True,
                }
            ],
        }


def _use_reader(monkeypatch: pytest.MonkeyPatch, fake: _FakeAlbumReader) -> _FakeAlbumReader:
    monkeypatch.setattr(album, "get_client", lambda: fake)
    return fake


def test_album_tracks_returns_the_list(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _use_reader(monkeypatch, _FakeAlbumReader())
    r = client.get(_TRACKS_PATH.format("OLAK5uy_1"))
    assert r.status_code == 200
    assert r.json() == {
        "artists": ["Artist A"],
        "duration_seconds": 186,
        "tracks": [
            {
                "number": 1,
                "title": "Track One",
                "artists": ["Artist A"],
                "duration_seconds": 186,
                "explicit": False,
                "available": True,
            }
        ],
    }
    assert fake.asked == ["OLAK5uy_1", "MPREb_1"]


def test_album_tracks_runs_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_reader(monkeypatch, _FakeAlbumReader())
    client.get(_TRACKS_PATH.format("OLAK5uy_1"))
    # Both ytmusicapi calls ran in a thread with no running event loop.
    assert fake.on_loop == [False, False]


def test_an_unknown_album_is_404_with_one_line(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_reader(monkeypatch, _FakeAlbumReader(browse_id=None))
    r = client.get(_TRACKS_PATH.format("OLAK5uy_1"))
    assert r.status_code == 404
    assert r.json() == {"detail": album.NOT_AN_ALBUM}


def test_an_album_tracks_failure_is_502_with_one_line(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_reader(
        monkeypatch, _FakeAlbumReader(error=RuntimeError("Server returned HTTP 500: secret body"))
    )
    r = client.get(_TRACKS_PATH.format("OLAK5uy_1"))
    assert r.status_code == 502
    assert r.json() == {"detail": album.TRACKS_FAILED}


@pytest.mark.parametrize(
    "playlist_id",
    [
        "PLabc",
        "VLOLAK5uy_1",
        "OLAK5uy_",
        "OLAK5uy_" + "x" * 121,
        "OLAK5uy_a.b",
        "olak5uy_1",
        "OLAK5uy_1%0A",
    ],
    ids=[
        "ordinary-playlist",
        "prefixed",
        "prefix-only",
        "too-long",
        "dot",
        "lower-case",
        "trailing-newline",
    ],
)
def test_a_playlist_id_that_is_not_an_album_id_is_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, playlist_id: str
) -> None:
    fake = _use_reader(monkeypatch, _FakeAlbumReader())
    r = client.get(_TRACKS_PATH.format(playlist_id))
    assert r.status_code == 422
    assert fake.asked == []


def test_the_longest_album_id_is_accepted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _use_reader(monkeypatch, _FakeAlbumReader())
    longest = "OLAK5uy_" + "aZ0_-" * 24
    r = client.get(_TRACKS_PATH.format(longest))
    assert r.status_code == 200
    assert fake.asked[0] == longest


def test_album_tracks_works_without_yubal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_reader(monkeypatch, _FakeAlbumReader())
    assert client.get("/api/yubal/settings").json()["configured"] is False
    assert client.get(_TRACKS_PATH.format("OLAK5uy_1")).status_code == 200
