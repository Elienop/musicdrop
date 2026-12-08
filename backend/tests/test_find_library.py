"""Find music: each YouTube Music result carries whether the library holds it.

A real beets library on tmp (the ``client`` fixture's hermetic handle) and a
fake ytmusicapi, so nothing leaves the test.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pytest
from beets.library import Item, Library
from fastapi.testclient import TestClient

from app.api import find
from app.beets.library import LibraryHandle
from app.beets.library_presence import mark_library_presence
from app.youtube_music import search


class _FakeYTMusic:
    def __init__(self, songs: list[dict[str, Any]], albums: list[dict[str, Any]]) -> None:
        self.songs = songs
        self.albums = albums

    def search(
        self, query: str, filter: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        return self.songs if filter == "songs" else self.albums


def _song(title: str, *artists: str) -> dict[str, Any]:
    return {"videoId": f"v-{title}", "title": title, "artists": [{"name": a} for a in artists]}


def _album(title: str, *artists: str) -> dict[str, Any]:
    return {"title": title, "playlistId": f"p-{title}", "artists": [{"name": a} for a in artists]}


def _track(lib: Library, title: str, artist: str, artists: list[str] | None = None) -> None:
    lib.add(Item(title=title, artist=artist, artists=artists or [], album="A", albumartist=artist))


def _record(lib: Library, album: str, albumartist: str) -> None:
    lib.add_album([Item(title="Track", artist=albumartist, album=album, albumartist=albumartist)])


def _find(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    songs: list[dict[str, Any]] | None = None,
    albums: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    fake = _FakeYTMusic(songs or [], albums or [])
    monkeypatch.setattr(search, "get_client", lambda: fake)
    r = client.get("/api/find/youtube-music", params={"q": "royel otis"})
    assert r.status_code == 200
    body: dict[str, Any] = r.json()
    return body


def _song_states(body: dict[str, Any]) -> list[str | None]:
    return [s["library"] for s in body["songs"]]


def test_the_same_title_is_in_the_library(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _track(beets_library.lib, "Linger", "Royel Otis")
    body = _find(client, monkeypatch, songs=[_song("Linger", "Royel Otis")])
    assert body["library_checked"] is True
    assert _song_states(body) == ["in_library"]


def test_a_bracketed_version_is_another_version_both_ways(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The owner's case: YouTube's session of a song the library holds, and the
    # library's live take of a song YouTube lists plainly.
    _track(beets_library.lib, "Linger", "Royel Otis")
    _track(beets_library.lib, "Fried Rice [Live at Abbey Road]", "Royel Otis")
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Linger (SiriusXM Session)", "Royel Otis"), _song("Fried Rice", "Royel Otis")],
    )
    assert _song_states(body) == ["other_version", "other_version"]


def test_the_same_title_wins_over_another_version(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _track(beets_library.lib, "Linger", "Royel Otis")
    _track(beets_library.lib, "Linger (SiriusXM Session)", "Royel Otis")
    body = _find(client, monkeypatch, songs=[_song("Linger (SiriusXM Session)", "Royel Otis")])
    assert _song_states(body) == ["in_library"]


@pytest.mark.parametrize(
    ("artist", "artists"),
    [
        ("Royel Otis feat. Someone", None),
        ("Royel Otis ft. Someone", None),
        # A combined credit matches through beets' multi-valued ``artists``.
        ("Royel Otis & Someone", ["Royel Otis", "Someone"]),
    ],
)
def test_a_featured_credit_in_the_library_matches_the_first_artist(
    client: TestClient,
    beets_library: LibraryHandle,
    monkeypatch: pytest.MonkeyPatch,
    artist: str,
    artists: list[str] | None,
) -> None:
    _track(beets_library.lib, "Linger", artist, artists)
    body = _find(client, monkeypatch, songs=[_song("Linger", "Royel Otis", "Other Guest")])
    assert _song_states(body) == ["in_library"]


def test_every_listed_artist_together_matches_a_combined_credit(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No ``artists`` list in the library: the combined credit still matches the
    # result's artists read together.
    _track(beets_library.lib, "Linger", "Royel Otis & Someone")
    body = _find(client, monkeypatch, songs=[_song("Linger", "Royel Otis", "Someone")])
    assert _song_states(body) == ["in_library"]


def test_case_punctuation_and_a_feat_credit_in_the_title_are_ignored(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _track(beets_library.lib, "LINGER!", "royel otis")
    _track(beets_library.lib, "Sofa King", "ROYEL OTIS")
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Linger", "Royel Otis"), _song("Sofa King (feat. Someone)", "Royel-Otis")],
    )
    assert _song_states(body) == ["in_library", "in_library"]


def test_non_ascii_text_matches_itself_and_across_case(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SQLite's LIKE folds ASCII only, and casefold makes "Straße" "strasse":
    # both cases here ride on an ASCII word in the artist ("sigur"); the tests
    # below cover text whose every word is non-ASCII.
    _track(beets_library.lib, "Straße", "Sigur Rós")
    _track(beets_library.lib, "Hoppípolla", "SIGUR RÓS")
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Straße", "Sigur Rós"), _song("HOPPÍPOLLA", "Sigur Rós")],
    )
    assert _song_states(body) == ["in_library", "in_library"]


def test_a_cased_non_ascii_word_is_never_a_like_word(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # SQLite's LIKE folds ASCII letters only, so the lowercased fallback word
    # "ísjaki" cannot find the library's "Ísjaki": such a word is dropped and
    # the artist's ASCII words fetch the rows instead.
    _track(beets_library.lib, "Ísjaki", "Sigur Rós")
    _track(beets_library.lib, "Über", "Rammstein")
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Ísjaki", "Sigur Rós"), _song("Über", "Rammstein")],
    )
    assert _song_states(body) == ["in_library", "in_library"]


def test_a_word_with_no_case_at_all_still_matches_itself(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Japanese letters have no case, so LIKE compares the longest-word fallback
    # exactly; this pins that fallback, which the test above removes for
    # cased scripts.
    _track(beets_library.lib, "夜に駆ける", "ヨルシカ")
    body = _find(client, monkeypatch, songs=[_song("夜に駆ける", "ヨルシカ")])
    assert _song_states(body) == ["in_library"]


def test_a_result_with_no_like_findable_word_is_not_checked(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cyrillic has case and SQLite folds ASCII only, so neither the title nor
    # the artist offers a word LIKE can find: the result comes back unchecked
    # rather than claiming "not_in_library" from a query that fetches nothing.
    _track(beets_library.lib, "Кукушка", "Кино")
    body = _find(client, monkeypatch, songs=[_song("Кукушка", "Кино")])
    assert _song_states(body) == [None]


def test_an_album_matches_by_album_artist_and_name(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _record(beets_library.lib, "Pratts & Pain", "Royel Otis")
    body = _find(
        client,
        monkeypatch,
        albums=[
            _album("PRATTS & PAIN!", "Royel Otis"),
            _album("Pratts & Pain", "Royel Otis"),
            _album("Pratts & Pain (Deluxe Edition)", "Royel Otis"),
            _album("Pratts & Pain", "Someone Else"),
        ],
    )
    assert [a["library"] for a in body["albums"]] == [
        "in_library",
        "in_library",
        "other_version",
        "not_in_library",
    ]


def test_a_punctuation_only_album_title_keys_on_its_own_text(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both titles empty the bracket-free key, so without _full_key's raw-text
    # fallback they would key as "" and compare EQUAL: "=" would be claimed
    # in_library just because "÷" is.
    _record(beets_library.lib, "÷", "Ed Sheeran")
    body = _find(
        client,
        monkeypatch,
        albums=[_album("=", "Ed Sheeran"), _album("÷", "Ed Sheeran")],
    )
    assert [a["library"] for a in body["albums"]] == ["not_in_library", "in_library"]


def test_an_album_is_matched_by_albums_not_by_tracks(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A track titled like the album, and a single track tagged with it, do not
    # put the album in the library: the album check reads beets' albums.
    _track(beets_library.lib, "Pratts & Pain", "Royel Otis")
    beets_library.lib.add(
        Item(
            title="Sofa King", artist="Royel Otis", album="Pratts & Pain", albumartist="Royel Otis"
        )
    )
    body = _find(client, monkeypatch, albums=[_album("Pratts & Pain", "Royel Otis")])
    assert [a["library"] for a in body["albums"]] == ["not_in_library"]


def test_no_match_is_not_in_the_library(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _track(beets_library.lib, "Linger", "Royel Otis")
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Linger", "The Cranberries"), _song("Oysters in My Pocket", "Royel Otis")],
    )
    assert body["library_checked"] is True
    assert _song_states(body) == ["not_in_library", "not_in_library"]


def test_a_result_without_an_artist_is_not_checked_and_asks_nothing(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    _track(beets_library.lib, "Linger", "Royel Otis")
    asked: list[object] = []
    real_items = beets_library.lib.items

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append(args)
        return real_items(*args, **kwargs)

    monkeypatch.setattr(beets_library.lib, "items", spy)
    body = _find(client, monkeypatch, songs=[_song("Linger")])
    assert body["library_checked"] is True
    assert _song_states(body) == [None]
    # No query at all: an empty OR would read every row of the library.
    assert asked == []


def test_an_unreadable_library_still_returns_the_results(
    client: TestClient, beets_library: LibraryHandle, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = beets_library.lib
    _track(lib, "Linger", "Royel Otis")
    lib._close()
    # Damage the database file: the next connection reads "file is not a database".
    Path(os.fsdecode(lib.path)).write_bytes(b"not a sqlite database" * 100)
    body = _find(
        client,
        monkeypatch,
        songs=[_song("Linger", "Royel Otis")],
        albums=[_album("Pratts & Pain", "Royel Otis")],
    )
    assert body["library_checked"] is False
    assert _song_states(body) == [None]
    assert [a["library"] for a in body["albums"]] == [None]


def test_the_library_check_runs_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_loop: list[bool] = []

    def spy(*args: Any) -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return mark_library_presence(*args)

    monkeypatch.setattr(find, "mark_library_presence", spy)
    _find(client, monkeypatch, songs=[_song("Linger", "Royel Otis")])
    assert on_loop == [False]
