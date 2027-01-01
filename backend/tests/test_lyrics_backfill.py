from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import beets
import pytest
import requests
from beets.library import Item, Library
from beets.util.lyrics import INSTRUMENTAL_LYRICS, Lyrics

from app.activity import masking
from app.activity.recorder import RunHandle, get_recorder
from app.beets.library import LibraryHandle, _require_id, library_paths_context
from app.import_jobs.history import PendingRun
from app.lyrics_jobs import runner
from app.lyrics_jobs.registry import LyricsBackfillRegistry
from app.lyrics_jobs.runner import sweep
from app.models.lyrics import ItemLyricsOutcome, ItemLyricsStatus
from tests._activity_rows import item_rows, run_count, the_run
from tests.conftest import beets_dir_for, make_test_handle


def test_backfill_status_model() -> None:
    from app.models.lyrics import LyricsBackfillStatus, LyricsCoverage

    cov = LyricsCoverage(total=10, with_lyrics=7, instrumental=1, checked_no_lyrics=2, percent=70.0)
    assert cov.percent == 70.0

    status = LyricsBackfillStatus(
        phase="running",
        job_id="abc",
        total=10,
        processed=4,
        found=3,
        instrumental=0,
        not_found=1,
        failed=0,
        skipped=0,
        current="Adele — 25 — Hello",
        writes_enabled=True,
        error=None,
        album_id=None,
        scope_label="library",
    )
    assert status.phase == "running"
    assert status.model_dump()["job_id"] == "abc"


def _outcome(status: ItemLyricsStatus) -> ItemLyricsOutcome:
    return ItemLyricsOutcome(item_id=1, status=status, source=None, written=False)


def test_registry_lifecycle_counts() -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry

    reg = LyricsBackfillRegistry()
    assert reg.state().phase == "idle"
    assert reg.is_running() is False

    reg.start(writes_enabled=True)
    assert reg.is_running() is True
    reg.set_total(3)
    reg.record(_outcome("found"))
    reg.record(_outcome("not_found"))
    reg.set_current("A — B — C")
    s = reg.state()
    assert (s.total, s.processed, s.found, s.not_found, s.current) == (3, 2, 1, 1, "A — B — C")

    reg.finish("done")
    assert reg.is_running() is False
    assert reg.state().phase == "done"


def test_registry_counts_instrumental_apart_from_found_and_skipped() -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=True)
    reg.record(_outcome("found"))
    reg.record(_outcome("instrumental"))
    reg.record(_outcome("skipped_instrumental"))

    s = reg.state()
    assert (s.found, s.instrumental, s.skipped, s.processed) == (1, 1, 1, 3)
    assert s.not_found == 0
    assert s.failed == 0


def test_registry_rejects_second_start() -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=True)
    with pytest.raises(RuntimeError):
        reg.start(writes_enabled=True)


def test_registry_stop_flag() -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)
    assert reg.should_stop() is False
    reg.request_stop()
    assert reg.should_stop() is True


def test_registry_singleton_accessors() -> None:
    from app.lyrics_jobs.registry import (
        get_lyrics_backfill,
        lyrics_backfill_active,
        reset_lyrics_backfill,
    )

    reset_lyrics_backfill()
    assert lyrics_backfill_active() is False
    get_lyrics_backfill().start(writes_enabled=True)
    assert lyrics_backfill_active() is True
    reset_lyrics_backfill()
    assert lyrics_backfill_active() is False


def test_sweep_processes_all_items_and_finishes_done(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)

    seen: list[int] = []

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        seen.append(int(item.id))
        return _outcome("found")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        fetch_one=fake_fetch_one,
        make_plugin=lambda **_: object(),
    )

    s = reg.state()
    assert s.phase == "done"
    assert s.total == 3
    assert s.processed == 3
    assert s.found == 3
    assert len(seen) == 3


def test_sweep_honours_stop(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        reg.request_stop()  # stop after the first item
        return _outcome("found")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        fetch_one=fake_fetch_one,
        make_plugin=lambda **_: object(),
    )
    s = reg.state()
    assert s.phase == "stopped"
    assert s.processed == 1


def test_sweep_failure_sets_failed_phase(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)

    def boom(**_: Any) -> Any:
        raise RuntimeError("kaboom")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        make_plugin=boom,
    )
    s = reg.state()
    assert s.phase == "failed"
    assert "kaboom" in (s.error or "")


