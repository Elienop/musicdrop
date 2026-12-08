"""yubal operations: send a link, list the downloads, test the connection.

The boundary that turns httpx (exception-throwing) into typed results and ONE
short line per failure. Every request goes through ``client`` (the seam).
``send`` and ``list_jobs`` raise :class:`YubalError`; ``test_connection`` never
raises, like slskd's, so the Settings panel always has a result to render.
yubal's own reply text is never passed on: only a status code at most.
"""

from __future__ import annotations

from typing import Final

import httpx

from app.models.yubal import YubalConnection, YubalJob
from app.yubal import client as client  # explicit re-export: the patchable seam
from app.yubal.config import YubalConfig
from app.yubal.errors import YubalError, YubalNotConfigured

NOT_CONFIGURED: Final = "yubal isn’t set up. Add its address in Settings → Integrations."
UNREACHABLE: Final = "Couldn’t reach yubal. Check it’s running and its address in Settings."
UNREADABLE: Final = "yubal sent a reply MusicDrop couldn’t read."
#: yubal 409 on ``POST /api/jobs``: its queue is full (jobs run one at a time).
QUEUE_FULL: Final = "yubal’s queue is full. Try again when a download finishes."
#: yubal 422 on ``POST /api/jobs``: its ``is_supported_url`` refused the link.
LINK_REFUSED: Final = "yubal can’t download this link."
#: The connection test's own "not configured" result (it never raises).
TEST_NOT_CONFIGURED: Final = "yubal is not set up."


def _status_line(code: int) -> str:
    return f"yubal returned an error (HTTP {code})."


def _failure_line(exc: Exception) -> str:
    """The one line for a failure every yubal call can hit."""
    if isinstance(exc, httpx.HTTPStatusError):
        return _status_line(exc.response.status_code)
    if isinstance(exc, httpx.HTTPError | httpx.InvalidURL):
        # RequestError covers connect/read/timeout and an unsupported scheme.
        return UNREACHABLE
    return UNREADABLE


def _base_url(config: YubalConfig) -> str:
    if not config.base_url:
        raise YubalNotConfigured(NOT_CONFIGURED)
    return config.base_url


def send(config: YubalConfig, url: str) -> str:
    """Queue ``url`` in yubal; returns yubal's job id."""
    base_url = _base_url(config)
    try:
        return client.create_job(base_url, url)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code == 409:
            raise YubalError(QUEUE_FULL) from exc
        if code == 422:
            raise YubalError(LINK_REFUSED) from exc
        raise YubalError(_status_line(code)) from exc
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        raise YubalError(_failure_line(exc)) from exc


def list_jobs(config: YubalConfig) -> list[YubalJob]:
    """yubal's downloads, newest first, trimmed to what the page shows."""
    base_url = _base_url(config)
    try:
        jobs = client.list_jobs(base_url)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        raise YubalError(_failure_line(exc)) from exc
    trimmed = [_trim(job) for job in jobs]
    trimmed.sort(key=lambda job: job.created_at, reverse=True)
    return trimmed


def _trim(job: client.Job) -> YubalJob:
    info = job.content_info or client.ContentInfo()
    return YubalJob(
        id=job.id,
        url=job.url,
        status=job.status,
        progress=job.progress,
        title=info.title,
        artist=info.artist,
        kind=info.kind,
        track_count=info.track_count,
        thumbnail_url=info.thumbnail_url,
        audio_codec=info.audio_codec,
        audio_bitrate=info.audio_bitrate,
        created_at=job.created_at,
        completed_at=job.completed_at,
    )


def test_connection(config: YubalConfig) -> YubalConnection:
    """Call yubal's ``/api/health``, or report one line why not (never raises)."""
    if not config.base_url:
        return YubalConnection(ok=False, error=TEST_NOT_CONFIGURED)
    try:
        client.health(config.base_url)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return YubalConnection(ok=False, error=_failure_line(exc))
    return YubalConnection(ok=True)
