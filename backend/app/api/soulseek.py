"""Soulseek through slskd: the connection, search, a folder, downloading, the downloads list.

Find music's second source. slskd keeps the searches, transfers and the Soulseek
connection; these routes forward to it (``app.slskd.soulseek``). Status codes
follow the yubal routes: 409 while slskd is not set up, 502 when it fails or
refuses, each with one line in ``detail``. Every slskd call is blocking httpx,
so it runs in the threadpool.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Annotated, Final, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool

from app.api.by_hand import record_failure
from app.api.slskd import get_slskd_store
from app.models.errors import ErrorDetail
from app.models.soulseek import (
    SoulseekConnection,
    SoulseekDownloadRequest,
    SoulseekDownloads,
    SoulseekFolder,
    SoulseekFolderRequest,
    SoulseekQueued,
    SoulseekResults,
    SoulseekSearchRequest,
)
from app.slskd import soulseek
from app.slskd.config import SlskdConfigStore
from app.slskd.errors import SlskdError, SlskdNotConfigured

router = APIRouter(tags=["soulseek"])

_T = TypeVar("_T")

_RESPONSES: Final[dict[int | str, dict[str, object]]] = {
    409: {
        "model": ErrorDetail,
        "description": "slskd is not set up: its base URL or API key is empty.",
    },
    502: {
        "model": ErrorDetail,
        "description": (
            "slskd could not be reached, or refused or failed the request; "
            "the detail is one line saying which."
        ),
    },
}

Store = Annotated[SlskdConfigStore, Depends(get_slskd_store)]


async def _ask_slskd(call: Callable[[], _T], *, by_hand: str | None = None) -> _T:
    """Run one blocking slskd call off the event loop; its failure line becomes 409 or 502.

    ``by_hand`` names what the owner did, and puts a 502 in the history. Never
    for a read the page repeats by itself.
    """
    try:
        return await run_in_threadpool(call)
    except SlskdNotConfigured as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SlskdError as exc:
        if by_hand is not None:
            await record_failure("slskd", by_hand, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/slskd/connection", responses=_RESPONSES)
async def get_soulseek_connection(store: Store) -> SoulseekConnection:
    return await _ask_slskd(partial(soulseek.connection, store.get()))


@router.post("/slskd/connection", status_code=204, responses=_RESPONSES)
async def connect_to_soulseek(store: Store) -> Response:
    """Ask slskd to connect to Soulseek. The API key needs slskd's administrator role."""
    await _ask_slskd(partial(soulseek.connect, store.get()))
    return Response(status_code=204)


@router.delete("/slskd/connection", status_code=204, responses=_RESPONSES)
async def disconnect_from_soulseek(store: Store) -> Response:
    """Ask slskd to disconnect from Soulseek. The API key needs slskd's administrator role."""
    await _ask_slskd(partial(soulseek.disconnect, store.get()))
    return Response(status_code=204)


@router.post("/find/soulseek", responses=_RESPONSES)
async def find_on_soulseek(body: SoulseekSearchRequest, store: Store) -> SoulseekResults:
    """Search Soulseek through slskd and answer once the search has ended or been stopped."""
    return await _ask_slskd(
        partial(soulseek.search, store.get(), body.q), by_hand="Soulseek search"
    )


@router.post("/find/soulseek/folder", responses=_RESPONSES)
async def soulseek_folder(body: SoulseekFolderRequest, store: Store) -> SoulseekFolder:
    """Every file in one of a person's folders."""
    return await _ask_slskd(partial(soulseek.folder, store.get(), body.username, body.folder))


@router.post("/find/soulseek/downloads", responses=_RESPONSES)
async def download_from_soulseek(body: SoulseekDownloadRequest, store: Store) -> SoulseekQueued:
    """Queue one person's files in slskd."""
    return await _ask_slskd(partial(soulseek.download, store.get(), body.username, body.files))


@router.get("/find/soulseek/downloads", responses=_RESPONSES)
async def soulseek_downloads(store: Store) -> SoulseekDownloads:
    return await _ask_slskd(partial(soulseek.downloads, store.get()))
