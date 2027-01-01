"""What holds for every route that starts a job: where its history run is written.

Opening and closing a run waits for the store's lock and then for the disk, so on
the event loop it stops every other request. What each run is named, and what the
job writes into it, is tested beside its route and its runner.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Final, NamedTuple, NoReturn

import pytest
from beets.library import Item
from fastapi.testclient import TestClient

import app.artist_art_jobs.runner as art_runner
import app.lyrics_jobs.runner as lyrics_runner
from app.activity.recorder import Recorder
from app.api.albums import get_library
from app.api.artists import get_artist_art_write_toggle, get_artist_image_cache
from app.artwork.cache import ArtistImageCache
from app.artwork.toggle import ArtistArtWriteToggle
from app.beets.library import LibraryHandle
from app.config import settings
from app.jobs.base import SingleSlotRegistry
from app.library_busy import library_job_active
from app.main import app as real_app
from app.models.artist_art import ArtistArtOutcome
from tests._activity_rows import run_count, the_run

#: The one album these routes are asked about.
_ALBUM: Final = 1


class _Start(NamedTuple):
    path: str
    kind: str
    subject: str
    body: dict[str, str] | None = None


_STARTS: Final = [
    _Start("/api/disk-sync", "disk_sync", "Whole library"),
    _Start("/api/lyrics/backfill", "lyrics", "Whole library"),
    _Start(f"/api/albums/{_ALBUM}/lyrics/fetch", "lyrics", "Artist - Album"),
    _Start("/api/reorganize", "reorganize", "Whole library"),
    _Start(f"/api/albums/{_ALBUM}/reorganize", "reorganize", "Artist - Album"),
    _Start("/api/artists/art/backfill", "artist_art", "All artists"),
    _Start("/api/artists/art/apply?name=Artist", "artist_art", "Artist"),
    # Last, because it is refused otherwise: the rename is done by then.
    _Start(
        "/api/artists/rename",
        "artist_art",
        "New Name",
        {"name": "Artist", "new_name": "New Name"},
    ),
]

every_start = pytest.mark.parametrize("start", _STARTS, ids=lambda s: s.path)


@pytest.fixture
def starts(
    client: TestClient,
    beets_library: LibraryHandle,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    """Every job can start, and none asks another service. A server error is an answer."""
    track = tmp_path / "music" / "one.mp3"
    track.write_bytes(b"not audio")
    album = beets_library.lib.add_album(
        [Item(albumartist="Artist", album="Album", title="One", path=str(track).encode())]
    )
    assert album.id == _ALBUM

    async def no_image(_service: object, _bg: object, _lib: object, name: str, **_: object) -> Any:
        return ArtistArtOutcome(artist=name, status="skipped", written=0, dirs=1)

    monkeypatch.setattr(art_runner, "_default_fetch_one", no_image)
    monkeypatch.setattr(lyrics_runner, "collect_lyrics_units", lambda *_args: [])
    images = tmp_path / "artist-images"
    monkeypatch.setattr(settings, "artist_image_cache_dir", str(images))
    real_app.dependency_overrides[get_artist_image_cache] = lambda: ArtistImageCache(images)
    toggle = ArtistArtWriteToggle(tmp_path / "art.json", default=True)
    real_app.dependency_overrides[get_artist_art_write_toggle] = lambda: toggle
    real_app.dependency_overrides[get_library] = lambda: beets_library
    yield TestClient(real_app, raise_server_exceptions=False)
    real_app.dependency_overrides.clear()


class _Spawned:
    """The server's event loop, and the worker a start route spawned from it."""

    def __init__(self) -> None:
        self.reg: SingleSlotRegistry[Any] | None = None  # Any: each job type has its own state
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ended = threading.Event()


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> _Spawned:
    seen = _Spawned()
    spawn = SingleSlotRegistry.spawn_worker

    def spawn_watched(
        reg: SingleSlotRegistry[Any],  # Any: each job type has its own state
        target: Callable[[], None],
        *,
        name: str,
    ) -> None:
        def work() -> None:
            try:
                target()
            finally:
                seen.ended.set()

        seen.reg = reg
        seen.loop = asyncio.get_running_loop()
        spawn(reg, work, name=name)

    monkeypatch.setattr(SingleSlotRegistry, "spawn_worker", spawn_watched)
    return seen


