"""A run that is opened only once its job is under way."""

from __future__ import annotations

import threading

from app.activity.recorder import (
    ItemKind,
    ResultClass,
    RunHandle,
    RunKind,
    RunOutcome,
    Trigger,
    get_recorder,
)


class PendingRun:
    """The run a job writes to, which a caller may hold before the job can start.

    It enters the history with :meth:`begin`, its first line or its end, whichever
    comes first. Two callers need that. A drain that finds the slot taken tries
    the same folder again every second, and the recorder cannot take a run back:
    opened before the start, each try would leave one behind. And a route on the
    event loop makes the run there but leaves the write to its worker thread.
    """

    def __init__(self, kind: RunKind, *, trigger: Trigger, subject: str) -> None:
        self._kind: RunKind = kind
        self._trigger: Trigger = trigger
        self._subject = subject
        self._run: RunHandle | None = None
        self._failed_request: str | None = None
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

    def failed_request(self, reason: str) -> None:
        """The import died on a failed request: keep ``reason`` as the error.

        Whoever closes the run has only the sentence the page shows, which is the
        HTTP client's own and can quote an address with a password in it.
        """
        self._failed_request = reason

    def close(self, outcome: RunOutcome, *, error: str | None = None) -> None:
        if error is not None and self._failed_request is not None:
            error = self._failed_request
        self.begin().close(outcome, error=error)
