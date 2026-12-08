"""yubal operations: send a link, list the downloads, test the connection.

The boundary that turns httpx (exception-throwing) into typed results and ONE
short line per failure. Every request goes through ``client`` (the seam).
``send`` and ``list_jobs`` raise :class:`YubalError` for every failure the
client documents; ``test_connection`` catches the same ones and returns a
result instead, like slskd's, so the Settings panel always has one to render.
yubal's own reply text is never passed on: only a status code at most.
"""

from __future__ import annotations

import logging
from typing import Final

import httpx
from pydantic import ValidationError

from app.models.yubal import YubalConnection, YubalJob
from app.yubal import client as client  # explicit re-export: the patchable seam
from app.yubal.config import YubalConfig
from app.yubal.errors import YubalError, YubalNotConfigured

logger = logging.getLogger(__name__)

NOT_CONFIGURED: Final = "yubal isn’t set up. Add its address in Settings → Sources."
UNREACHABLE: Final = "Couldn’t reach yubal. Check it’s running and its address in Settings."
UNREADABLE: Final = "yubal sent a reply MusicDrop couldn’t read."
#: A 2xx to ``POST /api/jobs`` whose body could not be read: yubal may already
#: have queued the link, so a plain retry could download it twice.
SENT_UNREADABLE: Final = "yubal may have queued this. Check its downloads before sending it again."
#: A 2xx from ``/api/health`` that is not yubal's health body.
NOT_YUBAL: Final = "Something answered at that address, but it isn’t yubal."
#: yubal 409 on ``POST /api/jobs``: its queue is full (jobs run one at a time).
QUEUE_FULL: Final = "yubal’s queue is full. Try again when a download finishes."
#: yubal 422 on ``POST /api/jobs``: its ``is_supported_url`` refused the link.
LINK_REFUSED: Final = "yubal can’t download this link."
#: The connection test's own "not configured" result (it returns, never raises).
TEST_NOT_CONFIGURED: Final = "yubal is not set up."


def _status_line(code: int) -> str:
    return f"yubal returned an error (HTTP {code})."


def _failure_line(exc: Exception) -> str:
    """The one line for a failure every yubal call can hit."""
    if isinstance(exc, httpx.HTTPStatusError):
        return _status_line(exc.response.status_code)
    if isinstance(exc, ValidationError):
        # yubal answered 2xx; the body did not parse.
        return UNREADABLE
    # RequestError covers connect/read/timeout and an unsupported scheme;
    # InvalidURL and a plain ValueError (idna's, for a host it cannot encode)
    # are an address httpx could not build a request for.
    return UNREACHABLE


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
    except ValidationError as exc:
        logger.warning("yubal accepted a link but its reply could not be read", exc_info=True)
        raise YubalError(SENT_UNREADABLE) from exc
    except ValueError as exc:
        logger.warning("yubal send failed", exc_info=True)
        raise YubalError(_failure_line(exc)) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise YubalError(_failure_line(exc)) from exc


def list_jobs(config: YubalConfig) -> list[YubalJob]:
    """yubal's downloads, newest first, trimmed to what the page shows."""
    base_url = _base_url(config)
    try:
        jobs = client.list_jobs(base_url)
    except ValueError as exc:
        # Logged with its traceback, which names the cause: one value the job
        # model does not know fails the whole list.
        logger.warning("yubal's downloads list failed", exc_info=True)
        raise YubalError(_failure_line(exc)) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise YubalError(_failure_line(exc)) from exc
    trimmed = [_trim(job) for job in jobs]
    # Sort on the epoch seconds, not the datetimes: comparing a naive
    # ``created_at`` with a timezone-aware one raises TypeError, past every
    # except arm above. A genuine yubal sends ``Z`` times; a broken or hostile
    # server at the saved address can mix the two.
    trimmed.sort(key=lambda job: job.created_at.timestamp(), reverse=True)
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
    """Call yubal's ``/api/health``, or report one line why not.

    Catches every failure the client documents, so the route answers 200.
    """
    if not config.base_url:
        return YubalConnection(ok=False, error=TEST_NOT_CONFIGURED)
    try:
        client.health(config.base_url)
    except ValidationError:
        # Before the ValueError arm: ValidationError is one.
        return YubalConnection(ok=False, error=NOT_YUBAL)
    except (httpx.HTTPError, httpx.InvalidURL, ValueError) as exc:
        return YubalConnection(ok=False, error=_failure_line(exc))
    return YubalConnection(ok=True)
