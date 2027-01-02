"""Find music: the YouTube Music search contract."""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, StringConstraints

#: The longest search query accepted, after trimming; both sources share it.
MAX_QUERY_LENGTH: Final = 200

#: Whether the library already holds a result, by artist + title for a song and
#: album artist + album name for an album, case and punctuation ignored.
#: ``other_version`` matches only once bracketed text is dropped (a live,
#: session, remaster or deluxe of something already there).
LibraryPresence = Literal["in_library", "other_version", "not_in_library"]


class YoutubeMusicSearchRequest(BaseModel):
    """POST /find/youtube-music body: what to search for, 1 to 200 characters once trimmed.

    A POST, not a GET, so the cross-origin write guard covers it: a search that
    fails is written to the activity history.
    """

    q: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_LENGTH)
    ]


class YoutubeMusicSong(BaseModel):
    """One song result.

    ``url`` is the link Add sends to yubal. ``available`` is false for a song
    YouTube Music greys out; such a song cannot be downloaded, so it is shown
    without Add. ``album`` is the album or single the song comes from, when
    YouTube Music names one. ``thumbnail_url`` is a list-row sized image.
    ``library`` is null when the song was not checked against the library: the
    whole check did not run, or the song cannot be looked up, as when it has no
    artist.
    """

    video_id: str
    title: str
    artists: list[str]
    album: str | None
    duration_seconds: int | None
    explicit: bool
    available: bool
    thumbnail_url: str | None
    url: str
    library: LibraryPresence | None


class YoutubeMusicAlbum(BaseModel):
    """One album result.

    ``kind`` is YouTube Music's own label (``Album``, ``Single`` or ``EP``).
    ``url`` is the link Add sends to yubal. ``thumbnail_url`` is a list-row sized
    image. ``library`` is null when the album was not checked against the
    library: the whole check did not run, or the album cannot be looked up, as
    when it has no artist.

    ``playlist_id`` is YouTube Music's id for the album's playlist (``OLAK5uy_…``),
    the one in ``url``: the key of the album's track list.
    """

    title: str
    artists: list[str]
    year: int | None
    kind: str | None
    explicit: bool
    thumbnail_url: str | None
    playlist_id: str
    url: str
    library: LibraryPresence | None


class YoutubeMusicResults(BaseModel):
    """POST /find/youtube-music: up to 10 songs and up to 10 albums, in YouTube Music's order.

    ``library_checked`` is false when the library could not be read: the results
    still come back, every ``library`` is null, and no row can be read as "not
    in your library".
    """

    songs: list[YoutubeMusicSong]
    albums: list[YoutubeMusicAlbum]
    library_checked: bool


class YoutubeMusicAlbumTrack(BaseModel):
    """One track of an album, as YouTube Music lists it.

    ``number`` is the album's own track number. It is null for a track YouTube
    Music greys out, which also comes with ``available`` false. ``artists`` are
    the track's own, or the album's when YouTube Music names none for the track.
    """

    number: int | None
    title: str
    artists: list[str]
    duration_seconds: int | None
    explicit: bool
    available: bool


class YoutubeMusicAlbumTracks(BaseModel):
    """GET /find/youtube-music/albums/{playlist_id}/tracks: one album's tracks, in album order.

    ``artists`` are the album's own, so a row can leave out a track's artists
    when they are the same. ``duration_seconds`` is the whole album's length,
    null when no track has one.
    """

    artists: list[str]
    duration_seconds: int | None
    tracks: list[YoutubeMusicAlbumTrack]
