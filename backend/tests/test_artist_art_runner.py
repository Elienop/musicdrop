# tests/test_artist_art_runner.py
import json
import logging
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from beets.library import Library

import app.artist_art_jobs.runner as runner_module
from app.activity import store
from app.activity.recorder import RunHandle, get_recorder
from app.artist_art_jobs.registry import ArtistArtBackfillRegistry
from app.artist_art_jobs.runner import start_backfill, sweep_async
from app.artwork.cache import ArtistImageCache
from app.artwork.chained import ChainedArtistImageSource
from app.artwork.service import ImageMiss
from app.artwork.source import ResolvedImage, TransientSourceError
from app.beets.artist_art import get_artist_dirs
from app.config import settings
from app.import_jobs.history import PendingRun
from app.models.artist_art import ArtistArtBackfillStatus, ArtistArtOutcome


class _Lib:
    directory = Path("/music")


@pytest.mark.anyio
async def test_default_fetch_one_skips_background_fetch_when_present(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-force sweep must NOT hit fanart.tv when every artist folder already has
    an artist-background.* — resolve_background is an uncached API call + full image
    download that write_artist_art would then discard (skip-existing)."""
    import app.artist_art_jobs.runner as runner
    from app.beets.artist_art import write_artist_art

    name = str(next(iter(edit_lib.albums())).albumartist)
    write_artist_art(
        edit_lib,
        name,
        poster=None,
        background=(b"\xff\xd8\xff\x00", "image/jpeg"),
        force=True,
        trash=None,  # nothing exists yet, so nothing is replaced
    )
    monkeypatch.setattr(runner, "get_artist_mbid", lambda lib, n: "mbid-123")  # reach the bg branch

    calls = {"bg": 0}

    class _Service:
        async def look_up(self, n: str, *, get_mbid: Any) -> ImageMiss:
            get_mbid()
            return ImageMiss()

    class _BgSource:
        async def resolve_background(self, mbid: str) -> None:
            calls["bg"] += 1
            return None

    service: Any = _Service()  # duck-typed stub for ArtistImageService
    bg_source: Any = _BgSource()
    await runner._default_fetch_one(
        service, bg_source, edit_lib, name, force=False, resolve_trash=None
    )
    assert calls["bg"] == 0  # skipped the fanart download (background already on disk)

    calls["bg"] = 0
    await runner._default_fetch_one(
        service, bg_source, edit_lib, name, force=True, resolve_trash=None
    )
    assert calls["bg"] == 1  # force re-fetches


@pytest.mark.anyio
async def test_the_trash_store_is_taken_on_the_worker_for_each_artist(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``checked_store_dirs`` is a per-call check, so the job asks again per
    artist instead of carrying one answer from the start of the run: a Trash dir
    swapped for a symlink into the library mid-run would otherwise send the rest
    of the run's replaced art into the library. A refused answer (``None``)
    refuses the folder — nothing written, the curated file where it was."""
    import app.artist_art_jobs.runner as runner
    from app.beets.artist_art import get_artist_dirs

    name = str(next(iter(edit_lib.albums())).albumartist)
    curated = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    for d in get_artist_dirs(edit_lib, name):
        (d / "artist-poster.png").write_bytes(curated)
    monkeypatch.setattr(runner, "get_artist_mbid", lambda lib, n: None)

    class _Poster:
        async def look_up(self, n: str, *, get_mbid: Any) -> tuple[bytes, str]:
            return (b"\xff\xd8\xff new poster", "image/jpeg")

    asked: list[str] = []

    def resolve() -> None:
        asked.append(name)
        return None  # the store is refused right now

    service: Any = _Poster()  # duck-typed stub for ArtistImageService
    out = await runner._default_fetch_one(
        service, None, edit_lib, name, force=True, resolve_trash=resolve
    )

    assert asked == [name]  # asked by the job, right before the write
    assert (out.status, out.written) == ("failed", 0)
    for d in get_artist_dirs(edit_lib, name):
        assert (d / "artist-poster.png").read_bytes() == curated  # untouched
        assert not (d / "artist-poster.jpg").exists()


@pytest.mark.anyio
async def test_the_sweep_asks_for_the_trash_store_once_per_artist(
    rename_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the real ``_default_fetch_one``, over two artists: the resolver is
    asked again for the second, and its refusal applies to that artist alone.

    A memo of the first answer — anywhere between the endpoint and the write —
    would send the rest of the run's replaced art wherever the first artist's
    store pointed, including a Trash dir swapped for a symlink into the library
    after the run started.
    """
    import app.artist_art_jobs.runner as runner
    from app.beets.artist_art import ArtTrashStore, get_artist_dirs
    from tests.conftest import protected_for

    trash = tmp_path / "trash"
    trash.mkdir()  # the request's own check creates it before taking the identity
    store = ArtTrashStore(
        trash_dir=trash,
        origins_dir=tmp_path / "trash-origins",
        protected=protected_for(trash_dir=trash, origins_dir=tmp_path / "trash-origins"),
    )
    curated = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    folders = {n: get_artist_dirs(rename_lib, n) for n in ("Fayrouz", "Fairuz")}
    for dirs in folders.values():
        for d in dirs:
            (d / "artist-poster.png").write_bytes(curated)

    class _Poster:
        async def look_up(self, n: str, *, get_mbid: Any) -> tuple[bytes, str]:
            return (b"\xff\xd8\xff new poster", "image/jpeg")

    monkeypatch.setattr(runner, "get_artist_mbid", lambda lib, n: None)
    monkeypatch.setattr(runner, "build_source_chain", lambda client, s: None)
    monkeypatch.setattr(runner, "build_fanart_background_source", lambda client, s: None)
    monkeypatch.setattr(runner, "ArtistImageService", lambda **kw: _Poster())

    asked: list[int] = []

    def resolve() -> ArtTrashStore | None:
        asked.append(1)
        return store if len(asked) == 1 else None  # refused from the second artist on

    reg = ArtistArtBackfillRegistry()
    reg.start(force=True)
    await sweep_async(
        reg,
        rename_lib,
        cache_dir=tmp_path / "cache",
        settings=settings,
        delay=0,
        force=True,
        resolve_trash=resolve,
        names=["Fayrouz", "Fairuz"],
    )

    assert len(asked) == 2  # once per artist, not once per run
    state = reg.state()
    assert (state.written, state.failed) == (1, 1)
    first = folders["Fayrouz"][0]
    assert (first / "artist-poster.jpg").read_bytes() == b"\xff\xd8\xff new poster"
    assert not (first / "artist-poster.png").exists()  # replaced, and in Trash
    second = folders["Fairuz"][0]
    assert (second / "artist-poster.png").read_bytes() == curated  # untouched
    assert not (second / "artist-poster.jpg").exists()  # nothing written
    # one container, the first artist's — the refused artist got none
    assert [p.name for p in store.trash_dir.iterdir()] == ["Fayrouz - artist art"]


@pytest.mark.anyio
async def test_sweep_records_and_finishes() -> None:
    reg = ArtistArtBackfillRegistry()
    reg.start(force=True)
    seen: list[str] = []

    async def fake_fetch(name: str) -> ArtistArtOutcome:
        seen.append(name)
        return ArtistArtOutcome(artist=name, status="written", written=2, dirs=1)

    await sweep_async(
        reg,
        _Lib(),
        cache_dir=Path("/tmp/x"),
        settings=settings,
        delay=0,
        force=True,
        names=["A", "B"],
        fetch_one=fake_fetch,
    )
    assert seen == ["A", "B"]
    st = reg.state()
    assert (st.phase, st.processed, st.written) == ("done", 2, 2)


@pytest.mark.anyio
async def test_sweep_fires_on_complete_when_done() -> None:
    reg = ArtistArtBackfillRegistry()
    reg.start(force=True)
    fired: list[bool] = []

    async def fake_fetch(name: str) -> ArtistArtOutcome:
        return ArtistArtOutcome(artist=name, status="written", written=1, dirs=1)

    await sweep_async(
        reg,
        _Lib(),
        cache_dir=Path("/tmp/x"),
        settings=settings,
        delay=0,
        force=True,
        names=["A", "B"],
        fetch_one=fake_fetch,
        on_complete=lambda: fired.append(True),
    )
    assert reg.state().phase == "done"
    assert fired == [True]  # SSE repaint fired exactly once on completion


@pytest.mark.anyio
async def test_sweep_fires_on_complete_on_failure() -> None:
    reg = ArtistArtBackfillRegistry()
    reg.start(force=True)
    fired: list[bool] = []

    async def boom(name: str) -> ArtistArtOutcome:
        raise RuntimeError("kaboom")

    await sweep_async(
        reg,
        _Lib(),
        cache_dir=Path("/tmp/x"),
        settings=settings,
        delay=0,
        force=True,
        names=["A"],
        fetch_one=boom,
        on_complete=lambda: fired.append(True),
    )
    assert reg.state().phase == "failed"
    assert fired == [True]  # fires on the fail path too


@pytest.mark.anyio
async def test_sweep_crash_is_logged_once_with_its_traceback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    reg = ArtistArtBackfillRegistry()
    reg.start(force=True)
    crash = RuntimeError("kaboom")

    async def boom(name: str) -> ArtistArtOutcome:
        raise crash

    with caplog.at_level(logging.ERROR):
        await sweep_async(
            reg,
            _Lib(),
            cache_dir=Path("/tmp/x"),
            settings=settings,
            delay=0,
            force=True,
            names=["A"],
            fetch_one=boom,
        )
    s = reg.state()
    assert (s.phase, s.error) == ("failed", "kaboom")
    [record] = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert (record.name, record.levelname) == ("app.artist_art_jobs.runner", "ERROR")
    assert record.getMessage() == "artist art backfill crashed"
    assert record.exc_info
    assert record.exc_info[1] is crash  # the traceback of THIS crash


@pytest.mark.anyio
async def test_sweep_honors_stop() -> None:
    reg = ArtistArtBackfillRegistry()
    reg.start(force=False)

    async def fake_fetch(name: str) -> ArtistArtOutcome:
        reg.request_stop()
        return ArtistArtOutcome(artist=name, status="skipped", written=0, dirs=1)

    await sweep_async(
        reg,
        _Lib(),
        cache_dir=Path("/tmp/x"),
        settings=settings,
        delay=0,
        force=False,
        names=["A", "B", "C"],
        fetch_one=fake_fetch,
    )
    assert reg.state().phase == "stopped"
    assert reg.state().processed == 1  # stopped after the first


# --- The history the job writes ---------------------------------------------

_JPEG = ResolvedImage(data=b"\xff\xd8\xff poster", content_type="image/jpeg")
#: What the chain raises for one or more failed sources; each source's own text
#: only reaches the log.
_CHAIN_ERROR = "all artist-image sources failed or returned no match"
_CONNECTION = (
    "conn:Artist images",
    "connection",
    "Artist images",
    "failed",
    "connection_failed",
)


@dataclass
class _Posters:
    """One poster source. An artist it has no answer for is a confirmed no-match."""

    answers: dict[str, ResolvedImage | Exception] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)

    async def resolve(self, name: str, *, mbid: str | None = None) -> ResolvedImage | None:
        self.asked.append(name)
        answer = self.answers.get(name)
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class _Backgrounds:
    answer: ResolvedImage | Exception | None = None

    async def resolve_background(self, mbid: str) -> ResolvedImage | None:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _sql(statement: str) -> list[tuple[Any, ...]]:
    """Run one statement on the recorder's own connection; the store allows no second."""
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with store._LOCK:
        return conn.execute(statement).fetchall()


def _items() -> list[tuple[Any, ...]]:
    return _sql("SELECT key, kind, label, result, status, detail, hits FROM item ORDER BY id")


def _run_row() -> tuple[str | None, str | None, dict[str, int]]:
    """How the newest run ended: outcome, error and counts."""
    outcome, error, counts = _sql(
        "SELECT outcome, error, counts_json FROM run ORDER BY id DESC LIMIT 1"
    )[0]
    return outcome, error, json.loads(counts) if counts else {}


def _pending_run() -> PendingRun:
    """A run as a route hands it over: the worker opens it."""
    return PendingRun("artist_art", trigger="manual", subject="All artists")


def _open_run() -> RunHandle:
    return get_recorder().open_run("artist_art", trigger="manual", subject="All artists")


@pytest.fixture
def sweep(
    rename_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Any:  # a local async callable
    """The real job over ``rename_lib`` (Fayrouz and Fairuz), with only the sources faked."""

    async def run(
        names: list[str],
        posters: _Posters,
        backgrounds: _Backgrounds | None = None,
        *,
        force: bool = False,
    ) -> ArtistArtBackfillStatus:
        monkeypatch.setattr(runner_module, "get_artist_mbid", lambda lib, n: "mbid")
        monkeypatch.setattr(
            runner_module, "build_source_chain", lambda c, s: ChainedArtistImageSource([posters])
        )
        monkeypatch.setattr(
            runner_module, "build_fanart_background_source", lambda c, s: backgrounds
        )
        reg = ArtistArtBackfillRegistry()
        reg.start(force=force)
        await sweep_async(
            reg,
            rename_lib,
            cache_dir=tmp_path / "cache",
            settings=settings,
            delay=0,
            force=force,
            names=names,
            run=_open_run(),
        )
        return reg.state()

    return run


@pytest.mark.anyio
async def test_a_transient_source_error_is_a_failed_item_and_one_connection_row(
    sweep: Any,
) -> None:
    down = TransientSourceError("Deezer search failed: timed out")

    await sweep(["Fayrouz", "Fairuz"], _Posters({"Fayrouz": down, "Fairuz": down}))

    assert _items() == [
        (*_CONNECTION, _CHAIN_ERROR, 2),
        ("artist:Fayrouz", "artist", "Fayrouz", "failed", "source_failed", _CHAIN_ERROR, 1),
        ("artist:Fairuz", "artist", "Fairuz", "failed", "source_failed", _CHAIN_ERROR, 1),
    ]
    assert _run_row() == ("done", None, {"source_failed": 2, "connection_failed": 1})


@pytest.mark.anyio
async def test_a_fresh_negative_reads_not_retried_never_no_image(sweep: Any) -> None:
    """The second run meets the marker the first one's source error left."""
    posters = _Posters({"Fayrouz": TransientSourceError("down")})
    await sweep(["Fayrouz"], posters)

    await sweep(["Fayrouz"], posters)

    assert posters.asked == ["Fayrouz"]  # the second run asked nothing
    assert _sql("SELECT run_id, result, status, detail FROM item WHERE kind = 'artist'") == [
        (1, "failed", "source_failed", _CHAIN_ERROR),
        (2, "ok", "not_retried", None),
    ]
    assert _sql("SELECT run_id FROM item WHERE kind = 'connection'") == [(1,)]


@pytest.mark.anyio
async def test_no_image_is_listed_and_still_counts_as_skipped_in_the_job_totals(
    sweep: Any, tmp_path: Path
) -> None:
    ArtistImageCache(tmp_path / "cache").store_negative("Fairuz", ttl_seconds=3600)

    state = await sweep(["Fayrouz", "Fairuz", "No Folder"], _Posters())

    assert (state.processed, state.written, state.skipped, state.failed) == (3, 0, 3, 0)
    assert _items() == [
        ("artist:Fayrouz", "artist", "Fayrouz", "ok", "no_image", None, 1),
        ("artist:Fairuz", "artist", "Fairuz", "ok", "not_retried", None, 1),
    ]
    assert _run_row() == ("done", None, {"no_image": 1, "not_retried": 1, "skipped": 1})


@pytest.mark.anyio
async def test_a_written_artist_lists_its_file_count_and_one_that_had_art_is_only_counted(
    sweep: Any,
) -> None:
    posters = _Posters({"Fayrouz": _JPEG, "Fairuz": _JPEG})
    await sweep(["Fairuz"], posters)

    state = await sweep(["Fayrouz", "Fairuz"], posters, _Backgrounds(_JPEG))
    await sweep(["Fayrouz", "Fairuz"], posters, _Backgrounds(_JPEG))

    assert (state.written, state.skipped) == (2, 0)
    assert _sql("SELECT run_id, label, result, status, detail FROM item") == [
        (1, "Fairuz", "ok", "written", "1 file"),
        (2, "Fayrouz", "ok", "written", "2 files"),
        (2, "Fairuz", "ok", "written", "1 file"),
    ]
    assert _run_row() == ("done", None, {"skipped": 2})


@pytest.mark.anyio
async def test_a_background_error_is_never_no_image(sweep: Any) -> None:
    """The background is fetched apart from the poster and its error was dropped."""
    down = TransientSourceError("fanart.tv request failed: timed out")

    await sweep(["Fayrouz"], _Posters(), _Backgrounds(down))

    assert [(i[4], i[5], i[6]) for i in _items()] == [
        ("connection_failed", str(down), 1),
        ("source_failed", str(down), 1),
    ]


_SECRET_URL = "http://someuser:fakepass@host/v3?api_key=fake-unknown-token"


def _refused() -> httpx.HTTPStatusError:
    """Nothing tells the masker these values, so masking cannot be what hides them."""
    request = httpx.Request("GET", _SECRET_URL)
    return httpx.HTTPStatusError(
        f"Client error '401 Unauthorized' for url '{_SECRET_URL}'",
        request=request,
        response=httpx.Response(401, request=request),
    )


def _source_error(text: str, cause: Exception) -> TransientSourceError:
    """As a source raises it: its own words, the client's text, and the cause."""
    error = TransientSourceError(f"{text}: {cause}")
    error.__cause__ = cause
    return error


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (_refused(), "fanart.tv error: HTTP 401"),
        (httpx.ConnectTimeout(f"timed out: {_SECRET_URL}"), "fanart.tv error: ConnectTimeout"),
        # Not a client's text: this one is ours and says what happened.
        (ValueError("not a public address"), "fanart.tv error: not a public address"),
    ],
    ids=["status", "no-answer", "our-own-refusal"],
)
async def test_a_background_failure_is_stored_without_the_clients_text(
    sweep: Any, cause: Exception, reason: str
) -> None:
    down = _source_error("fanart.tv error", cause)

    await sweep(["Fayrouz"], _Posters(), _Backgrounds(down))

    assert [(i[4], i[5]) for i in _items()] == [
        ("connection_failed", reason),
        ("source_failed", reason),
    ]


@pytest.mark.anyio
async def test_an_artist_whose_two_lookups_failed_is_one_hit_with_both_reasons(
    sweep: Any,
) -> None:
    posters = _Posters({"Fayrouz": TransientSourceError("down")})

    await sweep(["Fayrouz"], posters, _Backgrounds(TransientSourceError("fanart.tv is down")))

    both = f"{_CHAIN_ERROR}; fanart.tv is down"
    assert [(i[4], i[5], i[6]) for i in _items()] == [
        ("connection_failed", both, 1),
        ("source_failed", both, 1),
    ]


@pytest.mark.anyio
async def test_a_background_error_after_a_poster_landed_is_written_plus_the_connection(
    sweep: Any,
) -> None:
    posters = _Posters({"Fayrouz": _JPEG})
    down = _Backgrounds(TransientSourceError("fanart.tv is down"))

    await sweep(["Fayrouz"], posters, down)
    await sweep(["Fayrouz"], posters, down)

    assert _sql("SELECT run_id, status, detail FROM item ORDER BY id") == [
        (1, "connection_failed", "fanart.tv is down"),
        (1, "written", "1 file"),
        # The poster is already there now, so the error is all this run did.
        (2, "connection_failed", "fanart.tv is down"),
        (2, "source_failed", "fanart.tv is down"),
    ]


@pytest.mark.anyio
async def test_an_artist_without_a_folder_is_only_counted_and_its_source_error_kept(
    sweep: Any,
) -> None:
    await sweep(["No Folder"], _Posters({"No Folder": TransientSourceError("down")}))

    assert [i[4] for i in _items()] == ["connection_failed"]
    assert _run_row() == ("done", None, {"skipped": 1, "connection_failed": 1})


@pytest.mark.anyio
async def test_a_failed_write_is_a_failed_item(sweep: Any, rename_lib: Library) -> None:
    """Forced with no Trash store: the existing poster cannot be moved aside."""
    for folder in get_artist_dirs(rename_lib, "Fayrouz"):
        (folder / "artist-poster.png").write_bytes(b"curated")

    state = await sweep(["Fayrouz"], _Posters({"Fayrouz": _JPEG}), force=True)

    assert state.failed == 1
    assert _items() == [
        (
            "artist:Fayrouz",
            "artist",
            "Fayrouz",
            "failed",
            "failed",
            "Not every file could be written (0 written). The log has the reason.",
            1,
        )
    ]


async def _skipped(name: str) -> ArtistArtOutcome:
    return ArtistArtOutcome(artist=name, status="skipped", written=0, dirs=1)


async def _sweep_closing(reg: ArtistArtBackfillRegistry, **kwargs: Any) -> None:
    reg.start(force=False)
    await sweep_async(
        reg,
        _Lib(),
        cache_dir=Path("/tmp/x"),
        settings=settings,
        delay=0,
        force=False,
        run=_open_run(),
        **kwargs,
    )


@pytest.mark.anyio
async def test_a_stopped_job_closes_its_run_as_stopped() -> None:
    reg = ArtistArtBackfillRegistry()

    async def stop_after_one(name: str) -> ArtistArtOutcome:
        reg.request_stop()
        return await _skipped(name)

    await _sweep_closing(reg, names=["A", "B"], fetch_one=stop_after_one)

    assert _run_row()[:2] == ("stopped", None)


@pytest.mark.anyio
@pytest.mark.parametrize("message", ["kaboom", ""])
async def test_a_crashed_job_closes_its_run_with_the_jobs_own_error(message: str) -> None:
    reg = ArtistArtBackfillRegistry()

    async def boom(name: str) -> ArtistArtOutcome:
        raise RuntimeError(message)

    await _sweep_closing(reg, names=["A"], fetch_one=boom)

    assert reg.state().error == (message or "RuntimeError")
    assert _run_row()[:2] == ("failed", reg.state().error)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("crash", "reason"),
    [(_refused(), "HTTP 401"), (httpx.InvalidURL(f"bad: {_SECRET_URL}"), "InvalidURL")],
    ids=["status", "bad-address"],
)
async def test_a_job_a_request_crashed_is_stored_without_the_clients_text(
    crash: Exception, reason: str
) -> None:
    """The page keeps the text it has always shown."""
    reg = ArtistArtBackfillRegistry()

    async def boom(name: str) -> ArtistArtOutcome:
        raise crash

    await _sweep_closing(reg, names=["A"], fetch_one=boom)

    assert reg.state().error == str(crash)
    assert _run_row()[:2] == ("failed", reason)


