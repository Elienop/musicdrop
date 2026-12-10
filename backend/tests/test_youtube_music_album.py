"""An album's track list, against a fake ytmusicapi client (no network).

The album dict follows ytmusicapi 1.12.4's ``get_album`` (``mixins/browsing.py:525``):
camelCase keys, ``trackNumber`` None for a greyed-out track
(``parsers/playlists.py:298``), the album's ``duration_seconds`` the sum of its
tracks' (``helpers.py:93``).
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest

from app.youtube_music import album, search

_BROWSE_ID = "MPREb_x"


def _track(**overrides: Any) -> dict[str, Any]:
    track: dict[str, Any] = {
        "videoId": "v1",
        "title": "Track One",
        "artists": [{"name": "Artist A", "id": "UC1"}, {"name": "Guest B", "id": "UC2"}],
        "album": "Album X",
        "duration": "4:03",
        "duration_seconds": 243,
        "trackNumber": 1,
        "isExplicit": True,
        "isAvailable": True,
    }
    track.update(overrides)
    return track


def _album(**overrides: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "title": "Album X",
        "type": "Album",
        "artists": [{"name": "Artist A", "id": "UC1"}],
        "year": "2024",
        "trackCount": 2,
        "audioPlaylistId": "OLAK5uy_x",
        "duration_seconds": 500,
        "tracks": [
            _track(),
            _track(
                videoId="v2",
                title="Track Two",
                artists=[{"name": "Artist A", "id": "UC1"}],
                duration_seconds=257,
                trackNumber=2,
                isExplicit=False,
            ),
        ],
    }
    result.update(overrides)
    return result


class _FakeYTMusic:
    """The two ytmusicapi calls the album read makes; records each one."""

    def __init__(
        self,
        result: dict[str, Any] | None = None,
        *,
        browse_id: str | None = _BROWSE_ID,
        browse_error: Exception | None = None,
        album_error: Exception | None = None,
    ) -> None:
        self.result = _album() if result is None else result
        self.browse_id = browse_id
        self.browse_error = browse_error
        self.album_error = album_error
        self.calls: list[tuple[str, str]] = []

    def get_album_browse_id(self, audio_playlist_id: str) -> str | None:
        self.calls.append(("get_album_browse_id", audio_playlist_id))
        if self.browse_error is not None:
            raise self.browse_error
        return self.browse_id

    def get_album(self, browse_id: str) -> dict[str, Any]:
        self.calls.append(("get_album", browse_id))
        if self.album_error is not None:
            raise self.album_error
        return self.result


def _use(monkeypatch: pytest.MonkeyPatch, fake: _FakeYTMusic) -> _FakeYTMusic:
    monkeypatch.setattr(album, "get_client", lambda: fake)
    return fake


def test_tracks_map_to_what_the_list_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _use(monkeypatch, _FakeYTMusic())
    assert album.album_tracks("OLAK5uy_x").model_dump() == {
        "artists": ["Artist A"],
        "duration_seconds": 500,
        "tracks": [
            {
                "number": 1,
                "title": "Track One",
                "artists": ["Artist A", "Guest B"],
                "duration_seconds": 243,
                "explicit": True,
                "available": True,
            },
            {
                "number": 2,
                "title": "Track Two",
                "artists": ["Artist A"],
                "duration_seconds": 257,
                "explicit": False,
                "available": True,
            },
        ],
    }
    assert fake.calls == [("get_album_browse_id", "OLAK5uy_x"), ("get_album", _BROWSE_ID)]


def test_a_greyed_out_track_is_listed_as_not_available(monkeypatch: pytest.MonkeyPatch) -> None:
    greyed = _track(isAvailable=False, trackNumber=None)
    _use(monkeypatch, _FakeYTMusic(_album(tracks=[greyed])))
    (track,) = album.album_tracks("OLAK5uy_x").tracks
    assert track.available is False
    assert track.number is None


def test_missing_flags_read_as_available_and_not_explicit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use(monkeypatch, _FakeYTMusic(_album(tracks=[{"title": "Bare"}])))
    (track,) = album.album_tracks("OLAK5uy_x").tracks
    assert track.model_dump() == {
        "number": None,
        "title": "Bare",
        "artists": [],
        "duration_seconds": None,
        "explicit": False,
        "available": True,
    }


def test_a_track_with_no_title_is_listed_with_an_empty_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ytmusicapi gives None when it finds no title column (1.12.4
    # ``parsers/playlists.py:244``).
    _use(monkeypatch, _FakeYTMusic(_album(tracks=[_track(title=None)])))
    (track,) = album.album_tracks("OLAK5uy_x").tracks
    assert track.title == ""


def test_an_album_whose_tracks_have_no_length_has_no_total(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ytmusicapi sums the tracks' lengths and gives 0 when none has one.
    _use(monkeypatch, _FakeYTMusic(_album(duration_seconds=0)))
    assert album.album_tracks("OLAK5uy_x").duration_seconds is None


def test_a_playlist_id_with_no_album_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _use(monkeypatch, _FakeYTMusic(browse_id=None))
    with pytest.raises(album.AlbumNotFound) as excinfo:
        album.album_tracks("OLAK5uy_x")
    assert str(excinfo.value) == album.NOT_AN_ALBUM
    assert [name for name, _ in fake.calls] == ["get_album_browse_id"]


def test_an_album_that_is_not_the_one_asked_for_is_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ytmusicapi takes the first "MPRE…" id on the playlist page without
    # checking it (1.12.4 ``mixins/browsing.py:519``). For an id YouTube Music
    # does not know, a long-running client's page still names one: measured
    # 2026-12-11, two scratch servers each answered an invented id with another
    # artist's single. The album says whose it is (``parsers/albums.py:33``).
    fake = _use(monkeypatch, _FakeYTMusic(_album(audioPlaylistId="OLAK5uy_another")))
    with pytest.raises(album.AlbumNotFound) as excinfo:
        album.album_tracks("OLAK5uy_x")
    assert str(excinfo.value) == album.NOT_AN_ALBUM
    assert [name for name, _ in fake.calls] == ["get_album_browse_id", "get_album"]


def _album_without_its_playlist_id() -> dict[str, Any]:
    result = _album()
    del result["audioPlaylistId"]
    return result


@pytest.mark.parametrize(
    "result",
    [_album(audioPlaylistId=None), _album_without_its_playlist_id()],
    ids=["none", "absent"],
)
def test_an_album_that_names_no_playlist_id_is_kept(
    monkeypatch: pytest.MonkeyPatch, result: dict[str, Any]
) -> None:
    # ytmusicapi gives None when the album's header has no play button
    # (1.12.4 ``parsers/albums.py:33-35``); none of 12 albums read on
    # 2026-12-11 lacked it. With nothing to compare, the album is kept.
    _use(monkeypatch, _FakeYTMusic(result))
    assert [t.title for t in album.album_tracks("OLAK5uy_x").tracks] == ["Track One", "Track Two"]


def test_not_found_is_not_logged_as_a_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="app.youtube_music.album")
    _use(monkeypatch, _FakeYTMusic(browse_id=None))
    with pytest.raises(album.AlbumNotFound):
        album.album_tracks("OLAK5uy_x")
    assert caplog.records == []


@pytest.mark.parametrize(
    "fake",
    [
        _FakeYTMusic(browse_error=RuntimeError("Server returned HTTP 500: secret body")),
        _FakeYTMusic(album_error=KeyError("contents")),
        _FakeYTMusic({"tracks": "nope"}),
    ],
    ids=["browse-id-raises", "get-album-raises", "unreadable-album"],
)
def test_a_failure_is_one_line_and_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fake: _FakeYTMusic
) -> None:
    caplog.set_level(logging.WARNING, logger="app.youtube_music.album")
    _use(monkeypatch, fake)
    with pytest.raises(album.AlbumTracksError) as excinfo:
        album.album_tracks("OLAK5uy_x")
    assert str(excinfo.value) == album.TRACKS_FAILED
    assert type(excinfo.value) is album.AlbumTracksError
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None


def test_a_client_that_cannot_be_built_is_the_same_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> _FakeYTMusic:
        raise OSError("no locale files")

    monkeypatch.setattr(album, "get_client", broken)
    with pytest.raises(album.AlbumTracksError) as excinfo:
        album.album_tracks("OLAK5uy_x")
    assert str(excinfo.value) == album.TRACKS_FAILED


def test_the_album_read_shares_the_search_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # YTMusic.__init__ calls locale.setlocale (process-wide), so there is one
    # client for both reads. The real class is replaced: nothing is built.
    built: list[object] = []

    class _RecordingYTMusic:
        def __init__(self, requests_session: object = None) -> None:
            built.append(requests_session)

    monkeypatch.setattr(search, "YTMusic", _RecordingYTMusic)
    search._build_client.cache_clear()
    try:
        reader: object = album.get_client()
        searcher: object = search.get_client()
        assert reader is searcher
        assert len(built) == 1
    finally:
        search._build_client.cache_clear()


def test_the_album_read_gets_the_client_under_the_build_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The lock is what keeps two first uses from each running YTMusic.__init__.
    held: list[bool] = []
    lock = threading.Lock()

    def build() -> _FakeYTMusic:
        held.append(lock.locked())
        return _FakeYTMusic()

    monkeypatch.setattr(search, "_build_lock", lock)
    monkeypatch.setattr(search, "_build_client", build)
    album.get_client()
    assert held == [True]
