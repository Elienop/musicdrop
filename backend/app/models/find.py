"""Find music: the YouTube Music search contract."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

#: Whether the library already holds a result, by artist + title for a song and
#: album artist + album name for an album, case and punctuation ignored.
#: ``other_version`` matches only once bracketed text is dropped (a live,
#: session, remaster or deluxe of something already there).
LibraryPresence = Literal["in_library", "other_version", "not_in_library"]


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
    """

    title: str
    artists: list[str]
    year: int | None
    kind: str | None
    explicit: bool
    thumbnail_url: str | None
    url: str
    library: LibraryPresence | None


class YoutubeMusicResults(BaseModel):
    """GET /find/youtube-music: up to 10 songs and up to 10 albums, in YouTube Music's order.

    ``library_checked`` is false when the library could not be read: the results
    still come back, every ``library`` is null, and no row can be read as "not
    in your library".
    """

    songs: list[YoutubeMusicSong]
    albums: list[YoutubeMusicAlbum]
    library_checked: bool
