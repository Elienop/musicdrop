"""The slskd client against a fake slskd served over ``httpx.MockTransport``.

The real httpx request and response path runs (base-URL joining, the
``X-API-Key`` header, status handling, JSON decoding); only the socket is
replaced, through ``client.transport``. Bodies are slskd 0.26.2's own shapes.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Final
from urllib.parse import unquote

import httpx
import pytest
from pydantic import ValidationError

from app.slskd import client
from app.slskd.client import (
    ApplicationState,
    BatchFailure,
    ConnectionWatchdog,
    Directory,
    SearchFile,
    SearchResponse,
    SearchStatus,
    SoulseekServer,
    Transfer,
    TransferDirectory,
    UserTransfers,
)

_BASE: Final = "http://slskd:5030"
_TOKEN: Final = "key"
#: A search id as the caller makes it: a plain UUID string.
_SEARCH_ID: Final = "6f1ed060-7f09-4a1f-9c8f-2f1b0f0f7c1a"

Handler = Callable[[httpx.Request], httpx.Response]
Call = Callable[[], object]


def _serve(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Route every slskd request through ``handler``; return the requests seen."""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(client, "transport", httpx.MockTransport(record))
    return seen


def _json_reply(payload: object, status: int = 200) -> httpx.Response:
    """One reply whose body is ``payload`` written as JSON."""
    return httpx.Response(status, json=payload)


def _body(request: httpx.Request) -> object:
    """One request's body, read back as JSON."""
    return json.loads(request.content)


# --- One example reply per route, taken from slskd 0.26.2's own shapes. Each
# --- carries a field MusicDrop does not model, to show unknown fields pass.

_APPLICATION: Final = {
    "server": {
        "address": "x",
        "state": "Connected, LoggedIn",
        "isConnected": True,
        "isLoggedIn": True,
        "isTransitioning": False,
        "features": {"webIpInfo": True},
    },
    # Measured on 0.26.2 while connected.
    "connectionWatchdog": {
        "isEnabled": False,
        "isAttemptingConnection": False,
        "isAwaitingVpn": False,
    },
    "version": {"full": "0.26.2"},
}

_STATUS: Final = {
    "id": _SEARCH_ID,
    "searchText": "metal master",
    "state": "Completed, ResponseLimitReached",
    "isComplete": True,
    "responseCount": 250,
    "fileCount": 4114,
    "lockedFileCount": 173,
    "token": 1,
}

_RESPONSE_LIST: Final = [
    {
        "username": "someone",
        "uploadSpeed": 1284000,
        "hasFreeUploadSlot": True,
        "queueLength": 0,
        "fileCount": 2,
        "lockedFileCount": 0,
        "lockedFiles": [],
        "token": 7,
        "files": [
            {
                "filename": "music\\Artist\\Album\\01 - Song.flac",
                "size": 39036128,
                "extension": "flac",
                "length": 356,
                "bitDepth": 16,
                "sampleRate": 44100,
                "isLocked": False,
                "code": 1,
            },
            {
                "filename": "music\\Artist\\Album\\02 - Other.mp3",
                "size": 14329072,
                "extension": "",
                "length": 356,
                "bitRate": 320,
                "isVariableBitRate": False,
                "isLocked": False,
                "code": 1,
            },
        ],
    }
]

_DIRECTORY_LIST: Final = [
    {
        "name": "music\\Artist\\Album",
        "fileCount": 1,
        "files": [
            {
                "filename": "01 - Song.flac",
                "size": 39036128,
                "extension": "flac",
                "length": 356,
                "bitDepth": 16,
                "sampleRate": 44100,
                "code": 1,
            }
        ],
    }
]

_BATCH_REPLY: Final = {
    "batch": {"id": "1e2b0a1e-2c2b-4d6e-8f70-9c1d2e3f4a5b", "username": "someone"},
    "failures": [
        {
            "filename": "music\\Artist\\Album\\02 - Other.mp3",
            "message": "already in progress",
            "code": 409,
        }
    ],
}


