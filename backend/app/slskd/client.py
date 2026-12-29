"""The slskd HTTP seam: every request MusicDrop makes to slskd is made here.

Shapes are slskd 0.26.2's. Each call raises ``httpx.HTTPStatusError`` on a
non-2xx (401 = a bad API key; 403 = a key whose role may not do this),
``httpx.RequestError`` when slskd is
unreachable or slow, ``httpx.InvalidURL`` or a plain ``ValueError``
(``idna.IDNAError``, while building the request) for a base URL httpx cannot use,
and Pydantic's ``ValidationError`` (also a ``ValueError``) for a 2xx reply it
cannot read; the service layer turns each into a friendly result.

slskd itself keeps every search, transfer and the Soulseek connection, so this
module holds no state and adds no retry, queue or cache: it sends one request and
reads one reply, with Pydantic doing the reading.

``transport`` is the test seam for the functions below; tests set an
``httpx.MockTransport`` so the real request and response handling runs without a
socket. ``check``, the first call added here, is untouched: it is stubbed through
``httpx.get`` instead of through ``transport``.
"""

from __future__ import annotations

from typing import Final
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic.alias_generators import to_camel

_TIMEOUT: Final = 10.0
#: A peer's answer or share listing: slskd waits on the other side of the
#: Soulseek connection before it replies.
_PEER_TIMEOUT: Final = 30.0
#: A batch of downloads: slskd opens the peer's connection before it answers.
_BATCH_TIMEOUT: Final = 60.0

#: ``None`` in production (httpx's own transport); a ``MockTransport`` in tests.
transport: httpx.BaseTransport | None = None


class _SlskdModel(BaseModel):
    """Base for slskd's replies: its JSON is camelCase, the attributes are not.

    Unknown fields are ignored and optional ones may be missing or null, so a
    field a newer slskd adds cannot make a reply unreadable.
    """

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class SoulseekServer(_SlskdModel):
    """The ``server`` object of ``GET /api/v0/application``."""

    state: str = ""
    is_connected: bool = False
    is_logged_in: bool = False
    is_transitioning: bool = False


class SearchStatus(_SlskdModel):
    """One search's own progress.

    ``ended_at`` stays null until slskd has saved the responses: 0.26.2 sets it in
    the same write that saves them (``SearchService.cs:358-361``), a moment
    after ``is_complete`` turns true (``:284-285``). Kept as text, since only
    whether it is set is read.
    """

    state: str = ""
    is_complete: bool = False
    ended_at: str | None = None
    response_count: int = 0
    file_count: int = 0


class SearchFile(_SlskdModel):
    """One file, as a peer reports it in a search response or a share listing.

    ``size`` is read as the peer sent it, negative or not: one peer's bad number
    must not make the whole reply unreadable. The service drops such a file.
    """

    filename: str
    size: int
    length: int | None = None
    bit_rate: int | None = None
    bit_depth: int | None = None
    sample_rate: int | None = None
    is_variable_bit_rate: bool | None = None
    is_locked: bool = False


class SearchResponse(_SlskdModel):
    """One peer's answer to a search."""

    username: str
    upload_speed: int = 0
    has_free_upload_slot: bool = False
    queue_length: int = 0
    files: list[SearchFile] = []


class Directory(_SlskdModel):
    """One folder of a peer's share, as ``name`` plus its files."""

    name: str
    files: list[SearchFile] = []


class Transfer(_SlskdModel):
    """One transfer, with the progress numbers MusicDrop shows.

    ``ended_at`` is UTC: 0.26.2 marks it so as it reads it back
    (``TransfersDbContext.cs:84-86``), and leaves it out until it is set. Kept as
    text, so a time written some other way cannot make the whole list unreadable.
    A value that is not text (a number, an object) still does; 0.26.2 sends text.
    """

    id: str
    filename: str
    size: int = 0
    state: str = ""
    bytes_transferred: int = 0
    percent_complete: float = 0.0
    average_speed: float = 0.0
    ended_at: str | None = None


