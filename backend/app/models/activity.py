"""The activity history on the wire (``GET /api/activity/...``)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.activity.recorder import ItemKind, ResultClass, RunKind, RunOutcome, Trigger


class ActivitySummary(BaseModel):
    """The figures above the history.

    ``failed_24h`` is how many items failed in the last 24 hours, and
    ``connection_problems_24h`` how many lines say a service did not answer in
    that time; no line is in both. ``waiting_for_review`` is the Review page's
    "Waiting for review" count as it is now. ``available`` is false when the
    history cannot be read, and the two 24-hour figures are then 0.
    """

    available: bool
    failed_24h: int
    connection_problems_24h: int
    waiting_for_review: int


class ActivityItem(BaseModel):
    """What happened to one thing. ``attention`` and ``failed`` are its problems.

    ``hits`` and ``last_at`` are for a ``connection`` line: how often the service
    did not answer, and when it last did not. ``at`` is then the first time.
    ``album_id`` is null unless the library still holds that album. ``item_id`` is
    the track's id when the line was written, which another track may have by now.
    """

    id: int
    at: datetime
    kind: ItemKind
    label: str
    result: ResultClass
    status: str
    detail: str | None
    hits: int
    last_at: datetime | None
    album_id: int | None
    item_id: int | None


class ActivityRun(BaseModel):
    """One job, with its first problems.

    ``counts`` is how many items ended in each status, plus totals of what the job
    only counted; those are added when it ends. ``unlisted`` is how many items the
    history holds no line for, because the job had too many. ``problem_total`` is
    all its problems, ``problems`` the first 50 in the order they happened.
    """

    id: int
    kind: RunKind
    trigger: Trigger
    subject: str
    started_at: datetime
    finished_at: datetime | None
    outcome: Literal["running"] | RunOutcome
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