def test_sweep_crash_is_logged_once_with_its_traceback(
    edit_lib: Library, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)
    crash = RuntimeError("kaboom")

    def boom(**_: Any) -> Any:
        raise crash

    with caplog.at_level(logging.ERROR):
        sweep(
            reg,
            make_test_handle(edit_lib, beets_dir_for(tmp_path)),
            delay=0.0,
            write=False,
            make_plugin=boom,
        )
    s = reg.state()
    assert (s.phase, s.error) == ("failed", "kaboom")
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert (record.name, record.levelname) == ("app.lyrics_jobs.runner", "ERROR")
    assert record.getMessage() == "lyrics backfill crashed"
    assert record.exc_info
    assert record.exc_info[1] is crash  # the traceback of THIS crash


def test_lyrics_coverage(edit_lib: Library) -> None:
    from app.beets.lyrics import lyrics_coverage

    item = sorted(next(iter(edit_lib.albums())).items(), key=lambda it: it.track)[0]
    item.lyrics = "x"
    item.store()
    cov = lyrics_coverage(edit_lib)
    assert cov.total == 3
    assert cov.with_lyrics == 1
    assert cov.percent == pytest.approx(33.3, abs=0.1)


def test_lyrics_coverage_counts_checked_no_lyrics_flex_attr(edit_lib: Library) -> None:
    # lyrics_checked is a flex attr (item_attributes), not an items column: one
    # track has lyrics, one is checked-but-empty, one is neither.
    from app.beets.lyrics import lyrics_coverage

    tracks = sorted(next(iter(edit_lib.albums())).items(), key=lambda it: it.track)
    tracks[0].lyrics = "x"
    tracks[0].store()
    tracks[1]["lyrics_checked"] = 1  # searched, found nothing
    tracks[1].store()
    cov = lyrics_coverage(edit_lib)
    assert cov.total == 3
    assert cov.with_lyrics == 1
    assert cov.checked_no_lyrics == 1


def test_lyrics_coverage_buckets_are_mutually_exclusive(edit_lib: Library) -> None:
    """with_lyrics / instrumental / checked_no_lyrics must never double-count.

    The instrumental bucket does NOT depend on ``lyrics_checked``: beets' 2.13
    migration flags existing instrumentals without it, and those tracks have to
    read as instrumental immediately, before any sweep runs.
    """
    from beets.library import Item

    from app.beets.lyrics import lyrics_coverage

    tracks = sorted(next(iter(edit_lib.albums())).items(), key=lambda it: it.track)
    tracks[0].lyrics = "x"  # has lyrics
    tracks[0].store()
    tracks[1]["lyrics_instrumental"] = 1  # migrated shape: flag only, no lyrics_checked
    tracks[1].store()
    tracks[2]["lyrics_checked"] = 1  # searched, found nothing
    tracks[2].store()
    both = Item(
        album="In Rainbows", albumartist="Radiohead", artist="Radiohead", title="B", track=4
    )
    edit_lib.add(both)
    both["lyrics_instrumental"] = 1  # instrumental AND checked -> counts once
    both["lyrics_checked"] = 1
    both.store()
    edit_lib.add(  # neither: never searched
        Item(album="In Rainbows", albumartist="Radiohead", artist="Radiohead", title="N", track=5)
    )
    stale = Item(  # real lyrics AND a stale instrumental flag -> with_lyrics ONLY
        album="In Rainbows", albumartist="Radiohead", artist="Radiohead", title="S", track=6
    )
    edit_lib.add(stale)
    stale.lyrics = "real words"
    stale["lyrics_instrumental"] = 1
    stale.store()

    cov = lyrics_coverage(edit_lib)

    assert cov.total == 6
    assert cov.with_lyrics == 2
    assert cov.instrumental == 2
    assert cov.checked_no_lyrics == 1
    assert cov.with_lyrics + cov.instrumental + cov.checked_no_lyrics <= cov.total
    assert cov.percent == pytest.approx(33.3, abs=0.1)  # percent stays with_lyrics/total


def test_lyrics_coverage_ignores_a_false_instrumental_flag(edit_lib: Library) -> None:
    # beets writes lyrics_instrumental=False on tracks it DID find lyrics for;
    # that reads back as the string "0", which is truthy in Python.
    from app.beets.lyrics import lyrics_coverage

    tracks = sorted(next(iter(edit_lib.albums())).items(), key=lambda it: it.track)
    tracks[0]["lyrics_instrumental"] = False
    tracks[0]["lyrics_checked"] = 1
    tracks[0].store()

    cov = lyrics_coverage(edit_lib)

    assert cov.instrumental == 0
    assert cov.checked_no_lyrics == 1


