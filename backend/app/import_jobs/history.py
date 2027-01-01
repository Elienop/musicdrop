"""What an import writes to the activity history: one line per album.

The line is always made from the album's FEED ROW, by :meth:`JobHistory.line`
and nowhere else, so the history cannot tell another story than the import page.
Whether an album landed is the registry's answer, passed in: nothing here works
it out again.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from app.activity.pending import PendingRun
from app.activity.recorder import (
    NULL_RUN,
    ResultClass,
    RunHandle,
    RunOutcome,
    _never_raises,
)
from app.models.import_api import ImportAlbumStatus
from app.models.import_models import DuplicateAction, ImportAction

if TYPE_CHECKING:
    from app.import_jobs.registry import _FeedAlbum

#: The result class of every status word an import writes.
_RESULT: Final[dict[str, ResultClass]] = {
    # Chosen, and not known to be in the library yet. What an album keeps when the
    # app dies under it.
    "importing": "ok",
    "imported": "ok",
    "imported_as_is": "ok",
    "skipped_by_you": "ok",
    # At its question in an import that asks here; the next two wait in the review queue.
    "not_decided": "attention",
    "sent_to_review": "attention",
    "duplicate_waiting": "attention",
    "no_match": "attention",
    "no_match_source_down": "attention",
    "replace_refused": "failed",
    "did_not_land": "failed",
}


@dataclass(frozen=True)
class AlbumLine:
    """One album's whole row: the recorder replaces it, so nothing is left out."""

    key: str
    label: str
    result: ResultClass
    status: str
    detail: str | None
    album_id: int | None


class JobHistory:
    """One import's run in the activity history.

    A job starts with a run that records nothing; :meth:`begin` gives it one.
    """

    def __init__(self, *, as_is: bool = False, attended: bool = False) -> None:
        # A banked decision to keep the files' own tags. An attended one is on
        # the feed row.
        self._as_is = as_is
        # Its questions are asked on the import page and nothing is banked, so no
        # album of it ever waits in the review queue.
        self._attended = attended
        self._run: RunHandle = NULL_RUN
        # The same run once there is one, for :meth:`failed_request`.
        self._pending: PendingRun | None = None
        self._ours = False
        self._source_failed = False
        #: Held from reading an album's feed row until its line is written, so
        #: two threads cannot write their lines in the other order. Taken BEFORE
        #: the registry's lock, never after it, and that one is released before
        #: the write.
        self.writing = threading.Lock()

    def begin(self, run: PendingRun, *, ours: bool) -> None:
        """Record into ``run``. ``ours``: the registry opened it, and closes it."""
        self._run = self._pending = run
        self._ours = ours

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        """End the run, unless a caller opened it: then ending it is the caller's."""
        if self._ours:
            self._run.close(outcome, error=error)

    def source_failed(self, source: str, error: str) -> None:
        """A metadata source did not answer. A later no-match may be its doing."""
        self._source_failed = True
        self._run.connection(source, error)

    def failed_request(self, reason: str) -> None:
        """See :meth:`PendingRun.failed_request`. Before the run is closed, by anyone."""
        if self._pending is not None:
            self._pending.failed_request(reason)

    def known_skip(self) -> None:
        self._run.count("already_imported")

    # Guarded like the recorder's own methods: this runs inside the import, and a
    # bug in it must cost a line, not the import.
    @_never_raises(cast("AlbumLine | None", None))
    def line(self, row: _FeedAlbum, *, did_not_land: bool | None = None) -> AlbumLine | None:
        """The line for ``row``.

        ``did_not_land`` is the registry's verdict, which it has when the album is
        settled. None before that: only an album id then says it is in the library.
        """
        outcome = row.outcome
        status = self._status(row, did_not_land=did_not_land)
        return AlbumLine(
            key=f"album:{outcome.album_index}",
            label=album_label(outcome.artist, outcome.album, outcome.folder),
            result=_RESULT[status],
            status=status,
            detail=outcome.note if status == "replace_refused" else self._detail(row, status),
            album_id=outcome.album_id,
        )

    def write(self, line: AlbumLine | None) -> None:
        if line is None:
            return
        self._run.item(
            line.key,
            kind="album",
            label=line.label,
            result=line.result,
            status=line.status,
            detail=line.detail,
            album_id=line.album_id,
        )

    def _kept_as_is(self, row: _FeedAlbum) -> bool:
        return self._as_is or row.decided_action in (ImportAction.asis, ImportAction.astracks)

    def _status(self, row: _FeedAlbum, *, did_not_land: bool | None) -> str:
        outcome = row.outcome
        if outcome.note is not None:
            return "replace_refused"
        if did_not_land:
            return "did_not_land"
        imported = "imported_as_is" if self._kept_as_is(row) else "imported"
        # An id first: a banked Replace lands on a row still asking its question.
        if outcome.album_id is not None:
            return imported
        chosen = "importing" if did_not_land is None else imported
        if row.status is ImportAlbumStatus.applied:
            return chosen
        # The status before any decision: a row parked again keeps its last answer.
        if row.status is ImportAlbumStatus.needs_review:
            return self._undecided("sent_to_review")
        if row.status is ImportAlbumStatus.needs_dup_resolution:
            return self._undecided("duplicate_waiting")
        if row.status is ImportAlbumStatus.skipped:
            return self._no_match(row)
        if row.duplicate_action is not None:
            skipped = row.duplicate_action is DuplicateAction.skip_new
            return "skipped_by_you" if skipped else chosen
        if row.decided_action is ImportAction.skip:
            return "skipped_by_you"
        if row.decided_action in (ImportAction.apply, ImportAction.asis, ImportAction.astracks):
            return chosen
        # Being looked up again: a rescan decides nothing, and the album is parked
        # again after it.
        return self._undecided("sent_to_review")

    def _undecided(self, in_review: str) -> str:
        """An album at its question: ``in_review`` where it waits in the review queue."""
        return "not_decided" if self._attended else in_review

    def _no_match(self, row: _FeedAlbum) -> str:
        """An album left out, and whether a source that did not answer may be why."""
        blamed = self._source_failed and row.outcome.reason == "no_match"
        return "no_match_source_down" if blamed else "no_match"

    def _detail(self, row: _FeedAlbum, status: str) -> str | None:
        """Like "12 tracks · 97% match", for an album that is or may be in the library.

        The percentage is the top candidate's. Left out for files kept as they
        are, which were matched to nothing, and for an album the owner decided by
        hand, who may have picked another release.
        """
        if status not in ("importing", "imported", "imported_as_is"):
            return None
        outcome = row.outcome
        parts: list[str] = []
        if outcome.track_count is not None:
            parts.append(f"{outcome.track_count} track{'' if outcome.track_count == 1 else 's'}")
        if row.decided_action is None and not self._kept_as_is(row):
            # Rounded as the import page rounds it (``Math.round``), not half to even.
            parts.append(f"{math.floor(outcome.confidence + 0.5)}% match")
        return " · ".join(parts) or None


def album_label(artist: str | None, album: str | None, folder: str) -> str:
    if artist and album:
        return f"{artist} · {album}"
    return Path(folder).name or album or artist or "Unknown album"
