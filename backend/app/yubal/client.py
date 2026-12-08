"""The yubal HTTP seam: every request MusicDrop makes to yubal is made here.

Shapes are yubal v0.10.0's (``packages/api/src/yubal_api/api/routes/jobs.py``,
its ``/openapi.json``). Each call raises ``httpx.HTTPStatusError`` on a non-2xx,
``httpx.RequestError`` when yubal is unreachable or slow, ``httpx.InvalidURL``
or a plain ``ValueError`` (``idna.IDNAError``, while building the request) for a
base URL httpx cannot use, and Pydantic's ``ValidationError`` (also a
``ValueError``) for a 2xx reply it cannot read; the service turns each into one
line.

``transport`` is the test seam: tests set an ``httpx.MockTransport`` so the real
request and response handling runs without a socket. ``/api/jobs/sse`` (an
endless stream) is deliberately never called.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final, Literal

import httpx
from pydantic import BaseModel, FiniteFloat

from app.models.yubal import YubalJobStatus

_TIMEOUT: Final = 10.0

#: ``None`` in production (httpx's own transport); a ``MockTransport`` in tests.
transport: httpx.BaseTransport | None = None


class ContentInfo(BaseModel):
    """yubal's ``ContentInfo``, only the fields MusicDrop reads."""

    title: str | None = None
    artist: str | None = None
    track_count: int | None = None
    thumbnail_url: str | None = None
    audio_codec: str | None = None
    audio_bitrate: int | None = None
    # Plain text, not yubal's enum: it is only shown, and one kind a newer yubal
    # adds must not fail the whole list.
    kind: str | None = None


class Job(BaseModel):
    """yubal's ``Job``, only the fields MusicDrop reads."""

    id: str
    url: str
    status: YubalJobStatus
    # Finite only: a bare ``NaN`` or ``Infinity`` passes a plain ``float`` and
    # fails only when the response is rendered, a 500 on the whole downloads
    # list. Failing validation here gives the service's one "unreadable" line.
    # A genuine yubal sends NaN as null; a broken or hostile server need not.
    progress: FiniteFloat = 0.0
    content_info: ContentInfo | None = None
    created_at: datetime
    completed_at: datetime | None = None


class _Health(BaseModel):
    """yubal's ``HealthResponse``: ``status`` is the constant ``"healthy"``."""

    status: Literal["healthy"]


class _JobsResponse(BaseModel):
    jobs: list[Job]


class _JobCreated(BaseModel):
    id: str


def _client(base_url: str) -> httpx.Client:
    # httpx joins ``base_url`` and the route path itself, so a saved trailing
    # slash still reaches ``/api/...``.
    return httpx.Client(base_url=base_url, timeout=_TIMEOUT, transport=transport)


def health(base_url: str) -> None:
    """``GET /api/health``; returns when the reply is yubal's own health body.

    A 2xx alone is not enough: MusicDrop's own ``/api/health`` and yubal's
    single-page app (200 HTML for an unknown ``/api/*`` path) both answer one.
    Any other 2xx body raises ``ValidationError``.
    """
    with _client(base_url) as http:
        response = http.get("/api/health")
        response.raise_for_status()
        _Health.model_validate_json(response.content)


def create_job(base_url: str, url: str) -> str:
    """``POST /api/jobs`` with ``{"url": url}``; returns yubal's job id."""
    with _client(base_url) as http:
        response = http.post("/api/jobs", json={"url": url})
        response.raise_for_status()
        return _JobCreated.model_validate_json(response.content).id


def list_jobs(base_url: str) -> list[Job]:
    """``GET /api/jobs``; yubal's in-memory list, oldest first."""
    with _client(base_url) as http:
        response = http.get("/api/jobs")
        response.raise_for_status()
        return _JobsResponse.model_validate_json(response.content).jobs