def _downloads_body(percent: str, speed: str) -> str:
    """The downloads reply as raw JSON text, with the two numbers inserted as given."""
    return (
        '[{"username": "someone", "directories": ['
        '{"directory": "music\\\\Artist\\\\Album", "fileCount": 1, "files": ['
        '{"id": "c345c42b-03ba-4a45-a407-1eea4a4fc804", "username": "someone",'
        ' "direction": "Download",'
        ' "filename": "music\\\\Artist\\\\Album\\\\01 - Song.flac", "size": 12352090,'
        ' "state": "Completed, Succeeded", "bytesTransferred": 12352090,'
        f' "averageSpeed": {speed}, "percentComplete": {percent},'
        ' "elapsedTime": "00:00:14.01"}]}]}]'
    )


def _reply(request: httpx.Request) -> httpx.Response:
    """The body one of the two routes these sweep tests use needs."""
    if request.url.path == "/api/v0/application":
        return _json_reply(_APPLICATION)
    return _json_reply(_DIRECTORY_LIST)


#: One call per new function, all with the same base URL and token.
_ALL_CALLS: Final[list[tuple[str, Call]]] = [
    ("server_state", lambda: client.server_state(_BASE, _TOKEN)),
    ("connect", lambda: client.connect(_BASE, _TOKEN)),
    ("disconnect", lambda: client.disconnect(_BASE, _TOKEN)),
    ("create_search", lambda: client.create_search(_BASE, _TOKEN, _SEARCH_ID, "metal master")),
    ("search_status", lambda: client.search_status(_BASE, _TOKEN, _SEARCH_ID)),
    ("search_responses", lambda: client.search_responses(_BASE, _TOKEN, _SEARCH_ID)),
    ("stop_search", lambda: client.stop_search(_BASE, _TOKEN, _SEARCH_ID)),
    ("delete_search", lambda: client.delete_search(_BASE, _TOKEN, _SEARCH_ID)),
    ("directory_contents", lambda: client.directory_contents(_BASE, _TOKEN, "someone", "music")),
    (
        "enqueue",
        lambda: client.enqueue(_BASE, _TOKEN, "someone", [("music\\a.flac", 1)]),
    ),
    ("list_downloads", lambda: client.list_downloads(_BASE, _TOKEN)),
]

#: The ones that read a reply; the rest return nothing.
_VALUE_CALLS: Final[list[tuple[str, Call]]] = [
    pair
    for pair in _ALL_CALLS
    if pair[0] not in {"connect", "create_search", "delete_search", "disconnect", "stop_search"}
]


