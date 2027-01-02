"""yubal routes: settings, connection test, send, and the downloads list.

A fake yubal answers over ``httpx.MockTransport`` (``app.yubal.client.transport``),
so no socket is opened. The ``client`` fixture points ``settings.beets_dir`` at
a tmp dir, so ``yubal.json`` lands there.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.yubal import client as yubal_client
from app.yubal import service
from tests._activity_rows import item_rows, run_count, the_run

_BASE = "http://192.168.1.10:3010"
_LINK = "https://music.youtube.com/watch?v=aBc123"


def _serve(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(yubal_client, "transport", httpx.MockTransport(record))
    return seen


def _configure(client: TestClient) -> None:
    r = client.put("/api/yubal/settings", json={"base_url": _BASE})
    assert r.status_code == 200


# --- settings -------------------------------------------------------------


def test_settings_round_trip(client: TestClient) -> None:
    r = client.get("/api/yubal/settings")
    assert r.status_code == 200
    assert r.json() == {"base_url": "", "configured": False}

    r = client.put("/api/yubal/settings", json={"base_url": f"  {_BASE}  "})
    assert r.status_code == 200
    assert r.json() == {"base_url": _BASE, "configured": True}
    assert client.get("/api/yubal/settings").json() == {"base_url": _BASE, "configured": True}


def test_settings_accept_a_private_address(client: TestClient) -> None:
    # Unrestricted like slskd's base URL: every self-hosted yubal is private.
    r = client.put("/api/yubal/settings", json={"base_url": "http://yubal:8000"})
    assert r.status_code == 200
    assert r.json()["configured"] is True


def test_saving_an_empty_url_unconfigures_yubal(client: TestClient) -> None:
    _configure(client)
    r = client.put("/api/yubal/settings", json={"base_url": ""})
    assert r.json() == {"base_url": "", "configured": False}


def test_settings_url_is_bounded(client: TestClient) -> None:
    r = client.put("/api/yubal/settings", json={"base_url": "http://x/" + "a" * 2048})
    assert r.status_code == 422


# --- connection test ------------------------------------------------------


def test_test_endpoint_unconfigured(client: TestClient) -> None:
    r = client.post("/api/yubal/test")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "yubal is not set up."}


def test_test_endpoint_ok(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json={"status": "healthy"}))
    _configure(client)
    r = client.post("/api/yubal/test")
    assert r.json() == {"ok": True, "error": None}
    assert str(seen[0].url) == f"{_BASE}/api/health"


def test_test_endpoint_with_an_unencodable_host_answers_200(client: TestClient) -> None:
    # httpx raises idna's ValueError building the request (no socket): the
    # route still answers with the one line, never a 500.
    r = client.put("/api/yubal/settings", json={"base_url": "http://xn--.com"})
    assert r.status_code == 200
    r = client.post("/api/yubal/test")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": service.UNREACHABLE}


# --- send -----------------------------------------------------------------


def test_send_returns_yubals_job_id(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "job-1"}))
    _configure(client)
    r = client.post("/api/yubal/jobs", json={"url": f" {_LINK} "})
    assert r.status_code == 200
    assert r.json() == {"id": "job-1"}
    assert json.loads(seen[0].content) == {"url": _LINK}


def test_send_unconfigured_is_409_with_one_line(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "job-1"}))
    r = client.post("/api/yubal/jobs", json={"url": _LINK})
    assert r.status_code == 409
    assert r.json() == {"detail": service.NOT_CONFIGURED}
    assert seen == []


@pytest.mark.parametrize(
    ("upstream", "line"),
    [
        (httpx.Response(409, json={"error": "queue_full"}), service.QUEUE_FULL),
        (httpx.Response(422, json={"detail": []}), service.LINK_REFUSED),
        (httpx.Response(500, text="boom"), "yubal returned an error (HTTP 500)."),
    ],
)
def test_send_yubal_refusals_are_502_with_one_line(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    upstream: httpx.Response,
    line: str,
) -> None:
    _serve(monkeypatch, lambda r: upstream)
    _configure(client)
    r = client.post("/api/yubal/jobs", json={"url": _LINK})
    assert r.status_code == 502
    assert r.json() == {"detail": line}


def test_send_unreachable_is_502(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _serve(monkeypatch, refuse)
    _configure(client)
    r = client.post("/api/yubal/jobs", json={"url": _LINK})
    assert r.status_code == 502
    assert r.json() == {"detail": service.UNREACHABLE}


@pytest.mark.parametrize("url", ["", "   ", "x" * 2049])
def test_send_link_is_bounded(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "job-1"}))
    _configure(client)
    r = client.post("/api/yubal/jobs", json={"url": url})
    assert r.status_code == 422
    assert seen == []


def test_send_does_not_validate_the_link_itself(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # yubal judges the link (its is_supported_url); MusicDrop only bounds it.
    seen = _serve(monkeypatch, lambda r: httpx.Response(201, json={"id": "job-2"}))
    _configure(client)
    r = client.post("/api/yubal/jobs", json={"url": "not even a url"})
    assert r.status_code == 200
    assert json.loads(seen[0].content) == {"url": "not even a url"}


# --- list -----------------------------------------------------------------


def _the_line() -> tuple[str, str, str | None, int]:
    run = the_run()
    assert (run.kind, run.trigger, run.outcome) == ("connection", "manual", "failed")
    [line] = item_rows()
    assert (line.kind, line.result) == ("connection", "failed")
    return run.subject, line.label, line.detail, line.hits


@pytest.mark.parametrize("status", [409, 500])
def test_a_failed_yubal_send_writes_one_connection_run(
    status: int, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _serve(monkeypatch, lambda request: httpx.Response(status))

    assert client.post("/api/yubal/jobs", json={"url": _LINK}).status_code == 502

    assert _the_line() == ("YouTube Music download", "yubal", f"HTTP {status}", 1)


def test_a_link_yubal_refuses_is_not_a_connection_problem(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 422 is yubal working: it read the link and cannot download it."""
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(422))

    r = client.post("/api/yubal/jobs", json={"url": _LINK})

    assert (r.status_code, r.json()) == (502, {"detail": "yubal can’t download this link."})
    assert len(seen) == 1
    assert run_count() == 0


