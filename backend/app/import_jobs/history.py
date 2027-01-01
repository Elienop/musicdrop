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

from app.activity.recorder import (
    NULL_RUN,
    ItemKind,
    ResultClass,
    RunHandle,
    RunKind,
    RunOutcome,
    Trigger,
    _never_raises,
    get_recorder,
)
from app.models.import_api import ImportAlbumStatus
from app.models.import_models import AlbumOutcome, DuplicateAction, ImportAction

if TYPE_CHECKING:
    from app.import_jobs.registry import _FeedAlbum

#: The result class of every status word an import writes.
_RESULT: Final[dict[str, ResultClass]] = {
    "imported": "ok",
    "imported_as_is": "ok",
    "skipped_by_you": "ok",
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


class PendingRun:
    """A caller's own run for an import that may not be allowed to start yet.

    It enters the history with :meth:`begin`, its first line or its end, whichever
    comes first. A drain that finds the slot taken tries the same folder again
    every second, and the recorder cannot take a run back: opened before the
    start, each try would leave one behind.
    """

    def __init__(self, kind: RunKind, *, trigger: Trigger, subject: str) -> None:
        self._kind: RunKind = kind
        self._trigger: Trigger = trigger
        self._subject = subject
        self._run: RunHandle | None = None
        # The worker may write its first line while the caller is in ``begin``.
        self._lock = threading.Lock()

    def begin(self) -> RunHandle:
        """Open the run, once. For a caller whose import was accepted."""
        with self._lock:
            if self._run is None:
                self._run = get_recorder().open_run(
                    self._kind, trigger=self._trigger, subject=self._subject
                )
            return self._run

    def item(
        self,
        key: str,
        *,
        kind: ItemKind,
        label: str,
        result: ResultClass,
        status: str,
        detail: str | None = None,
        album_id: int | None = None,
        item_id: int | None = None,
    ) -> None:
        self.begin().item(
            key,
            kind=kind,
            label=label,
            result=result,
            status=status,
            detail=detail,
            album_id=album_id,
            item_id=item_id,
        )

    def connection(self, service: str, detail: str) -> None:
        self.begin().connection(service, detail)

    def count(self, name: str, n: int = 1) -> None:
        self.begin().count(name, n)

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        self.begin().close(outcome, error=error)


class JobHistory:
    """One import's run in the activity history.

    A job starts with a run that records nothing; :meth:`begin` gives it one.
    """

    def __init__(self, *, as_is: bool = False) -> None:
        # A banked decision to keep the files' own tags. An attended one is on
        # the feed row.
        self._as_is = as_is
        self._run: RunHandle = NULL_RUN
        self._ours = False
        self._source_failed = False
        #: Held from reading an album's feed row until its line is written, so
        #: two threads cannot write their lines in the other order. Taken BEFORE
        #: the registry's lock, never after it, and that one is released before
        #: the write.
        self.writing = threading.Lock()

    def begin(self, run: RunHandle, *, ours: bool) -> None:
        """Record into ``run``. ``ours``: the registry opened it, and closes it."""
        self._run = run
        self._ours = ours

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        """End the run, unless a caller opened it: then ending it is the caller's."""
        if self._ours:
            self._run.close(outcome, error=error)

    def source_failed(self, source: str, error: str) -> None:
        """A metadata source did not answer. A later no-match may be its doing."""
        self._source_failed = True
        self._run.connection(source, error)

    def known_skip(self) -> None:
        self._run.count("already_imported")

    # Guarded like the recorder's own methods: this runs inside the import, and a
    # bug in it must cost a line, not the import.
    @_never_raises(cast("AlbumLine | None", None))
    def line(self, row: _FeedAlbum, *, did_not_land: bool = False) -> AlbumLine | None:
        """The line for ``row``. ``did_not_land`` is the registry's verdict."""
        outcome = row.outcome
        status = self._status(row, did_not_land=did_not_land)
        return AlbumLine(
            key=f"album:{outcome.album_index}",
            label=album_label(outcome.artist, outcome.album, outcome.folder),
            result=_RESULT[status],
            status=status,
            detail=outcome.note if status == "replace_refused" else _detail(outcome, status),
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

    def _status(self, row: _FeedAlbum, *, did_not_land: bool) -> str:
        outcome = row.outcome
        if outcome.note is not None:
            return "replace_refused"
        if did_not_land:
            return "did_not_land"
        as_is = self._as_is or row.decided_action in (ImportAction.asis, ImportAction.astracks)
        imported = "imported_as_is" if as_is else "imported"
        # An id first: a banked Replace lands on a row still asking its question.
        if outcome.album_id is not None or row.status is ImportAlbumStatus.applied:
            return imported
        # The status before any decision: a row parked again keeps its last answer.
        if row.status is ImportAlbumStatus.needs_review:
            return "sent_to_review"
        if row.status is ImportAlbumStatus.needs_dup_resolution:
            return "duplicate_waiting"
        if row.status is ImportAlbumStatus.skipped:
            blamed = self._source_failed and outcome.reason == "no_match"
            return "no_match_source_down" if blamed else "no_match"
        if row.duplicate_action is not None:
            skipped = row.duplicate_action is DuplicateAction.skip_new
            return "skipped_by_you" if skipped else imported
        if row.decided_action is ImportAction.skip:
            return "skipped_by_you"
        if row.decided_action in (ImportAction.apply, ImportAction.asis, ImportAction.astracks):
            return imported
        # Being looked up again: a rescan decides nothing, and the album is parked
        # again after it.
        return "sent_to_review"


def album_label(artist: str | None, album: str | None, folder: str) -> str:
    if artist and album:
        return f"{artist} · {album}"
    return Path(folder).name or album or artist or "Unknown album"


def _detail(outcome: AlbumOutcome, status: str) -> str | None:
    """Like "12 tracks · 97% match". Files kept as they are were matched to nothing."""
    if status not in ("imported", "imported_as_is"):
        return None
    parts: list[str] = []
    if outcome.track_count is not None:
        parts.append(f"{outcome.track_count} track{'' if outcome.track_count == 1 else 's'}")
    if status == "imported":
        # Rounded as the import page rounds it (``Math.round``), not half to even.
        parts.append(f"{math.floor(outcome.confidence + 0.5)}% match")
    return " · ".join(parts) or None
