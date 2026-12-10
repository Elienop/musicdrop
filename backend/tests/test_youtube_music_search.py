"""The YouTube Music search, against a fake ytmusicapi client (no network).

Result dicts follow ytmusicapi 1.12.4's parser (``parsers/search.py``) and the
values measured on 2026-12-08 (spec ``2026-12-08-find-music-yubal.md``).
"""

from __future__ import annotations

from typing import Any

import pytest

from app.youtube_music import search
from app.youtube_music.search import SEARCH_FAILED, YoutubeMusicSearchError


def _thumbs(*sizes: int) -> list[dict[str, Any]]:
    return [{"url": f"https://lh3.example/{s}", "width": s, "height": s} for s in sizes]


def _song(**overrides: Any) -> dict[str, Any]:
    song: dict[str, Any] = {
        "category": "Songs",
        "resultType": "song",
        "videoId": "aBc123",
        "title": "Linger",
        "artists": [{"name": "Royel Otis", "id": "UC1"}, {"name": "Guest", "id": "UC2"}],
        "album": {"name": "Linger (Sirius XM Session)", "id": "MPREb_1"},
        "duration": "3:06",
        "duration_seconds": 186,
        "isExplicit": False,
        "isAvailable": True,
        "videoType": "MUSIC_VIDEO_TYPE_ATV",
        "year": None,
        "thumbnails": _thumbs(60, 120),
    }
    song.update(overrides)
    return song


def _album(**overrides: Any) -> dict[str, Any]:
    album: dict[str, Any] = {
        "category": "Albums",
        "resultType": "album",
        "title": "Pratts & Pain",
        "type": "Album",
        "artists": [{"name": "Royel Otis", "id": "UC1"}],
        "year": "2024",
        "browseId": "MPREb_2",
        "playlistId": "OLAK5uy_x",
        "isExplicit": True,
        "duration": None,
        "thumbnails": _thumbs(60, 120, 226, 544),
    }
    album.update(overrides)
    return album


class _FakeYTMusic:
    def __init__(
        self,
        songs: list[dict[str, Any]] | None = None,
        albums: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.songs = songs or []
        self.albums = albums or []
        self.error = error
        self.calls: list[tuple[str, str | None]] = []

    def search(
        self, query: str, filter: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        self.calls.append((query, filter))
        if self.error is not None:
            raise self.error
        return self.songs if filter == "songs" else self.albums


def _use(monkeypatch: pytest.MonkeyPatch, fake: _FakeYTMusic) -> _FakeYTMusic:
    monkeypatch.setattr(search, "get_client", lambda: fake)
    return fake


def test_a_song_maps_to_the_row_the_page_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(songs=[_song()]))
    (song,) = search.search_youtube_music("Royel Otis Linger").songs
    assert song.model_dump() == {
        "video_id": "aBc123",
        "title": "Linger",
        "artists": ["Royel Otis", "Guest"],
        "album": "Linger (Sirius XM Session)",
        "duration_seconds": 186,
        "explicit": False,
        "available": True,
        "thumbnail_url": "https://lh3.example/120",
        "url": "https://music.youtube.com/watch?v=aBc123",
        # Not checked yet: the route asks the library after the search.
        "library": None,
    }


def test_an_album_maps_to_the_row_the_page_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(albums=[_album()]))
    (album,) = search.search_youtube_music("Royel Otis").albums
    assert album.model_dump() == {
        "title": "Pratts & Pain",
        "artists": ["Royel Otis"],
        "year": 2024,
        "kind": "Album",
        "explicit": True,
        "thumbnail_url": "https://lh3.example/120",
        "playlist_id": "OLAK5uy_x",
        "url": "https://music.youtube.com/playlist?list=OLAK5uy_x",
        "library": None,
    }


