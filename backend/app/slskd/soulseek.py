"""Soulseek through slskd: the connection, search, a folder, downloading, the downloads list.

slskd keeps every search, transfer and the Soulseek connection, so this module
stores nothing: it forwards one request, trims the reply to what the page shows,
and turns each failure into ONE short line (:class:`SlskdError`). slskd's own
reply text is never passed on, and neither is the base URL or the API key.
Every request goes through ``client`` (the seam).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Final

import httpx
from pydantic import ValidationError

from app.models.soulseek import (
    MAX_FOLDER_LENGTH,
    MAX_NAME_LENGTH,
    MAX_USERNAME_LENGTH,
    SoulseekConnection,
    SoulseekDownloadFile,
    SoulseekDownloads,
    SoulseekFile,
    SoulseekFolder,
    SoulseekPerson,
    SoulseekQueued,
    SoulseekResults,
    SoulseekTransfer,
    SoulseekTransferFolder,
    SoulseekTransferPerson,
    SoulseekTransferState,
)
from app.slskd import client as client  # explicit re-export: the patchable seam
from app.slskd.config import SlskdConfig
from app.slskd.errors import SlskdError, SlskdNotConfigured

logger = logging.getLogger(__name__)

NOT_CONFIGURED: Final = "slskd isn’t set up. Add its address and API key in Settings → Sources."
UNREACHABLE: Final = "Couldn’t reach slskd. Check it’s running and its address in Settings."
KEY_REJECTED: Final = "slskd rejected the API key. Check it in Settings → Sources."
UNREADABLE: Final = "slskd sent a reply MusicDrop couldn’t read."
#: slskd 403 on ``PUT``/``DELETE /api/v0/server``: on 0.26.2 both need the
#: administrator role (``ServerController.cs:51``).
NEEDS_ADMIN: Final = (
    "This API key can’t connect or disconnect. It needs slskd’s administrator role."
)
#: slskd 409 on ``POST /api/v0/searches``: not logged in to Soulseek.
NOT_CONNECTED: Final = "slskd isn’t connected to Soulseek. Connect it and try again."
#: slskd 429 on ``POST /api/v0/searches``: another search is being started.
SEARCH_BUSY: Final = "slskd is busy with another search. Try again in a moment."
#: slskd had not ended a search a while after MusicDrop stopped it.
TOO_SLOW: Final = "The search took too long. Try again."
#: slskd 404 on a folder or a download: the person is offline.
OFFLINE: Final = "That person is offline. Try again later."
#: slskd 500 on a folder: anything but offline, a peer that did not answer
#: within 5 s among them, or slskd itself not logged in (0.26.2
#: ``UsersController.cs:185-214`` catches only ``UserOfflineException``;
#: measured as a ``TimeoutException``). It names neither side, and says the
#: files already listed are not what failed (owner, 2026-12-15).
NO_FOLDER: Final = "Couldn’t get more files from this folder. Try again later."
#: slskd 429 on a download.
BUSY: Final = "slskd is busy. Try again in a moment."
#: A 2xx to a download whose body could not be read: slskd may have queued some
#: or all of the files, and nothing says which. A retry cannot queue one twice
#: (slskd skips a file already queued, "Skipped: Already in progress", 0.26.2
#: ``DownloadService.cs:449-455``), but it would count those as not queued.
SENT_UNREADABLE: Final = (
    "slskd may have queued these. Check its downloads before sending them again."
)

#: How often a running search's progress is read.
POLL_SECONDS: Final = 0.5
#: When a search still running is stopped; slskd then saves what it gathered.
#: slskd's 15 s search timeout is not a total: it restarts on every response
#: (Soulseek.NET 10.0.2 ``SearchInternal.cs:266``). Measured: 250-response
#: searches ended in 1 to 13 s; a niche one ended at 19.9 s with its last
#: response at 5.3 s, another at 40.7 s with 235 of its 244 responses in by
#: 6.5 s. Stopping at 15 s keeps nearly every answer and spares the long tail.
SEARCH_DEADLINE_SECONDS: Final = 15.0
#: How long slskd gets to save a stopped search before the TOO_SLOW line, which
#: keeps the whole wait near 20 s.
STOP_GRACE_SECONDS: Final = 5.0

#: The search's waits; tests replace both so nothing sleeps for real.
sleep: Callable[[float], None] = time.sleep
clock: Callable[[], float] = time.monotonic

#: Every failure the client documents (``httpx.InvalidURL`` is not an HTTPError;
#: ``ValueError`` covers idna's and Pydantic's ``ValidationError``).
_FAILURES: Final = (httpx.HTTPError, httpx.InvalidURL, ValueError)


def _line(exc: Exception, words: Mapping[int, str]) -> str:
    """The one line for ``exc``; ``words`` names what a status means for this call."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in words:
            return words[code]
        if code in (401, 403):
            return KEY_REJECTED
        return f"slskd returned an error (HTTP {code})."
    if isinstance(exc, ValidationError):
        return UNREADABLE
    # RequestError covers connect/read/timeout and an unsupported scheme;
    # InvalidURL and idna's ValueError are an address httpx cannot use.
    return UNREACHABLE