@pytest.fixture
def writes(monkeypatch: pytest.MonkeyPatch) -> list[asyncio.AbstractEventLoop | None]:
    """The event loop each write to the store ran on, None off every loop."""
    loops: list[asyncio.AbstractEventLoop | None] = []
    use = Recorder._use

    def watched(recorder: Recorder, work: Any) -> Any:  # Any: passed through as it is
        try:
            loops.append(asyncio.get_running_loop())
        except RuntimeError:
            loops.append(None)
        return use(recorder, work)

    monkeypatch.setattr(Recorder, "_use", watched)
    return loops


def _refuse_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the job's own: the server under test needs its threads."""

    class Refused(threading.Thread):
        def start(self) -> NoReturn:
            raise RuntimeError("can't start new thread")

    class Threading:
        Thread = Refused
        Lock = staticmethod(threading.Lock)

    monkeypatch.setattr("app.jobs.base.threading", Threading)


@every_start
def test_the_run_is_written_off_the_event_loop(
    start: _Start,
    starts: TestClient,
    spawned: _Spawned,
    writes: list[asyncio.AbstractEventLoop | None],
) -> None:
    """Not "on no loop": artist art runs a loop of its own, on its own thread."""
    assert starts.post(start.path, json=start.body).status_code == 200
    assert spawned.ended.wait(10)

    run = the_run()
    assert (run.kind, run.trigger, run.subject) == (start.kind, "manual", start.subject)
    assert run.outcome == "done"
    assert spawned.loop is not None
    assert writes
    assert spawned.loop not in writes


@every_start
def test_the_run_is_open_before_the_job_does_anything(
    start: _Start, starts: TestClient, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One album can be the whole job, and a restart halfway must leave its run."""
    outcomes: list[str | None] = []
    monkeypatch.setattr(
        SingleSlotRegistry, "set_total", lambda _reg, _total: outcomes.append(the_run().outcome)
    )

    assert starts.post(start.path, json=start.body).status_code == 200
    assert spawned.ended.wait(10)

    assert outcomes == [None]


@every_start
def test_a_worker_that_cannot_start_leaves_no_run_and_frees_the_slot(
    start: _Start, starts: TestClient, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing ran. The answer and the job's own status already say why."""
    _refuse_threads(monkeypatch)

    answer = starts.post(start.path, json=start.body)

    assert (answer.status_code, answer.text) == (500, "Internal Server Error")
    assert run_count() == 0
    assert not library_job_active()
    assert spawned.reg is not None
    job = spawned.reg._job
    assert job is not None
    assert job.phase == "failed"
    assert job.error is not None
    assert job.error.startswith("could not start the musicdrop-")
    assert job.error.endswith(" worker: can't start new thread")


@pytest.mark.parametrize("start", _STARTS[:-1], ids=lambda s: s.path)
def test_a_start_refused_because_one_is_running_leaves_no_run(
    start: _Start, starts: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SingleSlotRegistry, "spawn_worker", lambda *_args, **_kwargs: None)
    started = starts.post(start.path, json=start.body)
    assert (started.status_code, started.json()["phase"]) == (200, "running")
    before = run_count()

    assert starts.post(start.path, json=start.body).status_code == 409

    assert run_count() == before


@every_start
def test_a_cancelled_request_never_keeps_the_slot_without_a_worker(
    start: _Start, starts: TestClient, spawned: _Spawned, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelled in the moment the slot is taken, which an await before the spawn would lose."""
    claim = SingleSlotRegistry._claim

    @contextmanager
    def claim_then_cancel(reg: SingleSlotRegistry[Any], message: str) -> Iterator[None]:
        with claim(reg, message):
            yield
        request = asyncio.current_task()
        assert request is not None
        request.cancel()

    monkeypatch.setattr(SingleSlotRegistry, "_claim", claim_then_cancel)

    # Whether the client still gets its answer is not what is tested.
    with suppress(BaseException):
        starts.post(start.path, json=start.body)

    assert spawned.ended.wait(10)
    assert the_run().outcome == "done"