def test_the_query_and_filters_reach_ytmusicapi(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _use(monkeypatch, _FakeYTMusic())
    search.search_youtube_music("Royel Otis")
    assert sorted(fake.calls) == [("Royel Otis", "albums"), ("Royel Otis", "songs")]


def test_each_section_is_trimmed_to_ten(monkeypatch: pytest.MonkeyPatch) -> None:
    # Measured: limit=10 still returns 20 songs; the cap is ours.
    songs = [_song(videoId=f"v{i}") for i in range(20)]
    albums = [_album(playlistId=f"OLAK{i}") for i in range(11)]
    _use(monkeypatch, _FakeYTMusic(songs=songs, albums=albums))
    results = search.search_youtube_music("q")
    assert [s.video_id for s in results.songs] == [f"v{i}" for i in range(10)]
    assert len(results.albums) == 10


def test_trimming_counts_only_usable_results(monkeypatch: pytest.MonkeyPatch) -> None:
    songs = [_song(videoId=None), *[_song(videoId=f"v{i}") for i in range(12)]]
    _use(monkeypatch, _FakeYTMusic(songs=songs))
    assert len(search.search_youtube_music("q").songs) == 10


def test_the_album_year_string_becomes_an_int(monkeypatch: pytest.MonkeyPatch) -> None:
    albums = [_album(year="2024"), _album(year=None), _album(year="Single"), _album(year="²")]
    _use(monkeypatch, _FakeYTMusic(albums=albums))
    assert [a.year for a in search.search_youtube_music("q").albums] == [2024, None, None, None]


def test_an_unavailable_song_is_kept_and_marked(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(songs=[_song(isAvailable=False)]))
    (song,) = search.search_youtube_music("q").songs
    assert song.available is False


def test_a_song_with_no_album_is_null(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(songs=[_song(album=None)]))
    assert search.search_youtube_music("q").songs[0].album is None


def test_a_song_without_a_video_id_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(songs=[_song(videoId=None), _song(videoId="")]))
    assert search.search_youtube_music("q").songs == []


def test_an_album_without_a_playlist_id_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Its browseId alone gives no link yubal can download: yubal v0.10.0 reads
    # only ``v=`` and ``list=``, and answers a /browse/ link with a 422.
    albums = [_album(playlistId=None), _album(playlistId="")]
    _use(monkeypatch, _FakeYTMusic(albums=albums))
    assert search.search_youtube_music("q").albums == []


def test_a_single_keeps_youtube_musics_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(albums=[_album(type="Single"), _album(type="EP")]))
    assert [a.kind for a in search.search_youtube_music("q").albums] == ["Single", "EP"]


def test_the_row_thumbnail_is_the_smallest_at_least_row_sized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    albums = [
        _album(thumbnails=_thumbs(544, 226, 120, 60)),  # order is not trusted
        _album(thumbnails=_thumbs(60)),  # nothing big enough: the largest there is
        _album(thumbnails=[]),
        _album(thumbnails=None),
    ]
    _use(monkeypatch, _FakeYTMusic(albums=albums))
    assert [a.thumbnail_url for a in search.search_youtube_music("q").albums] == [
        "https://lh3.example/120",
        "https://lh3.example/60",
        None,
        None,
    ]


def test_a_search_failure_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(error=KeyError("contents")))
    with pytest.raises(YoutubeMusicSearchError) as exc:
        search.search_youtube_music("q")
    assert str(exc.value) == SEARCH_FAILED
    assert "contents" not in str(exc.value)


def test_an_unparseable_result_is_the_same_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _FakeYTMusic(songs=[_song(artists="not a list")]))
    with pytest.raises(YoutubeMusicSearchError) as exc:
        search.search_youtube_music("q")
    assert str(exc.value) == SEARCH_FAILED


def test_a_client_that_cannot_be_built_is_the_same_one_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken() -> _FakeYTMusic:
        raise OSError("no locale files")

    monkeypatch.setattr(search, "get_client", broken)
    with pytest.raises(YoutubeMusicSearchError):
        search.search_youtube_music("q")


def test_the_client_is_built_once_with_a_request_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # YTMusic.__init__ calls locale.setlocale (process-wide), so the real class
    # is replaced: this checks how it is built, not ytmusicapi itself.
    built: list[Any] = []

    class _RecordingYTMusic:
        def __init__(self, requests_session: Any = None) -> None:
            built.append(requests_session)

    monkeypatch.setattr(search, "YTMusic", _RecordingYTMusic)
    search._build_client.cache_clear()
    try:
        first = search.get_client()
        assert search.get_client() is first
        (session,) = built
        assert session.request.keywords == {"timeout": search._REQUEST_TIMEOUT_S}
    finally:
        search._build_client.cache_clear()