def _failed(exc: Exception, what: str, words: Mapping[int, str] | None = None) -> SlskdError:
    if isinstance(exc, ValidationError):
        # The traceback names the field slskd sent that could not be read. Never
        # for an HTTPStatusError, whose text holds the URL with any password.
        logger.warning("slskd: %s could not be read", what, exc_info=True)
    return SlskdError(_line(exc, words or {}))


def _credentials(config: SlskdConfig) -> tuple[str, str]:
    if not (config.base_url and config.token):
        raise SlskdNotConfigured(NOT_CONFIGURED)
    return config.base_url, config.token


# --- the connection -----------------------------------------------------------


def connection(config: SlskdConfig) -> SoulseekConnection:
    """Whether slskd is logged in to Soulseek, from slskd's own flags."""
    base_url, token = _credentials(config)
    try:
        state = client.server_state(base_url, token)
    except _FAILURES as exc:
        raise _failed(exc, "the connection state") from exc
    server = state.server
    if server.is_logged_in:
        return SoulseekConnection(status="connected")
    # After Connect, slskd reads Disconnected between a failed attempt and the
    # next; only its watchdog says it is still trying.
    if server.is_transitioning or server.is_connected or state.connection_watchdog.is_enabled:
        return SoulseekConnection(status="connecting")
    return SoulseekConnection(status="disconnected")


def connect(config: SlskdConfig) -> None:
    """Ask slskd to connect to Soulseek; ``connection`` says when it has."""
    base_url, token = _credentials(config)
    try:
        client.connect(base_url, token)
    except _FAILURES as exc:
        raise _failed(exc, "connect", {403: NEEDS_ADMIN}) from exc


def disconnect(config: SlskdConfig) -> None:
    """Ask slskd to disconnect from Soulseek."""
    base_url, token = _credentials(config)
    try:
        client.disconnect(base_url, token)
    except _FAILURES as exc:
        raise _failed(exc, "disconnect", {403: NEEDS_ADMIN}) from exc


# --- search -------------------------------------------------------------------


def search(config: SlskdConfig, text: str) -> SoulseekResults:
    """Search Soulseek through slskd, wait for the answers, and forget the search.

    The search is deleted from slskd before this returns, on success and on
    every failure: slskd saves a search before it learns it is not logged in
    (0.26.2 ``SearchService.cs:263``), so even a refused one is deleted.
    """
    base_url, token = _credentials(config)
    search_id = str(uuid.uuid4())
    try:
        try:
            client.create_search(base_url, token, search_id, text)
        except _FAILURES as exc:
            raise _failed(exc, "a search", {409: NOT_CONNECTED, 429: SEARCH_BUSY}) from exc
        try:
            _wait_until_saved(base_url, token, search_id)
            responses = client.search_responses(base_url, token, search_id)
        except _FAILURES as exc:
            raise _failed(exc, "a search") from exc
    finally:
        _delete_search(base_url, token, search_id)
    return SoulseekResults(people=_people(responses))


