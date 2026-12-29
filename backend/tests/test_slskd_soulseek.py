"""Soulseek through slskd: the service, against a fake slskd over ``httpx.MockTransport``.

The real client runs (``app.slskd.client.transport`` is the seam), so no socket is
opened. The search's waits go through ``soulseek.sleep`` and ``soulseek.clock``,
replaced here by a fake clock, so nothing sleeps for real.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Final

import httpx
import pytest

from app.models.soulseek import (
    MAX_FOLDER_LENGTH,
    MAX_NAME_LENGTH,
    MAX_USERNAME_LENGTH,
    SoulseekConnection,
    SoulseekConnectionStatus,
    SoulseekDownloadFile,
    SoulseekFile,
    SoulseekFolder,
    SoulseekPerson,
    SoulseekQueued,
    SoulseekTransfer,
    SoulseekTransferFolder,
    SoulseekTransferPerson,
)
from app.slskd import client, soulseek
from app.slskd.config import SlskdConfig
from app.slskd.errors import SlskdError, SlskdNotConfigured

_BASE: Final = "http://slskd:5030"
_TOKEN: Final = "the-api-key"
_CONFIG: Final = SlskdConfig(base_url=_BASE, token=_TOKEN)

Handler = Callable[[httpx.Request], httpx.Response]

_SEARCH_PATH: Final = re.compile(r"^/api/v0/searches/([0-9a-f-]{36})(/responses)?$")
#: A search slskd keeps running: its timer restarts on every response.
_STILL_RUNNING: Final = 10_000


def _serve(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(client, "transport", httpx.MockTransport(record))
    return seen


class _Clock:
    """A clock that moves only when the service sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(soulseek, "clock", clock.monotonic)
    monkeypatch.setattr(soulseek, "sleep", clock.sleep)
    return clock


def _file(filename: str, size: int = 1, **extra: object) -> dict[str, object]:
    return {"filename": filename, "size": size, "extension": "", "code": 1, **extra}


def _response(username: str, files: list[dict[str, object]], **extra: object) -> dict[str, object]:
    return {
        "username": username,
        "uploadSpeed": 1000,
        "hasFreeUploadSlot": True,
        "queueLength": 0,
        "fileCount": len(files),
        "files": files,
        "lockedFileCount": 0,
        "lockedFiles": [],
        "token": 7,
        **extra,
    }


class _FakeSearch:
    """slskd's search routes: running for ``running_polls`` reads, then saved.

    ``create``, ``status``, ``read``, ``stop`` and ``delete`` are the status
    each route answers; ``saved_after_complete`` is how many reads say complete
    before ``endedAt`` is set (slskd marks a search complete a moment before it
    saves its responses). After a stop, ``saved_after_stop`` reads still say
    running before the search is saved; None means it never is. Set ``clock``
    to record the time of the stop.
    """

    def __init__(
        self,
        responses: list[dict[str, object]],
        *,
        running_polls: int = 0,
        saved_after_complete: int = 0,
        saved_after_stop: int | None = 0,
        create: int = 200,
        status: int = 200,
        read: int = 200,
        stop: int = 200,
        delete: int = 204,
    ) -> None:
        self.responses = responses
        self.running_polls = running_polls
        self.saved_after_complete = saved_after_complete
        self.saved_after_stop = saved_after_stop
        self.codes = {
            "create": create,
            "status": status,
            "read": read,
            "stop": stop,
            "delete": delete,
        }
        self.clock: _Clock | None = None
        self.created_id: str | None = None
        self.polls = 0
        self.polls_after_stop: int | None = None
        self.stopped_at: float | None = None
        self.events: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v0/searches":
            body = json.loads(request.content)
            self.created_id = body["id"]
            self.events.append(f"create {body['searchText']}")
            return httpx.Response(self.codes["create"], json={"id": body["id"]})
        match = _SEARCH_PATH.match(request.url.path)
        assert match is not None, request.url.path
        assert match.group(1) == self.created_id
        if request.method == "DELETE":
            self.events.append("delete")
            return httpx.Response(self.codes["delete"])
        if request.method == "PUT":
            assert request.content == b""
            self.events.append("stop")
            self.polls_after_stop = 0
            self.stopped_at = self.clock.now if self.clock else None
            # 0.26.2 answers a stop with a bare 200 (``SearchesController.cs:228``).
            return httpx.Response(self.codes["stop"])
        if match.group(2):
            self.events.append("read")
            return httpx.Response(self.codes["read"], json=self.responses)
        return self._status()

    def _status(self) -> httpx.Response:
        if self.polls_after_stop is not None:
            self.polls_after_stop += 1
            saved = (
                self.saved_after_stop is not None and self.polls_after_stop > self.saved_after_stop
            )
            self.events.append("saved" if saved else "running")
            return self._status_reply("Completed, Cancelled", complete=saved, saved=saved)
        self.polls += 1
        complete = self.polls > self.running_polls
        saved = self.polls > self.running_polls + self.saved_after_complete
        self.events.append("saved" if saved else ("complete" if complete else "running"))
        state = "Completed, ResponseLimitReached" if complete else "InProgress"
        return self._status_reply(state, complete=complete, saved=saved)

    def _status_reply(self, state: str, *, complete: bool, saved: bool) -> httpx.Response:
        body = {
            "id": self.created_id,
            "state": state,
            "isComplete": complete,
            "endedAt": "2026-12-15T10:00:13Z" if saved else None,
            "responseCount": len(self.responses),
        }
        return httpx.Response(self.codes["status"], json=body)


