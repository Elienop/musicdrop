"""yubal settings, connection test, send and downloads-list contract."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, StringConstraints

#: yubal's own ``MAX_URL_LENGTH`` (v0.10.0 ``packages/yubal/src/yubal/utils/url.py:25``):
#: a longer link is one yubal refuses anyway, so it is the bound on a send. Reused for
#: the base URL, which has no tighter natural limit.
MAX_URL_LENGTH: Final = 2048

#: yubal's ``JobStatus`` and ``ContentKind`` enums (v0.10.0 ``/openapi.json``).
YubalJobStatus = Literal[
    "pending", "fetching_info", "downloading", "importing", "completed", "failed", "cancelled"
]
YubalContentKind = Literal["album", "playlist", "track"]


class YubalSettings(BaseModel):
    """GET/PUT /yubal/settings: yubal's base URL, and whether it is set.

    ``configured`` is false while ``base_url`` is empty; until then Find music can
    search but cannot send.
    """

    base_url: str
    configured: bool


class YubalSettingsUpdate(BaseModel):
    """PUT body: yubal's base URL, e.g. ``http://192.168.8.123:3010``. Empty clears it."""

    base_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_URL_LENGTH)]


class YubalConnection(BaseModel):
    """POST /yubal/test: whether yubal's ``/api/health`` answered, else one line why."""

    ok: bool
    error: str | None = None


class YubalSendRequest(BaseModel):
    """POST /yubal/jobs body: the link to download.

    MusicDrop only bounds it; yubal judges whether it can download it, and a link
    it refuses comes back as that route's 502 line.
    """

    url: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_URL_LENGTH)
    ]


class YubalSent(BaseModel):
    """POST /yubal/jobs: the id yubal gave the new download."""

    id: str


class YubalJob(BaseModel):
    """One yubal download, trimmed to what the Downloads list shows.

    ``url`` is the link that was sent: the only label a job has until yubal has
    read it (``title`` and the rest are null while ``status`` is ``pending``).
    ``progress`` runs 0 to 100. ``audio_codec`` and ``audio_bitrate`` (kbps) are
    null until the download has finished.
    """

    id: str
    url: str
    status: YubalJobStatus
    progress: float
    title: str | None
    artist: str | None
    kind: YubalContentKind | None
    track_count: int | None
    thumbnail_url: str | None
    audio_codec: str | None
    audio_bitrate: int | None
    created_at: datetime
    completed_at: datetime | None


class YubalJobList(BaseModel):
    """GET /yubal/jobs: yubal's downloads, newest first.

    yubal keeps this list in memory (up to 200), so it is empty after yubal restarts.
    """

    jobs: list[YubalJob]
