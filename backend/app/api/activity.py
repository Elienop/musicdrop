"""What the Settings -> Activity page reads: the history the jobs wrote, and the log.

Every route answers 200 when what it reads cannot be read, with nothing in it; the
summary's ``available`` says so for the history, and the log page has its own. The
reads run in the threadpool: they wait for the store's lock, which a job takes for
each line it writes, or for the log's, which everything that logs takes.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool

from app.activity.log_file import LINE_ID, log_file
from app.activity.log_reads import read_log
from app.activity.reads import ItemRow
from app.activity.recorder import get_recorder
from app.api.albums import get_library
from app.api.bank import get_bank_dir
from app.bank import store as bank
from app.beets.library import LibraryHandle, albums_added_at
from app.models.activity import (
    ActivityItem,
    ActivityItemPage,
    ActivityLogLine,
    ActivityLogPage,
    ActivityRun,
    ActivityRunPage,
    ActivitySummary,
)
from app.models.errors import ErrorDetail

logger = logging.getLogger(__name__)

router = APIRouter(tags=["activity"])

_RECENT: Final = timedelta(hours=24)

_Library = Annotated[LibraryHandle, Depends(get_library)]
_Offset = Annotated[int, Query(ge=0)]
_Limit = Annotated[int, Query(ge=1, le=200)]


@router.get("/activity/summary")
async def activity_summary() -> ActivitySummary:
    return await run_in_threadpool(_summary)


@router.get("/activity/runs")
async def activity_runs(
    handle: _Library,
    offset: _Offset = 0,
    limit: _Limit = 30,
    problems_only: bool = False,
) -> ActivityRunPage:
    return await run_in_threadpool(
        _runs, handle, offset=offset, limit=limit, problems_only=problems_only
    )


@router.get(
    "/activity/runs/{run_id}/items",
    responses={404: {"model": ErrorDetail, "description": "The history holds no such run."}},
)
async def activity_run_items(
    run_id: int,
    handle: _Library,
    result: Annotated[
        Literal["ok", "problem"],
        Query(description="`problem` is every item that failed or needs attention."),
    ],
    offset: _Offset = 0,
    limit: _Limit = 50,
) -> ActivityItemPage:
    page = await run_in_threadpool(
        _items, handle, run_id, problems=result == "problem", offset=offset, limit=limit
    )
    if page is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return page


@router.get("/activity/log")
async def activity_log(
    before: Annotated[
        str | None,
        Query(pattern=f"^{LINE_ID}$", description="The `older` of the last page read."),
    ] = None,
    limit: _Limit = 50,
    problems_only: bool = False,
) -> ActivityLogPage:
    return await run_in_threadpool(_log, before=before, limit=limit, problems_only=problems_only)


def _summary() -> ActivitySummary:
    figures = get_recorder().read_figures(since=datetime.now(UTC) - _RECENT)
    return ActivitySummary(
        available=figures is not None,
        failed_24h=0 if figures is None else figures.failed,
        connection_problems_24h=0 if figures is None else figures.connection_problems,
        waiting_for_review=bank.count_items(get_bank_dir(), active_only=True),
    )


def _runs(
    handle: LibraryHandle, *, offset: int, limit: int, problems_only: bool
) -> ActivityRunPage:
    page = get_recorder().read_runs(offset=offset, limit=limit, problems_only=problems_only)
    added = _added(handle, (item for run in page.runs for item in run.problems))
    return ActivityRunPage(
        total=page.total,
        runs=[
            ActivityRun.model_validate(
                {
                    **run._asdict(),
                    "outcome": run.outcome or "running",
                    "problems": [_item(item, added) for item in run.problems],
                }
            )
            for run in page.runs
        ],
    )


def _items(
    handle: LibraryHandle, run_id: int, *, problems: bool, offset: int, limit: int
) -> ActivityItemPage | None:
    page = get_recorder().read_items(run_id, problems=problems, offset=offset, limit=limit)
    if page is None:
        return None
    added = _added(handle, page.items)
    return ActivityItemPage(total=page.total, items=[_item(item, added) for item in page.items])


def _log(*, before: str | None, limit: int, problems_only: bool) -> ActivityLogPage:
    handler = log_file()
    if handler is None:
        return ActivityLogPage(available=False, write_failed=False, lines=[], older=None)
    try:
        page = read_log(handler, before=before, limit=limit, problems_only=problems_only)
        lines = [
            ActivityLogLine.model_validate({**row._asdict(), "at": row.id}) for row in page.rows
        ]
    # ValueError: a time no clock gave, in a file changed by hand.
    except (OSError, ValueError) as exc:
        logger.warning("Activity: the log could not be read (%r)", exc)
        return ActivityLogPage(
            available=False, write_failed=handler.write_failed, lines=[], older=None
        )
    return ActivityLogPage(
        available=True, write_failed=handler.write_failed, lines=lines, older=page.older
    )


def _added(handle: LibraryHandle, items: Iterable[ItemRow]) -> dict[int, float]:
    """When the albums these lines name were added: one question for the whole page."""
    album_ids = {item.album_id for item in items if item.album_id is not None}
    if not album_ids:
        return {}
    try:
        return albums_added_at(handle, album_ids)
    except Exception as exc:
        # Deliberately broad: the library only adds links, so no failure of it (a
        # locked, missing or damaged database) may cost the history. One line and no
        # traceback: an open page asks again every few seconds.
        logger.warning("Activity: the album links could not be checked (%r)", exc)
        return {}


def _item(row: ItemRow, added: dict[int, float]) -> ActivityItem:
    """``row``, linked only to the album it was written about (``albums_added_at``)."""
    added_at = None if row.album_id is None else added.get(row.album_id)
    same_album = added_at is not None and added_at <= row.at.timestamp()
    return ActivityItem.model_validate(
        {**row._asdict(), "album_id": row.album_id if same_album else None}
    )
