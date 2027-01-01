"""Soulseek routes: the connection, search, a folder, downloading and the downloads list.

A fake slskd answers over ``httpx.MockTransport`` (``app.slskd.client.transport``),
so no socket is opened, and the search's waits are replaced, so nothing sleeps.
The ``client`` fixture points ``settings.beets_dir`` at a tmp dir, so
``slskd.json`` lands there.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, Final

import httpx
import pytest
from fastapi.testclient import TestClient

from app.slskd import client as slskd_client
from app.slskd import soulseek
from tests._activity_rows import item_rows, run_count, the_run

#: A base URL holding a password, and a key: neither may reach a response.
_BASE: Final = "http://admin:hunter2@slskd:5030"
_TOKEN: Final = "the-secret-api-key"

Handler = Callable[[httpx.Request], httpx.Response]


def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _serve(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        # Every slskd call is blocking httpx: it must run in the threadpool.
        assert not _has_running_loop()
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(slskd_client, "transport", httpx.MockTransport(record))
    monkeypatch.setattr(soulseek, "sleep", lambda seconds: None)
    return seen


def _configure(client: TestClient) -> None:
    r = client.put("/api/slskd/settings", json={"base_url": _BASE, "token": _TOKEN})
    assert r.status_code == 200


def _no_secret(text: str) -> None:
    assert _TOKEN not in text
    assert "hunter2" not in text


_DOWNLOAD: Final = {"username": "p", "files": [{"folder": "m", "name": "a.flac", "size": 1}]}

#: Every new route, as (method, path, JSON body).
_ROUTES: Final[list[tuple[str, str, Any]]] = [
    ("GET", "/api/slskd/connection", None),
    ("POST", "/api/slskd/connection", None),
    ("DELETE", "/api/slskd/connection", None),
    ("POST", "/api/find/soulseek", {"q": "album"}),
    ("POST", "/api/find/soulseek/folder", {"username": "p", "folder": "m"}),
    ("POST", "/api/find/soulseek/downloads", _DOWNLOAD),
    ("GET", "/api/find/soulseek/downloads", None),
]
_IDS: Final = [f"{method} {path}" for method, path, _ in _ROUTES]


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES, ids=_IDS)
def test_every_route_is_409_until_slskd_is_set_up(
    method: str, path: str, body: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _serve(monkeypatch, lambda request: httpx.Response(500))
    r = client.request(method, path, json=body)
    assert r.status_code == 409
    assert r.json() == {"detail": soulseek.NOT_CONFIGURED}
    assert seen == []


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES, ids=_IDS)
def test_every_route_is_502_with_one_line_when_slskd_cannot_be_reached(
    method: str, path: str, body: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {request.url}", request=request)

    _serve(monkeypatch, refuse)
    r = client.request(method, path, json=body)
    assert r.status_code == 502
    assert r.json() == {"detail": soulseek.UNREACHABLE}
    _no_secret(r.text)


@pytest.mark.parametrize(("method", "path", "body"), _ROUTES, ids=_IDS)
def test_slskd_s_own_error_text_never_reaches_the_page(
    method: str, path: str, body: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    # 503: a status no route names (the folder read names 500).
    _serve(monkeypatch, lambda request: httpx.Response(503, text=f"boom {_TOKEN}"))
    r = client.request(method, path, json=body)
    assert r.status_code == 502
    assert r.json() == {"detail": "slskd returned an error (HTTP 503)."}
    _no_secret(r.text)


def test_routes_send_the_saved_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(200, json={"server": {}}))
    assert client.get("/api/slskd/connection").json() == {"status": "disconnected"}
    assert seen[0].headers["X-API-Key"] == _TOKEN


# --- the connection -----------------------------------------------------------


def test_connection_reports_logged_in_as_connected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    server = {"state": "Connected, LoggedIn", "isConnected": True, "isLoggedIn": True}
    _serve(monkeypatch, lambda request: httpx.Response(200, json={"server": server}))
    r = client.get("/api/slskd/connection")
    assert r.status_code == 200
    assert r.json() == {"status": "connected"}


@pytest.mark.parametrize(("method", "slskd_method"), [("POST", "PUT"), ("DELETE", "DELETE")])
def test_connect_and_disconnect_answer_204(
    method: str, slskd_method: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(204))
    r = client.request(method, "/api/slskd/connection")
    assert r.status_code == 204
    assert r.content == b""
    assert [(s.method, s.url.path) for s in seen] == [(slskd_method, "/api/v0/server")]


@pytest.mark.parametrize("method", ["POST", "DELETE"])
def test_a_key_without_the_administrator_role_gets_one_line(
    method: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _serve(monkeypatch, lambda request: httpx.Response(403))
    r = client.request(method, "/api/slskd/connection")
    assert r.status_code == 502
    assert r.json() == {"detail": soulseek.NEEDS_ADMIN}


# --- search -------------------------------------------------------------------


def _search_slskd(responses: list[dict[str, object]], create: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            return httpx.Response(create, json={})
        if request.method == "DELETE":
            return httpx.Response(204)
        if path.endswith("/responses"):
            return httpx.Response(200, json=responses)
        return httpx.Response(200, json={"isComplete": True, "endedAt": "2026-12-15T10:00:00Z"})

    return handle


def test_search_answers_people_folders_and_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    responses: list[dict[str, object]] = [
        {
            "username": "p",
            "uploadSpeed": 5,
            "hasFreeUploadSlot": True,
            "queueLength": 2,
            "files": [{"filename": "m\\a.flac", "size": 10, "length": 60, "bitDepth": 24}],
        }
    ]
    seen = _serve(monkeypatch, _search_slskd(responses))
    r = client.post("/api/find/soulseek", json={"q": "  the album  "})
    assert r.status_code == 200
    assert r.json() == {
        "people": [
            {
                "username": "p",
                "upload_speed": 5,
                "free_slot": True,
                "queue_length": 2,
                "folders": [
                    {
                        "path": "m",
                        "files": [
                            {
                                "name": "a.flac",
                                "size": 10,
                                "length": 60,
                                "bit_rate": None,
                                "bit_depth": 24,
                                "sample_rate": None,
                                "is_variable_bit_rate": None,
                            }
                        ],
                    }
                ],
            }
        ]
    }
    assert json.loads(seen[0].content)["searchText"] == "the album"
    assert seen[-1].method == "DELETE"


@pytest.mark.parametrize(
    ("create", "line"),
    [(409, soulseek.NOT_CONNECTED), (429, soulseek.SEARCH_BUSY)],
    ids=["not connected", "busy"],
)
def test_a_refused_search_is_502_with_its_line(
    create: int, line: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _serve(monkeypatch, _search_slskd([], create=create))
    r = client.post("/api/find/soulseek", json={"q": "x"})
    assert r.status_code == 502
    assert r.json() == {"detail": line}


@pytest.mark.parametrize(
    "body",
    [{"q": ""}, {"q": "   "}, {"q": "a" * 201}, {}],
    ids=["empty", "blank", "too long", "no query"],
)
def test_the_query_is_bounded(
    body: dict[str, str], client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(500))
    assert client.post("/api/find/soulseek", json=body).status_code == 422
    assert seen == []


def test_a_search_from_a_foreign_page_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search makes slskd work, so it is a write: another site's page cannot start one."""
    _configure(client)
    seen = _serve(monkeypatch, _search_slskd([]))
    r = client.post("/api/find/soulseek", json={"q": "x"}, headers={"Origin": "http://evil.test"})
    assert r.status_code == 403
    assert seen == []
    # The same request from MusicDrop's own page searches, so the 403 is the guard's.
    assert client.post("/api/find/soulseek", json={"q": "x"}).status_code == 200
    assert seen != []


