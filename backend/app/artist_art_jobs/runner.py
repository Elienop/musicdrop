"""Artist-art backfill worker — sequential sweep over async image fetches.

The poster/background fetch is async (httpx), so the daemon thread runs its OWN
event loop via asyncio.run(). sweep_async builds its OWN httpx.AsyncClient +
ArtistImageService over the SHARED disk cache dir (so the manual override +
cached positives are seen) + a fanart background source. The app.state
service/client are bound to the MAIN loop and must NOT be reused here.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any, Literal

import httpx

from app.activity.reasons import failure_reason, wrapped_reason
from app.activity.recorder import NULL_RUN, RunHandle
from app.artist_art_jobs.registry import ArtistArtBackfillRegistry
from app.artwork.cache import ArtistImageCache
from app.artwork.factory import build_fanart_background_source, build_source_chain
from app.artwork.rate_limit import TokenBucketLimiter
from app.artwork.service import ArtistImageService, ImageMiss
from app.artwork.source import TransientSourceError
from app.beets.artist_art import ArtTrashStore, has_background, write_artist_art
from app.beets.library import get_artist_mbid, list_artists
from app.config import Settings
from app.models.artist_art import ArtistArtOutcome

_log = logging.getLogger(__name__)


def _record(
    run: RunHandle, outcome: ArtistArtOutcome, *, poster_miss: ImageMiss | None, errors: list[str]
) -> None:
    """Write one artist into the history. ``errors``: the sources that did not answer.

    "No image" is only said when every source that was asked answered.
    """
    error = "; ".join(errors)
    if errors:
        # Once per artist, so the row's hits count artists.
        run.connection("Artist images", error)
    item = partial(run.item, f"artist:{outcome.artist}", kind="artist", label=outcome.artist)
    if outcome.status == "written":
        files = "1 file" if outcome.written == 1 else f"{outcome.written} files"
        item(result="ok", status="written", detail=files)
    elif outcome.status == "failed":
        item(
            result="failed",
            status="failed",
            detail=f"Not every file could be written ({outcome.written} written)."
            " The log has the reason.",
        )
    elif outcome.status == "no_folder":
        run.count("skipped")
    elif errors:
        item(result="failed", status="source_failed", detail=error)
    elif outcome.status == "skipped":
        run.count("skipped")
    elif poster_miss is not None and not poster_miss.asked:
        item(result="ok", status="not_retried")
    else:
        item(result="ok", status="no_image")


async def _default_fetch_one(
    service: ArtistImageService,
    bg_source: Any,
    lib: Any,
    name: str,
    *,
    force: bool,
    resolve_trash: Callable[[], ArtTrashStore | None] | None,
    run: RunHandle = NULL_RUN,
) -> ArtistArtOutcome:
    mbid = await asyncio.to_thread(get_artist_mbid, lib, name)
    found = await service.look_up(name, get_mbid=lambda: mbid)
    poster, poster_miss = (None, found) if isinstance(found, ImageMiss) else (found, None)
    errors: list[str] = []
    if poster_miss is not None and poster_miss.error is not None:
        errors.append(poster_miss.error)
    background: tuple[bytes, str] | None = None
    needs_bg = bg_source is not None and bool(mbid)
    # Skip the fanart.tv API call + full image download when a non-force run would
    # write nothing anyway (every artist folder already has artist-background.*).
    # resolve_background is uncached, so without this the library-wide sweep
    # re-downloaded every artist's background — gigabytes — just to discard it.
    if needs_bg and not force and await asyncio.to_thread(has_background, lib, name):
        needs_bg = False
    if needs_bg:
        try:
            bg = await bg_source.resolve_background(mbid)
        except TransientSourceError as exc:
            bg = None
            # Our own words, unless a request failed: then ``exc`` quotes the client's.
            cause = exc.__cause__
            errors.append(
                wrapped_reason(exc, cause) if isinstance(cause, httpx.HTTPError) else str(exc)
            )
        if bg is not None:
            background = (bg.data, bg.content_type)
    # Asked here, per artist, and not once when the job started: the Trash dir's
    # configured string is fixed for the process and what it resolves to is not,
    # so a dir swapped for a symlink into the library mid-run is refused for the
    # artists still to come (``store_layout.checked_store_dirs``).
    trash = await asyncio.to_thread(resolve_trash) if resolve_trash is not None else None
    outcome = await asyncio.to_thread(
        partial(
            write_artist_art,
            lib,
            name,
            poster=poster,
            background=background,
            force=force,
            trash=trash,
        )
    )
    _record(run, outcome, poster_miss=poster_miss, errors=errors)
    return outcome


async def sweep_async(
    reg: ArtistArtBackfillRegistry,
    lib: Any,  # opaque beets Library — only ever passed through to adapter functions
    *,
    cache_dir: Path,
    settings: Settings,
    delay: float,
    force: bool,
    resolve_trash: Callable[[], ArtTrashStore | None] | None = None,
    artist: str | None = None,
    names: list[str] | None = None,
    fetch_one: Callable[[str], Awaitable[ArtistArtOutcome]] | None = None,
    on_complete: Callable[[], None] | None = None,
    run: RunHandle = NULL_RUN,
) -> None:
    """Run the (library- or single-artist-scoped) sweep to completion. Never raises.

    ``on_complete`` fires once on termination (done/stopped/fail) so open tabs
    repaint the just-written artist art — same contract as reorganize's sweep.

    ``resolve_trash`` answers where a file a FORCED run replaces goes, and it is
    asked on the worker for each artist rather than once here (see
    :func:`_default_fetch_one`). Only the forced run needs it; ``None`` reports
    every folder whose art the run would have replaced as failed, leaving those
    files in place (:func:`app.beets.artist_art.write_artist_art`).

    ``run`` is closed here on every way out, before ``on_complete``. A
    ``fetch_one`` passed in records its own artists.
    """
    try:
        if names is None:
            names = (
                [artist]
                if artist is not None
                else [a.name for a in await asyncio.to_thread(list_artists, lib)]
            )
        reg.set_total(len(names))
        if fetch_one is not None:
            run.close(await _run_loop(reg, names, fetch_one, delay))
            return
        async with httpx.AsyncClient(
            timeout=10.0,
            headers={
                "User-Agent": f"{settings.app_name}/{settings.version} (+https://github.com/Elienop/musicdrop)"
            },
        ) as client:
            service = ArtistImageService(
                source=build_source_chain(client, settings),
                cache=ArtistImageCache(cache_dir),
                limiter=TokenBucketLimiter(
                    rate_per_sec=settings.artist_image_rate_per_sec,
                    max_concurrency=settings.artist_image_max_concurrency,
                ),
                is_enabled=lambda: True,  # the write-gate already passed at the endpoint
                negative_ttl_seconds=settings.artist_image_negative_ttl_seconds,
                transient_ttl_seconds=settings.artist_image_transient_ttl_seconds,
            )
            bg_source = build_fanart_background_source(client, settings)

            async def real(name: str) -> ArtistArtOutcome:
                return await _default_fetch_one(
                    service,
                    bg_source,
                    lib,
                    name,
                    force=force,
                    resolve_trash=resolve_trash,
                    run=run,
                )

            ended = await _run_loop(reg, names, real, delay)
        # Only the first close counts, so not before the client has closed: that
        # can still fail the job.
        run.close(ended)
    except Exception as exc:  # any crash becomes a failed job, never a lost thread
        _log.exception("artist art backfill crashed")
        error = str(exc) or exc.__class__.__name__
        reg.fail(error)
        # ``InvalidURL`` is no ``HTTPError``, and no source catches it.
        failed_request = isinstance(exc, (httpx.HTTPError, httpx.InvalidURL))
        run.close("failed", error=failure_reason(exc) if failed_request else error)
    finally:
        # Fire once on termination (done/stopped/fail) so open tabs repaint the
        # just-written artist art — same contract as the reorganize sweep.
        if on_complete is not None:
            on_complete()


async def _run_loop(
    reg: ArtistArtBackfillRegistry,
    names: list[str],
    fetch_one: Callable[[str], Awaitable[ArtistArtOutcome]],
    delay: float,
) -> Literal["done", "stopped"]:
    for name in names:
        if reg.should_stop():
            reg.finish("stopped")
            return "stopped"
        reg.set_current(name)
        reg.record(await fetch_one(name))
        if delay:
            await asyncio.sleep(delay)
    reg.finish("done")
    return "done"


def start_backfill(
    reg: ArtistArtBackfillRegistry,
    lib: Any,  # opaque beets Library — only ever passed through to adapter functions
    *,
    cache_dir: Path,
    settings: Settings,
    delay: float,
    force: bool,
    resolve_trash: Callable[[], ArtTrashStore | None] | None = None,
    artist: str | None = None,
    on_complete: Callable[[], None] | None = None,
    run: RunHandle = NULL_RUN,
) -> None:
    """Spawn the sweep on a daemon thread that owns its event loop.

    Via ``reg.spawn_worker`` so a refused ``Thread.start()`` frees the slot
    instead of wedging every library mutation (see SingleSlotRegistry).
    ``resolve_trash`` — see :func:`sweep_async`; the caller supplies it
    (``api/artists._art_trash_store``) because this thread has no
    ``Settings``/handle pair of its own. ``run`` is closed even when the thread
    is refused."""
    try:
        reg.spawn_worker(
            lambda: asyncio.run(
                sweep_async(
                    reg,
                    lib,
                    cache_dir=cache_dir,
                    settings=settings,
                    delay=delay,
                    force=force,
                    resolve_trash=resolve_trash,
                    artist=artist,
                    on_complete=on_complete,
                    run=run,
                )
            ),
            name="musicdrop-artist-art-backfill",
        )
    except Exception as exc:
        run.close("failed", error=reg.state().error or str(exc))
        raise
