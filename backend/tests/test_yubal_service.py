"""The yubal service against a fake yubal served over ``httpx.MockTransport``.

The real httpx request/response path runs (base-URL joining, status handling,
JSON decoding); only the socket is replaced, through ``client.transport``.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.models.yubal import YubalConnection
from app.yubal import client, service
from app.yubal.config import YubalConfig
from app.yubal.errors import YubalError, YubalNotConfigured

_BASE = "http://yubal:3010"
#: httpx raises idna's ``IDNAError`` (a ``ValueError``, not ``httpx.InvalidURL``)
#: building a request to this host: no socket is ever opened.
_BAD_HOST = "http://xn--.com"
#: httpx raises ``httpx.InvalidURL`` for this one (the port parse fails).
_MALFORMED = "http://[::1"

Handler = Callable[[httpx.Request], httpx.Response]


def _serve(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Route every yubal request through ``handler``; return the requests seen."""
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(client, "transport", httpx.MockTransport(record))
    return seen


def _configured() -> YubalConfig:
    return YubalConfig(base_url=_BASE)


def _job(**overrides: Any) -> dict[str, Any]:
    """One job as yubal v0.10.0 lists it (shape from the owner's NAS, 2026-12-08)."""
    job: dict[str, Any] = {
        "id": "2b559ca5-71b1-40d5-ba15-eef8f788b6b9",
        "url": "https://music.youtube.com/playlist?list=OLAK5uy_n",
        "audio_format": "opus",
        "max_items": 100,
        "subscription_id": None,
        "source": "manual",
        "status": "completed",
        "progress": 100.0,
        "content_info": {
            "title": "Linger",
            "artist": "Royel Otis",
            "year": 2024,
            "track_count": 2,
            "playlist_id": "OLAK5uy_n",
            "url": "https://music.youtube.com/playlist?list=OLAK5uy_n",
            "thumbnail_url": "https://yt3.googleusercontent.com/x=w544-h544",
            "audio_codec": "OPUS",
            "audio_bitrate": 141,
            "kind": "album",
        },
        "download_stats": {"success": 2, "failed": 0, "skipped_by_reason": {}},
        "created_at": "2026-12-04T22:08:59.102467Z",
        "started_at": "2026-12-04T22:08:59.105323Z",
        "completed_at": "2026-12-04T22:09:23.966403Z",
    }
    job.update(overrides)
    return job


# --- not configured -------------------------------------------------------


def test_send_refuses_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "x"}))
    config = YubalConfig()
    with pytest.raises(YubalNotConfigured) as exc:
        service.send(config, "https://music.youtube.com/watch?v=abc")
    assert str(exc.value) == service.NOT_CONFIGURED
    assert seen == []


def test_list_refuses_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": []}))
    config = YubalConfig()
    with pytest.raises(YubalNotConfigured):
        service.list_jobs(config)
    assert seen == []


def test_not_configured_line_points_at_settings() -> None:
    assert "Settings" in service.NOT_CONFIGURED


# --- send -----------------------------------------------------------------


def test_send_posts_the_link_and_returns_the_job_id(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(
        monkeypatch, lambda r: httpx.Response(201, json={"id": "job-1", "message": "Job created"})
    )
    link = "https://music.youtube.com/watch?v=abc"
    assert service.send(_configured(), link) == "job-1"
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == f"{_BASE}/api/jobs"
    # Exactly the chosen link, nothing else (no max_items of our own).
    assert json.loads(request.content) == {"url": link}


def test_a_trailing_slash_on_the_base_url_still_reaches_the_route(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "job-1"}))
    service.send(YubalConfig(base_url=f"{_BASE}/"), "https://music.youtube.com/watch?v=abc")
    assert str(seen[0].url) == f"{_BASE}/api/jobs"