@pytest.mark.parametrize(
    ("answer", "reason"),
    [(httpx.Response(502), "HTTP 502"), (httpx.Response(200, text="<html>"), "ValidationError")],
    ids=["an error", "not yubal"],
)
def test_a_failed_yubal_test_writes_one_connection_run(
    answer: httpx.Response, reason: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    _serve(monkeypatch, lambda request: answer)

    assert client.post("/api/yubal/test").json()["ok"] is False

    assert _the_line() == ("yubal test", "yubal", reason, 1)


def test_the_downloads_poll_writes_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(client)
    seen = _serve(monkeypatch, lambda request: httpx.Response(503))

    for _poll in range(3):
        assert client.get("/api/yubal/jobs").status_code == 502

    assert len(seen) == 3
    assert run_count() == 0


def _job(**overrides: Any) -> dict[str, Any]:
    job: dict[str, Any] = {
        "id": "a",
        "url": _LINK,
        "status": "downloading",
        "progress": 42.5,
        "content_info": {
            "title": "Linger",
            "artist": "Royel Otis",
            "track_count": 1,
            "thumbnail_url": "https://i.ytimg.com/vi/x/sddefault.jpg",
            "audio_codec": None,
            "audio_bitrate": None,
            "kind": "track",
        },
        "created_at": "2026-12-07T13:24:32.693758Z",
        "completed_at": None,
    }
    job.update(overrides)
    return job


def test_list_returns_the_trimmed_jobs(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [_job()]}))
    _configure(client)
    r = client.get("/api/yubal/jobs")
    assert r.status_code == 200
    assert r.json() == {
        "jobs": [
            {
                "id": "a",
                "url": _LINK,
                "status": "downloading",
                "progress": 42.5,
                "title": "Linger",
                "artist": "Royel Otis",
                "kind": "track",
                "track_count": 1,
                "thumbnail_url": "https://i.ytimg.com/vi/x/sddefault.jpg",
                "audio_codec": None,
                "audio_bitrate": None,
                "created_at": "2026-12-07T13:24:32.693758Z",
                "completed_at": None,
                "playlist_id": None,
                "totals": None,
                # This fake answers every path with the jobs body, which is
                # not a log: the list still answers, without live tracks.
                "live": None,
            }
        ]
    }


