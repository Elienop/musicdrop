"""Find music: search a source for songs and albums to send to yubal.

YouTube Music is the one source today; the path names it so another source
(slskd, perhaps) can sit beside it. Search needs no yubal: only Add does.
Each result comes back marked with whether the library already holds it.
"""

from __future__ import annotations

import logging
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import StringConstraints

from app.api.albums import get_library
from app.beets.library import LibraryHandle
from app.beets.library_presence import mark_library_presence
from app.models.errors import ErrorDetail
from app.models.find import YoutubeMusicResults
from app.youtube_music import search

logger = logging.getLogger(__name__)

router = APIRouter(tags=["find"])

#: The longest query accepted, after trimming.
MAX_QUERY_LENGTH: Final = 200

_SEARCH_FAILED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "The YouTube Music search failed; the detail is one line.",
}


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
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    try:
        return await run_in_threadpool(mark_library_presence, handle, results)
    except Exception:
        # Deliberately broad: the library only adds a badge, so no failure of
        # it (a locked, missing or damaged database) may cost the search. The
        # results go out with ``library_checked`` false; the log keeps why.
        logger.warning("Find music: the library check for %r failed", q, exc_info=True)
        return results
