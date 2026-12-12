"""yubal settings, connection test, send and downloads-list contract."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, StringConstraints

#: yubal's own ``MAX_URL_LENGTH`` (v0.10.0 ``packages/yubal/src/yubal/utils/url.py:25``):
#: a longer link is one yubal refuses anyway, so it is the bound on a send. Reused for
#: the base URL, which has no tighter natural limit.
MAX_URL_LENGTH: Final = 2048

#: yubal's ``JobStatus`` enum (v0.10.0 ``/openapi.json``). Kept closed because
#: the page polls while a job is pending through importing. Its ``ContentKind``
#: is deliberately NOT mirrored: ``kind`` is only shown, so it stays plain text.
YubalJobStatus = Literal[
    "pending", "fetching_info", "downloading", "importing", "completed", "failed", "cancelled"
]


class YubalSettings(BaseModel):
    """GET/PUT /yubal/settings: yubal's base URL, and whether it is set.

    ``configured`` is false while ``base_url`` is empty; until then Find music can
    search but cannot send.
    """

    base_url: str
    configured: bool


class YubalSettingsUpdate(BaseModel):
    """PUT body: yubal's base URL, e.g. ``http://192.168.1.10:3010``. Empty clears it."""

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


#: How one track of a download ended: yubal wrote the file, found the file
#: already there, or moved on without writing one.
YubalTrackOutcome = Literal["downloaded", "already_there", "failed"]


class YubalLiveTrack(BaseModel):
    """One track yubal started in a download.

    ``outcome`` is null while yubal is still on this track.
    """

    title: str
    artist: str | None
    outcome: YubalTrackOutcome | None


class YubalLive(BaseModel):
    """The tracks yubal started in a download, in the order it started them.

    Read from yubal's log. ``total`` is how many tracks yubal is downloading in
    this job, null until it starts the first.
    """

    total: int | None
    tracks: list[YubalLiveTrack]


class YubalTotals(BaseModel):
    """yubal's own counts for a completed download.

    ``already_there`` counts tracks whose file was already on disk; ``skipped``
    counts every other reason yubal skipped a track.
    """

    downloaded: int
    already_there: int
    skipped: int
    failed: int


class YubalJob(BaseModel):
    """One yubal download, trimmed to what the Downloads list shows.

    ``url`` is the link that was sent: the only label a job has until yubal has
    read it (``title`` and the rest are null while ``status`` is ``pending``).
    ``progress`` runs 0 to 100. ``kind`` is yubal's own word (``album``,
    ``playlist``, ``track`` in v0.10.0), passed through as text. ``audio_codec``
    and ``audio_bitrate`` (kbps) are yubal's values as it reports them; the page
    shows them only on a ``completed`` job.

    ``playlist_id`` is the id yubal records for what it downloads: the playlist
    id for an album or a playlist, the video id for a single track; null until
    yubal has read the link. An album's own id is ``OLAK5uy_…``, but yubal also
    calls a playlist whose tracks are exactly one whole album an ``album``, and
    that one keeps the playlist's id, which the tracks route refuses.

    ``totals`` are yubal's counts, which it reports when a download completes;
    null until then.

    ``live`` is read from yubal's log, and null whenever the log cannot say. It
    is set on two kinds of job. While exactly one job is ``fetching_info``,
    ``downloading`` or ``importing``, on that job, when the latest download in
    the log is this job's link (``fetching_info`` is included because yubal
    leaves a job there until its first track has ended). And on a ``completed``
    job whose ``totals`` count a failed track, while the log still holds a
    download of its link whose outcomes match those totals; every track in it
    then has an outcome.
    """

    id: str
    url: str
    status: YubalJobStatus
    progress: float
    title: str | None
    artist: str | None
    kind: str | None
    track_count: int | None
    thumbnail_url: str | None
    audio_codec: str | None
    audio_bitrate: int | None
    created_at: datetime
    completed_at: datetime | None
    playlist_id: str | None
    totals: YubalTotals | None
    live: YubalLive | None


class YubalJobList(BaseModel):
    """GET /yubal/jobs: yubal's downloads, newest first.

    yubal keeps this list in memory (up to 200), so it is empty after yubal restarts.
    """

    jobs: list[YubalJob]
