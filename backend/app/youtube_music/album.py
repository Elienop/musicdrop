"""One album's track list from YouTube Music, through ytmusicapi.

The key is the album's playlist id (``OLAK5uy_…``): the id in the link Add sends
to yubal, and the one yubal records for the download. ytmusicapi turns it into
the album's browse id (1.12.4 ``mixins/browsing.py:504``), then reads the album
(``mixins/browsing.py:525``): two requests per read, nothing kept; three when
this is the shared client's first use (no search has run yet), which also
fetches the visitor id (``ytmusic.py:173-174``).

Synchronous, like the search: the route runs :func:`album_tracks` in the
threadpool. ``get_client`` is the test seam: tests replace it with a fake that
has the two methods, so no request leaves the test.
"""

from __future__ import annotations

import logging
from typing import Final, Protocol

from pydantic import BaseModel

from app.models.find import YoutubeMusicAlbumTrack, YoutubeMusicAlbumTracks
from app.youtube_music import search

logger = logging.getLogger(__name__)

TRACKS_FAILED: Final = "Couldn’t load the tracks."
NOT_AN_ALBUM: Final = "Couldn’t find this album on YouTube Music."


class AlbumTracksError(Exception):
    """The read failed; ``str(exc)`` is the one line to show."""


class AlbumNotFound(AlbumTracksError):
    """YouTube Music gave no album for the playlist id."""


class AlbumReader(Protocol):
    def get_album_browse_id(self, audio_playlist_id: str, /) -> str | None: ...

    def get_album(self, browse_id: str, /) -> dict[str, object]: ...


# ytmusicapi's album dict, only the keys read here. camelCase mirrors its keys.


class _Named(BaseModel):
    name: str | None = None


class _Track(BaseModel):
    title: str | None = None
    # Already the album's when the track names none (1.12.4 ``mixins/browsing.py:623``).
    artists: list[_Named] | None = None
    duration_seconds: int | None = None
    # None for a track YouTube Music greys out (1.12.4 ``parsers/playlists.py:298``).
    trackNumber: int | None = None
    isExplicit: bool | None = None
    isAvailable: bool | None = None


class _Album(BaseModel):
    # The album's own playlist id; None when its header has no play button
    # (1.12.4 ``parsers/albums.py:33-35``).
    audioPlaylistId: str | None = None
    artists: list[_Named] | None = None
    # The sum of the tracks' own, 0 when none has one (1.12.4 ``helpers.py:93-103``).
    duration_seconds: int | None = None
    tracks: list[_Track] = []


def get_client() -> AlbumReader:
    """The shared ytmusicapi client, the one the search uses."""
    return search.shared_client()


def _names(named: list[_Named] | None) -> list[str]:
    return [n.name for n in named or [] if n.name]


def _track(track: _Track) -> YoutubeMusicAlbumTrack:
    return YoutubeMusicAlbumTrack(
        number=track.trackNumber,
        title=track.title or "",
        artists=_names(track.artists),
        duration_seconds=track.duration_seconds,
        explicit=bool(track.isExplicit),
        available=track.isAvailable is not False,
    )


def _read(playlist_id: str) -> _Album | None:
    ytmusic = get_client()
    # None when the playlist page names no album (1.12.4 ``mixins/browsing.py:519-523``).
    browse_id = ytmusic.get_album_browse_id(playlist_id)
    if browse_id is None:
        return None
    album = _Album.model_validate(ytmusic.get_album(browse_id))
    # That browse id is the first "MPRE…" string on the page, unchecked (same
    # lines). For an id YouTube Music does not know, a long-running client's
    # page still names one: measured 2026-12-11, two scratch servers each
    # answered an invented id with another artist's single, where a fresh
    # process got None. The album says whose it is, and on 12 real albums that
    # was the id asked for. One that says another's is not the album asked
    # for; one that says nothing cannot be checked and is kept.
    if album.audioPlaylistId is not None and album.audioPlaylistId != playlist_id:
        return None
    return album


def album_tracks(playlist_id: str) -> YoutubeMusicAlbumTracks:
    """The album's tracks, in album order; raises :class:`AlbumTracksError`.

    Blocking (network): call it from a worker thread.
    """
    try:
        album = _read(playlist_id)
    except Exception as exc:
        # Deliberately broad, like the search: ytmusicapi raises its own
        # errors, requests', and plain KeyError/ValueError from a page it
        # could not parse. One line for the owner; the log keeps the detail.
        logger.warning("YouTube Music album tracks for %r failed", playlist_id, exc_info=True)
        raise AlbumTracksError(TRACKS_FAILED) from exc
    if album is None:
        raise AlbumNotFound(NOT_AN_ALBUM)
    return YoutubeMusicAlbumTracks(
        artists=_names(album.artists),
        duration_seconds=album.duration_seconds or None,
        tracks=[_track(track) for track in album.tracks],
    )
