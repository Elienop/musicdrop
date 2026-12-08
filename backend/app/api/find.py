"""Find music: search a source for songs and albums to send to yubal.

YouTube Music is the one source today; the path names it so another source
(slskd, perhaps) can sit beside it. Search needs no yubal: only Add does.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import StringConstraints

from app.models.errors import ErrorDetail
from app.models.find import YoutubeMusicResults
from app.youtube_music import search

router = APIRouter(tags=["find"])

#: The longest query accepted, after trimming.
MAX_QUERY_LENGTH: Final = 200

_SEARCH_FAILED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "The YouTube Music search failed; the detail is one line.",
}


@router.get("/find/youtube-music", responses={502: _SEARCH_FAILED_RESPONSE})
async def find_on_youtube_music(
    q: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_LENGTH),
        Query(description="What to search for, 1 to 200 characters once trimmed."),
    ],
) -> YoutubeMusicResults:
    try:
        # ytmusicapi is blocking (requests): never on the event loop.
        return await run_in_threadpool(search.search_youtube_music, q)
    except search.YoutubeMusicSearchError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
