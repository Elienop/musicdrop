"""CRUD endpoints for MusicDrop-owned playlists.

Thin router over ``app.playlists.store``. The store directory is resolved from
``settings`` (not ``app.state``) so it works under the lifespan-less ``client``
test fixture; tests drive it via the monkeypatched ``settings.beets_dir``.
"""

from __future__ import annotations

import logging
import os
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, Final, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.activity.pending import PendingRun
from app.activity.recorder import NULL_RUN, RunHandle, RunOutcome
from app.api.albums import get_library
from app.api.http_cache import revalidating_image_response
from app.api.plex import get_plex_store
from app.beets.library import LibraryHandle
from app.beets.playlist_match import build_match_index, match_entries
from app.beets.playlists import (
    TrackRef,
    cover_album_ids,
    item_exists,
    resolve_entries,
    track_match_refs,
)
from app.models.errors import ErrorDetail, validation_or_detail_422
from app.models.playlist import (
    Playlist,
    PlaylistAddTracksRequest,
    PlaylistCreateRequest,
    PlaylistDetail,
    PlaylistMergeRequest,
    PlaylistMergeResponse,
    PlaylistReorderRequest,
    PlaylistResolveEntryRequest,
    PlaylistUpdateRequest,
)
from app.models.playlist_import import (
    PlaylistImportFailure,
    PlaylistImportPlaylist,
    PlaylistImportPreview,
    PlaylistImportPreviewRequest,
    PlaylistImportPreviewResponse,
    PlaylistImportRequest,
    PlaylistImportResponse,
)
from app.models.plex import PlexTargetState
from app.playlists import store
from app.playlists.m3u import delete_m3u
from app.playlists.m3u_parse import parse_m3u
from app.playlists.reexport import export_dir_for, export_playlist
from app.playlists.store import StoredEntry, StoredPlaylist, get_playlists_dir
from app.plex import playlists_pull
from app.plex import sync as plex_sync
from app.plex.config import PlexConfig, PlexConfigStore
from app.plex.errors import PlexConnectionError, PlexNotConfigured
from app.plex.mapping import PlexTrackSpec
from app.plex.paths import translate_path
from app.plex.sync import PlexArtwork

router = APIRouter(tags=["playlists"])
logger = logging.getLogger(__name__)

# Cover-art upload cap. Playlist collages/posters are modest; 8 MiB is generous
# headroom for a full-res JPEG/PNG while bounding an abusive upload.
_MAX_ARTWORK_BYTES = 8 * 1024 * 1024

# 404 detail strings (matched verbatim by the API tests).
_PLAYLIST_NOT_FOUND = "Playlist not found"
_PLAYLIST_ENTRY_NOT_FOUND = "Playlist entry not found"
# A sync with no account ticked and no Plex copy left to remove.
_NOTHING_TO_SYNC = "Tick a Plex account first."
# A sync with no account ticked whose only job, removing the copies, did not all land.
_NOT_REMOVED = "Couldn't remove the Plex copy."

#: The OpenAPI entry for a route that 404s ONLY because the named playlist does
#: not exist (see app/models/errors.py for why the model must be named). Named
#: because EIGHT routes share this single cause and must not drift apart - the
#: artwork GET below is deliberately NOT one of them, because it has two further
#: causes and needs its own sentence.
_PLAYLIST_NOT_FOUND_RESPONSE: Final = {
    "model": ErrorDetail,
    "description": "The playlist does not exist.",
}