def _send_failure(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> str:
    _serve(monkeypatch, handler)
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.send(config, "https://music.youtube.com/watch?v=abc")
    return str(exc.value)


def test_send_queue_full_is_its_own_line(monkeypatch: pytest.MonkeyPatch) -> None:
    line = _send_failure(
        monkeypatch,
        lambda r: httpx.Response(409, json={"error": "queue_full", "message": "Queue is full"}),
    )
    assert line == service.QUEUE_FULL


def test_send_link_refused_is_its_own_line(monkeypatch: pytest.MonkeyPatch) -> None:
    line = _send_failure(
        monkeypatch, lambda r: httpx.Response(422, json={"detail": [{"msg": "Unsupported URL"}]})
    )
    assert line == service.LINK_REFUSED


def test_send_other_status_names_the_status_not_the_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = _send_failure(monkeypatch, lambda r: httpx.Response(500, text="Traceback: boom"))
    assert line == "yubal returned an error (HTTP 500)."
    assert "Traceback" not in line


def test_send_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    assert _send_failure(monkeypatch, refuse) == service.UNREACHABLE


def test_send_timeout_reads_as_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    assert _send_failure(monkeypatch, slow) == service.UNREACHABLE


def test_send_unreadable_2xx_says_check_the_downloads_and_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # yubal said 2xx, so it may have queued the link: a plain "couldn't read"
    # would invite a retry and a second download.
    caplog.set_level(logging.WARNING, logger="app.yubal.service")
    line = _send_failure(monkeypatch, lambda r: httpx.Response(201, text="<html>"))
    assert line == service.SENT_UNREADABLE
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None


def test_send_to_a_malformed_base_url_reads_as_unreachable() -> None:
    # No transport patched: httpx refuses the URL before any socket exists.
    config = YubalConfig(base_url=_MALFORMED)
    with pytest.raises(YubalError) as exc:
        service.send(config, "https://music.youtube.com/watch?v=a")
    assert str(exc.value) == service.UNREACHABLE


def test_send_to_an_unencodable_host_reads_as_unreachable_and_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # No transport patched: idna refuses the host while httpx builds the
    # request, before any socket exists. That ValueError is an address problem,
    # not an unreadable reply.
    caplog.set_level(logging.WARNING, logger="app.yubal.service")
    config = YubalConfig(base_url=_BAD_HOST)
    with pytest.raises(YubalError) as exc:
        service.send(config, "https://music.youtube.com/watch?v=a")
    assert str(exc.value) == service.UNREACHABLE
    (record,) = caplog.records
    assert record.exc_info is not None


def test_send_to_a_schemeless_base_url_reads_as_unreachable() -> None:
    config = YubalConfig(base_url="yubal:3010")
    with pytest.raises(YubalError) as exc:
        service.send(config, "https://music.youtube.com/watch?v=a")
    assert str(exc.value) == service.UNREACHABLE


# --- list -----------------------------------------------------------------


def test_list_trims_each_job_to_what_the_page_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [_job()]}))
    (job,) = service.list_jobs(_configured())
    assert job.model_dump() == {
        "id": "2b559ca5-71b1-40d5-ba15-eef8f788b6b9",
        "url": "https://music.youtube.com/playlist?list=OLAK5uy_n",
        "status": "completed",
        "progress": 100.0,
        "title": "Linger",
        "artist": "Royel Otis",
        "kind": "album",
        "track_count": 2,
        "thumbnail_url": "https://yt3.googleusercontent.com/x=w544-h544",
        "audio_codec": "OPUS",
        "audio_bitrate": 141,
        "created_at": datetime(2026, 12, 4, 22, 8, 59, 102467, tzinfo=UTC),
        "completed_at": datetime(2026, 12, 4, 22, 9, 23, 966403, tzinfo=UTC),
    }
    assert seen[0].method == "GET"
    assert str(seen[0].url) == f"{_BASE}/api/jobs"


def test_list_is_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    # yubal lists oldest first (FIFO); the page wants the newest on top.
    jobs = [
        _job(id="old", created_at="2026-12-04T10:00:00Z"),
        _job(id="new", created_at="2026-12-07T10:00:00Z"),
        _job(id="mid", created_at="2026-12-05T10:00:00Z"),
    ]
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": jobs}))
    assert [j.id for j in service.list_jobs(_configured())] == ["new", "mid", "old"]


def test_mixed_naive_and_aware_created_at_still_sorts(monkeypatch: pytest.MonkeyPatch) -> None:
    # A broken or hostile server at the saved address can send an offset-less
    # time next to ``Z`` ones; the sort keys on epoch seconds so the two kinds
    # cannot raise TypeError on being compared.
    jobs = [
        _job(id="old", created_at="2026-12-04T10:00:00Z"),
        _job(id="naive", created_at="2026-12-06T10:00:00"),
        _job(id="new", created_at="2026-12-07T10:00:00Z"),
    ]
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": jobs}))
    assert [j.id for j in service.list_jobs(_configured())] == ["new", "naive", "old"]


def test_a_pending_job_has_no_content_info_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    pending = _job(status="pending", progress=0.0, content_info=None, completed_at=None)
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [pending]}))
    (job,) = service.list_jobs(_configured())
    assert job.status == "pending"
    assert job.title is None
    assert job.audio_bitrate is None
    assert job.completed_at is None
    # The link stays, so the row has something to show before yubal reads it.
    assert job.url == "https://music.youtube.com/playlist?list=OLAK5uy_n"


@pytest.mark.parametrize(
    "status",
    ["pending", "fetching_info", "downloading", "importing", "completed", "failed", "cancelled"],
)
def test_every_yubal_status_is_accepted(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [_job(status=status)]}))
    assert service.list_jobs(_configured())[0].status == status


