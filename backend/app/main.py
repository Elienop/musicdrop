import asyncio
import logging
import os
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import library_busy
from app.activity import masking
from app.activity.log_file import close_log_file, open_log_file
from app.activity.log_safety import protect_container_output
from app.activity.recorder import get_recorder, reset_recorder
from app.activity.store import close_connections
from app.api.acquisition import router as acquisition_router
from app.api.activity import router as activity_router
from app.api.albums import router as albums_router
from app.api.artists import router as artists_router
from app.api.auth import router as auth_router
from app.api.bank import get_bank_dir
from app.api.bank import router as bank_router
from app.api.browse import router as browse_router
from app.api.config_ import router as config_router
from app.api.disk_sync import router as disk_sync_router
from app.api.duplicates import router as duplicates_router
from app.api.events import router as events_router
from app.api.find import router as find_router
from app.api.folders import router as folders_router
from app.api.health import router as health_router
from app.api.import_ import router as import_router
from app.api.lyrics import router as lyrics_router
from app.api.playlists import router as playlists_router
from app.api.plex import router as plex_router
from app.api.reorganize import router as reorganize_router
from app.api.search import router as search_router
from app.api.slskd import router as slskd_router
from app.api.soulseek import router as soulseek_router
from app.api.sources import router as sources_router
from app.api.stats import router as stats_router
from app.api.trash import router as trash_router
from app.api.yubal import router as yubal_router
from app.artwork.cache import ArtistImageCache
from app.artwork.cover_thumbs import CoverThumbCache
from app.artwork.factory import ArtistImageSources, build_artist_image_sources
from app.artwork.filler import ArtistImageFiller
from app.artwork.rate_limit import TokenBucketLimiter
from app.artwork.service import ArtistImageService
from app.artwork.toggle import ArtistArtWriteToggle, ArtistImageToggle
from app.auth.gate import SessionGateMiddleware, boot_auth_posture
from app.auth.session import load_or_create_session_secret, session_secret_path
from app.bank.store import reconcile_interrupted
from app.beets.library import LibraryHandle, close_library
from app.beets.log_output import wire_beets_log_output
from app.beets.setup import CONFIG_ERRORS, setup_beets
from app.beets.store_layout import StoreLayoutError, checked_store_dirs
from app.body_limit import BodySizeLimitMiddleware
from app.config import (
    ACTIVITY_STORE,
    resolve_artist_image_cache_dir,
    resolve_cover_thumb_cache_dir,
    settings,
    store_dir,
)
from app.events.emit import emit_art_changed
from app.host_guard import HostGuardMiddleware, resolve_allowed_hosts
from app.openapi_overlay import overlay_middleware_responses
from app.origin_guard import OriginGuardMiddleware, resolve_extra_origins
from app.playlists.store import get_playlists_dir
from app.security_headers import SecurityHeadersMiddleware
from app.static_files import mount_static
from app.wire import SurrogateSafeJSONResponse, install_wire_safety

# Shutdown grace: after the inbox drain is stopped, poll the import slot for up
# to TICKS * INTERVAL seconds (~5s) so an import already in flight gets a
# best-effort moment to release the slot (commit its DB row) before we close the
# library's SQLite connection. The beets worker runs on its own daemon thread we
# cannot join, so this only narrows — never eliminates — the shutdown race.
_SHUTDOWN_IMPORT_DRAIN_TICKS = 50
_SHUTDOWN_IMPORT_DRAIN_INTERVAL = 0.1


def _resolve_library() -> LibraryHandle:
    """Run beets' startup and return the opened library handle.

    Delegates to setup_beets, which mirrors beets' own _setup: ensure BEETSDIR
    exists, copy the starter config.yaml on first run, read it with confuse,
    load the plugins listed in the user's config, then open the library with
    path formats + replacements and fire library_opened. Always returns a
    handle (the dir/file are created if missing). Sync helper: runs once at
    startup (cold path).
    """
    return setup_beets(
        settings.beets_dir,
        # static_dir doubles as the "running from the image" marker.
        container_music_default=bool(settings.static_dir),
    )


#: What beets' own startup raises for a value it cannot open, measured on this
#: tree by calling ``setup_beets`` directly: ``sqlite3.OperationalError`` for a
#: ``library:`` that is a symlink loop, ``ValueError`` for one holding a NUL, and
#: ``RuntimeError`` from ``Path.resolve`` for a ``MUSICDROP_BEETS_DIR`` that is a
#: symlink loop. Each already failed CLOSED; what was missing was the one
#: level-tagged line naming a setting that the layout gate below prints.
_BEETS_STARTUP_FAILED = (OSError, RuntimeError, ValueError, sqlite3.Error)