@pytest.mark.anyio
async def test_a_roster_that_cannot_be_read_closes_the_run_as_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unreadable(lib: object) -> list[object]:
        raise RuntimeError("no library")

    monkeypatch.setattr(runner_module, "list_artists", unreadable)

    await _sweep_closing(ArtistArtBackfillRegistry())

    assert _run_row()[:2] == ("failed", "no library")


@pytest.mark.anyio
async def test_a_crash_after_the_last_artist_is_not_recorded_as_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The HTTP client closes after the loop finished the job, and can still raise."""

    async def refuse(*_: object) -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(httpx.AsyncClient, "__aexit__", refuse)
    reg = ArtistArtBackfillRegistry()

    await _sweep_closing(reg, names=[])

    assert (reg.state().phase, reg.state().error) == ("failed", "close failed")
    assert _run_row()[:2] == ("failed", "close failed")


@pytest.mark.anyio
async def test_the_run_is_closed_before_open_tabs_are_told() -> None:
    seen: list[str | None] = []

    await _sweep_closing(
        ArtistArtBackfillRegistry(),
        names=["A"],
        fetch_one=_skipped,
        on_complete=lambda: seen.append(_run_row()[0]),
    )

    assert seen == ["done"]


def test_a_worker_that_cannot_start_leaves_the_run_to_the_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    reg = ArtistArtBackfillRegistry()
    reg.start(force=False)
    run = _pending_run()
    monkeypatch.setattr(threading.Thread, "start", refuse)

    with pytest.raises(RuntimeError, match="can't start new thread"):
        start_backfill(
            reg,
            _Lib(),
            cache_dir=Path("/tmp/x"),
            settings=settings,
            delay=0,
            force=False,
            run=run,
        )

    error = reg.state().error
    assert error is not None
    assert "can't start new thread" in error
    assert _sql("SELECT * FROM run") == []  # the route writes it, off the event loop


def test_the_started_worker_writes_into_the_run_it_was_given(
    edit_lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``start_backfill`` hands the run on to the sweep on its own line, off-thread."""
    monkeypatch.setattr(
        runner_module, "build_source_chain", lambda c, s: ChainedArtistImageSource([_Posters()])
    )
    monkeypatch.setattr(runner_module, "build_fanart_background_source", lambda c, s: None)
    finished = threading.Event()
    reg = ArtistArtBackfillRegistry()
    reg.start(force=False)

    start_backfill(
        reg,
        edit_lib,
        cache_dir=tmp_path / "cache",
        settings=settings,
        delay=0,
        force=False,
        artist="No Folder",
        on_complete=finished.set,
        run=_pending_run(),
    )

    assert finished.wait(10)
    assert _run_row() == ("done", None, {"skipped": 1})
