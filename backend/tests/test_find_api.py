"""``GET /api/find/youtube-music``: the route over the search (ytmusicapi faked)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.youtube_music import search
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