def _the_line() -> tuple[str, str, str | None, int]:
    run = the_run()
    assert (run.kind, run.trigger, run.outcome) == ("connection", "manual", "failed")
    [line] = item_rows()
    assert (line.kind, line.result) == ("connection", "failed")
    return run.subject, line.label, line.detail, line.hits


@pytest.mark.parametrize("status", [401, 409, 429, 503])
def test_a_failed_soulseek_search_writes_one_connection_run(
    status: int, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _serve(monkeypatch, _search_slskd([], create=status))

    assert client.post("/api/find/soulseek", json={"q": "album"}).status_code == 502

    assert _the_line() == ("Soulseek search", "slskd", f"HTTP {status}", 1)


def test_a_search_slskd_never_ends_is_recorded_in_our_own_words(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No request failed, so there is no status or class to keep."""
    _configure(client)
    now = iter(range(0, 10_000, 10))
    monkeypatch.setattr(soulseek, "clock", lambda: float(next(now)))
    _serve(monkeypatch, lambda request: httpx.Response(200, json={"endedAt": None}))

    r = client.post("/api/find/soulseek", json={"q": "album"})

    assert r.json() == {"detail": soulseek.TOO_SLOW}
    assert _the_line() == ("Soulseek search", "slskd", soulseek.TOO_SLOW, 1)


def test_the_status_poll_writes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nor does any other slskd route but the search."""
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(503))
    others = [route for route in _ROUTES if route[1] != "/api/find/soulseek"]

    for method, path, body in [*others, *others]:
        assert client.request(method, path, json=body).status_code == 502

    assert len(seen) == 2 * len(others) == 12
    assert run_count() == 0


# --- a folder -----------------------------------------------------------------


def test_folder_answers_the_folder_s_files(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    listing = [{"name": "m", "files": [{"filename": "b.flac", "size": 3}]}]
    seen = _serve(monkeypatch, lambda request: httpx.Response(200, json=listing))
    r = client.post("/api/find/soulseek/folder", json={"username": "p q", "folder": "m"})
    assert r.status_code == 200
    assert r.json()["path"] == "m"
    assert [f["name"] for f in r.json()["files"]] == ["b.flac"]
    assert seen[0].url.raw_path == b"/api/v0/users/p%20q/directory"


def test_an_offline_person_is_one_line(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(client)
    _serve(monkeypatch, lambda request: httpx.Response(404))
    r = client.post("/api/find/soulseek/folder", json={"username": "p", "folder": "m"})
    assert r.status_code == 502
    assert r.json() == {"detail": soulseek.OFFLINE}


@pytest.mark.parametrize(
    "body",
    [
        {"username": "", "folder": "m"},
        {"username": "u" * 101, "folder": "m"},
        {"username": "p", "folder": "f" * 1025},
        {"username": "p"},
    ],
    ids=["no username", "long username", "long folder", "no folder"],
)
def test_the_folder_request_is_bounded(
    body: dict[str, object], client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(500))
    assert client.post("/api/find/soulseek/folder", json=body).status_code == 422
    assert seen == []


# --- downloading --------------------------------------------------------------


def test_download_answers_the_counts(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(client)
    reply = {"failures": [{"filename": "m\\b.flac", "message": "no"}]}
    seen = _serve(monkeypatch, lambda request: httpx.Response(207, json=reply))
    body = {
        "username": "p",
        "files": [
            {"folder": "m", "name": "a.flac", "size": 1},
            {"folder": "m", "name": "b.flac", "size": 2},
        ],
    }
    r = client.post("/api/find/soulseek/downloads", json=body)
    assert r.status_code == 200
    assert r.json() == {"queued": 1, "failed": 1}
    assert [f["filename"] for f in json.loads(seen[0].content)["files"]] == [
        "m\\a.flac",
        "m\\b.flac",
    ]


def _files(count: int) -> list[dict[str, object]]:
    return [{"folder": "m", "name": f"{n}.flac", "size": 1} for n in range(count)]


@pytest.mark.parametrize(
    "body",
    [
        {"username": "p", "files": []},
        {"username": "p", "files": _files(1001)},
        {"username": "", "files": _files(1)},
        {"username": "p", "files": [{"folder": "m", "name": "", "size": 1}]},
        {"username": "p", "files": [{"folder": "m", "name": "n" * 513, "size": 1}]},
        {"username": "p", "files": [{"folder": "f" * 1025, "name": "a", "size": 1}]},
        {"username": "p", "files": [{"folder": "m", "name": "a", "size": -1}]},
    ],
    ids=["none", "too many", "no username", "no name", "long name", "long folder", "size"],
)
def test_the_download_request_is_bounded(
    body: dict[str, object], client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(500))
    assert client.post("/api/find/soulseek/downloads", json=body).status_code == 422
    assert seen == []


def test_a_thousand_files_is_accepted(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(client)
    _serve(monkeypatch, lambda request: httpx.Response(201, json={}))
    body = {"username": "p", "files": _files(1000)}
    r = client.post("/api/find/soulseek/downloads", json=body)
    assert r.json() == {"queued": 1000, "failed": 0}


# --- the downloads list -------------------------------------------------------


def test_downloads_answers_the_list_and_whether_any_is_unfinished(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    reply = [
        {
            "username": "p",
            "directories": [
                {
                    "directory": "m",
                    "files": [
                        {
                            "id": "1",
                            "filename": "m\\a.flac",
                            "size": 10,
                            "state": "Queued, Remotely",
                            "percentComplete": 0,
                            "averageSpeed": 0,
                        },
                        {
                            "id": "2",
                            "filename": "m\\b.flac",
                            "size": 10,
                            "state": "Completed, Succeeded",
                            "percentComplete": 100,
                            "averageSpeed": 0,
                            "endedAt": "2026-12-15T10:00:13.1234567Z",
                        },
                    ],
                }
            ],
        }
    ]
    _serve(monkeypatch, lambda request: httpx.Response(200, json=reply))
    r = client.get("/api/find/soulseek/downloads")
    assert r.status_code == 200
    assert r.json() == {
        "people": [
            {
                "username": "p",
                "folders": [
                    {
                        "path": "m",
                        "files": [
                            {
                                "id": "1",
                                "name": "a.flac",
                                "size": 10,
                                "state": "queued",
                                "percent": 0.0,
                                "speed": 0.0,
                                "ended_at": None,
                            },
                            {
                                "id": "2",
                                "name": "b.flac",
                                "size": 10,
                                "state": "done",
                                "percent": 100.0,
                                "speed": 0.0,
                                "ended_at": "2026-12-15T10:00:13.1234567Z",
                            },
                        ],
                    }
                ],
            }
        ],
        "active": True,
    }
