"""Find music: the YouTube Music search contract."""

from __future__ import annotations

from pydantic import BaseModel


class YoutubeMusicSong(BaseModel):
    """One song result.

    ``url`` is the link Add sends to yubal. ``available`` is false for a song
    YouTube Music greys out; such a song cannot be downloaded, so it is shown
    without Add. ``album`` is the album or single the song comes from, when
    YouTube Music names one. ``thumbnail_url`` is a list-row sized image.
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


class YoutubeMusicAlbum(BaseModel):
    """One album result.

    ``kind`` is YouTube Music's own label (``Album``, ``Single`` or ``EP``).
    ``url`` is the link Add sends to yubal. ``thumbnail_url`` is a list-row sized
    image.
    """

    title: str
    artists: list[str]
    year: int | None
    kind: str | None
    explicit: bool
    thumbnail_url: str | None
    url: str


class YoutubeMusicResults(BaseModel):
    """GET /find/youtube-music: up to 10 songs and up to 10 albums, in YouTube Music's order."""

    songs: list[YoutubeMusicSong]
    albums: list[YoutubeMusicAlbum]