def test_lyrics_coverage_does_not_materialize_every_item(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Perf: the three counts come from ONE SQL aggregate, never a full lib.items()
    # scan that builds a beets Item per (15k-75k) track on every panel mount.
    from app.beets.lyrics import lyrics_coverage

    def _boom(*a: object, **k: object) -> object:
        raise AssertionError("lyrics_coverage must not iterate lib.items()")

    monkeypatch.setattr(edit_lib, "items", _boom)
    cov = lyrics_coverage(edit_lib)
    assert cov.total == 3


def test_per_album_fetch_409_during_backfill(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A running backfill blocks the per-album fetch start op (409)."""
    from fastapi import HTTPException

    from app.beets.lyrics import start_album_lyrics_op
    from app.lyrics_jobs.registry import reset_lyrics_backfill

    reset_lyrics_backfill().start(writes_enabled=True)

    class _App:
        class state:
            beets_library = None

    class _Req:
        app = _App()

    req = _Req()
    with pytest.raises(HTTPException) as ei:
        asyncio.run(start_album_lyrics_op(req, 1))
    assert ei.value.status_code == 409
    reset_lyrics_backfill()


def test_backfill_active_helper_reflects_state() -> None:
    from app.lyrics_jobs.registry import lyrics_backfill_active, reset_lyrics_backfill

    reg = reset_lyrics_backfill()
    assert lyrics_backfill_active() is False
    reg.start(writes_enabled=True)
    assert lyrics_backfill_active() is True
    reset_lyrics_backfill()


# The following pair proves the autouse ``reset_lyrics_backfill_registry``
# fixture in conftest cleans the GLOBAL backfill registry between tests: the
# first leaves a backfill running with NO manual cleanup; the second (which
# runs after it) must still see an idle slot. Without the autouse reset the
# leaked "running" job would make the second assertion fail.
def test_leaks_a_running_backfill_for_the_next_test() -> None:
    from app.lyrics_jobs.registry import get_lyrics_backfill, lyrics_backfill_active

    get_lyrics_backfill().start(writes_enabled=True)
    assert lyrics_backfill_active() is True  # deliberately left running


def test_global_backfill_registry_is_idle_at_test_entry() -> None:
    from app.lyrics_jobs.registry import lyrics_backfill_active

    assert lyrics_backfill_active() is False


def test_registry_album_scope_in_state() -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry

    reg = LyricsBackfillRegistry()
    # library scope defaults
    reg.start(writes_enabled=True)
    s = reg.state()
    assert s.album_id is None
    assert s.scope_label == "library"
    reg.finish("done")

    # album scope
    reg.start(writes_enabled=True, album_id=42, scope_label="Adele — 25")
    s = reg.state()
    assert s.album_id == 42
    assert s.scope_label == "Adele — 25"


def test_sweep_album_scope_only_touches_that_album(edit_lib: Library, tmp_path: Path) -> None:
    from beets.library import Item

    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    # edit_lib has one album (Radiohead, 3 tracks). Add a second 1-track album.
    extra = Item(
        album="Other", albumartist="Someone", artist="Someone", title="Solo", track=1, disc=1
    )
    edit_lib.add_album([extra])
    target_id = _require_id(next(iter(edit_lib.albums())).id)  # Radiohead album (first added)

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False, album_id=target_id, scope_label="Radiohead — In Rainbows")

    def fake_fetch_one(
        plugin: object, item: object, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        return _outcome("found")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        album_id=target_id,
        fetch_one=fake_fetch_one,
        make_plugin=lambda **_: object(),
    )
    s = reg.state()
    assert s.phase == "done"
    assert s.total == 3  # only the Radiohead album, not the 4th item
    assert s.processed == 3


def test_lyrics_coverage_counts_checked_no_lyrics(edit_lib: Library) -> None:
    from app.beets.lyrics import lyrics_coverage

    items = sorted(next(iter(edit_lib.albums())).items(), key=lambda it: it.track)
    items[0].lyrics = "x"
    items[0].store()
    items[1]["lyrics_checked"] = 1  # searched, none found
    items[1].store()

    cov = lyrics_coverage(edit_lib)
    assert cov.total == 3
    assert cov.with_lyrics == 1
    assert cov.checked_no_lyrics == 1


def test_sweep_threads_recheck_misses(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)
    seen: list[bool] = []

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        seen.append(recheck_misses)
        return _outcome("found")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        recheck_misses=True,
        fetch_one=fake_fetch_one,
        make_plugin=lambda **_: object(),
    )
    assert seen
    assert all(seen)  # every fetch saw recheck_misses=True


def test_sweep_logs_end_summary(
    edit_lib: Library, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        return _outcome("found")

    with caplog.at_level(logging.INFO, logger="app.lyrics_jobs.runner"):
        sweep(
            reg,
            make_test_handle(edit_lib, beets_dir_for(tmp_path)),
            delay=0.0,
            write=False,
            fetch_one=fake_fetch_one,
            make_plugin=lambda **_: object(),
        )
    assert "sweep done" in caplog.text
    assert "found" in caplog.text  # per-status tally present


def test_sweep_library_scope_queries_lrclib_only(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)
    seen: dict[str, bool] = {}

    def spy_make_plugin(*, lrclib_only: bool = False) -> object:
        seen["lrclib_only"] = lrclib_only
        return object()

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        return _outcome("found")

    sweep(  # album_id=None -> library scope
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        fetch_one=fake_fetch_one,
        make_plugin=spy_make_plugin,
    )
    assert seen["lrclib_only"] is True


def test_sweep_album_scope_keeps_genius(edit_lib: Library, tmp_path: Path) -> None:
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    reg = LyricsBackfillRegistry()
    aid = _require_id(next(iter(edit_lib.albums())).id)
    reg.start(writes_enabled=False, album_id=aid, scope_label="x")
    seen: dict[str, bool] = {}

    def spy_make_plugin(*, lrclib_only: bool = False) -> object:
        seen["lrclib_only"] = lrclib_only
        return object()

    def fake_fetch_one(
        plugin: Any, item: Any, *, force: bool, write: bool, recheck_misses: bool = False
    ) -> ItemLyricsOutcome:
        return _outcome("found")

    sweep(
        reg,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=False,
        album_id=aid,
        fetch_one=fake_fetch_one,
        make_plugin=spy_make_plugin,
    )
    assert seen["lrclib_only"] is False


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (b'{"error": "invalid_token"}', "KeyError"),
        (b"[]", "TypeError"),
        (b'"refused"', "TypeError"),
        (b"null", "TypeError"),
        # A real Genius refusal, its message holding a forged log line.
        (
            b'{"meta": {"status": 401, "message": "x\\nERROR:    forged"}}',
            "GeniusHTTPError",
        ),
    ],
)
def test_album_sweep_survives_a_refused_genius_key(
    edit_lib: Library,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    body: bytes,
    error: str,
) -> None:
    """beets' own Genius backend, answered with a 401 it cannot use."""
    from app.lyrics_jobs.registry import LyricsBackfillRegistry
    from app.lyrics_jobs.runner import sweep

    def refuse(_session: requests.Session, _method: str, url: str, **_: Any) -> requests.Response:
        response = requests.Response()
        response.status_code = 401
        response.url = url
        response._content = body
        return response

    monkeypatch.setattr(requests.Session, "request", refuse)
    beets.config["lyrics"]["sources"].set(["genius"])
    aid = _require_id(next(iter(edit_lib.albums())).id)
    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False, album_id=aid, scope_label="x")

    with caplog.at_level(logging.WARNING, logger="app"):
        sweep(
            reg,
            make_test_handle(edit_lib, beets_dir_for(tmp_path)),
            delay=0.0,
            write=False,
            album_id=aid,
        )

    s = reg.state()
    assert (s.phase, s.processed, s.failed) == ("done", 3, 3)
    assert not any(item.get("lyrics_checked") for item in edit_lib.items())
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) >= 3
    for line in lines:
        assert line.startswith("lyrics fetch failed: 'Radiohead - In Rainbows - ")
        assert f"[genius]: {error}(" in line
        assert "\n" not in line
    assert not any(r.exc_info for r in caplog.records)