#: uvicorn's own error logger; ``_boot_log`` below says why app records go there.
_UVICORN_ERROR_LOGGER = "uvicorn.error"


def _boot_log() -> logging.Logger:
    """The logger a refusal to start goes to.

    ``uvicorn.error`` and not this module's own: under the Dockerfile CMD an
    app-namespace record reaches stderr only through logging's ``lastResort``
    handler, with no level tag — and the operator grepping for why the process
    died has only ``docker logs``.
    """
    return logging.getLogger(_UVICORN_ERROR_LOGGER)


def wire_app_log_namespace() -> None:
    """Give the ``app.*`` loggers the handler uvicorn writes its own records on.

    Under the shipped CMD (``Dockerfile``, no ``--log-config``) uvicorn
    configures only ``uvicorn``/``uvicorn.error``/``uvicorn.access`` and leaves
    root at WARNING with no handler, so every ``app.*`` record reached stderr
    through logging's ``lastResort``: no level, no timestamp, no logger name -
    and INFO dropped entirely. ``_boot_log`` works around it for boot refusals
    by logging to ``uvicorn.error``; this is the same fix for the namespace.

    The ``uvicorn``/``uvicorn.error`` pair ONLY, and the walk STOPS there
    (measured: ``uvicorn.error`` carries no handler of its own - it propagates
    to ``uvicorn``, which owns the one that prints, so reading
    ``getLogger("uvicorn.error").handlers`` finds nothing and this no-ops).
    Not ``uvicorn.access``, whose formatter reads each record's args as the
    access tuple and would raise on an ordinary one; and never root, which off
    uvicorn is where pytest's own capture handlers live.

    What arrives is uvicorn's own line, ``<LEVEL>: <message>`` - its formatter
    prints no logger name, so an app record reads exactly like uvicorn's. That
    is the same trade the ``operator_logger`` convention already makes; a
    name-carrying format would mean a second formatter, not this handler.

    Propagation stays on: root has no handler under that config, so nothing
    double-prints, and ``caplog`` (a root handler) keeps seeing app records.
    Adding each handler at most once makes repeat calls (a second app in one
    test process) idempotent.

    Does NOTHING when uvicorn's loggers have no handler, which is every run
    that is not under uvicorn (pytest, another ASGI server): nothing is touched
    and ``lastResort`` behaves exactly as before.
    """
    handlers: list[logging.Handler] = []
    for name in (_UVICORN_ERROR_LOGGER, "uvicorn"):
        source = logging.getLogger(name)
        handlers.extend(h for h in source.handlers if h not in handlers)
        if not source.propagate:
            break
    if not handlers:
        return
    app_logger = logging.getLogger("app")
    for handler in handlers:
        if handler not in app_logger.handlers:
            app_logger.addHandler(handler)
    # Without this the effective level is root's WARNING and INFO stays dropped
    # even with a handler attached. uvicorn's own, so ``--log-level`` carries.
    app_logger.setLevel(logging.getLogger(_UVICORN_ERROR_LOGGER).getEffectiveLevel())


def _refuse_boot(message: str, *args: object) -> None:
    """The one ERROR line a refusal to start writes: which setting, and why.

    ERROR and not ``.exception()``. Every caller re-raises, and Starlette sends
    the traceback on as the ``lifespan.startup.failed`` message for uvicorn to
    print — so ``.exception()`` here put the SAME traceback in the operator's
    console twice on every refused boot. One line naming the setting, one
    traceback, and it is the lifespan's.
    """
    _boot_log().error(message, *args)


def _refusal_with_leftovers(refusal: str, handle: LibraryHandle) -> str:
    """The refusal, with where this start already wrote folded into its last sentence.

    beets' startup runs first — it is what supplies the ``directory:`` and
    ``library:`` this check compares — so this is the earliest honest point. Two
    directories, not a file list: a refused ``MUSICDROP_BEETS_DIR=<music>`` left
    13 files in the music library, a refused ``library: trash/library.db`` left
    12 under Trash. ``repr``, like every other path this module logs.

    A clause on the refusal's own fix sentence rather than a fourth sentence,
    which is what put this line past the three the operator reads.
    """
    db_dir = Path(os.fsdecode(handle.lib.path)).parent
    places = sorted({str(handle.beets_dir), str(db_dir)})
    where = ", ".join(repr(p) for p in places)
    return f"{refusal.rstrip().removesuffix('.')}; files this start created may be in {where}."