def _wait_until_saved(base_url: str, token: str, search_id: str) -> None:
    """Return once slskd has saved the search's responses, stopping it at the deadline.

    A stopped search is saved like a finished one, with what it gathered
    (0.26.2 ``SearchService.cs:337-340,358-361``). TOO_SLOW only when slskd has
    still not saved it a while after the stop.
    """
    if _saved_within(base_url, token, search_id, SEARCH_DEADLINE_SECONDS):
        return
    client.stop_search(base_url, token, search_id)
    if not _saved_within(base_url, token, search_id, STOP_GRACE_SECONDS):
        raise SlskdError(TOO_SLOW)


def _saved_within(base_url: str, token: str, search_id: str, seconds: float) -> bool:
    """Whether slskd sets the search's ``endedAt`` within ``seconds``."""
    deadline = clock() + seconds
    while client.search_status(base_url, token, search_id).ended_at is None:
        if clock() >= deadline:
            return False
        sleep(POLL_SECONDS)
    return True


def _delete_search(base_url: str, token: str, search_id: str) -> None:
    """Delete the search from slskd; a failure is logged, never shown."""
    try:
        client.delete_search(base_url, token, search_id)
    except _FAILURES as exc:
        # The class or status only: an HTTPStatusError's text holds the URL.
        if isinstance(exc, httpx.HTTPStatusError):
            if exc.response.status_code == 404:
                # slskd never saved it (a refusal before the search started).
                logger.debug("slskd search %s was already gone", search_id)
                return
            reason = f"HTTP {exc.response.status_code}"
        else:
            reason = type(exc).__name__
        logger.warning("slskd search %s could not be deleted (%s)", search_id, reason)


def _people(responses: Iterable[client.SearchResponse]) -> list[SoulseekPerson]:
    people: list[SoulseekPerson] = []
    for response in responses:
        # A peer names itself; an empty or over-long name could not be sent back
        # to read a folder or download (``Username`` bounds both ends).
        if not response.username or len(response.username) > MAX_USERNAME_LENGTH:
            continue
        folders = _folders(response.files)
        if folders:
            people.append(
                SoulseekPerson(
                    username=response.username,
                    upload_speed=response.upload_speed,
                    free_slot=response.has_free_upload_slot,
                    queue_length=response.queue_length,
                    folders=folders,
                )
            )
    return people


def _folders(files: Iterable[client.SearchFile]) -> list[SoulseekFolder]:
    """Each folder's downloadable files, folders and files in slskd's order."""
    grouped: dict[str, list[SoulseekFile]] = {}
    for file in files:
        split = _split(file.filename)
        if split is not None and _downloadable(file, *split):
            path, name = split
            grouped.setdefault(path, []).append(_file(name, file))
    return [SoulseekFolder(path=path, files=listed) for path, listed in grouped.items()]


def _downloadable(file: client.SearchFile, folder: str, name: str) -> bool:
    """Whether Download could send this file back without failing its own checks (a 422).

    Unlocked, a size of 0 or more, and within the download request's caps.
    """
    return (
        not file.is_locked
        and file.size >= 0
        and len(folder) <= MAX_FOLDER_LENGTH
        and 0 < len(name) <= MAX_NAME_LENGTH
    )


def _split(filename: str) -> tuple[str, str] | None:
    """slskd's filename as (folder, name) at its last backslash.

    None when joining them back would not give the filename exactly (a leading
    backslash with no folder, or no name), since a download sends the join.
    """
    path, _, name = filename.rpartition("\\")
    if name and _join(path, name) == filename:
        return path, name
    return None


def _join(path: str, name: str) -> str:
    return f"{path}\\{name}" if path else name


