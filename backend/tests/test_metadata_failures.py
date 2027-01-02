"""What the import is told when a metadata source does not answer.

beets swallows the error and logs it, in one of two lines, so these drive the
INSTALLED beets: its own sources with every request failing, and a made-up source
that raises. A release that rewords a line fails here, rather than leaving the
history to say "no match" while a source was down.
"""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest
import requests
from beets import logging as beets_logging
from beets import metadata_plugins
from beets.autotag import AlbumInfo, TrackInfo
from beets.library import Item
from beetsplug.deezer import DeezerPlugin
from beetsplug.musicbrainz import MusicBrainzPlugin

from app.activity import store
from app.beets import metadata_failures
from app.beets.import_session import ImportBridge
from app.beets.library import LibraryHandle
from app.config import settings
from app.import_jobs.registry import ImportJobRegistry
from app.import_jobs.runner import BeetsImportRunner
from app.models.bank import BankApplyDirective
from app.models.import_api import ImportPhase
from app.models.import_models import ImportOptions
from tests.test_trash_manage import _tagged_flac


class DownPlugin(metadata_plugins.MetadataSourcePlugin):
    """A source whose album lookup fails for the albums named in ``fails_on``."""

    fails_on: str = ""

    def candidates(
        self, items: Sequence[Item], artist: str, album: str, va_likely: bool
    ) -> Iterable[AlbumInfo]:
        if self.fails_on in album:
            raise ConnectionError("name or service not known")
        return ()

    def item_candidates(self, item: Item, artist: str, title: str) -> Iterable[TrackInfo]:
        return ()

    def album_for_id(self, album_id: str) -> AlbumInfo | None:
        raise TimeoutError("read timed out\nafter 10 s")

    def track_for_id(self, track_id: str) -> TrackInfo | None:
        return None


@pytest.fixture
def down_source(monkeypatch: pytest.MonkeyPatch) -> DownPlugin:
    plugin = DownPlugin()
    _use(monkeypatch, plugin)
    return plugin


#: What an HTTP client's own error text can hold, and the history must not.
_ADDRESS = "https://fake-user:fake-password@example.invalid/ws/2/release?token=fake-token"


@pytest.fixture
def dead_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every request fails before it leaves the machine, as with no network."""

    def send(*_args: object, **_kwargs: object) -> requests.Response:
        raise requests.exceptions.ConnectionError(f"cannot reach {_ADDRESS}")

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)


@pytest.fixture
def busy_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every request is answered 503."""

    def send(
        _adapter: object, request: requests.PreparedRequest, **_kwargs: object
    ) -> requests.Response:
        response = requests.Response()
        response.status_code = 503
        response.url = _ADDRESS
        response.request = request
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)


def _use(monkeypatch: pytest.MonkeyPatch, *plugins: metadata_plugins.MetadataSourcePlugin) -> None:
    # Cached like the original, whose cache MusicDrop clears when it opens beets.
    found = functools.cache(lambda: list(plugins))
    monkeypatch.setattr(metadata_plugins, "find_metadata_source_plugins", found)


def _search() -> None:
    list(metadata_plugins.candidates([], "Artist", "Album", False))


_MBID = "6b0a2b3c-0000-4000-8000-000000000000"


@pytest.mark.usefixtures("dead_http")
def test_a_failed_name_search_is_reported_for_each_of_beets_own_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """beets logs these from a pool thread, not from the one that asked."""
    _use(monkeypatch, MusicBrainzPlugin(), DeezerPlugin())
    told: list[tuple[str, str]] = []

    with metadata_failures.watching(lambda source, reason: told.append((source, reason))):
        _search()

    assert sorted(told) == [("Deezer", "ConnectionError"), ("MusicBrainz", "ConnectionError")]