# --- not set up ---------------------------------------------------------------

_EVERY_CALL: Final[list[tuple[str, Callable[[SlskdConfig], object]]]] = [
    ("connection", soulseek.connection),
    ("connect", soulseek.connect),
    ("disconnect", soulseek.disconnect),
    ("search", lambda config: soulseek.search(config, "x")),
    ("folder", lambda config: soulseek.folder(config, "someone", "music")),
    (
        "download",
        lambda config: soulseek.download(
            config, "someone", [SoulseekDownloadFile(folder="music", name="a.flac", size=1)]
        ),
    ),
    ("downloads", soulseek.downloads),
]


@pytest.mark.parametrize(("name", "call"), _EVERY_CALL, ids=[name for name, _ in _EVERY_CALL])
@pytest.mark.parametrize(
    "config",
    [SlskdConfig(), SlskdConfig(base_url=_BASE), SlskdConfig(token=_TOKEN)],
    ids=["nothing", "no key", "no address"],
)
def test_every_call_needs_both_the_address_and_the_key(
    name: str,
    call: Callable[[SlskdConfig], object],
    config: SlskdConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(500))
    with pytest.raises(SlskdNotConfigured) as caught:
        call(config)
    assert str(caught.value) == soulseek.NOT_CONFIGURED
    assert seen == []


@pytest.mark.parametrize(("name", "call"), _EVERY_CALL, ids=[name for name, _ in _EVERY_CALL])
@pytest.mark.parametrize(
    ("reply", "line"),
    [
        (httpx.Response(401), soulseek.KEY_REJECTED),
        # 503: a status no call names (the folder read names 500).
        (httpx.Response(503), "slskd returned an error (HTTP 503)."),
    ],
    ids=["401", "503"],
)
def test_a_refusal_every_call_shares_is_one_line(
    name: str,
    call: Callable[[SlskdConfig], object],
    reply: httpx.Response,
    line: str,
    monkeypatch: pytest.MonkeyPatch,
    fake_clock: _Clock,
) -> None:
    _serve(monkeypatch, lambda request: reply)
    with pytest.raises(SlskdError) as caught:
        call(_CONFIG)
    assert str(caught.value) == line


