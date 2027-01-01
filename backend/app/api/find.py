"""Find music: search a source for songs and albums to send to yubal.

YouTube Music is the one source today; the path names it so another source
(slskd, perhaps) can sit beside it. Search needs no yubal: only Add does.
Each result comes back marked with whether the library already holds it.
An album's track list is read on demand, by its playlist id.
"""

from __future__ import annotations

import logging
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import StringConstraints

from app.api.albums import get_library
from app.api.by_hand import record_failure
from app.beets.library import LibraryHandle
from app.beets.library_presence import mark_library_presence
from app.models.errors import ErrorDetail
from app.models.find import MAX_QUERY_LENGTH, YoutubeMusicAlbumTracks, YoutubeMusicResults
from app.youtube_music import album, search

logger = logging.getLogger(__name__)

router = APIRouter(tags=["find"])

_SEARCH_FAILED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "The YouTube Music search failed; the detail is one line.",
}
_NO_ALBUM_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "YouTube Music has no album for this playlist id; the detail is one line.",
}
_TRACKS_FAILED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "The album's tracks could not be read; the detail is one line.",
}

#: An album's playlist id. ytmusicapi's ``get_album_browse_id`` takes "the id of
#: the audio playlist (starting with ``OLAK5uy_``)" (1.12.4
#: ``mixins/browsing.py:508``). No source gives a length (the ids seen on
#: 2026-12-10 are 41 characters), so the 120 is only a roomy cap.
_ALBUM_PLAYLIST_ID: Final = r"^OLAK5uy_[A-Za-z0-9_-]{1,120}$"


@router.get("/find/youtube-music", responses={502: _SEARCH_FAILED_RESPONSE})
async def find_on_youtube_music(
    handle: Annotated[LibraryHandle, Depends(get_library)],
    q: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_LENGTH),
        Query(description="What to search for, 1 to 200 characters once trimmed."),
    ],
) -> YoutubeMusicResults:
    try:
        # ytmusicapi is blocking (requests): never on the event loop.
        results = await run_in_threadpool(search.search_youtube_music, q)
    except search.YoutubeMusicSearchError as exc:
        await record_failure("YouTube Music", "YouTube Music search", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        return await run_in_threadpool(mark_library_presence, handle, results)
    except Exception:
        # Deliberately broad: the library only adds a badge, so no failure of
        # it (a locked, missing or damaged database) may cost the search. The
        # results go out with ``library_checked`` false; the log keeps why.
        logger.warning("Find music: the library check for %r failed", q, exc_info=True)
        return results


@router.get(
    "/find/youtube-music/albums/{playlist_id}/tracks",
    responses={404: _NO_ALBUM_RESPONSE, 502: _TRACKS_FAILED_RESPONSE},
)
async def youtube_music_album_tracks(
    playlist_id: Annotated[
        str,
        Path(
            pattern=_ALBUM_PLAYLIST_ID,
            description="The album's YouTube Music playlist id, as in a result's `playlist_id`.",
        ),
    ],
) -> YoutubeMusicAlbumTracks:
    try:
        # ytmusicapi is blocking (requests): never on the event loop.
        return await run_in_threadpool(album.album_tracks, playlist_id)
    except album.AlbumNotFound as exc:
        # Before the next arm: AlbumNotFound is an AlbumTracksError.
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except album.AlbumTracksError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
