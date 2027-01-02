"""Records in the history that something the owner did by hand failed on another service."""

from __future__ import annotations

from fastapi.concurrency import run_in_threadpool

from app.activity.reasons import failure_reason
from app.activity.recorder import get_recorder


async def record_failure(service: str, action: str, failure: Exception) -> None:
    """One history line for ``action``, which ``failure`` ended. Never changes the answer.

    ``failure`` is the one-line error of our slskd, yubal or YouTube Music code.
    The request's own error, which it was raised from, gives the reason; without
    one no single request failed, and the line, a fixed sentence of ours, is kept.

    Nothing is written for a 422: the service works, and refused what it was asked
    for, like a link yubal cannot download.

    Off the event loop: the write waits for the store's lock.
    """

    def write() -> None:
        cause = failure.__cause__
        reason = str(failure) if cause is None else failure_reason(cause)
        if reason == "HTTP 422":
            return
        get_recorder().note_connection(service, action, reason)

    await run_in_threadpool(write)