class TransferDirectory(_SlskdModel):
    """The transfers slskd groups under one directory."""

    directory: str
    files: list[Transfer] = []


class UserTransfers(_SlskdModel):
    """One peer's transfers."""

    username: str
    directories: list[TransferDirectory] = []


class BatchFailure(_SlskdModel):
    """One file a batch enqueue did not take, with slskd's reason."""

    filename: str
    message: str = ""


class ConnectionWatchdog(_SlskdModel):
    """The ``connectionWatchdog`` object of ``GET /api/v0/application``.

    ``is_enabled`` turns on at Connect, at startup and after a disconnect slskd
    did not intend, and stays on through every failed attempt and the wait
    before the next, while ``server`` reads Disconnected (0.26.2
    ``ConnectionWatchdog.cs:138-139``, ``:326``). It turns off when the network
    connection opens or at Disconnect (``:171-172``). A Connect sent while
    already logged in turns it on and leaves it on, so being logged in decides
    first. Missing on a slskd without it: read as off.
    """

    is_enabled: bool = False


class ApplicationState(_SlskdModel):
    """The part of ``GET /api/v0/application`` MusicDrop reads."""

    server: SoulseekServer
    connection_watchdog: ConnectionWatchdog = Field(default_factory=ConnectionWatchdog)


class _Batch(_SlskdModel):
    """The part of a batch enqueue reply MusicDrop reads; empty when all was taken."""

    failures: list[BatchFailure] = []


_RESPONSES: Final = TypeAdapter(list[SearchResponse])
_DIRECTORIES: Final = TypeAdapter(list[Directory])
_DOWNLOADS: Final = TypeAdapter(list[UserTransfers])


def check(base_url: str, token: str) -> str:
    """GET the slskd version (a network call in production; patched in tests).

    Hits ``/api/v0/application/version`` with the ``X-API-Key`` header and returns
    the reported version string. Raises ``httpx.HTTPStatusError`` on a non-2xx
    (401/403 = a bad API key), ``httpx.RequestError`` when the server is
    unreachable, and ``httpx.InvalidURL`` or idna's ``ValueError`` for a base URL
    httpx cannot build a request for — the service layer turns each into a
    friendly result.
    """
    response = httpx.get(
        f"{base_url}/api/v0/application/version",
        headers={"X-API-Key": token},
        timeout=10.0,
    )
    response.raise_for_status()
    # slskd returns the version as a JSON string (``Ok(SemanticVersion)``); fall
    # back to the raw body if a future build sends plain text.
    try:
        return str(response.json()).strip()
    except ValueError:
        return response.text.strip()


def _client(base_url: str, token: str, timeout: float = _TIMEOUT) -> httpx.Client:
    # httpx joins ``base_url`` and the route path itself, so a saved trailing
    # slash still reaches ``/api/...``.
    return httpx.Client(
        base_url=base_url,
        headers={"X-API-Key": token},
        timeout=timeout,
        transport=transport,
    )


def server_state(base_url: str, token: str) -> ApplicationState:
    """``GET /api/v0/application``; the Soulseek side of slskd's own state."""
    with _client(base_url, token) as http:
        response = http.get("/api/v0/application")
        response.raise_for_status()
        return ApplicationState.model_validate_json(response.content)


def connect(base_url: str, token: str) -> None:
    """``PUT /api/v0/server``; asks slskd to connect to Soulseek.

    200 and 205 both only mean it started; the caller reads ``server_state`` for
    whether the connection is up.
    """
    with _client(base_url, token) as http:
        response = http.put("/api/v0/server")
        response.raise_for_status()


def disconnect(base_url: str, token: str) -> None:
    """``DELETE /api/v0/server`` (204), with the reason slskd logs.

    ``httpx.Client.delete`` takes no body, so this goes through ``http.request``.
    """
    with _client(base_url, token) as http:
        response = http.request("DELETE", "/api/v0/server", json="Disconnected from MusicDrop")
        response.raise_for_status()