def _entry(message: str, entry_type: str = "default", **fields: Any) -> dict[str, Any]:
    """One yubal ``LogEntry`` as ``GET /api/logs`` serves it."""
    return {
        "timestamp": "12:00:00",
        "level": "INFO",
        "message": message,
        "entry_type": entry_type,
        **fields,
    }


def _started(current: int, total: int, title: str) -> dict[str, Any]:
    return _entry(
        f"Artist A - {title}",
        "progress",
        event_type="track_download",
        current=current,
        total=total,
        track_title=title,
        track_artist="Artist A",
    )


def test_live_carries_only_the_total_titles_artists_and_outcomes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/music/Secret Folder/One.opus"
    log = [
        _entry("Starting new download", "header", header="New Download"),
        _entry(f"URL: {_LINK}"),
        _started(1, 2, "One"),
        _entry("Found lyrics from lrclib for 'One'"),
        _entry(f"Downloaded: '{path}'", "status", status="success", file_path=path),
        _started(2, 2, "Two"),
    ]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/logs":
            return httpx.Response(200, json=log)
        return httpx.Response(200, json={"jobs": [_job()]})

    _serve(monkeypatch, handle)
    _configure(client)
    r = client.get("/api/yubal/jobs")
    assert r.status_code == 200
    assert r.json()["jobs"][0]["live"] == {
        "total": 2,
        "tracks": [
            {"title": "One", "artist": "Artist A", "outcome": "downloaded"},
            {"title": "Two", "artist": "Artist A", "outcome": None},
        ],
    }
    for leak in ("Secret Folder", "Downloaded:", "lrclib", "URL:", "New Download"):
        assert leak not in r.text


def test_a_finished_download_keeps_its_failed_track_but_never_the_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "/music/Secret Folder/Two.opus"
    reason = "unable to download video data: HTTP Error 403: Forbidden"
    log = [
        _entry("Starting new download", "header", header="New Download"),
        _entry(f"URL: {_LINK}"),
        _started(1, 2, "One"),
        _entry(f"Track 'One' failed: {reason}", level="ERROR"),
        _started(2, 2, "Two"),
        _entry(f"Downloaded: '{path}'", "status", status="success", file_path=path),
        _entry("Downloads complete", "stats", stats={"success": 1, "failed": 1}),
        _entry("Failed Downloads (1 track)", "header", header="Failed Downloads (1 track)"),
        _entry(
            f"Artist A - One: {reason}",
            "status",
            status="failed",
            track_title="One",
            track_artist="Artist A",
        ),
        _entry("Album download complete", "status", status="success"),
    ]
    stats = {"success": 1, "failed": 1, "skipped_by_reason": {}}
    finished = _job(status="completed", progress=100.0, download_stats=stats)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/logs":
            return httpx.Response(200, json=log)
        return httpx.Response(200, json={"jobs": [finished]})

    _serve(monkeypatch, handle)
    _configure(client)
    r = client.get("/api/yubal/jobs")
    assert r.status_code == 200
    assert r.json()["jobs"][0]["live"] == {
        "total": 2,
        "tracks": [
            {"title": "One", "artist": "Artist A", "outcome": "failed"},
            {"title": "Two", "artist": "Artist A", "outcome": "downloaded"},
        ],
    }
    for leak in ("403", "Forbidden", "Secret Folder", "Failed Downloads", "URL:"):
        assert leak not in r.text


def test_list_unconfigured_is_409(client: TestClient) -> None:
    r = client.get("/api/yubal/jobs")
    assert r.status_code == 409
    assert r.json() == {"detail": service.NOT_CONFIGURED}


def test_list_unreachable_is_502(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    _serve(monkeypatch, refuse)
    _configure(client)
    r = client.get("/api/yubal/jobs")
    assert r.status_code == 502
    assert r.json() == {"detail": service.UNREACHABLE}