def _sniff_image_format(data: bytes) -> Literal["jpg", "png"] | None:
    """The image format from its magic bytes — JPEG or PNG only, else None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    return None


def _plex_without_miss_identities(
    states: dict[str, PlexTargetState],
) -> dict[str, PlexTargetState]:
    """``states`` with the per-target miss IDENTITIES dropped, counts kept.

    ``PlexTargetState.missing_tracks`` carries up to ``MISSING_TRACKS_CAP`` (200)
    track identities PER TARGET — ~80 KB of JSON for one row's ``plex`` map with
    three targets at the cap, and a single wrong ``library_path`` puts every
    playlist at the cap at once. Nothing that renders a summary row shows them —
    the playlists page reads no ``plex`` field at all today, and the per-track
    miss markers live on the detail view — so a summary keeps the ``missing``
    COUNT (one int a row could honestly show) and nothing else.

    ``Playlist.plex``'s field description states this rule FOR CALLERS — it ships
    in the OpenAPI contract. This function is what makes it true; keep the two in
    step.
    """
    return {
        target: state.model_copy(update={"missing_tracks": []}) for target, state in states.items()
    }


def _to_playlist(record: StoredPlaylist, cover_ids: list[int]) -> Playlist:
    resolved = len(record.resolved_item_ids)
    return Playlist(
        id=record.id,
        name=record.name,
        description=record.description,
        track_count=resolved,
        pending_count=len(record.entries) - resolved,
        target_plex_users=record.target_plex_users,
        sync_to_owner=record.sync_to_owner,
        plex=_plex_without_miss_identities(record.plex),
        created_at=record.created_at,
        updated_at=record.updated_at,
        artwork_hash=record.artwork.hash if record.artwork else None,
        cover_album_ids=cover_ids,
    )


async def _summary(record: StoredPlaylist, handle: LibraryHandle) -> Playlist:
    """Build the summary model, resolving the collage cover album ids off-thread.

    A playlist with real uploaded artwork never shows the collage (the FE's
    PlaylistCover short-circuits on ``artwork_hash``), so the album scan is dead
    weight there — skip it and emit empty cover ids.
    """
    if record.artwork is not None:
        return _to_playlist(record, [])
    cover_ids = await run_in_threadpool(cover_album_ids, handle, record.resolved_item_ids)
    return _to_playlist(record, cover_ids)


async def _detail_response(record: StoredPlaylist, handle: LibraryHandle) -> PlaylistDetail:
    tracks = await run_in_threadpool(resolve_entries, handle.lib, record.entries)
    summary = await _summary(record, handle)
    # The detail view is the one place the miss identities belong, so the full
    # per-target state goes back on — see _plex_without_miss_identities for what
    # the summary drops and why. PlaylistDetail extends Playlist, so it is the
    # same field: without this the identities would reach no caller at all.
    return PlaylistDetail(**summary.model_dump(exclude={"plex"}), plex=record.plex, tracks=tracks)


async def _export_playlist(record: StoredPlaylist, handle: LibraryHandle) -> None:
    """Best-effort `.m3u8` (re)write. The owned store is the source of truth, so
    a filesystem hiccup never fails the mutation.

    ``export_playlist`` already swallows a render failure; the try still wraps it
    because ``export_dir_for`` (and the threadpool hop) run out here too.
    """
    try:
        await run_in_threadpool(export_playlist, record, handle.lib, export_dir_for(handle.lib))
    except Exception:
        # Best-effort: a filesystem hiccup (or any export failure) must never
        # fail the mutation — the owned store already holds the truth. Log it.
        logger.warning("Playlist .m3u8 export failed for %s", record.id, exc_info=True)


async def _remove_export(playlist_id: str, handle: LibraryHandle) -> None:
    try:
        await run_in_threadpool(delete_m3u, export_dir_for(handle.lib) / f"{playlist_id}.m3u8")
    except Exception:
        logger.warning("Playlist .m3u8 removal failed for %s", playlist_id, exc_info=True)


async def _best_effort_plex_delete(
    config: PlexConfig, rating_keys: dict[str, str | None], ctx: str, *, playlist_id: str
) -> dict[str, str]:
    """Remove the playlist (by recorded ratingKey, else its id marker) from the
    given Plex accounts. Best-effort: a Plex hiccup (or no Plex configured) must
    never fail the local operation.

    Returns the per-target ``{target: "deleted"|"absent"|"failed"}`` result so a
    caller can tell which deletes were CONFIRMED (deleted/absent) from which
    failed — an empty map means nothing ran (unconfigured / no keys) or the whole
    call raised. The de-target sync path uses this to retain an unconfirmed
    target's entry rather than dropping it and orphaning a live Plex copy."""
    if not (config.base_url and config.token) or not rating_keys:
        return {}
    try:
        return await run_in_threadpool(
            plex_sync.delete_playlist_on_targets, config, rating_keys, playlist_id=playlist_id
        )
    except Exception:  # best-effort cleanup — log and move on, never fail the op
        logger.warning("Plex playlist cleanup failed (%s)", ctx, exc_info=True)
        return {}


