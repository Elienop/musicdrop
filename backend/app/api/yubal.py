"""yubal settings, connection test, send a link, and the downloads list.

The store is resolved from ``settings`` per request (like slskd's) so it works
under the lifespan-less test client. Status codes follow the Plex list routes
(``app/api/plex.py``): 409 while the integration is not set up, 502 when the
upstream server fails or refuses, each with one line in ``detail``. Every
yubal call is blocking httpx, so it runs in the threadpool.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from app.activity import masking
from app.api.by_hand import record_failure
from app.config import YUBAL_STORE, settings, store_dir
from app.models.errors import ErrorDetail
from app.models.yubal import (
    YubalConnection,
    YubalJobList,
    YubalSendRequest,
    YubalSent,
    YubalSettings,
    YubalSettingsUpdate,
)
from app.yubal import service
from app.yubal.config import YubalConfig, YubalConfigStore
from app.yubal.errors import YubalError, YubalNotConfigured

router = APIRouter(tags=["yubal"])

_YUBAL_NOT_CONFIGURED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "yubal is not set up: its base URL is empty.",
}
_YUBAL_FAILED_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": (
        "yubal could not be reached, or refused or failed the request; "
        "the detail is one line saying which."
    ),
}


def get_yubal_store() -> YubalConfigStore:
    directory = store_dir(settings, YUBAL_STORE, Path(settings.beets_dir))
    env = YubalConfig(base_url=settings.yubal_url)
    return YubalConfigStore(directory / "yubal.json", env_defaults=env)


def _to_settings(config: YubalConfig) -> YubalSettings:
    return YubalSettings(base_url=config.base_url, configured=bool(config.base_url))


@router.get("/yubal/settings")
async def get_yubal_settings(
    store: Annotated[YubalConfigStore, Depends(get_yubal_store)],
) -> YubalSettings:
    return _to_settings(store.get())


@router.put("/yubal/settings")
async def put_yubal_settings(
    body: YubalSettingsUpdate,
    store: Annotated[YubalConfigStore, Depends(get_yubal_store)],
) -> YubalSettings:
    config = await run_in_threadpool(store.update, base_url=body.base_url)
    await run_in_threadpool(masking.refresh)
    return _to_settings(config)


@router.post("/yubal/test")
async def test_yubal(
    store: Annotated[YubalConfigStore, Depends(get_yubal_store)],
) -> YubalConnection:
    return await run_in_threadpool(service.test_connection, store.get())


@router.post(
    "/yubal/jobs",
    responses={409: _YUBAL_NOT_CONFIGURED_RESPONSE, 502: _YUBAL_FAILED_RESPONSE},
)
async def send_to_yubal(
    body: YubalSendRequest,
    store: Annotated[YubalConfigStore, Depends(get_yubal_store)],
) -> YubalSent:
    try:
        job_id = await run_in_threadpool(service.send, store.get(), body.url)
    except YubalNotConfigured as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except YubalError as exc:
        await record_failure("yubal", "YouTube Music download", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return YubalSent(id=job_id)


@router.get(
    "/yubal/jobs",
    responses={409: _YUBAL_NOT_CONFIGURED_RESPONSE, 502: _YUBAL_FAILED_RESPONSE},
)
async def list_yubal_jobs(
    store: Annotated[YubalConfigStore, Depends(get_yubal_store)],
) -> YubalJobList:
    try:
        jobs = await run_in_threadpool(service.list_jobs, store.get())
    except YubalNotConfigured as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except YubalError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return YubalJobList(jobs=jobs)
