"""What is kept of an import that dies: in the history, on the page, in the log.

An HTTP client's own error text quotes the address it called, with any password in
it, and masking by value misses one the client cut short. So the history never gets
that text, whoever closes the run: the registry (by hand), the inbox drain, or the
review runner.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
import requests
from beetsplug._utils.requests import HTTPNotFoundError

from app.acquisition.ledger import AcquisitionLedger
from app.acquisition.queue import AcquisitionQueue
from app.bank import store as bank_store
from app.bank.apply_runner import BankApplyRunner
from app.bank.fingerprint import folder_fingerprint
from app.beets.import_session import ImportBridge, WebImportSession
from app.beets.library import LibraryHandle
from app.import_jobs.history import PendingRun
from app.import_jobs.registry import ImportJobRegistry
from app.import_jobs.runner import BeetsImportRunner
from app.models.bank import BankDecision
from app.models.import_api import ImportPhase
from tests._activity_rows import the_run

#: What ``requests`` says of ``https://mirror:fake-first#fake-rest@host``: the
#: password up to the ``#``, which no list of known values holds.
_QUOTES_A_PASSWORD = "Failed to parse: 'mirror:fake-first' is not a valid host or port"


def _answered(status: int) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    return response


def _wait(until: Callable[[], bool]) -> None:
    pause = threading.Event()
    for _ in range(1000):
        if until():
            return
        pause.wait(0.01)
    raise TimeoutError


def _crash(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> None:
    def run(_session: WebImportSession) -> None:
        raise exc

    monkeypatch.setattr(WebImportSession, "run", run)


def _by_hand(registry: ImportJobRegistry, folder: Path, _tmp: Path) -> str | None:
    job_id = registry.start(str(folder))
    _wait(lambda: registry.state(job_id).phase is ImportPhase.failed)
    return registry.state(job_id).error


def _from_the_inbox(registry: ImportJobRegistry, folder: Path, tmp: Path) -> str | None:
    queue = AcquisitionQueue(
        import_registry=registry,
        ledger=AcquisitionLedger(tmp / "ledger.json"),
        poll_interval=0.01,
        busy_backoff=0.01,
    )
    queue._process_one(folder)
    return queue.status().error


def _from_review(registry: ImportJobRegistry, folder: Path, tmp: Path) -> str | None:
    def no_library() -> LibraryHandle:
        raise AssertionError("an as-is decision asks nothing of the library")

    bank = tmp / "bank"
    item = bank_store.create_item(
        bank,
        folder=str(folder),
        source="sweep",
        reason="no_match",
        fingerprint=folder_fingerprint(folder),
        artist="Artist",
        album="Album",
    )
    bank_store.decide_item(bank, item.id, BankDecision(action="asis"))
    runner = BankApplyRunner(
        bank_dir=bank,
        import_registry=registry,
        library=no_library,
        poll_interval=0.01,
        busy_backoff=0.01,
        idle_poll=0.05,
    )
    runner.start()
    try:
        _wait(lambda: (row := bank_store.get_item(bank, item.id)) is not None and bool(row.error))
    finally:
        runner.stop()
    row = bank_store.get_item(bank, item.id)
    assert row is not None
    return row.error


_Start = Callable[[ImportJobRegistry, Path, Path], str | None]


@pytest.mark.parametrize(
    "start", [_by_hand, _from_the_inbox, _from_review], ids=["by-hand", "inbox", "review"]
)
@pytest.mark.parametrize(
    ("crash", "kept"),
    [
        (
            requests.exceptions.InvalidURL(_QUOTES_A_PASSWORD),
            "A network request failed: InvalidURL",
        ),
        (
            requests.HTTPError("403 Client Error for url: http://u:p@h", response=_answered(403)),
            "A network request failed: HTTP 403",
        ),
        (HTTPNotFoundError(response=_answered(404)), "A network request failed: HTTP 404"),
        # The diagnosis, and no client's text. ``PermissionError`` is an ``OSError``
        # like every ``requests`` error.
        (ValueError("the album has no tracks"), "the album has no tracks"),
        (PermissionError(13, "Permission denied"), "[Errno 13] Permission denied"),
    ],
    ids=["address", "status", "beets-own", "other", "file"],
)
def test_a_crash_is_kept_in_our_words_when_a_request_failed(
    crash: Exception,
    kept: str,
    start: _Start,
    beets_library: LibraryHandle,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _crash(monkeypatch, crash)
    folder = tmp_path / "incoming"
    folder.mkdir()

    shown = start(ImportJobRegistry(runner=BeetsImportRunner(beets_library.lib)), folder, tmp_path)

    assert shown == str(crash)  # every page still shows the error's own sentence
    run = the_run()
    assert (run.outcome, run.error) == ("failed", kept)


def test_a_run_closed_without_an_error_gets_none() -> None:
    """A review row banked again meanwhile closes as ``stopped``: its apply, crashed
    or not, settles nothing any more."""
    run = PendingRun("review", trigger="manual", subject="Artist · Album")
    run.failed_request("A network request failed: HTTP 403")
    run.close("stopped")

    assert (the_run().outcome, the_run().error) == ("stopped", None)


def test_a_crash_is_logged_with_its_traceback(
    beets_library: LibraryHandle,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The history may not have the text, so this is where the whole of it is."""
    crash = requests.exceptions.InvalidURL(_QUOTES_A_PASSWORD)
    _crash(monkeypatch, crash)

    _by_hand(ImportJobRegistry(runner=BeetsImportRunner(beets_library.lib)), tmp_path, tmp_path)

    (record,) = [r for r in caplog.records if r.name == "app.import_jobs.runner"]
    assert record.levelno == logging.ERROR
    assert record.exc_info
    assert record.exc_info[1] is crash
    assert repr(str(tmp_path)) in record.getMessage()


def test_an_import_nobody_records_can_still_crash(
    beets_library: LibraryHandle, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bridge without callbacks, as a Trash restore builds one."""
    _crash(monkeypatch, requests.ConnectionError("no route to host"))
    told: list[str] = []
    ended = threading.Event()

    def on_error(message: str) -> None:
        told.append(message)
        ended.set()

    BeetsImportRunner(beets_library.lib).run(
        [str(tmp_path)], ImportBridge(), on_finish=ended.set, on_error=on_error
    )

    assert ended.wait(5)
    assert told == ["no route to host"]
