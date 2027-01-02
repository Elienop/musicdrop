"""The activity history and the log on the wire (``GET /api/activity/...``).

In the history, ``kind``, ``trigger``, ``result`` and ``outcome`` are plain text here, though the
recorder writes from fixed lists (``app/activity/recorder.py``): after going back
to an older version the history holds words that version does not know, and a
closed list would fail every page with one on it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class ActivitySummary(BaseModel):
    """The figures above the history.

    ``failed_24h`` is how many items failed in the last 24 hours, plus one for
    each job that ended as failed in that time without listing a failed item.
    ``connection_problems_24h`` is how many lines say a service did not answer in
    that time; no line is in both. ``waiting_for_review`` is the Review page's
    "Waiting for review" count as it is now. ``available`` is false when the
    history cannot be read, and the two 24-hour figures are then 0.
    """

    available: bool
    failed_24h: int
    connection_problems_24h: int
    waiting_for_review: int


class ActivityItem(BaseModel):
    """What happened to one thing. ``result`` is ``ok``, or ``attention`` or
    ``failed`` for a problem. A newer version may have stored another word in it
    or in ``kind``, so neither is a closed list.

    ``hits`` and ``last_at`` are for a ``connection`` line: how often the service
    did not answer, and when it last did not. ``at`` is then the first time.
    ``album_id`` is null unless the library still holds that album. ``item_id`` is
    the track's id when the line was written, which another track may have by now.
    """

    id: int
    at: datetime
    kind: str
    label: str
    result: str
    status: str
    detail: str | None
    hits: int
    last_at: datetime | None
    album_id: int | None
    item_id: int | None


class ActivityRun(BaseModel):
    """One job, with its first problems.

    ``outcome`` is ``running``, ``done``, ``failed``, ``stopped`` or
    ``interrupted``. A newer version may have stored another word in it, in
    ``kind`` or in ``trigger``, so none is a closed list.

    ``counts`` is how many items ended in each status, plus totals of what the job
    only counted; those are added when it ends. ``unlisted`` is how many items the
    history holds no line for, because the job had too many. ``problem_total`` is
    all its problems, ``problems`` the first 50 in the order they happened.
    """

    id: int
    kind: str
    trigger: str
    subject: str
    started_at: datetime
    finished_at: datetime | None
    outcome: str
    error: str | None
    counts: dict[str, int]
    unlisted: int
    problem_total: int
    problems: list[ActivityItem]


class ActivityRunPage(BaseModel):
    """One page of jobs, newest first. ``total`` is every job that matches."""

    total: int
    runs: list[ActivityRun]


class ActivityItemPage(BaseModel):
    """One page of a job's items, in the order they happened."""

    total: int
    items: list[ActivityItem]


class ActivityLogLine(BaseModel):
    """One record of the log. ``text`` can hold several lines, as a traceback does.

    ``at`` is when it was written. ``id`` is the same moment to the nanosecond, and
    no two records share one.
    """

    id: str
    at: datetime
    level: Literal["INFO", "WARNING", "ERROR", "CRITICAL"]
    logger: str
    text: str


class ActivityLogPage(BaseModel):
    """One page of the log, newest first.

    ``older`` is the ``before`` that asks for the next page, null on the last one.
    ``available`` is false when no log is kept or it cannot be read.
    ``write_failed`` is true when a line could not be written since MusicDrop
    started, so the log is missing some.
    """

    available: bool
    write_failed: bool
    lines: list[ActivityLogLine]
    older: str | None