@router.get("/playlists")
async def list_playlists_endpoint(
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> list[Playlist]:
    records = await run_in_threadpool(store.list_playlists, playlists_dir)
    return [await _summary(record, handle) for record in records]


@router.post("/playlists")
async def create_playlist_endpoint(
    body: PlaylistCreateRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> Playlist:
    record = await run_in_threadpool(
        store.create_playlist,
        playlists_dir,
        name=body.name,
        description=body.description,
    )
    await _export_playlist(record, handle)
    return await _summary(record, handle)


@router.get(
    "/playlists/{playlist_id}",
    responses={404: _PLAYLIST_NOT_FOUND_RESPONSE},
)
async def get_playlist_endpoint(
    playlist_id: str,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> PlaylistDetail:
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    return await _detail_response(record, handle)


@router.post(
    "/playlists/{playlist_id}/tracks",
    responses={404: _PLAYLIST_NOT_FOUND_RESPONSE},
)
async def add_tracks_endpoint(
    playlist_id: str,
    body: PlaylistAddTracksRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> PlaylistDetail:
    record = await run_in_threadpool(
        store.add_tracks,
        playlists_dir,
        playlist_id,
        track_ids=body.track_ids,
        position=body.position,
    )
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _export_playlist(record, handle)
    return await _detail_response(record, handle)


@router.delete(
    "/playlists/{playlist_id}/entries/{entry_uid}",
    responses={
        404: {
            "model": ErrorDetail,
            "description": "The playlist does not exist, or one of its entries does not.",
        },
    },
)
async def remove_entry_endpoint(
    playlist_id: str,
    entry_uid: str,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> PlaylistDetail:
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None or all(e.uid != entry_uid for e in record.entries):
        raise HTTPException(status_code=404, detail=_PLAYLIST_ENTRY_NOT_FOUND)
    record = await run_in_threadpool(store.remove_entry, playlists_dir, playlist_id, entry_uid)
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _export_playlist(record, handle)
    return await _detail_response(record, handle)


@router.patch(
    "/playlists/{playlist_id}/entries/{entry_uid}",
    responses={
        404: {
            "model": ErrorDetail,
            "description": "The playlist does not exist, or one of its entries does not.",
        },
        # An unknown item id is a well-formed request that is semantically
        # wrong, so it stays 422 - which means this route returns BOTH 422
        # bodies (see app/models/errors.py).
        422: validation_or_detail_422(
            "No library track has the requested item id, or the request failed validation."
        ),
    },
)
async def resolve_entry_endpoint(
    playlist_id: str,
    entry_uid: str,
    body: PlaylistResolveEntryRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> PlaylistDetail:
    """Point an entry at a library track — resolves a pending row (or
    re-points a resolved one) while keeping its position."""
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None or all(e.uid != entry_uid for e in record.entries):
        raise HTTPException(status_code=404, detail=_PLAYLIST_ENTRY_NOT_FOUND)
    if not await run_in_threadpool(item_exists, handle.lib, body.item_id):
        raise HTTPException(status_code=422, detail=f"unknown item ids: {body.item_id}")
    record = await run_in_threadpool(
        store.resolve_entry, playlists_dir, playlist_id, entry_uid, item_id=body.item_id
    )
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_ENTRY_NOT_FOUND)
    await _export_playlist(record, handle)
    return await _detail_response(record, handle)


@router.put(
    "/playlists/{playlist_id}/tracks",
    responses={
        404: _PLAYLIST_NOT_FOUND_RESPONSE,
        # Unknown entry uids: see resolve_entry above for why this stays 422.
        422: validation_or_detail_422(
            "The new order names entry uids this playlist does not have, or the"
            " request failed validation."
        ),
    },
)
async def reorder_tracks_endpoint(
    playlist_id: str,
    body: PlaylistReorderRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> PlaylistDetail:
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    known = {e.uid for e in record.entries}
    unknown = [uid for uid in body.entry_uids if uid not in known]
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown entry uids: {', '.join(unknown)}")
    record = await run_in_threadpool(
        store.set_entry_order, playlists_dir, playlist_id, uids=body.entry_uids
    )
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _export_playlist(record, handle)
    return await _detail_response(record, handle)


@router.post(
    "/playlists/{playlist_id}/sync",
    responses={
        404: _PLAYLIST_NOT_FOUND_RESPONSE,
        409: {
            "model": ErrorDetail,
            "description": (
                "Plex is not connected on this install, or no account is ticked and no"
                " copy is left to remove, so the sync has nothing to do."
            ),
        },
        502: {
            "model": ErrorDetail,
            "description": (
                "Plex could not be reached, the library files could not be read, or, with"
                " no account ticked, a Plex copy could not be removed (the record is still"
                " updated)."
            ),
        },
        500: {
            "model": ErrorDetail,
            "description": "The sync ran but its result could not be recorded.",
        },
    },
)
async def sync_playlist_endpoint(
    playlist_id: str,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
    plex_store: Annotated[PlexConfigStore, Depends(get_plex_store)],
) -> PlaylistDetail:
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    config = plex_store.get()
    if not (config.base_url and config.token):
        raise HTTPException(status_code=409, detail="Connect Plex first")
    # Every account this sync writes to. A copy recorded for any other account
    # (a user unticked, or the owner) is removed below — best-effort, so a
    # cleanup hiccup never fails the sync.
    wanted = {*record.target_plex_users, *(["admin"] if record.sync_to_owner else [])}
    removed = sorted(set(record.plex) - wanted)
    if not wanted and not removed:
        raise HTTPException(status_code=409, detail=_NOTHING_TO_SYNC)

    # The cover to push as the Plex poster: only when the record marks art AND
    # the file is actually on disk (else None -> no poster upload). The hash
    # rides along so the reconcile can skip the upload when the art has not
    # changed since it was last pushed to that copy.
    artwork: PlexArtwork | None = None
    if record.artwork is not None:
        candidate = store.artwork_path(playlists_dir, record.id, record.artwork.format)
        if candidate.is_file():
            artwork = PlexArtwork(file=candidate, hash=record.artwork.hash)

    sync = partial(
        _sync_and_save,
        record,
        playlist_id,
        wanted=wanted,
        removed=removed,
        playlists_dir=playlists_dir,
        handle=handle,
        config=config,
        artwork=artwork,
    )
    if not wanted:
        # It only removes copies, so it matches no track and writes no history.
        return await sync(run=NULL_RUN)
    run = PendingRun("plex_sync", trigger="manual", subject=record.name)
    with _closing(run):
        # Inside the block: a request cancelled here leaves the thread opening it.
        await run_in_threadpool(run.begin)
        return await sync(run=run)


@contextmanager
def _closing(run: RunHandle) -> Iterator[None]:
    """Close ``run`` on every way out of the block, with the error that ended it.

    The one history write left on the event loop. A cancelled request leaves
    through here too, and the next ``await`` of a cancelled task can be cancelled
    as well, which would leave the run reading as running until the next boot.
    """
    outcome: RunOutcome = "done"
    error: str | None = None
    try:
        yield
    except BaseException as exc:
        outcome = "failed"
        reason = str(exc.detail) if isinstance(exc, HTTPException) else str(exc)
        error = reason or type(exc).__name__
        raise
    finally:
        run.close(outcome, error=error)


async def _sync_and_save(
    record: StoredPlaylist,
    playlist_id: str,
    *,
    wanted: set[str],
    removed: list[str],
    playlists_dir: Path,
    handle: LibraryHandle,
    config: PlexConfig,
    artwork: PlexArtwork | None,
    run: RunHandle,
) -> PlaylistDetail:
    """Sync the ``wanted`` accounts, take the copy off the ``removed`` ones, save both."""
    # Nothing ticked: no copy to write, so no library read or Plex scan either.
    states = await _sync_states(record, handle, config, artwork, run) if wanted else {}

    # `record` still holds the PRE-sync plex state map. The owner's copy goes
    # through the same path as a user's, deleted on the owner's own server. Its
    # marker fallback there cannot reach a user's copy: each account's
    # `/playlists` lists only its own playlists (measured live 2026-12-08).
    removed_keys = {target: record.plex[target].rating_key for target in removed}
    delete_results = await _best_effort_plex_delete(
        config, removed_keys, f"de-target {playlist_id}", playlist_id=record.id
    )

    now = datetime.now(UTC).isoformat()
    states = {key: state.model_copy(update={"synced_at": now}) for key, state in states.items()}
    # Retain a de-targeted account's entry (with its recorded ratingKey) when its
    # delete did NOT confirm removal. Otherwise the whole-map replace below drops
    # the mapping, and a transient failure (e.g. a user's token lookup failing
    # before the ratingKey/marker delete can run) would orphan the still-existing
    # Plex copy forever — no later op references an unticked account. Keeping the
    # entry leaves a retry path: the next sync re-lists it in `removed` and tries again;
    # a confirmed deleted/absent target is correctly dropped. The retained state
    # is also truthful — a copy really does still exist on that account. Its miss
    # IDENTITIES are dropped though: the entry survives only as a delete handle
    # for an account we no longer sync, so pinning up to 200 track identities to
    # the record for it (indefinitely — nothing refreshes them) buys nothing. The
    # `missing` count stays, so the entry still reads honestly.
    unconfirmed = [t for t in removed if delete_results.get(t) not in ("deleted", "absent")]
    for target in unconfirmed:
        states[target] = record.plex[target].model_copy(update={"missing_tracks": []})
    try:
        saved = await run_in_threadpool(
            store.replace_plex_states, playlists_dir, playlist_id, states
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Failed to record sync state.") from exc
    if saved is None:  # deleted mid-flight
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    # With nothing ticked, the removal IS the sync: a 200 over a copy still in
    # Plex would say it went. The record above already keeps that copy's entry
    # for the next try.
    if not wanted and unconfirmed:
        raise HTTPException(status_code=502, detail=_NOT_REMOVED)
    return await _detail_response(saved, handle)


async def _sync_states(
    record: StoredPlaylist,
    handle: LibraryHandle,
    config: PlexConfig,
    artwork: PlexArtwork | None,
    run: RunHandle,
) -> dict[str, PlexTargetState]:
    """Sync the playlist to every ticked account; the Plex failures as HTTP errors."""
    try:
        specs = await run_in_threadpool(_plex_specs_for, record, handle, config)
        return await run_in_threadpool(
            plex_sync.sync_playlist_to_targets,
            config,
            record.name,
            specs,
            record.target_plex_users,
            playlist_id=record.id,
            # The WHOLE prior state per target, not just its ratingKey: the
            # reconcile also reads the poster hash off it, and `replace_plex_states`
            # at the end of the sync handler stores what comes back. That round
            # trip is what stops the poster re-uploading on every single sync.
            priors=dict(record.plex),
            artwork=artwork,
            include_owner=record.sync_to_owner,
            run=run,
        )
    except PlexNotConfigured as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PlexConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except OSError as exc:
        # Reading the library files to resolve paths failed — surface a clean
        # error instead of a raw 500.
        raise HTTPException(status_code=502, detail="Couldn't read the library files.") from exc


def _plex_specs_for(
    record: StoredPlaylist, handle: LibraryHandle, config: PlexConfig
) -> list[PlexTrackSpec]:
    beets_root = os.fsdecode(handle.lib.directory)
    refs: list[TrackRef] = track_match_refs(handle.lib, record.resolved_item_ids)
    return [
        PlexTrackSpec(
            item_id=r.item_id,
            path=translate_path(r.abs_path, beets_root, config.library_path),
            albumartist=r.albumartist,
            album=r.album,
            title=r.title,
            track=r.track,
            length_seconds=r.length_seconds,
        )
        for r in refs
    ]


@router.patch(
    "/playlists/{playlist_id}",
    responses={404: _PLAYLIST_NOT_FOUND_RESPONSE},
)
async def update_playlist_endpoint(
    playlist_id: str,
    body: PlaylistUpdateRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> Playlist:
    record = await run_in_threadpool(
        store.update_playlist,
        playlists_dir,
        playlist_id,
        name=body.name,
        description=body.description,
        target_plex_users=body.target_plex_users,
        sync_to_owner=body.sync_to_owner,
    )
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _export_playlist(record, handle)
    return await _summary(record, handle)


@router.delete(
    "/playlists/{playlist_id}",
    status_code=204,
    responses={404: _PLAYLIST_NOT_FOUND_RESPONSE},
)
async def delete_playlist_endpoint(
    playlist_id: str,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
    plex_store: Annotated[PlexConfigStore, Depends(get_plex_store)],
) -> Response:
    # Read the record first so we know which Plex accounts (+ ratingKeys) it was
    # synced to before the owned record is gone. `delete_playlist` stays the 404
    # authority, so a present-but-unreadable record is still removable (we just
    # skip the Plex cascade, since its targets are then unknown).
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    deleted = await run_in_threadpool(store.delete_playlist, playlists_dir, playlist_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _remove_export(playlist_id, handle)
    if record is not None:
        rating_keys = {target: state.rating_key for target, state in record.plex.items()}
        await _best_effort_plex_delete(
            plex_store.get(), rating_keys, f"delete {playlist_id}", playlist_id=record.id
        )
    return Response(status_code=204)


@router.post(
    "/playlists/{playlist_id}/merge",
    responses={
        # Named models, not bare descriptions: a description-only entry REPLACES
        # the generated response and leaves the status with no body schema, which
        # openapi-typescript renders as `content?: never` for a body the client
        # must read (see app/models/errors.py).
        404: {"model": ErrorDetail, "description": "The target or the source playlist is gone."},
        409: {"model": ErrorDetail, "description": "A playlist cannot be merged into itself."},
    },
)
async def merge_playlist_endpoint(
    playlist_id: str,
    body: PlaylistMergeRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
    plex_store: Annotated[PlexConfigStore, Depends(get_plex_store)],
) -> PlaylistMergeResponse:
    """Fold ``source_id``'s rows into THIS playlist (the target), appending them
    in source order and skipping any whose library item is already here.

    Does NOT sync. It bumps the target's ``updated_at``, so the editor's
    existing out-of-date rule asks for a re-sync - syncing here would fan out to
    every target account off a single merge click.
    """
    if body.source_id == playlist_id:
        raise HTTPException(status_code=409, detail="A playlist cannot be merged into itself.")
    # Only a delete needs the source record, and it has to be read BEFORE the
    # merge: once delete_source removes it, nothing knows which Plex accounts
    # held a copy. Same shape (and reason) as the DELETE handler reading the
    # record before store.delete_playlist. Keeping the source is the common
    # case, so that read is skipped entirely there.
    source = (
        await run_in_threadpool(store.get_playlist, playlists_dir, body.source_id)
        if body.delete_source
        else None
    )
    outcome = await run_in_threadpool(
        store.merge_playlists,
        playlists_dir,
        playlist_id,
        body.source_id,
        delete_source=body.delete_source,
    )
    if outcome is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    await _export_playlist(outcome.playlist, handle)
    if outcome.source_deleted:
        await _remove_export(body.source_id, handle)
        if source is not None:
            rating_keys = {target: state.rating_key for target, state in source.plex.items()}
            await _best_effort_plex_delete(
                plex_store.get(),
                rating_keys,
                f"merge-delete {body.source_id}",
                playlist_id=source.id,
            )
    detail = await _detail_response(outcome.playlist, handle)
    return PlaylistMergeResponse(
        playlist=detail,
        added=outcome.added,
        skipped_duplicates=outcome.skipped_duplicates,
        source_deleted=outcome.source_deleted,
    )


@router.get(
    "/playlists/{playlist_id}/artwork",
    responses={
        # THREE causes, not two: the first arm of the guard below is
        # ``record is None``, i.e. the playlist itself does not exist - the same
        # cause every other route on this router spells out.
        404: {
            "model": ErrorDetail,
            "description": (
                "The playlist does not exist, it has no cover artwork, or the"
                " artwork file could not be read."
            ),
        },
    },
)
async def get_playlist_artwork_endpoint(
    playlist_id: str,
    request: Request,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
) -> Response:
    """Serve the playlist's uploaded cover. 404 when the record or file is
    missing; otherwise a revalidating image (content-hash ETag, no-cache) so a
    replaced cover shows up without a hard refresh (same mechanics as /cover)."""
    record = await run_in_threadpool(store.get_playlist, playlists_dir, playlist_id)
    if record is None or record.artwork is None:
        raise HTTPException(status_code=404, detail="Artwork not found")
    path = store.artwork_path(playlists_dir, playlist_id, record.artwork.format)
    try:
        image_bytes = await run_in_threadpool(path.read_bytes)
    except OSError as exc:
        # The marker says there's art but the file is gone — treat as no cover.
        raise HTTPException(status_code=404, detail="Artwork not found") from exc
    mime = "image/jpeg" if record.artwork.format == "jpg" else "image/png"
    return revalidating_image_response(request, image_bytes, mime)


@router.put(
    "/playlists/{playlist_id}/artwork",
    responses={
        404: _PLAYLIST_NOT_FOUND_RESPONSE,
        # Naming BOTH caps, like the album-cover and artist-portrait uploads.
        # This route reads a RAW body, so the operation carries no
        # ``requestBody`` and app/openapi_overlay.py never stamps the body-size
        # guard's 413 on it - which makes this entry the only place that
        # refusal can be documented at all. A sentence naming only the 8 MB
        # route cap would leave the app-wide guard undescribed.
        413: {
            "model": ErrorDetail,
            "description": (
                "The uploaded image exceeds the 8 MB limit, or the request body"
                " exceeds the app-wide size limit."
            ),
        },
        415: {"model": ErrorDetail, "description": "The uploaded image is not a JPEG or PNG."},
    },
)
async def put_playlist_artwork_endpoint(
    playlist_id: str,
    request: Request,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
) -> Playlist:
    """Upload a playlist cover (raw JPEG/PNG bytes). 413 over 8 MiB, 415 for a
    non-JPEG/PNG body, 404 for an unknown playlist."""
    # Reject an oversized body before reading it when the client declares its
    # size; the post-read check below stays authoritative (Content-Length is
    # client-supplied and may be absent or wrong).
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > _MAX_ARTWORK_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 8 MB)")
    data = await request.body()
    if len(data) > _MAX_ARTWORK_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 8 MB)")
    image_format = _sniff_image_format(data)
    if image_format is None:
        raise HTTPException(status_code=415, detail="Unsupported image type (JPEG or PNG only)")
    record = await run_in_threadpool(
        store.set_artwork, playlists_dir, playlist_id, data, image_format
    )
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    return await _summary(record, handle)


@router.delete(
    "/playlists/{playlist_id}/artwork",
    status_code=204,
    responses={404: _PLAYLIST_NOT_FOUND_RESPONSE},
)
async def delete_playlist_artwork_endpoint(
    playlist_id: str,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
) -> Response:
    """Remove the playlist's cover. Idempotent (204 even with no art); 404 only
    for an unknown playlist."""
    record = await run_in_threadpool(store.delete_artwork, playlists_dir, playlist_id)
    if record is None:
        raise HTTPException(status_code=404, detail=_PLAYLIST_NOT_FOUND)
    return Response(status_code=204)


@router.post(
    "/playlists/import/preview",
    responses={
        409: {
            "model": ErrorDetail,
            "description": "Plex is not configured, so the requested playlists cannot be pulled.",
        },
        502: {
            "model": ErrorDetail,
            "description": "Plex could not be reached while pulling the playlists.",
        },
    },
)
async def import_preview_endpoint(
    body: PlaylistImportPreviewRequest,
    handle: Annotated[LibraryHandle, Depends(get_library)],
    plex_store: Annotated[PlexConfigStore, Depends(get_plex_store)],
) -> PlaylistImportPreviewResponse:
    """Parse/pull the source playlists and match every entry. Read-only:
    nothing is stored; the uploaded content never touches disk."""
    if body.files is not None:
        parsed = [parse_m3u(f.name, f.content) for f in body.files]
    else:
        try:
            parsed = await run_in_threadpool(
                playlists_pull.pull_playlist_entries,
                plex_store.get(),
                body.plex_rating_keys or [],
            )
        except PlexNotConfigured as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PlexConnectionError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    def _match_all() -> list[PlaylistImportPreview]:
        index = build_match_index(handle.lib)  # ONE scan for the whole request
        previews: list[PlaylistImportPreview] = []
        for playlist in parsed:
            entries = match_entries(index, playlist.entries)
            previews.append(
                PlaylistImportPreview(
                    preview_id=uuid.uuid4().hex,
                    name=playlist.name,
                    entries=entries,
                    matched_count=sum(e.status == "matched" for e in entries),
                    ambiguous_count=sum(e.status == "ambiguous" for e in entries),
                    unmatched_count=sum(e.status == "unmatched" for e in entries),
                )
            )
        return previews

    return PlaylistImportPreviewResponse(playlists=await run_in_threadpool(_match_all))


def _unique_name(name: str, taken: set[str]) -> str:
    if name not in taken:
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    return f"{name} ({n})"


async def _import_one_playlist(
    playlist: PlaylistImportPlaylist,
    name: str,
    playlists_dir: Path,
    handle: LibraryHandle,
    plex_store: PlexConfigStore,
) -> Playlist | None:
    """Create one imported playlist — entries, then best-effort poster — export
    it and return its summary. Returns ``None`` (with a warning) if creation
    itself fails, so the caller can record the failure and keep going."""
    entries = [
        StoredEntry(uid=uuid.uuid4().hex, item_id=e.item_id, pending=e.pending)
        for e in playlist.entries
    ]
    try:
        record = await run_in_threadpool(
            store.create_playlist,
            playlists_dir,
            name=name,
            description=playlist.description,
            entries=entries,
        )
    except Exception:
        # One playlist failing (e.g. a store write error) must not strand the
        # ones already created nor 500 the request — report it and continue,
        # so a retry doesn't re-mint "Name (2)" duplicates of the successes.
        logger.warning("Playlist import failed for %r", name, exc_info=True)
        return None
    if playlist.plex_rating_key or playlist.plex_source:
        try:
            # The ratingKey identifies the source playlist; the title is only
            # the fallback for a body minted before keys were carried.
            poster = await run_in_threadpool(
                playlists_pull.download_poster,
                plex_store.get(),
                playlist.plex_rating_key,
                playlist.plex_source,
            )
            if poster is not None:
                data, image_format = poster
                updated = await run_in_threadpool(
                    store.set_artwork, playlists_dir, record.id, data, image_format
                )
                if updated is not None:
                    record = updated
        except Exception:
            # Best-effort poster seed: an artless import is still a successful
            # import, so any Plex/network failure is logged and swallowed
            # (mirrors the editSummary best-effort stamp in plex/sync.py).
            logger.warning("Plex poster pull failed for %r", name, exc_info=True)
    await _export_playlist(record, handle)
    return await _summary(record, handle)


@router.post(
    "/playlists/import",
    responses={
        # Unknown item ids: see resolve_entry for why this stays 422.
        422: validation_or_detail_422(
            "One of the reviewed entries names an item id no library track has,"
            " or the request failed validation."
        ),
    },
)
async def import_commit_endpoint(
    body: PlaylistImportRequest,
    playlists_dir: Annotated[Path, Depends(get_playlists_dir)],
    handle: Annotated[LibraryHandle, Depends(get_library)],
    plex_store: Annotated[PlexConfigStore, Depends(get_plex_store)],
) -> PlaylistImportResponse:
    """Create the playlists exactly as reviewed — resolved entries as tracks,
    unresolved ones as position-holding pending rows."""
    wanted_ids = sorted(
        {e.item_id for pl in body.playlists for e in pl.entries if e.item_id is not None}
    )

    def _missing() -> list[int]:
        return [item_id for item_id in wanted_ids if not item_exists(handle.lib, item_id)]

    missing = await run_in_threadpool(_missing)
    if missing:
        raise HTTPException(
            status_code=422,
            detail=f"unknown item ids: {', '.join(str(i) for i in missing)}",
        )

    existing = await run_in_threadpool(store.list_playlists, playlists_dir)
    taken = {record.name for record in existing}
    created: list[Playlist] = []
    failed: list[PlaylistImportFailure] = []
    for playlist in body.playlists:
        name = _unique_name(playlist.name.strip() or "Imported playlist", taken)
        taken.add(name)  # reserve the name even on failure so siblings stay distinct
        summary = await _import_one_playlist(playlist, name, playlists_dir, handle, plex_store)
        if summary is None:
            failed.append(PlaylistImportFailure(name=name, error="Couldn't save this playlist."))
        else:
            created.append(summary)
    return PlaylistImportResponse(created=created, failed=failed)