def create_search(base_url: str, token: str, search_id: str, text: str) -> None:
    """``POST /api/v0/searches``; starts a search under the id the caller made.

    The reply only says it started; ``search_status`` and ``search_responses``
    read the results.
    """
    with _client(base_url, token) as http:
        response = http.post("/api/v0/searches", json={"id": search_id, "searchText": text})
        response.raise_for_status()


def search_status(base_url: str, token: str, search_id: str) -> SearchStatus:
    """``GET /api/v0/searches/{id}``; how far that search has got."""
    with _client(base_url, token) as http:
        response = http.get(f"/api/v0/searches/{search_id}")
        response.raise_for_status()
        return SearchStatus.model_validate_json(response.content)


def search_responses(base_url: str, token: str, search_id: str) -> list[SearchResponse]:
    """``GET /api/v0/searches/{id}/responses``; every peer answer taken so far."""
    with _client(base_url, token, _PEER_TIMEOUT) as http:
        response = http.get(f"/api/v0/searches/{search_id}/responses")
        response.raise_for_status()
        return _RESPONSES.validate_json(response.content)


def stop_search(base_url: str, token: str, search_id: str) -> None:
    """``PUT /api/v0/searches/{id}``; slskd stops the search and saves what it gathered.

    0.26.2 answers a bare 200 (``SearchesController.cs:209-228``), so no body is
    read. Measured on 0.26.2: ``endedAt`` was set 0.26 s after the stop, with the
    242 responses gathered so far.
    """
    with _client(base_url, token) as http:
        response = http.put(f"/api/v0/searches/{search_id}")
        response.raise_for_status()


def delete_search(base_url: str, token: str, search_id: str) -> None:
    """``DELETE /api/v0/searches/{id}`` (204); slskd forgets the search."""
    with _client(base_url, token) as http:
        response = http.delete(f"/api/v0/searches/{search_id}")
        response.raise_for_status()


def directory_contents(
    base_url: str,
    token: str,
    username: str,
    directory: str,
) -> list[Directory]:
    """``POST /api/v0/users/{username}/directory``; one folder of a peer's share.

    The username is one percent-encoded path segment, so a name holding ``/``, a
    space, ``?``, ``#`` or ``%`` stays in it. A name of exactly ``.`` or ``..`` is
    a dot segment, which httpx resolves, moving the path to ``/api/v0/users/directory``
    or ``/api/v0/directory``: harmless, since slskd answers an unknown ``/api``
    path with a bare 404 (0.26.2 ``Program.cs:1199-1204``). The directory itself
    travels in the JSON body, with its backslashes unchanged.
    """
    with _client(base_url, token, _PEER_TIMEOUT) as http:
        response = http.post(
            f"/api/v0/users/{quote(username, safe='')}/directory",
            json={"directory": directory},
        )
        response.raise_for_status()
        return _DIRECTORIES.validate_json(response.content)


def enqueue(
    base_url: str,
    token: str,
    username: str,
    files: list[tuple[str, int]],
) -> list[BatchFailure]:
    """``POST /api/v0/transfers/downloads/batches``; queue a batch of downloads.

    201 means every file was queued, 207 some, and 200 none (slskd 0.26.2
    ``TransfersController.cs:304``); the returned failures name each file not
    taken. ``options`` is always sent:
    slskd reads it without checking for null.
    """
    with _client(base_url, token, _BATCH_TIMEOUT) as http:
        response = http.post(
            "/api/v0/transfers/downloads/batches",
            json={
                "username": username,
                "files": [{"filename": name, "size": size} for name, size in files],
                "options": {},
            },
        )
        response.raise_for_status()
        return _Batch.model_validate_json(response.content).failures


def list_downloads(base_url: str, token: str) -> list[UserTransfers]:
    """``GET /api/v0/transfers/downloads``; slskd's transfers, grouped by peer."""
    with _client(base_url, token) as http:
        response = http.get("/api/v0/transfers/downloads")
        response.raise_for_status()
        return _DOWNLOADS.validate_json(response.content)