def test_an_unknown_kind_does_not_fail_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    # ``kind`` is only shown; a kind a newer yubal adds is passed through.
    info = {**_job()["content_info"], "kind": "compilation"}
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [_job(content_info=info)]}))
    assert service.list_jobs(_configured())[0].kind == "compilation"


def test_an_unknown_status_fails_the_list_with_a_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # ``status`` stays closed (polling depends on it), so the list fails; the
    # log says which value did it.
    caplog.set_level(logging.WARNING, logger="app.yubal.service")
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [_job(status="paused")]}))
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == service.UNREADABLE
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None
    assert "paused" in str(record.exc_info[1])


@pytest.mark.parametrize("base_url", [_MALFORMED, _BAD_HOST])
def test_list_from_a_bad_address_reads_as_unreachable(base_url: str) -> None:
    config = YubalConfig(base_url=base_url)
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == service.UNREACHABLE


def test_list_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _serve(monkeypatch, refuse)
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == service.UNREACHABLE


def test_list_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(503, text="down"))
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == "yubal returned an error (HTTP 503)."


def test_list_unreadable_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [{"id": 1}]}))
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == service.UNREADABLE


def test_a_non_finite_progress_is_an_unreadable_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python's JSON reader takes a bare ``NaN`` (a genuine yubal sends null),
    # but no response can render it: ``progress`` is a ``FiniteFloat``, so
    # the body fails at the seam and the list reports its one unreadable
    # line instead of the response render 500ing later.
    _serve(
        monkeypatch,
        lambda r: httpx.Response(
            200,
            content=(
                b'{"jobs": [{"id": "x", "url": "u", "status": "downloading",'
                b' "progress": NaN, "created_at": "2026-12-04T10:00:00Z"}]}'
            ),
            headers={"content-type": "application/json"},
        ),
    )
    config = _configured()
    with pytest.raises(YubalError) as exc:
        service.list_jobs(config)
    assert str(exc.value) == service.UNREADABLE


# --- connection test ------------------------------------------------------


def test_connection_unconfigured() -> None:
    assert service.test_connection(YubalConfig()) == YubalConnection(
        ok=False, error="yubal is not set up."
    )


def test_connection_ok_calls_health(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json={"status": "healthy"}))
    assert service.test_connection(_configured()) == YubalConnection(ok=True, error=None)
    assert seen[0].method == "GET"
    assert str(seen[0].url) == f"{_BASE}/api/health"


def test_connection_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    _serve(monkeypatch, refuse)
    assert service.test_connection(_configured()) == YubalConnection(
        ok=False, error=service.UNREACHABLE
    )


def test_connection_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(404, text="nope"))
    assert service.test_connection(_configured()) == YubalConnection(
        ok=False, error="yubal returned an error (HTTP 404)."
    )


@pytest.mark.parametrize(
    "body",
    [
        # MusicDrop's own /api/health answers 200 with another status.
        {"status": "ok"},
        {},
    ],
)
def test_connection_to_something_else_is_not_ok(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, Any]
) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(200, json=body))
    assert service.test_connection(_configured()) == YubalConnection(
        ok=False, error=service.NOT_YUBAL
    )


def test_connection_to_an_html_page_is_not_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    # yubal's single-page app answers 200 HTML for an /api/* path it lacks.
    _serve(monkeypatch, lambda r: httpx.Response(200, html="<!doctype html><html></html>"))
    assert service.test_connection(_configured()) == YubalConnection(
        ok=False, error=service.NOT_YUBAL
    )


@pytest.mark.parametrize("base_url", [_MALFORMED, _BAD_HOST])
def test_connection_to_a_bad_address_is_a_result_not_a_raise(base_url: str) -> None:
    assert service.test_connection(YubalConfig(base_url=base_url)) == YubalConnection(
        ok=False, error=service.UNREACHABLE
    )


# --- the client ------------------------------------------------------------

_TEN_SECONDS = {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}


@pytest.mark.parametrize(
    ("call", "reply"),
    [
        (lambda: client.health(_BASE), {"status": "healthy"}),
        (lambda: client.create_job(_BASE, "https://music.youtube.com/watch?v=a"), {"id": "j"}),
        (lambda: client.list_jobs(_BASE), {"jobs": []}),
    ],
    ids=["health", "create_job", "list_jobs"],
)
def test_every_request_has_a_timeout(
    monkeypatch: pytest.MonkeyPatch, call: Callable[[], object], reply: dict[str, Any]
) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json=reply))
    call()
    (request,) = seen
    assert request.extensions["timeout"] == _TEN_SECONDS