class _LrclibByTitle:
    """A lyrics backend that answers by track title, or raises."""

    name = "lrclib"

    def __init__(self, answers: dict[str, Lyrics | Exception]) -> None:
        self._answers = answers

    def fetch(self, artist: str, title: str, album: str, length: int) -> Lyrics | None:
        answer = self._answers.get(title)
        if isinstance(answer, Exception):
            raise answer
        return answer


class _Plugin:
    def __init__(self, *backends: object) -> None:
        self.backends = list(backends)


def _plugin_answering(answers: dict[str, Lyrics | Exception]) -> Callable[..., _Plugin]:
    return lambda **_: _Plugin(_LrclibByTitle(answers))


def _pending_run() -> PendingRun:
    """A run as a route hands it over: the worker opens it."""
    return PendingRun("lyrics", trigger="manual", subject="Whole library")


def _open_run() -> RunHandle:
    return get_recorder().open_run("lyrics", trigger="manual", subject="Whole library")


def _started() -> LyricsBackfillRegistry:
    reg = LyricsBackfillRegistry()
    reg.start(writes_enabled=False)
    return reg


def _handle(lib: Library, tmp_path: Path) -> LibraryHandle:
    return make_test_handle(lib, beets_dir_for(tmp_path))


def _add_track(lib: Library, title: str, **fields: object) -> None:
    item = Item(album="Extras", albumartist="Radiohead", artist="Radiohead", title=title)
    for field, value in fields.items():
        item[field] = value
    lib.add(item)


