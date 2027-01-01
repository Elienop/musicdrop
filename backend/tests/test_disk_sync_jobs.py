"""Registry + runner tests for the single-slot disk-sync job."""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from beets.library import Item, Library

from app.activity.recorder import RunHandle, get_recorder
from app.beets.library import LibraryHandle, library_paths_context
from app.disk_sync_jobs import runner
from app.disk_sync_jobs.registry import DiskSyncRegistry
from app.disk_sync_jobs.runner import sweep
from app.import_jobs.history import PendingRun
from app.models.disk_sync import DiskSyncOutcome
from tests._activity_rows import item_rows, run_count, the_run
from tests.conftest import beets_dir_for, make_test_handle


def test_registry_single_slot_and_counts() -> None:
    from app.disk_sync_jobs.registry import DiskSyncRegistry

    reg = DiskSyncRegistry()
    reg.start()
    with pytest.raises(RuntimeError):
        reg.start()
    reg.set_total(4)
    reg.record(DiskSyncOutcome(status="removed", label="a"))
    reg.record(DiskSyncOutcome(status="updated", label="b", fields=["title"]))
    reg.record(DiskSyncOutcome(status="unchanged", label="c"))
    reg.record(DiskSyncOutcome(status="read_error", label="d", error="boom"))
    reg.record_emptied(2)
    reg.finish("done")
    s = reg.state()
    assert (s.total, s.processed) == (4, 4)
    assert (s.removed, s.updated, s.unchanged, s.read_errors) == (1, 1, 1, 1)
    assert s.emptied_albums == 2
    assert len(s.failures) == 1
    assert s.failures[0].label == "d"
    assert s.failures[0].error == "boom"
    assert s.phase == "done"


def test_registry_failures_capped_at_10() -> None:
    from app.disk_sync_jobs.registry import FAILURE_ROW_CAP, DiskSyncRegistry

    reg = DiskSyncRegistry()
    reg.start()
    for i in range(FAILURE_ROW_CAP + 3):
        reg.record(DiskSyncOutcome(status="read_error", label=f"x{i}", error="e"))
    s = reg.state()
    assert s.read_errors == FAILURE_ROW_CAP + 3
    assert len(s.failures) == FAILURE_ROW_CAP


def test_sweep_runs_to_done_and_fires_on_complete(edit_lib: Library, tmp_path: Path) -> None:
    from app.disk_sync_jobs.registry import DiskSyncRegistry
    from app.disk_sync_jobs.runner import sweep
    from tests.conftest import beets_dir_for, make_test_handle

    victim = next(iter(edit_lib.items()))
    os.remove(victim.path)
    handle = make_test_handle(edit_lib, beets_dir_for(tmp_path))
    reg = DiskSyncRegistry()
    reg.start()
    fired: list[bool] = []
    sweep(reg, handle, on_complete=lambda: fired.append(True))
    s = reg.state()
    assert s.phase == "done"
    assert s.removed == 1
    assert fired == [True]


def test_sweep_missing_root_fails_job(edit_lib: Library, tmp_path: Path) -> None:
    import shutil

    from app.disk_sync_jobs.registry import DiskSyncRegistry
    from app.disk_sync_jobs.runner import sweep
    from tests.conftest import beets_dir_for, make_test_handle

    shutil.rmtree(os.fsdecode(edit_lib.directory))
    handle = make_test_handle(edit_lib, beets_dir_for(tmp_path))
    reg = DiskSyncRegistry()
    reg.start()
    sweep(reg, handle)
    s = reg.state()
    assert s.phase == "failed"
    assert s.error is not None
    assert "unavailable" in s.error.lower()


def test_sweep_crash_is_logged_and_fails_job(
    edit_lib: Library,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from app.disk_sync_jobs import runner
    from app.disk_sync_jobs.registry import DiskSyncRegistry
    from tests.conftest import beets_dir_for, make_test_handle

    def boom(*args: object, **kwargs: object) -> int:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(runner, "run_disk_sync", boom)
    reg = DiskSyncRegistry()
    reg.start()
    with caplog.at_level("ERROR"):
        runner.sweep(reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)))
    assert reg.state().phase == "failed"
    assert reg.state().error == "kaboom"
    assert any(r.exc_info for r in caplog.records)  # traceback reaches the logs


def test_stop_yields_stopped_phase(edit_lib: Library, tmp_path: Path) -> None:
    from app.disk_sync_jobs.registry import DiskSyncRegistry
    from app.disk_sync_jobs.runner import sweep
    from tests.conftest import beets_dir_for, make_test_handle

    handle = make_test_handle(edit_lib, beets_dir_for(tmp_path))
    reg = DiskSyncRegistry()
    reg.start()
    reg.request_stop()
    sweep(reg, handle)
    assert reg.state().phase == "stopped"


