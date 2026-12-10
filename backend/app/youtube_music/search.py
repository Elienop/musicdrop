"""Find music's YouTube Music search, through ytmusicapi (no scraping of our own).

ytmusicapi does the request and the parsing (1.12.4 ``mixins/search.py:27``,
``parsers/search.py``); this module picks the fields a result row needs, builds
the link Add sends to yubal, and turns any failure into one line.

Synchronous on purpose: ytmusicapi uses ``requests``. The route runs
:func:`search_youtube_music` in the threadpool, never on the event loop.

``get_client`` is the test seam: tests replace it with a fake that has a
``search`` method, so no request leaves the test.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from itertools import islice
from typing import Final, Literal, Protocol, TypeVar

import requests
from pydantic import BaseModel
from ytmusicapi import YTMusic

from app.models.find import YoutubeMusicAlbum, YoutubeMusicResults, YoutubeMusicSong

logger = logging.getLogger(__name__)

SEARCH_FAILED: Final = "YouTube Music search failed. Try again in a moment."

#: Per section. ytmusicapi's ``limit`` is a floor, not a cap: measured
#: 2026-12-08, ``limit=10`` still returned 20 songs, so the cut is ours.
RESULTS_PER_SECTION: Final = 10

#: The smallest thumbnail at least this wide is the row's image (a 60 px row at
#: 2x). Songs come at 60 and 120 px, albums up to 544 px.
ROW_THUMBNAIL_PX: Final = 120

#: Per request. ytmusicapi's own default session waits 30 s
#: (``ytmusic.py`` ``_prepare_session``); a search box should give up sooner.
_REQUEST_TIMEOUT_S: Final = 10.0

_SONG_LINK: Final = "https://music.youtube.com/watch?v={}"
_PLAYLIST_LINK: Final = "https://music.youtube.com/playlist?list={}"


class YoutubeMusicSearchError(Exception):
    """The search failed; ``str(exc)`` is the one line to show."""


class Searcher(Protocol):
    def search(
        self, query: str, *, filter: Literal["songs", "albums"], limit: int
    ) -> list[dict[str, object]]: ...


# ytmusicapi's result dicts, only the keys read here. camelCase mirrors its keys.


class _Named(BaseModel):
    name: str | None = None


class _Thumbnail(BaseModel):
    url: str
    width: int | None = None


class _SongResult(BaseModel):
    videoId: str | None = None
    title: str | None = None
    artists: list[_Named] | None = None
    album: _Named | None = None
    duration_seconds: int | None = None
    isExplicit: bool | None = None
    isAvailable: bool | None = None
    thumbnails: list[_Thumbnail] | None = None


class _AlbumResult(BaseModel):
    playlistId: str | None = None
    title: str | None = None
    type: str | None = None
    artists: list[_Named] | None = None
    year: str | None = None
    isExplicit: bool | None = None
    thumbnails: list[_Thumbnail] | None = None


# One lock around building the client: ``YTMusic.__init__`` calls
# ``locale.setlocale`` (process-wide, not thread-safe), so it is built once and
# shared. What a search writes on it is small: the first one fills the cached
# ``base_headers`` (two first searches at once may each fetch the visitor id;
# the last write wins), and ``_send_request`` puts the client's nested
# ``context`` dict into each body by reference, reading it, never editing it
# (1.12.4 ``ytmusic.py:166-176,236-237``). So sharing it between threads is safe.
# The album track list's GET (``get_album_browse_id``) reads the same headers
# and writes nothing more on the client (``ytmusic.py:253-264``). It does enter
# ``warnings.catch_warnings()`` on every call (``mixins/browsing.py:514-516``),
# which swaps the process-wide warning filters and is not thread-safe: two
# reads at once can leave its DeprecationWarning "ignore" filter in place.
_build_lock = threading.Lock()


@functools.cache
def _build_client() -> YTMusic:
    session = requests.Session()
    # ytmusicapi's documented way to set a timeout (``YTMusic.__init__``
    # docstring), the same line its own ``_prepare_session`` uses for its 30 s.
    session.request = functools.partial(  # type: ignore[method-assign]  # the documented override
        session.request, timeout=_REQUEST_TIMEOUT_S
    )
    return YTMusic(requests_session=session)


def shared_client() -> YTMusic:
    """The one unauthenticated ytmusicapi client (built on first use).

    Shared by the search and the album track list (``app.youtube_music.album``).
    """
    with _build_lock:
        return _build_client()


def get_client() -> Searcher:
    """The shared client, as the search uses it."""
    return shared_client()


def _names(named: list[_Named] | None) -> list[str]:
    return [n.name for n in named or [] if n.name]


def _row_thumbnail(thumbnails: list[_Thumbnail] | None) -> str | None:
    if not thumbnails:
        return None
    by_width = sorted(thumbnails, key=lambda t: t.width or 0)
    big_enough = [t for t in by_width if (t.width or 0) >= ROW_THUMBNAIL_PX]
    return (big_enough[0] if big_enough else by_width[-1]).url


def _year(value: str | None) -> int | None:
    # ytmusicapi gives the year as text (1.12.4 ``parsers/songs.py:56-57``).
    if value and value.isascii() and value.isdigit():
        return int(value)
    return None


def _song(raw: dict[str, object]) -> YoutubeMusicSong | None:
    result = _SongResult.model_validate(raw)
    if not result.videoId:
        return None
    return YoutubeMusicSong(
        video_id=result.videoId,
        title=result.title or "",
        artists=_names(result.artists),
        album=result.album.name if result.album else None,
        duration_seconds=result.duration_seconds,
        explicit=bool(result.isExplicit),
        available=result.isAvailable is not False,
        thumbnail_url=_row_thumbnail(result.thumbnails),
        url=_SONG_LINK.format(result.videoId),
        library=None,
    )


def _album(raw: dict[str, object]) -> YoutubeMusicAlbum | None:
    result = _AlbumResult.model_validate(raw)
    # The playlist form is the one yubal's own job list records for an album.
    # Without a playlist id the album is dropped, like a song without a video
    # id: yubal v0.10.0 reads only ``v=`` and ``list=`` (a ``/browse/`` link is
    # a 422 ``playlist_parse_error`` from its ``/api/info``, measured live).
    if not result.playlistId:
        return None
    url = _PLAYLIST_LINK.format(result.playlistId)
    return YoutubeMusicAlbum(
        title=result.title or "",
        artists=_names(result.artists),
        year=_year(result.year),
        kind=result.type,
        explicit=bool(result.isExplicit),
        thumbnail_url=_row_thumbnail(result.thumbnails),
        playlist_id=result.playlistId,
        url=url,
        library=None,
    )


_Row = TypeVar("_Row")


def _first_usable(
    raws: Iterable[dict[str, object]], build: Callable[[dict[str, object]], _Row | None]
) -> list[_Row]:
    usable: Iterator[_Row] = (row for row in map(build, raws) if row is not None)
    return list(islice(usable, RESULTS_PER_SECTION))


def search_youtube_music(query: str) -> YoutubeMusicResults:
    """Songs and albums for ``query``; raises :class:`YoutubeMusicSearchError`.

    Blocking (network): call it from a worker thread.
    """
    try:
        ytmusic = get_client()
        songs = ytmusic.search(query, filter="songs", limit=RESULTS_PER_SECTION)
        albums = ytmusic.search(query, filter="albums", limit=RESULTS_PER_SECTION)
        return YoutubeMusicResults(
            songs=_first_usable(songs, _song),
            albums=_first_usable(albums, _album),
            # The route checks the library after the search (``app.api.find``).
            library_checked=False,
        )
    except Exception as exc:
        # Deliberately broad: ytmusicapi raises its own errors, requests', and
        # plain KeyError/ValueError from parsing a page YouTube Music changed.
        # Whatever it was, the owner gets one line; the log keeps the detail.
        logger.warning("YouTube Music search for %r failed", query, exc_info=True)
        raise YoutubeMusicSearchError(SEARCH_FAILED) from exc