def test_the_history_lists_each_search_and_only_counts_the_skips(
    edit_lib: Library, tmp_path: Path
) -> None:
    _add_track(edit_lib, "Silence")
    _add_track(edit_lib, "Down")
    _add_track(edit_lib, "Searched", lyrics_checked=1)
    _add_track(edit_lib, "Marked", lyrics_instrumental=1)
    _add_track(edit_lib, " ")
    has_lyrics = Path(os.fsdecode(next(iter(edit_lib.items("title:Nude"))).path))
    has_lyrics.with_suffix(".lrc").write_text("[00:01.00] Here\n")
    make_plugin = _plugin_answering(
        {
            "15 Step": Lyrics("[00:01.00] Synced", "lrclib", "u"),
            "Bodysnatchers": Lyrics("Plain", "lrclib", "u"),
            "Silence": Lyrics(INSTRUMENTAL_LYRICS, "lrclib", "u"),
            "Down": requests.exceptions.ReadTimeout("read timed out"),
        }
    )
    _add_track(edit_lib, "Nowhere")
    reg = _started()

    sweep(
        reg,
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=make_plugin,
        run=_open_run(),
    )

    rows = item_rows()
    tracks = {
        row.label.removeprefix("Radiohead - "): (row.status, row.result, row.detail)
        for row in rows
        if row.kind == "track"
    }
    assert tracks == {
        "In Rainbows - 15 Step": ("synced", "ok", "lrclib"),
        "In Rainbows - Bodysnatchers": ("plain", "ok", "lrclib"),
        "Extras - Silence": ("instrumental", "ok", "lrclib"),
        "Extras - Nowhere": ("not_found", "ok", None),
        "Extras - Down": ("fetch_failed", "failed", "lrclib: ReadTimeout"),
    }
    [outage] = [row for row in rows if row.kind == "connection"]
    assert (outage.label, outage.detail, outage.hits) == (
        "lrclib",
        "ReadTimeout",
        1,
    )
    step = next(iter(edit_lib.items("title:15")))
    [step_row] = [row for row in rows if row.status == "synced"]
    assert (step_row.key, step_row.item_id, step_row.album_id) == (
        f"track:{step.id}",
        step.id,
        step.album_id,
    )

    counts = the_run().counts
    assert counts == {
        "synced": 1,
        "plain": 1,
        "instrumental": 1,
        "not_found": 1,
        "fetch_failed": 1,
        "connection_failed": 1,
        "skipped_existing": 1,
        "skipped_checked": 1,
        "skipped_instrumental": 1,
        "skipped_no_metadata": 1,
    }
    s = reg.state()
    assert s.processed == 9
    assert s.found == counts["synced"] + counts["plain"]
    assert s.instrumental == counts["instrumental"]
    assert s.not_found == counts["not_found"]
    assert s.failed == counts["fetch_failed"]
    assert s.skipped == sum(n for name, n in counts.items() if name.startswith("skipped_"))


def test_an_outage_is_one_line_that_counts_the_tracks_it_hit(
    edit_lib: Library, tmp_path: Path
) -> None:
    down = requests.exceptions.ConnectionError("refused")

    sweep(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=_plugin_answering({"15 Step": down, "Bodysnatchers": down, "Nude": down}),
        run=_open_run(),
    )

    [outage] = [row for row in item_rows() if row.kind == "connection"]
    assert outage.hits == 3