def _build_artist_image_service(
    cache: ArtistImageCache,
    is_enabled: Callable[[], bool],
    sources: ArtistImageSources,
) -> ArtistImageService:
    limiter = TokenBucketLimiter(
        rate_per_sec=settings.artist_image_rate_per_sec,
        max_concurrency=settings.artist_image_max_concurrency,
    )
    return ArtistImageService(
        # The chain wraps the registry's instances: the manual per-source fetch
        # addresses the SAME objects, so credentials and Spotify's token cache
        # exist exactly once. Taking the registry as a parameter (rather than
        # building one here) is what makes a second construction impossible.
        source=sources.chain(),
        cache=cache,
        limiter=limiter,
        is_enabled=is_enabled,
        negative_ttl_seconds=settings.artist_image_negative_ttl_seconds,
        transient_ttl_seconds=settings.artist_image_transient_ttl_seconds,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # FIRST, so every record below reaches the operator level-tagged rather
    # than through ``lastResort`` (see the helper). No-op off uvicorn.
    wire_app_log_namespace()
    # And beets' own records, which an import would otherwise silence.
    wire_beets_log_output()
    # Before beets opens: a plugin that fails to load is logged with its traceback.
    protect_container_output()
    # Open the beets library once at startup (a SQLite connection we keep for
    # the process lifetime) and close it on shutdown. setup_beets always returns
    # a handle — missing BEETSDIR / config.yaml are created from the starter —
    # so there is no "library disabled" branch in production.
    #
    # The ``except`` is here because this runs BEFORE the layout gate below and
    # can fail on the same class of operator input: a value beets cannot open
    # used to leave a bare traceback with no line saying which setting to look
    # at. It re-raises — the process still does not come up — and only adds the
    # line, through ``_refuse_boot``, which is where the traceback's one owner
    # is written down.
    try:
        handle = _resolve_library()
    except CONFIG_ERRORS as exc:
        # ``%r`` of the exception: a YAML error's own text spans several lines.
        # "or one of its includes": beets' read follows ``include:``, so a typed
        # value or a skipped include can be the fault. "cannot be used", not
        # "beets rejected": MusicDrop refuses some includes beets would load.
        _refuse_boot(
            "refusing to start: config.yaml or one of its includes under %s=%r"
            " cannot be used (%r). Fix it.",
            "MUSICDROP_BEETS_DIR",
            settings.beets_dir,
            exc,
        )
        raise
    except _BEETS_STARTUP_FAILED as exc:
        _refuse_boot(
            "refusing to start: beets could not open the library under %s=%r. %s: %s."
            " Check `library:` and `directory:` in that directory's config.yaml.",
            "MUSICDROP_BEETS_DIR",
            settings.beets_dir,
            type(exc).__name__,
            exc,
        )
        raise

    # Every source. Opening beets has already told the masker beets' own credentials.
    masking.refresh()

    # Before ANYTHING is attached or started: refuse to come up on a refused
    # store layout (see app/beets/store_layout.py for the table). Here as well as
    # at the use sites, not instead of them — what the configured strings resolve
    # to moves after boot, which is why the same check runs at every destructive
    # route and job. This one is what keeps the process from serving at all.
    # Logged through ``uvicorn.error`` (see ``_boot_log``). ERROR, not WARNING —
    # the process does not come up, and the operator grepping for the reason
    # after "Application startup failed" must find a line whose level says so.
    #
    # The PAIR it returns is what the import registry is handed below, so the
    # boot gate and the values the process actually runs on come from one call.
    # Taking them from the bare resolvers afterwards, as this did, left a window
    # where a Trash swapped between the two reached ``attach_library`` unchecked.
    try:
        boot_trash_dir, boot_origins_dir = checked_store_dirs(settings, handle)
    except StoreLayoutError as exc:
        _refuse_boot("refusing to start: %s", _refusal_with_leftovers(str(exc), handle))
        # Give back the SQLite connection ``_resolve_library`` just opened. The
        # raise below skips the ``finally`` teardown further down (it has not
        # been entered yet), so this is the only place that can.
        close_library(handle.lib)
        raise

    # Before the history, so a warning about that one is kept.
    open_log_file(store_dir(settings, ACTIVITY_STORE, Path(settings.beets_dir)))
    # Before any job can start, so every run still open belongs to the process
    # before this one. Neither call raises: the app runs without a history.
    recorder = get_recorder()
    recorder.close_interrupted()
    recorder.prune()

    app.state.beets_library = handle

    # Settings + the swap lock back the Apply endpoint (Task 8). The lock
    # serialises the in-process beets-globals teardown + rebuild so two
    # concurrent Applies cannot trample each other's ``app.state.beets_library``
    # swap; ``settings`` is exposed so the handler reads ``beets_dir`` without
    # re-importing the module (and so tests can monkeypatch it on a single
    # surface).
    app.state.settings = settings
    # The session gate reads its signing secret off ``app.state`` on every
    # request, because the middleware stack is declared at import time while
    # the secret lives under ``settings.beets_dir`` — a value that is not
    # settled until now. Seeded ONLY IF ABSENT: the test suite pre-seeds a
    # fixed secret on this same surface (tests/conftest.py), mirroring how
    # ``app.state.settings`` exists to be monkeypatched, and overwriting it
    # here would 401 every request made inside a ``with TestClient(app)``
    # block. Correspondingly the teardown deletes it only if THIS lifespan
    # created it, so a pre-seed survives the block it wrapped.
    created_session_secret = not hasattr(app.state, "session_secret")
    if created_session_secret:
        app.state.session_secret = load_or_create_session_secret(
            session_secret_path(settings.beets_dir)
        )
    app.state.beets_swap_lock = asyncio.Lock()
    # Let the cross-job claim gate see beets swaps too — a config Apply holds
    # this lock while tearing down the Library handle but claims no job slot.
    library_busy.register_swap_lock(app.state.beets_swap_lock)

    from app.events.broker import EventBroker

    app.state.event_broker = EventBroker(loop=asyncio.get_running_loop())

    from app.import_jobs.registry import registry as import_registry

    # The import runner builds a WebImportSession from a beets Library, so feed
    # it the raw lib (not the snapshot handle). The Trash dir is where the
    # duplicate-on-import Replace action moves the old copies (same reversible
    # Trash the /duplicates page uses) — and it is the pair the gate above
    # checked, not a second resolve of the same setting.
    import_registry.attach_library(
        handle.lib,
        boot_trash_dir,
        bank_dir=get_bank_dir(),
        playlists_dir=get_playlists_dir(),
        trash_origins_dir=boot_origins_dir,
        settings=settings,
        beets_dir=handle.beets_dir,
    )
    import_registry.attach_event_broker(app.state.event_broker)

    # The acquisition seam drives completed inbox drops through the SAME single
    # import slot (Option A) — constructed AFTER attach_library so it shares that
    # registry, and started here so it can drain in the background. It defers
    # while the import slot / backfills / the swap lock are busy (it consumes the
    # existing gate; it is not a new mutex participant). Built before the ``try``
    # so it is in scope for the ``finally`` teardown.
    from app.acquisition.inbox import record_imported, resolve_inbox_dir
    from app.acquisition.ledger import AcquisitionLedger
    from app.acquisition.queue import AcquisitionQueue

    inbox_dir = resolve_inbox_dir(settings, handle)
    ledger = AcquisitionLedger(inbox_dir / ".musicdrop-ledger.json")
    # Every finished run that landed a folder inside slskd's folder records it,
    # whoever started it (decisions #77), so "Not imported yet" hides it.
    import_registry.attach_import_recorder(
        lambda folders: record_imported(ledger, inbox_dir, folders)
    )
    acquisition_queue = AcquisitionQueue(
        import_registry=import_registry,
        ledger=ledger,
        inbox_dir=inbox_dir,
        swap_lock=app.state.beets_swap_lock,
    )
    app.state.acquisition_queue = acquisition_queue
    app.state.inbox_dir = inbox_dir
    app.state.acquisition_ledger = ledger  # the Review page lists + annotates the inbox backlog
    # Whether slskd's last webhook missed Path in slskd (``app/api/slskd.py``).
    app.state.slskd_last_download_missed = False

    # Bank reconciliation: rows stuck in "applying" from a mid-apply crash
    # revert to needs_review with a note (never blind-requeued). Being the first
    # bank call, it also opens ``bank.db``, and on the first start after the
    # upgrade that imports the old per-row JSON files, once (``app.bank.store``).
    #
    # A bank the process cannot reach still stops the boot, but through the same
    # one line the layout gate writes: measured, a mode-000 parent gives
    # ``PermissionError`` out of the bank folder's ``mkdir`` and the operator got
    # a traceback with no ERROR record naming the setting. A database SQLite
    # cannot open or read (``sqlite3.Error``, not an ``OSError``) is the same
    # refusal, and so is a bank path that is a symlink loop (``RuntimeError``
    # from ``Path.resolve``, as for MUSICDROP_BEETS_DIR above).
    try:
        reconcile_interrupted(get_bank_dir())
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        # ``%r`` of the STRING, like every other path this module logs: a
        # newline in MUSICDROP_BANK_DIR forged a second line in ``docker logs``,
        # and the repr of a ``Path`` prints ``PosixPath('...')`` around it. The
        # exception is repr'd for the same reason, and it carries its class name
        # that way — its own ``str`` names the path a second time.
        _refuse_boot(
            "refusing to start: the import bank at %r could not be read (%r)."
            " Set MUSICDROP_BANK_DIR to a folder MusicDrop can read and write,"
            " or restore bank.db from a snapshot.",
            str(get_bank_dir()),
            exc,
        )
        raise

    # The bank apply runner drains decided (queued) rows through the SAME
    # single import slot, deferring on the same gate union the acquisition
    # queue consumes. Started AFTER reconciliation so a crashed mid-apply row
    # is back in needs_review before the first drain pass; queued rows from
    # before the restart drain immediately - no decision re-post needed.
    from app.bank.apply_runner import BankApplyRunner

    def live_library() -> LibraryHandle:
        """The CURRENT library handle, read at call time.

        The config editor's Apply rebuilds beets and swaps
        ``app.state.beets_library`` mid-process, so the runner must not capture
        ``handle`` from above: its duplicate-enforcement check would then read
        the pre-Apply database. A getter is the whole fix.
        """
        current: LibraryHandle = app.state.beets_library
        return current

    bank_apply_runner = BankApplyRunner(
        bank_dir=get_bank_dir(),
        import_registry=import_registry,
        library=live_library,
        swap_lock=app.state.beets_swap_lock,
    )
    app.state.bank_apply_runner = bank_apply_runner

    # Build the artist-image stack once: the disk cache + the persisted enabled
    # toggle are shared on app.state so the override + settings endpoints reach
    # the SAME instances the service uses. The cache dir is created lazily on
    # first write, so no startup mkdir.
    cache = ArtistImageCache(resolve_artist_image_cache_dir())
    # Derived album-cover thumbnails — a separate on-disk cache (the cover
    # ITSELF isn't cached here; that's beets' library, not this cache's job).
    # Dir is created lazily on first write, same as the artist-image cache.
    app.state.cover_thumb_cache = CoverThumbCache(resolve_cover_thumb_cache_dir())
    toggle = ArtistImageToggle(
        resolve_artist_image_cache_dir() / "_enabled.json", default=settings.artist_images_enabled
    )
    app.state.artist_image_cache = cache
    app.state.artist_image_toggle = toggle
    art_write_toggle = ArtistArtWriteToggle(
        resolve_artist_image_cache_dir() / "_art_write_enabled.json",
        default=settings.artist_art_write_enabled,
    )
    app.state.artist_art_write_toggle = art_write_toggle
    http_client = httpx.AsyncClient(
        timeout=10.0,
        headers={
            "User-Agent": (
                f"{settings.app_name}/{settings.version} (+https://github.com/Elienop/musicdrop)"
            )
        },
    )
    app.state.artist_image_http_client = http_client
    # ONE set of source objects per httpx client: the automatic chain and the
    # by-id fetch the API serves both address these instances, so Spotify's
    # client-credentials token is cached once instead of twice.
    artist_image_sources = build_artist_image_sources(http_client, settings)
    app.state.artist_image_sources = artist_image_sources
    # The write toggle ALSO enables fetching (one switch): the engine resolves
    # portraits whenever EITHER the image toggle OR the write toggle is on.
    app.state.artist_image_service = _build_artist_image_service(
        cache,
        lambda: toggle.is_enabled() or art_write_toggle.is_enabled(),
        artist_image_sources,
    )
    # Uncached portraits resolve OFF the request path from here on: the filler
    # single-flights one resolve per artist and announces a drained burst with
    # one coalesced repaint. UNSCOPED for the same reason every artist-image
    # mutation is: the asset is served under a NORMALIZED name, so a display
    # name is not a reliable identity. Built before the ``try`` so it is in
    # scope for the ``finally`` teardown.
    artist_image_filler = ArtistImageFiller(on_filled=lambda: emit_art_changed(app))
    app.state.artist_image_filler = artist_image_filler
    from app.artwork.factory import build_fanart_background_source

    app.state.artist_background_source = build_fanart_background_source(http_client, settings)

    # Both drains start here, after every refusal above: a boot refused earlier
    # leaves no drain thread running (measured: the inbox drain used to outlive
    # the bank refusal). ``Thread.start`` can raise, so a failed second start
    # stops the first; after that the ``finally`` stops both.
    acquisition_queue.start()
    try:
        bank_apply_runner.start()
    except BaseException:
        acquisition_queue.stop()
        raise
    try:
        yield
    finally:
        # Stop the inbox drain first (join its thread) so teardown triggers no
        # NEW import. The drain runs each beets import on its own daemon worker
        # thread that we cannot join, so an import already in flight — an
        # auto-triggered inbox drop OR a manual import — may still own the single
        # slot here. Give it a bounded, best-effort moment to release that slot
        # (and commit its DB row) before we close the SQLite connection beneath
        # it: the same best-effort posture a manual import running at shutdown
        # already has — we never hard-kill the worker.
        acquisition_queue.stop()
        bank_apply_runner.stop()
        for _ in range(_SHUTDOWN_IMPORT_DRAIN_TICKS):
            if not import_registry.has_active_job():
                break
            await asyncio.sleep(_SHUTDOWN_IMPORT_DRAIN_INTERVAL)
        # Cancel outstanding background fills BEFORE the client they fetch
        # through is closed, so a shutdown mid-resolve raises CancelledError
        # (which the filler expects) rather than "client has been closed".
        await artist_image_filler.close()
        await http_client.aclose()
        # ``app.state.beets_library``, not the ``handle`` bound at boot: a
        # successful Apply rebinds it, and measured, closing the boot handle left
        # the LIVE connection open (its fd still on ``/proc/self/fd`` and ``select
        # 1`` still answering). beets' ``_close`` on an already-closed library is
        # a no-op, so the pre-Apply case is unchanged.
        live: LibraryHandle = app.state.beets_library
        close_library(live.lib)
        # After the import drain above, so a by-hand import or a sweep that finished
        # in it has closed its own run. An inbox or review run has not: the thread
        # that closes it was stopped first, so it stays open and the next boot
        # closes it as interrupted, whatever the import did. Reset first: a worker
        # still running then records nothing through the run it holds, where a
        # closed file would read as a failed write. One that asks for a NEW run from
        # here on builds a recorder again, which can reopen the file; the next boot
        # closes that run if it is open.
        reset_recorder()
        close_connections()
        # Remove the broker before the event loop is torn down so that any
        # subsequent test that skips the lifespan (and therefore has no broker)
        # does not find a stale EventBroker whose loop is already closed.
        del app.state.event_broker
        # Same hazard for the source registry: its sources hold the httpx client
        # just closed above, and unlike the other artwork state its getter has a
        # FALLBACK — a leaked registry would shadow that fallback, so a later
        # test skipping the lifespan would fetch through a closed client instead
        # of building its own. Both attributes are set before the `try`, so the
        # deletes cannot race a half-built lifespan.
        del app.state.artist_image_sources
        # And the slskd miss flag, whose reader falls back to False: a leaked True
        # would show a later lifespan-less test a miss it never had.
        del app.state.slskd_last_download_missed
        # Only what this lifespan created: a secret pre-seeded by the suite
        # must outlive the block, or every test after the first
        # ``with TestClient(app)`` would run against a gate with no key and 401.
        if created_session_secret:
            del app.state.session_secret
        # Last, so what the lines above log is kept.
        close_log_file()


class App(FastAPI):
    """FastAPI whose served OpenAPI schema also declares the ASGI guards' 400/401/403/413.

    ``host_guard`` (400), ``auth/gate`` (401 on every gated path),
    ``origin_guard`` (403 on the UNSAFE_METHODS writes), and ``body_limit``
    (413 on bodied requests) reject requests before any route runs, so no
    route's ``responses=`` can describe them; ``overlay_middleware_responses``
    adds them to every operation instead. ``super().openapi()`` keeps FastAPI's
    ``openapi_schema`` cache (the base schema is computed once) and the overlay
    is idempotent on repeat calls.

    It never touches a declared RESPONSE entry or any 422. It does set
    ``security`` unconditionally — ``[]`` on the five gate-exempt operations,
    and the document-wide requirement at the top level — because that is a fact
    about the middleware rather than a description a route could know better.
    """

    # dict[str, Any], not dict[str, object]: this override keeps FastAPI's own
    # signature, so existing consumers (tests subscript the schema directly)
    # stay natural instead of isinstance-narrowing at every step.
    def openapi(self) -> dict[str, Any]:
        return overlay_middleware_responses(super().openapi())


app = App(
    title=settings.app_name,
    version=settings.version,
    lifespan=lifespan,
    # A filesystem path that is not valid UTF-8 must degrade to a placeholder,
    # never 500 the endpoint that mentions it — see app/wire.py for why the
    # scrub lives at the sink rather than at each path-to-wire boundary.
    default_response_class=SurrogateSafeJSONResponse,
)
install_wire_safety(app)

extra_origins = resolve_extra_origins(settings.static_dir)

allowed_hosts = resolve_allowed_hosts(settings.static_dir, settings.allowed_hosts)

# The middleware stack, innermost first: session gate, origin guard, body
# limit, host guard, security headers, CORS. Starlette applies add_middleware
# in REVERSE add order, so each block below wraps the ones above it.
#
# Innermost of them all — the last thing before the router. Three properties
# make that the right seat rather than an arbitrary one:
#  * the security-headers stamper wraps outside every rejecting guard, so a 401
#    is stamped with nosniff/CSP exactly like the 400/403/413 are (pinned by
#    test_unauthenticated_401_carries_the_security_headers);
#  * CORS still answers preflights outermost, and OPTIONS never reaches here;
#  * the cheaper guards keep winning: a wrong Host is still 400, an oversize
#    body still 413 and a foreign-origin write still 403, all without spending
#    an HMAC — so every existing precedence pin is untouched and
#    test_disallowed_host_beats_the_session_gate pins the new pair.
# Authentication being INSIDE the CSRF guard also means a cross-origin write
# from a logged-in browser is refused as cross-origin (403), not accepted as
# authenticated: the session cookie does not buy a page the right to use it.
# That ordering is doing real work, because the cookie's SameSite=Lax is
# WEAKER here than it looks: cookies are scoped to a host, not a port, so any
# other HTTP service on the same LAN IP is same-SITE and Lax does nothing
# against it. What actually stops that neighbour is the origin guard's
# port-aware authority compare. Do not weaken it on the belief SameSite
# covers this.
app.add_middleware(SessionGateMiddleware)

# Added after the session gate above, so it wraps outside it: a cross-origin
# write is refused as CSRF before the gate spends an HMAC deciding whether the
# forged request was also signed in. BodySizeLimit MUST wrap outside THIS one
# so an oversize
# body is refused before the origin guard (or CORS) touches it — that one is
# load-bearing and pinned by test_oversize_body_beats_the_origin_guard. (CORS
# does wrap outside the guard — it must, to sit outermost per python:S8414 —
# but that position is not load-bearing for preflights: CORS answers them
# itself, and the guard ignores OPTIONS by construction, so preflights are
# answered either way.)
# (A guard 403 carries no Access-Control-Allow-Origin header — CORSMiddleware
# still stamps Allow-Credentials: the guard's allowed origins are a superset of
# the CORS allowlist, so an origin the guard rejects was never CORS-approved
# either — the rejection is opaque to a foreign page, which is fine.)
app.add_middleware(OriginGuardMiddleware, extra_origins=extra_origins)
# Added after the origin guard above so it wraps outside it: an oversize body
# is refused before any route touches it — CORS wraps outside it and sees the
# request first, but it never reads the body, so the oversize bytes stop here.
app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_body_bytes)