@pytest.mark.parametrize("lookup", ["name", "id"])
@pytest.mark.usefixtures("busy_http")
def test_a_source_that_answers_an_error_is_reported_by_its_status(
    lookup: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same reason from both of beets' lines."""
    _use(monkeypatch, MusicBrainzPlugin())
    told: list[tuple[str, str]] = []

    with metadata_failures.watching(lambda source, reason: told.append((source, reason))):
        if lookup == "name":
            _search()
        else:
            list(metadata_plugins.albums_for_ids([_MBID]))

    assert told == [("MusicBrainz", "HTTP 503")]


def _own_reports(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    """What the watcher itself logged: that it failed on a line."""
    return [r for r in caplog.records if r.name == "app.beets.metadata_failures"]


def _handlers() -> list[beets_logging.Handler]:
    return list(beets_logging.getLogger("beets").handlers)


@pytest.mark.usefixtures("down_source")
def test_a_raising_metadata_plugin_is_reported_by_source() -> None:
    told: list[tuple[str, str]] = []

    with metadata_failures.watching(lambda source, error: told.append((source, error))):
        _search()
        list(metadata_plugins.albums_for_ids(["an-id"]))

    assert told == [
        ("Down", "ConnectionError"),
        ("Down", "TimeoutError"),
    ]


@pytest.mark.usefixtures("down_source")
def test_a_failure_on_any_thread_is_reported() -> None:
    """The cost of hearing the pool threads: a review page's search counts too."""
    told: list[str] = []

    with metadata_failures.watching(lambda source, _reason: told.append(source)):
        other = threading.Thread(target=_search)
        other.start()
        other.join(timeout=10)
        assert not other.is_alive()

    assert told == ["Down"]


def test_other_lines_on_the_logger_are_not_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    told: list[str] = []
    log = beets_logging.getLogger("beets")

    with metadata_failures.watching(lambda source, _error: told.append(source)):
        log.error("state file could not be written: {}", "Error in 'Down.candidates': x")
        log.warning("Error in '{}.{}': {}", "Down", "candidates", OSError("only a warning"))
        log.error(OSError("logged as it is, with no message around it"))
        beets_logging.getLogger("beets.deezer").error("Error fetching data from {}: {}", "x", "y")
        assert told == []
        log.error("Error in '{}.{}': {}", "Down", "candidates", OSError("the control"))

    assert told == ["Down"]
    assert _own_reports(caplog) == []  # passed over, not failed on


@pytest.mark.usefixtures("down_source")
def test_the_watch_ends_on_every_way_out() -> None:
    told: list[str] = []
    before = _handlers()

    def run(fails: bool) -> None:
        with metadata_failures.watching(lambda source, _error: told.append(source)):
            assert len(_handlers()) == len(before) + 1
            if fails:
                raise RuntimeError("the import crashed")

    run(fails=False)
    assert _handlers() == before
    with pytest.raises(RuntimeError, match="the import crashed"):
        run(fails=True)
    assert _handlers() == before
    _search()
    assert told == []


@pytest.mark.usefixtures("down_source")
def test_a_failing_callback_does_not_fail_the_lookup(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(_source: str, _error: str) -> None:
        raise ValueError("a bug in the callback")

    with metadata_failures.watching(broken):
        _search()

    [report] = _own_reports(caplog)
    assert report.levelno == logging.ERROR
    assert report.exc_info
    assert str(report.exc_info[1]) == "a bug in the callback"
    # Not logging's own report: it goes past every handler, so nothing masks it.
    assert "--- Logging error ---" not in capsys.readouterr().err


def test_no_match_after_a_source_failure_says_so(
    beets_library: LibraryHandle, down_source: DownPlugin, tmp_path: Path
) -> None:
    down_source.fails_on = "Second"
    source = tmp_path / "incoming"
    for n, album in enumerate(("1 First", "2 Second", "3 Third"), start=1):
        for track in range(1, n + 1):
            _tagged_flac(
                source / album / f"0{track}.flac",
                artist="Artist",
                album=album,
                title=f"T{track}",
                track=track,
            )
    registry = ImportJobRegistry(runner=BeetsImportRunner(beets_library.lib))

    job_id = registry.start(str(source), options=ImportOptions(unattended=True))

    _wait_until_done(registry, job_id)
    assert _items() == [
        ("album:0", "Artist · 1 First", "attention", "no_match", None, 1),
        ("conn:Down", "Down", "failed", "connection_failed", "ConnectionError", 1),
        ("album:1", "Artist · 2 Second", "attention", "no_match_source_down", None, 1),
        # Once a source has failed, any later no-match may be its doing.
        ("album:2", "Artist · 3 Third", "attention", "no_match_source_down", None, 1),
    ]


@pytest.mark.usefixtures("dead_http")
def test_an_import_with_musicbrainz_down_says_so(
    beets_library: LibraryHandle, tmp_path: Path
) -> None:
    """The ordinary outage, whole: beets' own MusicBrainz, loaded as the app loads it."""
    source = tmp_path / "incoming"
    for album in ("1 First", "2 Second"):
        _tagged_flac(source / album / "01.flac", artist="Artist", album=album, title="T", track=1)
    registry = ImportJobRegistry(runner=BeetsImportRunner(beets_library.lib))

    _wait_until_done(registry, registry.start(str(source), options=ImportOptions(unattended=True)))

    assert _items() == [
        ("conn:MusicBrainz", "MusicBrainz", "failed", "connection_failed", "ConnectionError", 2),
        ("album:0", "Artist · 1 First", "attention", "no_match_source_down", None, 1),
        ("album:1", "Artist · 2 Second", "attention", "no_match_source_down", None, 1),
    ]


@pytest.mark.usefixtures("down_source")
def test_a_banked_release_that_could_not_be_fetched_says_so(
    beets_library: LibraryHandle, tmp_path: Path
) -> None:
    source = tmp_path / "incoming"
    _tagged_flac(source / "01.flac", artist="Artist", album="A", title="T", track=1)
    registry = ImportJobRegistry(runner=BeetsImportRunner(beets_library.lib))

    directive = BankApplyDirective(action="apply", search_id="an-id")
    _wait_until_done(registry, registry.start(str(source), directive=directive))

    assert _items() == [
        ("conn:Down", "Down", "failed", "connection_failed", "TimeoutError", 1),
        ("album:0", "Artist · A", "attention", "no_match_source_down", None, 1),
    ]


@pytest.mark.usefixtures("down_source")
def test_an_import_with_no_failure_callback_is_not_watched(
    beets_library: LibraryHandle, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a Trash restore is: the same session, on a bridge with no callbacks."""
    from app.beets.import_session import WebImportSession, run_import_worker

    watched: list[object] = []
    monkeypatch.setattr(metadata_failures, "watching", watched.append)
    source = tmp_path / "incoming"
    _tagged_flac(source / "A" / "01.flac", artist="Artist", album="A", title="T", track=1)
    bridge = ImportBridge()

    run_import_worker(
        WebImportSession(
            beets_library.lib, None, [str(source).encode()], None, bridge, unattended=True
        )
    )

    assert len(bridge.drain_outcomes()) == 1  # the control: it did run
    assert watched == []


def _items() -> list[tuple[object, ...]]:
    conn = store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with store._LOCK:
        return conn.execute(
            "SELECT key, label, result, status, detail, hits FROM item ORDER BY id"
        ).fetchall()


def _wait_until_done(registry: ImportJobRegistry, job_id: str) -> None:
    pause = threading.Event()
    for _ in range(1000):
        if registry.state(job_id).phase is ImportPhase.done:
            return
        pause.wait(0.01)
    raise TimeoutError(registry.state(job_id))