def test_an_outage_shows_even_when_another_source_had_the_lyrics(
    edit_lib: Library, tmp_path: Path
) -> None:
    class Genius(_LrclibByTitle):
        name = "genius"

    down = _LrclibByTitle({"Nude": requests.exceptions.ConnectionError("refused")})
    found = Genius({"Nude": Lyrics("Plain", "genius", "u")})

    sweep(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=lambda **_: _Plugin(down, found),
        run=_open_run(),
    )

    rows = {row.key: row for row in item_rows()}
    assert rows["conn:lrclib"].detail == "ConnectionError"
    [nude] = [row for row in rows.values() if row.label.endswith("Nude")]
    assert (nude.status, nude.detail) == ("plain", "genius")


def test_a_google_failure_is_stored_without_its_key(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """beets' own Google backend: its key is in the address the error quotes.

    The address itself is not stored either.
    """

    def refuse(
        _adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **_: Any
    ) -> requests.Response:
        response = requests.Response()
        response.status_code = 500
        response.reason = "Internal Server Error"
        response.url = request.url or ""
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", refuse)
    beets.config["lyrics"]["sources"].set(["google"])
    beets.config["lyrics"]["google_API_key"].set("AIzaNotARealKey-0123456789")
    masking.note("AIzaNotARealKey-0123456789")
    aid = _require_id(next(iter(edit_lib.albums())).id)

    sweep(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        album_id=aid,
        run=_open_run(),
    )

    rows = item_rows()
    assert [row.status for row in rows if row.kind == "track"] == ["fetch_failed"] * 3
    assert {row.detail for row in rows if row.kind == "track"} == {"google: HTTP 500"}
    assert [row.detail for row in rows if row.kind == "connection"] == ["HTTP 500"]


_SECRET_URL = "http://someuser:fakepass@host/api?key=fake-unknown-token"


def _refused() -> requests.HTTPError:
    response = requests.Response()
    response.status_code = 503
    return requests.HTTPError(f"503 Server Error for url: {_SECRET_URL}", response=response)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (_refused(), "HTTP 503"),
        (
            requests.ConnectionError(f"Max retries exceeded with url: {_SECRET_URL}"),
            "ConnectionError",
        ),
    ],
    ids=["status", "no-answer"],
)
def test_a_failed_source_is_stored_as_its_status_or_class(
    edit_lib: Library, tmp_path: Path, failure: requests.RequestException, reason: str
) -> None:
    """Nothing told the masker about these values, so masking cannot be what hides them."""
    sweep(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=_plugin_answering({"Nude": failure}),
        run=_open_run(),
    )

    failed = {row.kind: row.detail for row in item_rows() if row.result == "failed"}
    assert failed == {"connection": reason, "track": f"lrclib: {reason}"}


def test_the_run_closes_as_done(edit_lib: Library, tmp_path: Path) -> None:
    sweep(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=_plugin_answering({}),
        run=_open_run(),
    )

    assert (the_run().outcome, the_run().error) == ("done", None)


def test_the_run_closes_as_stopped(edit_lib: Library, tmp_path: Path) -> None:
    reg = _started()
    reg.request_stop()

    sweep(
        reg,
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=_plugin_answering({}),
        run=_open_run(),
    )

    assert (the_run().outcome, the_run().error) == ("stopped", None)


@pytest.mark.parametrize("stopped", [False, True])
def test_the_run_fails_when_the_job_crashes_after_it_finished(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stopped: bool
) -> None:
    """The job reads failed then (``SingleSlotRegistry.fail``), so the history must too."""
    monkeypatch.setattr(runner, "library_paths_context", _raises_on_exit)
    reg = _started()
    if stopped:
        reg.request_stop()

    sweep(
        reg,
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        make_plugin=_plugin_answering({}),
        run=_open_run(),
    )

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
            reg, _handle(edit_lib, tmp_path), delay=0.0, write=False, run=_pending_run()
        )

    assert "can't start new thread" in (reg.state().error or "")
    assert run_count() == 0  # the route writes it, off the event loop


def test_the_worker_thread_gets_the_run(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        LyricsBackfillRegistry, "spawn_worker", lambda _reg, target, *, name: target()
    )

    # An album that is not there has no tracks, so nothing is searched.
    runner.start_backfill(
        _started(),
        _handle(edit_lib, tmp_path),
        delay=0.0,
        write=False,
        album_id=999,
        run=_pending_run(),
    )

    assert the_run().outcome == "done"