# Added after BodySizeLimit so it wraps outside those two: a request whose
# Host is not allowlisted (the DNS-rebinding guard) is refused before the body
# limit or the origin guard spend anything on it. CORS now sits outside it and
# runs first on every request, but preflight OPTIONS never reach this guard —
# CORSMiddleware answers them itself. Pinned by
# test_disallowed_host_beats_the_body_limit.
app.add_middleware(HostGuardMiddleware, allowed_hosts=allowed_hosts)

# Added after the four guards so it wraps OUTSIDE ALL OF THEM: the guards
# above write their rejections (400/413/403/401) straight to the transport without
# reaching the router, so this is the only position from which the security
# headers land on them too. It does not need to be outermost overall — CORS
# wraps outside it (added last, for python:S8414, below) — and it never
# rejects, buffers or reorders: it edits the response head in flight, so the
# precedence the two ordering pins above describe is unchanged. Pinned by
# test_security_headers_wrap_outside_the_guards.
app.add_middleware(SecurityHeadersMiddleware)

# Added LAST of all, so it wraps OUTERMOST — the position python:S8414
# requires for CORSMiddleware. The one trade of sitting outside the stamper:
# CORS answers OPTIONS preflights itself at this outermost layer, so those
# responses never reach the stamper and carry no security headers — inert on a
# bodiless OPTIONS response (nothing renders, nothing is framed, nothing is
# embedded, no body to sniff). It never rejects an ordinary request, so the
# guard order above is unchanged. The preflight shape is pinned by
# test_cors_preflight_is_answered_by_cors_itself.
app.add_middleware(
    CORSMiddleware,
    # Dev: the Vite server. Prod: empty — cross-origin pages get no read
    # access either (owner decision, see the origin-guard spec).
    allow_origins=list(extra_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# One loud line so the deploy-time posture is never silent (`static_dir`
# selects dev/prod for BOTH guards; MUSICDROP_ALLOWED_HOSTS extends the host
# guard). Closes the "static_dir silently controls the CSRF posture" minor.
# Logged through `uvicorn.error`, NOT `__name__`: uvicorn's LOGGING_CONFIG
# configures only its own loggers and leaves root at WARNING with no handlers,
# so an INFO record from `app.main` is discarded before it reaches any output
# under the Dockerfile CMD. Pinned by test_posture_log_emits_under_real_uvicorn.
#
# The session-cookie clause is a fixed RULE, not a %s state, and deliberately
# so: the Secure flag is decided per request from that request's scheme
# (app/auth/cookies.py), so there is no boot-time value to report. Wording it
# as a state would be a claim the process cannot make — an operator behind a
# TLS proxy and one on the LAN read the same line and both read the truth.
logging.getLogger(_UVICORN_ERROR_LOGGER).info(
    "security posture: %s; extra write origins: %s; allowed hosts: IP literals, localhost%s;"
    " auth: %s; session cookie: Secure on HTTPS requests, plain otherwise",
    "prod (static_dir set)" if settings.static_dir else "dev (static_dir empty)",
    ", ".join(extra_origins) or "none",
    "".join(f", {name}" for name in allowed_hosts),
    # The auth clause is the difference between a locked deployment and one
    # that refuses everything: an unset (or unreadable) password hash is
    # indistinguishable from a working one until the first login fails, and this
    # line is the only place it is ever said out loud. It reports the SOURCE
    # too, because with two of them (env var, stored file) an operator who
    # removed the compose line has to be told the stored one is still there.
    # Resolved once, at import, and read off the disk: a file written after boot
    # is invisible to this line until the next restart.
    #
    # One no-argument call rather than unpacking the resolver here: the arguments
    # ARE the message, and a call site that builds them is a call site that can
    # get them wrong with nothing to notice. app/auth/gate.py::boot_auth_posture
    # owns the composition and is pinned per state.
    boot_auth_posture(),
)

app.include_router(health_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(events_router, prefix="/api")
app.include_router(albums_router, prefix="/api")
app.include_router(artists_router, prefix="/api")
app.include_router(browse_router, prefix="/api")
app.include_router(search_router, prefix="/api")
app.include_router(import_router, prefix="/api")
app.include_router(folders_router, prefix="/api")
app.include_router(config_router, prefix="/api")
app.include_router(duplicates_router, prefix="/api")
app.include_router(lyrics_router, prefix="/api")
app.include_router(reorganize_router, prefix="/api")
app.include_router(disk_sync_router, prefix="/api")
app.include_router(stats_router, prefix="/api")
app.include_router(playlists_router, prefix="/api")
app.include_router(plex_router, prefix="/api")
app.include_router(slskd_router, prefix="/api")
app.include_router(sources_router, prefix="/api")
app.include_router(acquisition_router, prefix="/api")
app.include_router(bank_router, prefix="/api")
app.include_router(trash_router, prefix="/api")
app.include_router(yubal_router, prefix="/api")
app.include_router(find_router, prefix="/api")
app.include_router(soulseek_router, prefix="/api")
app.include_router(activity_router, prefix="/api")

# Production single-image mode: serve the built SPA. Registered after every
# API router so the catch-all cannot shadow /api/*. Dev (static_dir unset)
# skips this entirely.
if settings.static_dir:
    mount_static(app, settings.static_dir)