def test_server_state_reads_the_server_object(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET /api/v0/application gives its ``server`` and watchdog, ignoring the rest."""
    seen = _serve(monkeypatch, lambda request: _json_reply(_APPLICATION))
    state = client.server_state(_BASE, _TOKEN)
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v0/application"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert state == ApplicationState(
        server=SoulseekServer(
            state="Connected, LoggedIn",
            is_connected=True,
            is_logged_in=True,
            is_transitioning=False,
        ),
        connection_watchdog=ConnectionWatchdog(is_enabled=False),
    )


@pytest.mark.parametrize(
    ("watchdog", "enabled"),
    [({"isEnabled": True}, True), (None, False)],
    ids=["retrying", "missing"],
)
def test_server_state_reads_whether_slskd_is_still_trying_to_connect(
    watchdog: dict[str, object] | None, enabled: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    body: dict[str, object] = {"server": {"state": "Disconnected"}}
    if watchdog is not None:
        body["connectionWatchdog"] = watchdog
    _serve(monkeypatch, lambda request: _json_reply(body))
    assert client.server_state(_BASE, _TOKEN).connection_watchdog.is_enabled is enabled


@pytest.mark.parametrize("status", [200, 205])
def test_connect_accepts_both_answers_slskd_gives(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """A bodyless PUT /api/v0/server; 200 and 205 both mean it started."""
    seen = _serve(monkeypatch, lambda request: httpx.Response(status))
    client.connect(_BASE, _TOKEN)
    assert seen[0].method == "PUT"
    assert seen[0].url.path == "/api/v0/server"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert seen[0].content == b""


def test_disconnect_sends_the_reason_as_a_json_string(monkeypatch: pytest.MonkeyPatch) -> None:
    """DELETE /api/v0/server carries a JSON string body; a 204 is success."""
    seen = _serve(monkeypatch, lambda request: httpx.Response(204))
    client.disconnect(_BASE, _TOKEN)
    request = seen[0]
    assert request.method == "DELETE"
    assert request.url.path == "/api/v0/server"
    assert request.headers["X-API-Key"] == _TOKEN
    assert request.headers["content-type"].startswith("application/json")
    assert _body(request) == "Disconnected from MusicDrop"


def test_create_search_sends_the_id_and_the_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """POST /api/v0/searches carries the caller's id and the search text."""
    seen = _serve(
        monkeypatch,
        lambda request: _json_reply({"id": _SEARCH_ID, "searchText": "metal master", "x": 1}),
    )
    client.create_search(_BASE, _TOKEN, _SEARCH_ID, "metal master")
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/v0/searches"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert _body(seen[0]) == {"id": _SEARCH_ID, "searchText": "metal master"}


def test_search_status_reads_the_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    """GET of a search id gives its status, with the camelCase counts read in."""
    seen = _serve(monkeypatch, lambda request: _json_reply(_STATUS))
    status = client.search_status(_BASE, _TOKEN, _SEARCH_ID)
    assert seen[0].method == "GET"
    assert seen[0].url.path == f"/api/v0/searches/{_SEARCH_ID}"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert status == SearchStatus(
        state="Completed, ResponseLimitReached",
        is_complete=True,
        response_count=250,
        file_count=4114,
    )


def test_search_status_reads_when_slskd_saved_the_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``endedAt`` is read as given; it stays null until slskd has saved the responses."""
    ended = {**_STATUS, "endedAt": "2026-12-15T10:00:13.123Z"}
    _serve(monkeypatch, lambda request: _json_reply(ended))
    assert client.search_status(_BASE, _TOKEN, _SEARCH_ID).ended_at == "2026-12-15T10:00:13.123Z"

    running = {**_STATUS, "endedAt": None}
    _serve(monkeypatch, lambda request: _json_reply(running))
    assert client.search_status(_BASE, _TOKEN, _SEARCH_ID).ended_at is None


def test_search_responses_reads_each_peer_and_its_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """The response list is read, backslashes and all, ignoring unknown fields."""
    seen = _serve(monkeypatch, lambda request: _json_reply(_RESPONSE_LIST))
    responses = client.search_responses(_BASE, _TOKEN, _SEARCH_ID)
    assert seen[0].method == "GET"
    assert seen[0].url.path == f"/api/v0/searches/{_SEARCH_ID}/responses"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert responses == [
        SearchResponse(
            username="someone",
            upload_speed=1284000,
            has_free_upload_slot=True,
            queue_length=0,
            files=[
                SearchFile(
                    filename="music\\Artist\\Album\\01 - Song.flac",
                    size=39036128,
                    length=356,
                    bit_depth=16,
                    sample_rate=44100,
                ),
                SearchFile(
                    filename="music\\Artist\\Album\\02 - Other.mp3",
                    size=14329072,
                    length=356,
                    bit_rate=320,
                    is_variable_bit_rate=False,
                ),
            ],
        )
    ]


def test_stop_search_sends_a_bodyless_put(monkeypatch: pytest.MonkeyPatch) -> None:
    """PUT of a search id stops it; 0.26.2 answers 200 with no body."""
    seen = _serve(monkeypatch, lambda request: httpx.Response(200))
    client.stop_search(_BASE, _TOKEN, _SEARCH_ID)
    assert seen[0].method == "PUT"
    assert seen[0].url.path == f"/api/v0/searches/{_SEARCH_ID}"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert seen[0].content == b""


def test_a_negative_size_is_read_as_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """One peer's bad size must not make the whole reply unreadable; the service drops the file."""
    reply = [{"username": "someone", "files": [{"filename": "m\\a.flac", "size": -1}]}]
    _serve(monkeypatch, lambda request: _json_reply(reply))
    responses = client.search_responses(_BASE, _TOKEN, _SEARCH_ID)
    assert responses[0].files[0].size == -1


def test_delete_search_calls_the_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """DELETE of a search id takes a 204 and reads no body."""
    seen = _serve(monkeypatch, lambda request: httpx.Response(204))
    client.delete_search(_BASE, _TOKEN, _SEARCH_ID)
    assert seen[0].method == "DELETE"
    assert seen[0].url.path == f"/api/v0/searches/{_SEARCH_ID}"
    assert seen[0].headers["X-API-Key"] == _TOKEN


def test_directory_contents_sends_the_folder_in_the_body(monkeypatch: pytest.MonkeyPatch) -> None:
    """The backslashed folder travels in JSON unchanged; the listing is read back."""
    seen = _serve(monkeypatch, lambda request: _json_reply(_DIRECTORY_LIST))
    folders = client.directory_contents(_BASE, _TOKEN, "someone", "music\\Artist\\Album")
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/api/v0/users/someone/directory"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert _body(seen[0]) == {"directory": "music\\Artist\\Album"}
    assert folders == [
        Directory(
            name="music\\Artist\\Album",
            files=[
                SearchFile(
                    filename="01 - Song.flac",
                    size=39036128,
                    length=356,
                    bit_depth=16,
                    sample_rate=44100,
                )
            ],
        )
    ]


@pytest.mark.parametrize("status", [200, 201, 207])
def test_enqueue_accepts_every_success_status(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """200, 201 and 207 are all success, and 207's failures come back."""
    seen = _serve(monkeypatch, lambda request: _json_reply(_BATCH_REPLY, status))
    failures = client.enqueue(
        _BASE,
        _TOKEN,
        "someone",
        [
            ("music\\Artist\\Album\\01 - Song.flac", 39036128),
            ("music\\Artist\\Album\\02 - Other.mp3", 14329072),
        ],
    )
    request = seen[0]
    assert request.method == "POST"
    assert request.url.path == "/api/v0/transfers/downloads/batches"
    assert request.headers["X-API-Key"] == _TOKEN
    assert _body(request) == {
        "username": "someone",
        "files": [
            {"filename": "music\\Artist\\Album\\01 - Song.flac", "size": 39036128},
            {"filename": "music\\Artist\\Album\\02 - Other.mp3", "size": 14329072},
        ],
        "options": {},
    }
    assert failures == [
        BatchFailure(
            filename="music\\Artist\\Album\\02 - Other.mp3",
            message="already in progress",
        )
    ]


def test_enqueue_reports_nothing_when_the_reply_carries_no_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 201 with only the batch means the whole batch was queued."""
    _serve(monkeypatch, lambda request: _json_reply({"batch": {"id": "1e2b"}}, 201))
    assert client.enqueue(_BASE, _TOKEN, "someone", [("music\\a.flac", 1)]) == []


def test_list_downloads_reads_the_grouped_transfers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The grouped transfers are read; slskd's extra fields are ignored."""
    seen = _serve(
        monkeypatch,
        lambda request: httpx.Response(
            200,
            content=_downloads_body("100", "881328.11").encode(),
            headers={"Content-Type": "application/json"},
        ),
    )
    downloads = client.list_downloads(_BASE, _TOKEN)
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/api/v0/transfers/downloads"
    assert seen[0].headers["X-API-Key"] == _TOKEN
    assert downloads == [
        UserTransfers(
            username="someone",
            directories=[
                TransferDirectory(
                    directory="music\\Artist\\Album",
                    files=[
                        Transfer(
                            id="c345c42b-03ba-4a45-a407-1eea4a4fc804",
                            filename="music\\Artist\\Album\\01 - Song.flac",
                            size=12352090,
                            state="Completed, Succeeded",
                            bytes_transferred=12352090,
                            percent_complete=100.0,
                            average_speed=881328.11,
                        )
                    ],
                )
            ],
        )
    ]


@pytest.mark.parametrize(
    "sent",
    [
        "2026-12-15T10:00:13.1234567Z",
        "2026-12-15T10:00:13.12Z",
        "2026-12-15T10:00:13Z",
        "2026-12-15T10:00:13.1234567",
    ],
    ids=["seven digits", "trailing zeros trimmed", "whole second", "no offset"],
)
def test_list_downloads_reads_when_a_transfer_ended_as_sent(
    sent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``endedAt`` is text, kept whole.

    .NET writes 0 to 7 fractional digits. 0.26.2 marks this time as UTC, so it
    sends the ``Z``; one without it still reads.
    """
    body = _downloads_body("100", "0").replace(
        '"elapsedTime"', f'"endedAt": "{sent}", "elapsedTime"'
    )
    _serve(monkeypatch, lambda request: httpx.Response(200, content=body.encode()))
    downloads = client.list_downloads(_BASE, _TOKEN)
    assert downloads[0].directories[0].files[0].ended_at == sent


@pytest.mark.parametrize("sent", ["", '"endedAt": null, '], ids=["left out", "null"])
def test_list_downloads_reads_a_transfer_that_has_not_ended(
    sent: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0.26.2 leaves a null field out of its JSON; a null reads the same."""
    body = _downloads_body("40", "0").replace('"elapsedTime"', f'{sent}"elapsedTime"')
    _serve(monkeypatch, lambda request: httpx.Response(200, content=body.encode()))
    downloads = client.list_downloads(_BASE, _TOKEN)
    assert downloads[0].directories[0].files[0].ended_at is None


@pytest.mark.parametrize(
    ("name", "call"),
    _ALL_CALLS,
    ids=[name for name, _ in _ALL_CALLS],
)
def test_a_server_error_reaches_the_caller_as_a_status_error(
    name: str, call: Call, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 500 is raised by every function; none of them catches it."""
    _serve(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(httpx.HTTPStatusError):
        call()


@pytest.mark.parametrize(
    ("name", "call"),
    _VALUE_CALLS,
    ids=[name for name, _ in _VALUE_CALLS],
)
def test_a_2xx_body_of_the_wrong_shape_is_a_validation_error(
    name: str, call: Call, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 2xx reply that is not the expected JSON shape raises ``ValidationError``."""
    _serve(monkeypatch, lambda request: _json_reply("nope"))
    with pytest.raises(ValidationError):
        call()


def test_a_username_reaches_the_route_as_one_path_segment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A username with ``/``, a space, ``?``, ``#`` or ``%`` stays one segment."""
    username = "a/b c?d#e%f"
    seen = _serve(monkeypatch, _reply)
    client.directory_contents(_BASE, _TOKEN, username, "music\\Artist\\Album")
    raw = seen[0].url.raw_path
    prefix, suffix = b"/api/v0/users/", b"/directory"
    assert raw.startswith(prefix)
    assert raw.endswith(suffix)
    segment = raw[len(prefix) : -len(suffix)]
    assert b"/" not in segment
    assert b" " not in segment
    assert b"?" not in segment
    assert b"#" not in segment
    assert unquote(segment.decode("ascii")) == username
    assert seen[0].url.query == b""


@pytest.mark.parametrize("base_url", [_BASE, f"{_BASE}/"])
def test_a_trailing_slash_on_the_base_url_still_reaches_the_api(
    monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    """httpx joins the saved base URL and the route path itself."""
    seen = _serve(monkeypatch, _reply)
    client.server_state(base_url, _TOKEN)
    assert seen[0].url.path == "/api/v0/application"