def _pending_run() -> PendingRun:
    """A run as a route hands it over: the worker opens it."""
    return PendingRun("disk_sync", trigger="manual", subject="Whole library")


def _open_run() -> RunHandle:
    return get_recorder().open_run("disk_sync", trigger="manual", subject="Whole library")


def _started() -> DiskSyncRegistry:
    reg = DiskSyncRegistry()
    reg.start()
    return reg


def test_the_history_lists_what_changed_and_only_counts_the_rest(
    edit_lib: Library, tmp_path: Path
) -> None:
    from mediafile import MediaFile

    removed, updated, unreadable = list(edit_lib.items())
    edit_lib.add(_copy_of(updated, "04 Same.flac"))
    os.remove(removed.path)
    tags = MediaFile(os.fsdecode(updated.path))
    tags.title, tags.genre = "Retagged", "Art Rock"
    tags.save()
    Path(os.fsdecode(unreadable.path)).write_bytes(b"not audio")
    reg = _started()

    sweep(reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_open_run())

    rows = {row.key: row for row in item_rows()}
    assert set(rows) == {f"track:{i.id}" for i in (removed, updated, unreadable)}
    gone = rows[f"track:{removed.id}"]
    assert (gone.status, gone.result, gone.detail) == ("removed", "ok", None)
    assert (gone.kind, gone.label, gone.item_id) == ("track", "Radiohead - 15 Step", removed.id)
    changed = rows[f"track:{updated.id}"]
    assert (changed.status, changed.result) == ("updated", "ok")
    assert changed.detail is not None
    assert {"genres", "title"} <= set(changed.detail.split(", "))
    broken = rows[f"track:{unreadable.id}"]
    assert (broken.status, broken.result) == ("read_error", "failed")
    assert broken.detail == reg.state().failures[0].error != ""

    s = reg.state()
    assert the_run().counts == {
        "removed": s.removed,
        "updated": s.updated,
        "read_error": s.read_errors,
        "unchanged": s.unchanged,
    }
    assert (s.removed, s.updated, s.read_errors, s.unchanged) == (1, 1, 1, 1)


def _copy_of(item: Item, name: str) -> Item:
    """Another track on disk, whose row is already as new as its file."""
    target = Path(os.fsdecode(item.path)).with_name(name)
    shutil.copyfile(os.fsdecode(item.path), target)
    row = Item(artist="Radiohead", albumartist="Radiohead", title="Same", track=4)
    row.path = os.fsencode(str(target))
    row.mtime = int(target.stat().st_mtime) + 60
    return row


def test_the_run_closes_as_done(edit_lib: Library, tmp_path: Path) -> None:
    sweep(_started(), make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_open_run())

    assert (the_run().outcome, the_run().error) == ("done", None)


def test_the_run_closes_as_stopped(edit_lib: Library, tmp_path: Path) -> None:
    reg = _started()
    reg.request_stop()

    sweep(reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_open_run())

    assert (the_run().outcome, the_run().error) == ("stopped", None)


def test_the_run_fails_with_the_jobs_error_when_the_library_is_not_there(
    edit_lib: Library, tmp_path: Path
) -> None:
    shutil.rmtree(os.fsdecode(edit_lib.directory))
    reg = _started()

    sweep(reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_open_run())

    assert reg.state().error
    assert (the_run().outcome, the_run().error) == ("failed", reg.state().error)


def test_the_run_fails_when_the_job_crashes_after_it_finished(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The job reads failed then (``SingleSlotRegistry.fail``), so the history must too."""
    monkeypatch.setattr(runner, "library_paths_context", _raises_on_exit)
    reg = _started()

    sweep(reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_open_run())

    assert (reg.state().phase, reg.state().error) == ("failed", "exit failed")
    assert (the_run().outcome, the_run().error) == ("failed", "exit failed")


@contextmanager
def _raises_on_exit(handle: LibraryHandle) -> Iterator[None]:
    with library_paths_context(handle):
        yield
    raise RuntimeError("exit failed")


def test_a_worker_thread_that_does_not_start_leaves_the_run_to_the_caller(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", refuse)
    reg = _started()

    with pytest.raises(RuntimeError, match="can't start new thread"):
        runner.start_backfill(
            reg, make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_pending_run()
        )

    assert "can't start new thread" in (reg.state().error or "")
    assert run_count() == 0  # the route writes it, off the event loop


def test_the_worker_thread_gets_the_run(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(DiskSyncRegistry, "spawn_worker", lambda _reg, target, *, name: target())

    runner.start_backfill(
        _started(), make_test_handle(edit_lib, beets_dir_for(tmp_path)), run=_pending_run()
    )

    assert the_run().outcome == "done"