@pytest.mark.parametrize(("name", "call"), _EVERY_CALL, ids=[name for name, _ in _EVERY_CALL])
def test_an_unreachable_slskd_is_one_line(
    name: str,
    call: Callable[[SlskdConfig], object],
    monkeypatch: pytest.MonkeyPatch,
    fake_clock: _Clock,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _serve(monkeypatch, refuse)
    with pytest.raises(SlskdError) as caught:
        call(_CONFIG)
    assert str(caught.value) == soulseek.UNREACHABLE


@pytest.mark.parametrize(
    "base_url", ["http://[::1", "http://xn--.com", "ftp://slskd"], ids=["bad", "idna", "scheme"]
)
def test_an_address_httpx_cannot_use_is_the_unreachable_line(
    base_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SlskdConfig(base_url=base_url, token=_TOKEN)
    with pytest.raises(SlskdError) as caught:
        soulseek.connection(config)
    assert str(caught.value) == soulseek.UNREACHABLE


# --- the connection -----------------------------------------------------------


@pytest.mark.parametrize(
    ("server", "status"),
    [
        ({"state": "Connected, LoggedIn", "isConnected": True, "isLoggedIn": True}, "connected"),
        ({"state": "Connected", "isConnected": True, "isLoggedIn": False}, "connecting"),
        ({"state": "Connecting", "isTransitioning": True}, "connecting"),
        ({"state": "Disconnected"}, "disconnected"),
        ({"state": "Disconnected, Disconnecting", "isTransitioning": True}, "connecting"),
    ],
)
def test_connection_reads_slskd_s_own_flags(
    server: dict[str, object], status: SoulseekConnectionStatus, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(200, json={"server": server}))
    assert soulseek.connection(_CONFIG) == SoulseekConnection(status=status)
    assert [(r.method, r.url.path) for r in seen] == [("GET", "/api/v0/application")]
    assert seen[0].headers["X-API-Key"] == _TOKEN


@pytest.mark.parametrize(
    ("watchdog", "status"),
    [(True, "connecting"), (False, "disconnected")],
    ids=["still trying", "stopped"],
)
def test_a_connect_slskd_is_still_retrying_reads_connecting(
    watchdog: bool, status: SoulseekConnectionStatus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between a failed attempt and the next, slskd's server reads Disconnected.

    Seen 2026-12-15: after Connect the page read connecting, then disconnected,
    and stopped asking while slskd went on to log in.
    """
    body = {"server": {"state": "Disconnected"}, "connectionWatchdog": {"isEnabled": watchdog}}
    _serve(monkeypatch, lambda request: httpx.Response(200, json=body))
    assert soulseek.connection(_CONFIG) == SoulseekConnection(status=status)


def test_logged_in_reads_connected_even_while_the_watchdog_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Connect sent while already logged in leaves slskd's watchdog on (0.26.2
    ``ServerController.cs:97-100`` starts it without checking); the page must
    not read that as connecting, which would block Search for good."""
    body = {
        "server": {"state": "Connected, LoggedIn", "isConnected": True, "isLoggedIn": True},
        "connectionWatchdog": {"isEnabled": True},
    }
    _serve(monkeypatch, lambda request: httpx.Response(200, json=body))
    assert soulseek.connection(_CONFIG) == SoulseekConnection(status="connected")


def test_an_unreadable_application_reply_is_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda request: httpx.Response(200, json={"server": "up"}))
    with pytest.raises(SlskdError) as caught:
        soulseek.connection(_CONFIG)
    assert str(caught.value) == soulseek.UNREADABLE


@pytest.mark.parametrize(
    ("call", "method"),
    [(soulseek.connect, "PUT"), (soulseek.disconnect, "DELETE")],
    ids=["connect", "disconnect"],
)
def test_connect_and_disconnect_send_one_request(
    call: Callable[[SlskdConfig], None], method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(204))
    call(_CONFIG)
    assert [(r.method, r.url.path) for r in seen] == [(method, "/api/v0/server")]


@pytest.mark.parametrize(
    "call", [soulseek.connect, soulseek.disconnect], ids=["connect", "disconnect"]
)
def test_a_key_that_may_not_connect_says_it_needs_the_administrator_role(
    call: Callable[[SlskdConfig], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, lambda request: httpx.Response(403))
    with pytest.raises(SlskdError) as caught:
        call(_CONFIG)
    assert str(caught.value) == soulseek.NEEDS_ADMIN


# --- search -------------------------------------------------------------------


def test_search_groups_each_person_s_files_by_folder(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch(
        [
            _response(
                "first",
                [
                    _file(
                        "music\\A\\Album\\01.flac",
                        100,
                        length=356,
                        bitDepth=16,
                        sampleRate=44100,
                        isLocked=False,
                    ),
                    _file("music\\A\\Album\\cover.jpg", 5),
                    _file("music\\B\\02.mp3", 7, bitRate=320, isVariableBitRate=False),
                    _file("music\\A\\Album\\03.flac", 9),
                    _file("loose.mp3", 3),
                ],
                uploadSpeed=2048,
                hasFreeUploadSlot=False,
                queueLength=4,
            ),
            _response("second", [_file("x\\y.ogg", 1)]),
        ]
    )
    _serve(monkeypatch, fake)

    results = soulseek.search(_CONFIG, "the album")

    bare: dict[str, None] = {
        "length": None,
        "bit_rate": None,
        "bit_depth": None,
        "sample_rate": None,
        "is_variable_bit_rate": None,
    }
    assert results.people == [
        SoulseekPerson(
            username="first",
            upload_speed=2048,
            free_slot=False,
            queue_length=4,
            folders=[
                SoulseekFolder(
                    path="music\\A\\Album",
                    files=[
                        SoulseekFile(
                            name="01.flac",
                            size=100,
                            length=356,
                            bit_rate=None,
                            bit_depth=16,
                            sample_rate=44100,
                            is_variable_bit_rate=None,
                        ),
                        SoulseekFile(name="cover.jpg", size=5, **bare),
                        SoulseekFile(name="03.flac", size=9, **bare),
                    ],
                ),
                SoulseekFolder(
                    path="music\\B",
                    files=[
                        SoulseekFile(
                            name="02.mp3",
                            size=7,
                            length=None,
                            bit_rate=320,
                            bit_depth=None,
                            sample_rate=None,
                            is_variable_bit_rate=False,
                        )
                    ],
                ),
                SoulseekFolder(path="", files=[SoulseekFile(name="loose.mp3", size=3, **bare)]),
            ],
        ),
        SoulseekPerson(
            username="second",
            upload_speed=1000,
            free_slot=True,
            queue_length=0,
            folders=[SoulseekFolder(path="x", files=[SoulseekFile(name="y.ogg", size=1, **bare)])],
        ),
    ]
    assert fake.events[0] == "create the album"


def test_search_drops_locked_files_and_whoever_is_left_with_none(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch(
        [
            _response("locked", [_file("m\\a.flac", isLocked=True)]),
            _response("mixed", [_file("m\\a.flac", isLocked=True), _file("n\\b.flac")]),
            _response("empty", []),
        ]
    )
    _serve(monkeypatch, fake)
    people = soulseek.search(_CONFIG, "x").people
    assert [(p.username, [f.path for f in p.folders]) for p in people] == [("mixed", ["n"])]


@pytest.mark.parametrize("filename", ["\\a.flac", "m\\", "\\"], ids=["root", "no name", "bare"])
def test_search_drops_a_file_whose_name_cannot_be_sent_back_exactly(
    filename: str, monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    """A download rebuilds slskd's filename from folder and name; these would not survive."""
    fake = _FakeSearch([_response("p", [_file(filename), _file("m\\ok.flac")])])
    _serve(monkeypatch, fake)
    people = soulseek.search(_CONFIG, "x").people
    assert [(f.path, [x.name for x in f.files]) for f in people[0].folders] == [("m", ["ok.flac"])]


_LONG_FOLDER: Final = "f" * (MAX_FOLDER_LENGTH + 1)
_LONG_NAME: Final = "n" * MAX_NAME_LENGTH + ".flac"


@pytest.mark.parametrize(
    "bad",
    [
        _file("m\\neg.flac", -1),
        _file(f"{_LONG_FOLDER}\\a.flac"),
        _file(f"m\\{_LONG_NAME}"),
    ],
    ids=["negative size", "long folder", "long name"],
)
def test_search_drops_a_file_download_could_not_send_and_keeps_everyone_else(
    bad: dict[str, object], monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    """A Download of what is shown must never fail its own request's checks (a raw 422)."""
    fake = _FakeSearch(
        [
            _response("bad", [bad, _file("m\\ok.flac")]),
            _response("good", [_file("g\\fine.flac")]),
        ]
    )
    _serve(monkeypatch, fake)
    people = soulseek.search(_CONFIG, "x").people
    assert [
        (p.username, [(f.path, [x.name for x in f.files]) for f in p.folders]) for p in people
    ] == [("bad", [("m", ["ok.flac"])]), ("good", [("g", ["fine.flac"])])]


def test_search_keeps_a_file_at_each_cap(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    folder = "f" * MAX_FOLDER_LENGTH
    name = "n" * (MAX_NAME_LENGTH - len(".flac")) + ".flac"
    username = "u" * MAX_USERNAME_LENGTH
    fake = _FakeSearch([_response(username, [_file(f"{folder}\\{name}", 0)])])
    _serve(monkeypatch, fake)
    people = soulseek.search(_CONFIG, "x").people
    assert [(p.username, p.folders) for p in people] == [
        (
            username,
            [
                SoulseekFolder(
                    path=folder,
                    files=[
                        SoulseekFile(
                            name=name,
                            size=0,
                            length=None,
                            bit_rate=None,
                            bit_depth=None,
                            sample_rate=None,
                            is_variable_bit_rate=None,
                        )
                    ],
                )
            ],
        )
    ]


def test_search_drops_a_person_whose_name_download_could_not_send(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch(
        [
            _response("u" * (MAX_USERNAME_LENGTH + 1), [_file("m\\a.flac")]),
            _response("", [_file("m\\a.flac")]),
            _response("good", [_file("m\\a.flac")]),
        ]
    )
    _serve(monkeypatch, fake)
    assert [p.username for p in soulseek.search(_CONFIG, "x").people] == ["good"]


def test_search_waits_until_slskd_has_saved_the_responses(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    """Complete is not enough: slskd saves the responses a moment later, with ``endedAt``."""
    fake = _FakeSearch(
        [_response("p", [_file("m\\a.flac")])], running_polls=3, saved_after_complete=2
    )
    _serve(monkeypatch, fake)
    assert soulseek.search(_CONFIG, "x").people != []
    assert fake.events == [
        "create x",
        "running",
        "running",
        "running",
        "complete",
        "complete",
        "saved",
        "read",
        "delete",
    ]
    assert fake_clock.sleeps == [soulseek.POLL_SECONDS] * 5


def test_search_with_no_answers_is_an_empty_list(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch([])
    _serve(monkeypatch, fake)
    assert soulseek.search(_CONFIG, "x").people == []
    assert fake.events[-1] == "delete"


def test_search_deletes_the_search_it_made(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch([])
    seen = _serve(monkeypatch, fake)
    soulseek.search(_CONFIG, "x")
    assert fake.created_id is not None
    assert seen[-1].method == "DELETE"
    assert seen[-1].url.path == f"/api/v0/searches/{fake.created_id}"


@pytest.mark.parametrize(
    ("codes", "line"),
    [
        ({"create": 409}, soulseek.NOT_CONNECTED),
        ({"create": 429}, soulseek.SEARCH_BUSY),
        ({"create": 401}, soulseek.KEY_REJECTED),
        ({"status": 500}, "slskd returned an error (HTTP 500)."),
        ({"read": 502}, "slskd returned an error (HTTP 502)."),
        ({"stop": 500, "running_polls": _STILL_RUNNING}, "slskd returned an error (HTTP 500)."),
    ],
    ids=["not connected", "busy", "key", "status fails", "read fails", "stop fails"],
)
def test_a_failed_search_is_one_line_and_is_still_deleted(
    codes: dict[str, int], line: str, monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    """slskd saves a search before it knows it is not logged in: a refused one is deleted too."""
    fake = _FakeSearch([], **codes)
    _serve(monkeypatch, fake)
    with pytest.raises(SlskdError) as caught:
        soulseek.search(_CONFIG, "x")
    assert str(caught.value) == line
    assert fake.events[-1] == "delete"


def test_unreadable_responses_are_one_line_and_still_deleted(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch([{"username": "p", "files": [{"filename": "a"}]}])
    _serve(monkeypatch, fake)
    with pytest.raises(SlskdError) as caught:
        soulseek.search(_CONFIG, "x")
    assert str(caught.value) == soulseek.UNREADABLE
    assert fake.events[-1] == "delete"


def test_a_search_still_running_at_the_deadline_is_stopped_and_answers_what_it_gathered(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    """slskd saves a stopped search's responses with ``endedAt``, like a finished one."""
    fake = _FakeSearch(
        [_response("p", [_file("m\\a.flac")])],
        running_polls=_STILL_RUNNING,
        saved_after_stop=2,
    )
    fake.clock = fake_clock
    _serve(monkeypatch, fake)
    people = soulseek.search(_CONFIG, "x").people
    assert [person.username for person in people] == ["p"]
    assert fake.events[-6:] == ["stop", "running", "running", "saved", "read", "delete"]
    assert fake.events.count("stop") == 1
    assert fake.stopped_at is not None
    assert soulseek.SEARCH_DEADLINE_SECONDS <= fake.stopped_at
    assert fake.stopped_at < soulseek.SEARCH_DEADLINE_SECONDS + soulseek.POLL_SECONDS


def test_a_search_slskd_does_not_end_after_the_stop_is_one_line_and_still_deleted(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch([], running_polls=_STILL_RUNNING, saved_after_stop=None)
    _serve(monkeypatch, fake)
    with pytest.raises(SlskdError) as caught:
        soulseek.search(_CONFIG, "x")
    assert str(caught.value) == soulseek.TOO_SLOW
    assert "stop" in fake.events
    assert "read" not in fake.events
    assert fake.events[-1] == "delete"
    worst = soulseek.SEARCH_DEADLINE_SECONDS + soulseek.STOP_GRACE_SECONDS
    assert worst <= fake_clock.now < worst + 2 * soulseek.POLL_SECONDS
    # The page waits roughly 20 s at worst.
    assert worst <= 20.0


@pytest.mark.parametrize("delete", [404, 500], ids=["404", "500"])
def test_a_failed_delete_is_logged_never_shown(
    delete: int,
    monkeypatch: pytest.MonkeyPatch,
    fake_clock: _Clock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake = _FakeSearch([_response("p", [_file("m\\a.flac")])], delete=delete)
    _serve(monkeypatch, fake)
    caplog.set_level("DEBUG", logger=soulseek.__name__)
    assert soulseek.search(_CONFIG, "x").people != []
    assert fake.created_id is not None
    assert any(fake.created_id in record.getMessage() for record in caplog.records)
    assert all(_TOKEN not in record.getMessage() for record in caplog.records)


def test_a_failed_delete_does_not_replace_the_search_s_own_line(
    monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock
) -> None:
    fake = _FakeSearch([], create=409, delete=500)
    _serve(monkeypatch, fake)
    with pytest.raises(SlskdError) as caught:
        soulseek.search(_CONFIG, "x")
    assert str(caught.value) == soulseek.NOT_CONNECTED


def test_each_search_gets_its_own_id(monkeypatch: pytest.MonkeyPatch, fake_clock: _Clock) -> None:
    ids: list[str | None] = []
    for _ in range(2):
        fake = _FakeSearch([])
        _serve(monkeypatch, fake)
        soulseek.search(_CONFIG, "x")
        ids.append(fake.created_id)
    assert ids[0] != ids[1]


# --- a folder -----------------------------------------------------------------

_LISTING: Final = [
    {
        "name": "music\\A\\Album",
        "fileCount": 3,
        "files": [
            _file("01.flac", 100, length=356, bitDepth=16, sampleRate=44100),
            _file("02.flac", 9, isLocked=True),
            _file("cover.jpg", 5),
        ],
    },
    {"name": "music\\A\\Album\\Scans", "fileCount": 1, "files": [_file("back.jpg")]},
]


def test_folder_lists_the_first_directory_under_the_folder_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(200, json=_LISTING))
    listing = soulseek.folder(_CONFIG, "some one", "music\\A\\Album")
    assert listing == SoulseekFolder(
        path="music\\A\\Album",
        files=[
            SoulseekFile(
                name="01.flac",
                size=100,
                length=356,
                bit_rate=None,
                bit_depth=16,
                sample_rate=44100,
                is_variable_bit_rate=None,
            ),
            SoulseekFile(
                name="cover.jpg",
                size=5,
                length=None,
                bit_rate=None,
                bit_depth=None,
                sample_rate=None,
                is_variable_bit_rate=None,
            ),
        ],
    )
    assert seen[0].url.raw_path == b"/api/v0/users/some%20one/directory"
    assert json.loads(seen[0].content) == {"directory": "music\\A\\Album"}


def test_folder_drops_a_file_download_could_not_send(monkeypatch: pytest.MonkeyPatch) -> None:
    at_cap = "n" * (MAX_NAME_LENGTH - len(".flac")) + ".flac"
    listing = [
        {
            "name": "m",
            "files": [
                _file("neg.flac", -1),
                _file(_LONG_NAME),
                _file(""),
                _file(at_cap, 0),
                _file("ok.flac"),
            ],
        }
    ]
    _serve(monkeypatch, lambda request: httpx.Response(200, json=listing))
    listed = soulseek.folder(_CONFIG, "p", "m")
    assert [(f.name, f.size) for f in listed.files] == [(at_cap, 0), ("ok.flac", 1)]


def test_a_reply_with_no_folder_is_the_no_folder_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Some clients answer a folder read with nothing; slskd's own page calls that
    a failure and keeps the files, so the page must not show an empty folder."""
    _serve(monkeypatch, lambda request: httpx.Response(200, json=[]))
    with pytest.raises(SlskdError) as caught:
        soulseek.folder(_CONFIG, "p", "m")
    assert str(caught.value) == soulseek.NO_FOLDER


def test_a_folder_that_is_there_but_empty_has_no_files(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda request: httpx.Response(200, json=[{"name": "m", "files": []}]))
    assert soulseek.folder(_CONFIG, "p", "m") == SoulseekFolder(path="m", files=[])


@pytest.mark.parametrize(
    ("reply", "line"),
    [
        (httpx.Response(404), soulseek.OFFLINE),
        (httpx.Response(500), soulseek.NO_FOLDER),
        (httpx.Response(200, json={"name": "m"}), soulseek.UNREADABLE),
    ],
    ids=["offline", "no answer", "unreadable"],
)
def test_a_failed_folder_is_one_line(
    reply: httpx.Response, line: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, lambda request: reply)
    with pytest.raises(SlskdError) as caught:
        soulseek.folder(_CONFIG, "p", "m")
    assert str(caught.value) == line


# --- downloading --------------------------------------------------------------


def test_download_sends_slskd_s_own_filenames_in_one_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(201, json={"batch": {}}))
    queued = soulseek.download(
        _CONFIG,
        "some/one",
        [
            SoulseekDownloadFile(folder="music\\A\\Album", name="01.flac", size=100),
            SoulseekDownloadFile(folder="", name="loose.mp3", size=0),
            SoulseekDownloadFile(folder="x", name="b\\c.ogg", size=3),
        ],
    )
    assert queued == SoulseekQueued(queued=3, failed=0)
    assert len(seen) == 1
    assert seen[0].url.path == "/api/v0/transfers/downloads/batches"
    assert json.loads(seen[0].content) == {
        "username": "some/one",
        "files": [
            {"filename": "music\\A\\Album\\01.flac", "size": 100},
            {"filename": "loose.mp3", "size": 0},
            {"filename": "x\\b\\c.ogg", "size": 3},
        ],
        "options": {},
    }


@pytest.mark.parametrize(
    ("status", "failures", "expected"),
    [
        (207, ["m\\b.flac"], SoulseekQueued(queued=1, failed=1)),
        (200, ["m\\a.flac", "m\\b.flac"], SoulseekQueued(queued=0, failed=2)),
    ],
    ids=["some", "all"],
)
def test_download_counts_what_slskd_did_not_take(
    status: int,
    failures: list[str],
    expected: SoulseekQueued,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply = {"failures": [{"filename": name, "message": "no"} for name in failures]}
    _serve(monkeypatch, lambda request: httpx.Response(status, json=reply))
    files = [
        SoulseekDownloadFile(folder="m", name="a.flac", size=1),
        SoulseekDownloadFile(folder="m", name="b.flac", size=1),
    ]
    assert soulseek.download(_CONFIG, "p", files) == expected


@pytest.mark.parametrize(
    ("reply", "line"),
    [
        (httpx.Response(404), soulseek.OFFLINE),
        (httpx.Response(429), soulseek.BUSY),
        (httpx.Response(201, json={"failures": "none"}), soulseek.SENT_UNREADABLE),
    ],
    ids=["offline", "busy", "unreadable"],
)
def test_a_failed_download_is_one_line(
    reply: httpx.Response, line: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, lambda request: reply)
    files = [SoulseekDownloadFile(folder="m", name="a.flac", size=1)]
    with pytest.raises(SlskdError) as caught:
        soulseek.download(_CONFIG, "p", files)
    assert str(caught.value) == line


# --- the downloads list -------------------------------------------------------


def _transfer(state: str, name: str = "m\\a.flac", **extra: object) -> dict[str, object]:
    return {
        "id": f"id-{name}",
        "username": "p",
        "direction": "Download",
        "filename": name,
        "size": 10,
        "state": state,
        "bytesTransferred": 5,
        "percentComplete": 50.0,
        "averageSpeed": 1234.5,
        **extra,
    }


def _downloads_reply(transfers: list[dict[str, object]]) -> httpx.Response:
    return httpx.Response(
        200,
        json=[{"username": "p", "directories": [{"directory": "m", "files": transfers}]}],
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("Completed, Succeeded", "done"),
        ("Completed, Cancelled", "cancelled"),
        ("Completed, Errored", "failed"),
        ("Completed, Rejected", "failed"),
        ("Completed, TimedOut", "failed"),
        ("Completed", "failed"),
        ("InProgress", "downloading"),
        ("Requested", "queued"),
        ("Queued, Remotely", "queued"),
        ("Queued, Locally", "queued"),
        ("Initializing", "queued"),
        ("Something, New", "queued"),
        ("", "queued"),
    ],
)
def test_downloads_word_slskd_s_state_flags(
    state: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _serve(monkeypatch, lambda request: _downloads_reply([_transfer(state)]))
    listed = soulseek.downloads(_CONFIG)
    assert listed.people[0].folders[0].files[0].state == expected
    assert listed.active is (expected in {"queued", "downloading"})


def test_downloads_keep_slskd_s_grouping_and_order(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = [
        {
            "username": "p",
            "directories": [
                {
                    "directory": "music\\A",
                    "files": [
                        _transfer("Completed, Succeeded", "music\\A\\02.flac"),
                        _transfer("InProgress", "music\\A\\01.flac", percentComplete=12.5),
                    ],
                },
                {"directory": "music\\Empty", "files": []},
            ],
        },
        {"username": "nobody", "directories": []},
        {
            "username": "q",
            "directories": [{"directory": "", "files": [_transfer("Requested", "bare.mp3")]}],
        },
    ]
    _serve(monkeypatch, lambda request: httpx.Response(200, json=reply))
    listed = soulseek.downloads(_CONFIG)
    assert listed.active is True
    assert listed.people == [
        SoulseekTransferPerson(
            username="p",
            folders=[
                SoulseekTransferFolder(
                    path="music\\A",
                    files=[
                        SoulseekTransfer(
                            id="id-music\\A\\02.flac",
                            name="02.flac",
                            size=10,
                            state="done",
                            percent=50.0,
                            speed=1234.5,
                            ended_at=None,
                        ),
                        SoulseekTransfer(
                            id="id-music\\A\\01.flac",
                            name="01.flac",
                            size=10,
                            state="downloading",
                            percent=12.5,
                            speed=1234.5,
                            ended_at=None,
                        ),
                    ],
                )
            ],
        ),
        SoulseekTransferPerson(
            username="q",
            folders=[
                SoulseekTransferFolder(
                    path="",
                    files=[
                        SoulseekTransfer(
                            id="id-bare.mp3",
                            name="bare.mp3",
                            size=10,
                            state="queued",
                            percent=50.0,
                            speed=1234.5,
                            ended_at=None,
                        )
                    ],
                )
            ],
        ),
    ]


def test_downloads_say_when_slskd_says_each_one_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each file carries its own ``endedAt``, whatever its state.

    The third is a download between two attempts: slskd words it queued again and
    keeps the failed attempt's time until the next attempt starts.
    """
    transfers = [
        _transfer("Completed, Succeeded", "m\\1.flac", endedAt="2026-12-15T10:00:13.1234567Z"),
        _transfer("InProgress", "m\\2.flac"),
        _transfer("Queued, Locally", "m\\3.flac", endedAt="2026-12-15T10:00:14Z"),
        _transfer("Completed, Errored", "m\\4.flac", endedAt="2026-12-15T10:00:12.5Z"),
    ]
    _serve(monkeypatch, lambda request: _downloads_reply(transfers))
    files = soulseek.downloads(_CONFIG).people[0].folders[0].files
    assert [(file.name, file.state, file.ended_at) for file in files] == [
        ("1.flac", "done", "2026-12-15T10:00:13.1234567Z"),
        ("2.flac", "downloading", None),
        ("3.flac", "queued", "2026-12-15T10:00:14Z"),
        ("4.flac", "failed", "2026-12-15T10:00:12.5Z"),
    ]


def test_no_downloads_is_an_inactive_empty_list(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda request: httpx.Response(200, json=[]))
    listed = soulseek.downloads(_CONFIG)
    assert listed.people == []
    assert listed.active is False
