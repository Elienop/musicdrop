"""What holds for every by-hand action that records a service that did not answer.

Which line each one writes is tested beside its route. Here: the route's answer
never depends on the history, nothing private is stored, and what is not a
connection problem writes nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Final, NamedTuple, NoReturn

import httpx
import httpx2
import pytest
import requests
from fastapi.testclient import TestClient

from app.activity.recorder import Recorder, get_recorder, reset_recorder
from app.config import settings
from app.plex import service as plex_service
from app.slskd import client as slskd_client
from app.slskd import soulseek
from app.youtube_music import search as youtube_search
from app.yubal import client as yubal_client
from tests._activity_rows import item_rows, run_count, the_run

#: What a client library quotes in an error. The key is not a saved one, so the
#: masker does not know it: only leaving the text out keeps it from the history.
_QUOTED: Final = "GET http://sam:fake-pw@fake-host.lan:5030/x?token=fake-unsaved-key failed"
_PRIVATE: Final = ("sam", "fake-pw", "fake-host", "5030", "://", "fake-unsaved-key", "fake-words")


class _Action(NamedTuple):
    method: str
    path: str
    body: dict[str, str] | None = None


_SOULSEEK: Final = _Action("POST", "/api/find/soulseek", {"q": "fake-words"})
_YOUTUBE: Final = _Action("GET", "/api/find/youtube-music?q=fake-words")
_SEND: Final = _Action("POST", "/api/yubal/jobs", {"url": "https://fake-host.lan/fake-words"})
_TESTS: Final = [_Action("POST", f"/api/{name}/test") for name in ("plex", "slskd", "yubal")]
_ACTIONS: Final = [_SOULSEEK, _YOUTUBE, _SEND, *_TESTS]

every_action = pytest.mark.parametrize("action", _ACTIONS, ids=lambda a: a.path)


class _YoutubeMusic:
    def search(self, _query: str, **_kwargs: object) -> list[dict[str, object]]:
        return []


class _Plex:
    friendlyName = "Living Room"


def _ask(client: TestClient, action: _Action) -> httpx2.Response:
    return client.request(action.method, action.path, json=action.body)


def _raise(error: Exception) -> NoReturn:
    raise error


def _configure(client: TestClient) -> None:
    address = {"base_url": "http://sam:fake-pw@fake-host.lan:5030", "token": "fake-saved-key"}
    for service in ("plex", "slskd"):
        assert client.put(f"/api/{service}/settings", json=address).status_code == 200
    only_url = {"base_url": address["base_url"]}
    assert client.put("/api/yubal/settings", json=only_url).status_code == 200


def _serve(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[httpx.Request], httpx.Response]
) -> None:
    """slskd and yubal as ``answer``, over every way they are asked."""
    monkeypatch.setattr(slskd_client, "transport", httpx.MockTransport(answer))
    monkeypatch.setattr(yubal_client, "transport", httpx.MockTransport(answer))
    monkeypatch.setattr(httpx, "get", lambda url, **_kwargs: answer(httpx.Request("GET", url)))
    monkeypatch.setattr(soulseek, "sleep", lambda _seconds: None)


def _all_down(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda _request: _raise(httpx.ConnectError(_QUOTED)))
    down = requests.ConnectionError(_QUOTED)
    monkeypatch.setattr(plex_service.client, "connect", lambda *_args: _raise(down))
    monkeypatch.setattr(youtube_search, "get_client", lambda: _raise(down))


def _all_up(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/responses"):
            return httpx.Response(200, json=[])
        if path.endswith("/version"):
            return httpx.Response(200, json="0.26.2", request=request)
        reply = {"id": "1", "status": "healthy", "endedAt": "2026-12-15T10:00:00Z"}
        return httpx.Response(200, json=reply)

    _serve(monkeypatch, answer)
    monkeypatch.setattr(plex_service.client, "connect", lambda *_args: _Plex())
    monkeypatch.setattr(youtube_search, "get_client", _YoutubeMusic)


def _no_disk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "not-a-folder").write_bytes(b"")
    monkeypatch.setattr(settings, "activity_dir", str(tmp_path / "not-a-folder"))
    reset_recorder()
    assert not get_recorder().available


def _a_bug(monkeypatch: pytest.MonkeyPatch, _tmp_path: Path) -> None:
    monkeypatch.setattr(Recorder, "_use", lambda *_args: _raise(RuntimeError("bug")))


@pytest.mark.parametrize("break_history", [_no_disk, _a_bug])
@every_action
def test_the_answer_is_the_same_whether_or_not_the_history_works(
    action: _Action,
    break_history: Callable[[pytest.MonkeyPatch, Path], None],
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(client)
    _all_down(monkeypatch)

    with monkeypatch.context() as patched:
        patched.setattr(Recorder, "note_connection", lambda *_args: None)
        unrecorded = _ask(client, action)
    assert run_count() == 0
    recorded = _ask(client, action)
    assert run_count() == 1
    break_history(monkeypatch, tmp_path)
    not_written = _ask(client, action)

    for answer in (recorded, not_written):
        assert answer.status_code == unrecorded.status_code
        assert answer.content == unrecorded.content
        assert answer.headers.multi_items() == unrecorded.headers.multi_items()


@every_action
def test_neither_the_address_nor_a_key_nor_what_was_asked_for_is_stored(
    action: _Action, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _all_down(monkeypatch)

    _ask(client, action)

    run = the_run()
    [line] = item_rows()
    assert line.detail in ("ConnectError", "ConnectionError")
    assert [word for word in _PRIVATE if word in repr((run, line))] == []


@every_action
def test_the_history_is_written_off_the_event_loop(
    action: _Action, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write waits for the store's lock, which a job or a slow disk can hold."""
    on_loop: list[bool] = []

    def spy(*_args: object) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)

    _configure(client)
    _all_down(monkeypatch)
    monkeypatch.setattr(Recorder, "note_connection", spy)

    _ask(client, action)

    assert on_loop == [False]


@every_action
def test_a_service_that_answers_writes_nothing(
    action: _Action, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _all_up(monkeypatch)

    answer = _ask(client, action)

    assert answer.status_code == 200
    assert answer.json().get("ok", True) is True
    assert run_count() == 0


@pytest.mark.parametrize("action", [_SOULSEEK, _SEND, *_TESTS], ids=lambda a: a.path)
def test_a_service_that_is_not_set_up_writes_nothing(
    action: _Action, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _all_down(monkeypatch)

    answer = _ask(client, action)

    assert answer.status_code == 409 or answer.json()["ok"] is False
    assert run_count() == 0


@pytest.mark.parametrize(
    "action",
    [
        _SOULSEEK._replace(body={"q": " "}),
        _SEND._replace(body={"url": ""}),
        _YOUTUBE._replace(path="/api/find/youtube-music?q="),
    ],
    ids=lambda a: a.path,
)
def test_a_request_we_refuse_writes_nothing(
    action: _Action, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _all_down(monkeypatch)

    assert _ask(client, action).status_code == 422
    assert run_count() == 0