def _file(name: str, file: client.SearchFile) -> SoulseekFile:
    return SoulseekFile(
        name=name,
        size=file.size,
        length=file.length,
        bit_rate=file.bit_rate,
        bit_depth=file.bit_depth,
        sample_rate=file.sample_rate,
        is_variable_bit_rate=file.is_variable_bit_rate,
    )


# --- a folder -----------------------------------------------------------------


def folder(config: SlskdConfig, username: str, path: str) -> SoulseekFolder:
    """Every downloadable file in one of ``username``'s folders.

    Like slskd's own page, the first directory slskd returns is the folder, and
    its files are named under the folder asked for. A reply with no directory
    at all is a failure there too ("some clients might send an empty response",
    0.26.2 ``Response.jsx:96-99``): the files a search listed must not be
    replaced by nothing.
    """
    base_url, token = _credentials(config)
    try:
        directories = client.directory_contents(base_url, token, username, path)
    except _FAILURES as exc:
        raise _failed(exc, "a folder", {404: OFFLINE, 500: NO_FOLDER}) from exc
    if not directories:
        raise SlskdError(NO_FOLDER)
    files = directories[0].files
    return SoulseekFolder(
        path=path,
        files=[
            _file(file.filename, file) for file in files if _downloadable(file, path, file.filename)
        ],
    )


# --- downloading --------------------------------------------------------------


def download(
    config: SlskdConfig, username: str, files: list[SoulseekDownloadFile]
) -> SoulseekQueued:
    """Queue ``files`` from ``username`` in slskd, as one batch."""
    base_url, token = _credentials(config)
    wanted = [(_join(file.folder, file.name), file.size) for file in files]
    try:
        failures = client.enqueue(base_url, token, username, wanted)
    except ValidationError as exc:
        # Before the next arm: a ValidationError is a ValueError.
        logger.warning("slskd took a download but its reply could not be read", exc_info=True)
        raise SlskdError(SENT_UNREADABLE) from exc
    except _FAILURES as exc:
        raise _failed(exc, "a download", {404: OFFLINE, 429: BUSY}) from exc
    failed = len(failures)
    if failed:
        reasons = sorted({failure.message for failure in failures})
        logger.warning("slskd did not queue %d of %d files: %r", failed, len(wanted), reasons)
    return SoulseekQueued(queued=len(wanted) - failed, failed=failed)


# --- the downloads list -------------------------------------------------------


def downloads(config: SlskdConfig) -> SoulseekDownloads:
    """slskd's downloads, grouped by person and folder, in slskd's order."""
    base_url, token = _credentials(config)
    try:
        users = client.list_downloads(base_url, token)
    except _FAILURES as exc:
        raise _failed(exc, "the downloads list") from exc
    people: list[SoulseekTransferPerson] = []
    for user in users:
        folders = [
            SoulseekTransferFolder(
                path=directory.directory,
                files=[_transfer(transfer) for transfer in directory.files],
            )
            for directory in user.directories
            if directory.files
        ]
        if folders:
            people.append(SoulseekTransferPerson(username=user.username, folders=folders))
    active = any(
        file.state in ("queued", "downloading")
        for person in people
        for listed in person.folders
        for file in listed.files
    )
    return SoulseekDownloads(people=people, active=active)


def _transfer(transfer: client.Transfer) -> SoulseekTransfer:
    return SoulseekTransfer(
        id=transfer.id,
        name=transfer.filename.rpartition("\\")[2] or transfer.filename,
        size=transfer.size,
        state=_state(transfer.state),
        percent=transfer.percent_complete,
        speed=transfer.average_speed,
        ended_at=transfer.ended_at,
    )


def _state(flags: str) -> SoulseekTransferState:
    """slskd's state flags (``"Completed, Succeeded"``) as one word."""
    parts = {part.strip() for part in flags.split(",")}
    if "Completed" in parts:
        if "Succeeded" in parts:
            return "done"
        if "Cancelled" in parts:
            return "cancelled"
        return "failed"
    if "InProgress" in parts:
        return "downloading"
    return "queued"
