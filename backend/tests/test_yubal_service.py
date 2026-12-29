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

from app.models.yubal import YubalConnection, YubalJob, YubalLive, YubalLiveTrack, YubalTotals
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
        "playlist_id": "OLAK5uy_n",
        "totals": {"downloaded": 2, "already_there": 0, "skipped": 0, "failed": 0},
        "live": None,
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
    assert isinstance(record.exc_info, tuple)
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


# --- totals and playlist id -------------------------------------------------


def _list_one(monkeypatch: pytest.MonkeyPatch, job: dict[str, Any]) -> YubalJob:
    _serve(monkeypatch, lambda r: httpx.Response(200, json={"jobs": [job]}))
    (trimmed,) = service.list_jobs(_configured())
    return trimmed


def test_a_finished_job_carries_yubals_totals(monkeypatch: pytest.MonkeyPatch) -> None:
    stats = {
        "success": 5,
        "failed": 1,
        "skipped_by_reason": {"file_exists": 2, "ugc": 1, "region_unavailable": 3},
    }
    job = _list_one(monkeypatch, _job(download_stats=stats))
    assert job.totals == YubalTotals(downloaded=5, already_there=2, skipped=4, failed=1)


def test_a_skip_reason_a_newer_yubal_adds_counts_as_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stats = {"success": 1, "failed": 0, "skipped_by_reason": {"some_new_reason": 2}}
    job = _list_one(monkeypatch, _job(download_stats=stats))
    assert job.totals == YubalTotals(downloaded=1, already_there=0, skipped=2, failed=0)


def test_totals_default_like_yubals_own(monkeypatch: pytest.MonkeyPatch) -> None:
    # PhaseStats defaults every count to 0 and the reasons to {} (v0.10.0 /openapi.json).
    job = _list_one(monkeypatch, _job(download_stats={}))
    assert job.totals == YubalTotals(downloaded=0, already_there=0, skipped=0, failed=0)


def test_a_job_without_download_stats_has_no_totals(monkeypatch: pytest.MonkeyPatch) -> None:
    absent = _job()
    del absent["download_stats"]
    assert _list_one(monkeypatch, absent).totals is None
    assert _list_one(monkeypatch, _job(download_stats=None)).totals is None


def test_the_playlist_id_is_yubals_own(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _list_one(monkeypatch, _job()).playlist_id == "OLAK5uy_n"


def test_an_empty_or_missing_playlist_id_is_null(monkeypatch: pytest.MonkeyPatch) -> None:
    # yubal defaults ``playlist_id`` to "" (v0.10.0 /openapi.json ``ContentInfo``).
    info = {**_job()["content_info"], "playlist_id": ""}
    assert _list_one(monkeypatch, _job(content_info=info)).playlist_id is None
    pending = _job(status="pending", content_info=None, download_stats=None)
    assert _list_one(monkeypatch, pending).playlist_id is None


def test_a_null_playlist_id_does_not_fail_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    # Every other ``ContentInfo`` field is nullable here; a yubal sending null
    # for this one must not make the whole list unreadable.
    info = {**_job()["content_info"], "playlist_id": None}
    assert _list_one(monkeypatch, _job(content_info=info)).playlist_id is None


# --- live: what yubal is on --------------------------------------------------

_URL = "https://music.youtube.com/playlist?list=OLAK5uy_n"
_OTHER_URL = "https://music.youtube.com/playlist?list=OLAK5uy_other"
#: Stand-ins for what must never leave the log: a file path and message text.
_SECRET_DIR = "/music/Secret Folder"


def _entry(message: str, entry_type: str = "default", **fields: Any) -> dict[str, Any]:
    """One ``LogEntry`` as yubal v0.10.0 serialises it (``log_buffer.py:130-153``)."""
    return {
        "timestamp": "12:00:00",
        "level": "INFO",
        "message": message,
        "entry_type": entry_type,
        **fields,
    }


def _download_header(url: str) -> list[dict[str, Any]]:
    # The extractor's own stats line comes before the first track starts (v0.10.0
    # ``services/extractor.py:356-370``, then ``playlist_download_service.py:388-392``).
    extraction = {"stats_type": "extraction", "success": 4, "failed": 0, "skipped_by_reason": {}}
    return [
        _entry("Starting new download", "header", header="New Download"),
        _entry(f"URL: {url}"),
        _entry("Fetching metadata", "phase", phase="extracting", phase_num=1),
        _entry("Album contains 4 tracks", "stats", stats=extraction),
        _entry("Downloading 4 tracks", "phase", phase="downloading", phase_num=2),
    ]


def _start(current: int, total: int, title: str, artist: str | None = "Artist A") -> dict[str, Any]:
    return _entry(
        f"{artist} - {title}",
        "progress",
        event_type="track_download",
        current=current,
        total=total,
        track_title=title,
        track_artist=artist,
    )


def _wrote(status: str, name: str) -> dict[str, Any]:
    path = f"{_SECRET_DIR}/{name}.opus"
    return _entry(f"Downloaded: '{path}'", "status", status=status, file_path=path)


def _stats_line() -> dict[str, Any]:
    stats = {"stats_type": "download", "success": 1, "failed": 1, "skipped_by_reason": {}}
    return _entry("Downloads complete", "stats", stats=stats)


def _serve_yubal(
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[dict[str, Any]],
    logs: Handler | list[dict[str, Any]],
) -> list[httpx.Request]:
    """yubal's two routes: the jobs list, and ``logs`` for ``/api/logs``."""
    logs_handler: Handler = logs if callable(logs) else (lambda r: httpx.Response(200, json=logs))

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/logs":
            return logs_handler(request)
        return httpx.Response(200, json={"jobs": jobs})

    return _serve(monkeypatch, handle)


def _active(status: str = "downloading", **overrides: Any) -> dict[str, Any]:
    return _job(status=status, progress=40.0, download_stats=None, completed_at=None, **overrides)


def _live_of(jobs: list[YubalJob], job_id: str) -> YubalLive | None:
    (job,) = (j for j in jobs if j.id == job_id)
    return job.live


@pytest.mark.parametrize("status", ["pending", "completed", "failed", "cancelled"])
def test_with_no_job_downloading_the_log_is_not_read(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    seen = _serve_yubal(monkeypatch, [_job(status=status)], [])
    (job,) = service.list_jobs(_configured())
    assert job.live is None
    assert [r.url.path for r in seen] == ["/api/jobs"]


def test_a_job_still_reading_its_link_shows_its_first_track_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # yubal moves a job on from ``fetching_info`` only once its first track has
    # ended (``services/download_service.py:457-471``): while track 1 downloads,
    # the job is still ``fetching_info``.
    log = [*_download_header(_URL), _start(1, 4, "One")]
    seen = _serve_yubal(monkeypatch, [_active("fetching_info")], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=4, tracks=[YubalLiveTrack(title="One", artist="Artist A", outcome=None)]
    )
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


def test_an_empty_list_reads_no_log(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _serve_yubal(monkeypatch, [], [])
    assert service.list_jobs(_configured()) == []
    assert [r.url.path for r in seen] == ["/api/jobs"]


def test_the_downloading_job_lists_the_tracks_yubal_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = [
        # An earlier download: none of it is this job's.
        *_download_header(_OTHER_URL),
        _start(1, 1, "Elsewhere"),
        _wrote("success", "Elsewhere"),
        _stats_line(),
        # This job's download.
        *_download_header(_URL),
        _start(1, 4, "One"),
        _entry("Found lyrics from lrclib for 'One'"),
        _wrote("success", "One"),
        _start(2, 4, "Two", artist=None),
        _wrote("skipped", "Two"),
        _start(3, 4, "Three"),
        _entry("Track 'Three' failed: no video", level="ERROR"),
        _start(4, 4, "Four"),
    ]
    jobs = [_job(id="done", created_at="2026-12-04T10:00:00Z"), _active(id="now")]
    seen = _serve_yubal(monkeypatch, jobs, log)
    listed = service.list_jobs(_configured())
    assert _live_of(listed, "now") == YubalLive(
        total=4,
        tracks=[
            YubalLiveTrack(title="One", artist="Artist A", outcome="downloaded"),
            YubalLiveTrack(title="Two", artist=None, outcome="already_there"),
            YubalLiveTrack(title="Three", artist="Artist A", outcome="failed"),
            YubalLiveTrack(title="Four", artist="Artist A", outcome=None),
        ],
    )
    # A finished download yubal counted no failed track in shows totals only.
    assert _live_of(listed, "done") is None
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


def test_an_importing_job_ends_its_last_track_at_the_stats_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = [
        *_download_header(_URL),
        _start(1, 2, "One"),
        _wrote("success", "One"),
        _start(2, 2, "Two"),
        _entry("Track 'Two' failed: no video", level="ERROR"),
        _stats_line(),
        # After the loop: the cover, m3u, ReplayGain, the failed-tracks summary
        # (itself a header) and the closing line mark nothing.
        _entry("Saving cover", "phase", phase="composing", phase_num=3),
        _entry(
            f"Saved cover: '{_SECRET_DIR}/cover.jpg'",
            "file",
            file_type="cover",
            file_path=f"{_SECRET_DIR}/cover.jpg",
        ),
        _entry(
            f"Saved M3U: '{_SECRET_DIR}/x.m3u'",
            "file",
            file_type="m3u",
            file_path=f"{_SECRET_DIR}/x.m3u",
        ),
        _entry("Failed Downloads (1 track)", "header", header="Failed Downloads (1 track)"),
        _entry(
            "Artist A - Two: no video",
            "status",
            status="failed",
            track_title="Two",
            track_artist="Artist A",
        ),
        _entry("Album download complete", "status", status="success"),
    ]
    _serve_yubal(monkeypatch, [_active("importing")], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=2,
        tracks=[
            YubalLiveTrack(title="One", artist="Artist A", outcome="downloaded"),
            YubalLiveTrack(title="Two", artist="Artist A", outcome="failed"),
        ],
    )


def test_before_the_first_track_live_is_empty_not_null(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve_yubal(monkeypatch, [_active()], _download_header(_URL))
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(total=None, tracks=[])


@pytest.mark.parametrize(
    "log",
    [
        # The last URL line is another download's.
        [*_download_header(_URL), _start(1, 1, "One"), *_download_header(_OTHER_URL)],
        # No URL line at all (the buffer is only the last 500 entries).
        [_start(1, 1, "One"), _wrote("success", "One")],
        # A URL line that only starts with this job's url.
        [*_download_header(_URL + "x"), _start(1, 1, "One")],
        [],
    ],
    ids=["another-download-after", "no-url-line", "longer-url", "empty-log"],
)
def test_live_is_null_unless_the_last_url_line_is_this_jobs(
    monkeypatch: pytest.MonkeyPatch, log: list[dict[str, Any]]
) -> None:
    _serve_yubal(monkeypatch, [_active()], log)
    (job,) = service.list_jobs(_configured())
    assert job.live is None


def test_two_downloading_jobs_read_no_log(monkeypatch: pytest.MonkeyPatch) -> None:
    # yubal runs one download at a time; two at once is a state the log
    # cannot attribute, so neither gets live and the log is not read.
    jobs = [_active(id="a"), _active("importing", id="b")]
    seen = _serve_yubal(monkeypatch, jobs, [*_download_header(_URL), _start(1, 1, "One")])
    assert [j.live for j in service.list_jobs(_configured())] == [None, None]
    assert [r.url.path for r in seen] == ["/api/jobs"]


def test_values_a_newer_yubal_may_add_do_not_fail_live(monkeypatch: pytest.MonkeyPatch) -> None:
    log = [
        *_download_header(_URL),
        _entry("Something new", "a_new_entry_type"),
        _entry("Retrying", event_type="a_new_event_type"),
        _start(1, 1, "One"),
        # A status word yubal v0.10.0 never writes on a file line: not a mark.
        _entry("Replaced", "status", status="replaced", file_path=f"{_SECRET_DIR}/One.opus"),
    ]
    _serve_yubal(monkeypatch, [_active()], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=1, tracks=[YubalLiveTrack(title="One", artist="Artist A", outcome=None)]
    )


def test_only_a_line_with_a_status_and_a_file_marks_a_track(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = [
        *_download_header(_URL),
        _start(1, 1, "One"),
        # A status with no file, like the closing "Album download complete".
        _entry("Album download complete", "status", status="success"),
        # A file with no status, like the cover's (``services/artifacts.py:271-275``).
        _entry("Saved cover", "file", file_type="cover", file_path=f"{_SECRET_DIR}/cover.jpg"),
    ]
    _serve_yubal(monkeypatch, [_active()], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=1, tracks=[YubalLiveTrack(title="One", artist="Artist A", outcome=None)]
    )


def test_a_started_track_without_a_title_leaves_live_null(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = {**_start(1, 1, "One"), "track_title": None}
    _serve_yubal(monkeypatch, [_active()], [*_download_header(_URL), started])
    (job,) = service.list_jobs(_configured())
    assert job.live is None


# --- live: a finished download that failed a track ---------------------------

#: Stand-in for yubal's failure reason, which must never reach the page.
_REASON = "HTTP Error 403: Forbidden"


def _failed_summary(*titles: str) -> list[dict[str, Any]]:
    """yubal's "Failed Downloads" block (``playlist_download_service.py:425-446``)."""
    word = "track" if len(titles) == 1 else "tracks"
    header = f"Failed Downloads ({len(titles)} {word})"
    return [
        _entry(header, "header", level="WARNING", header=header),
        *(
            _entry(
                f"Artist A - {title}: {_REASON}",
                "status",
                level="WARNING",
                status="failed",
                track_title=title,
                track_artist="Artist A",
            )
            for title in titles
        ),
    ]


def _closed_download(url: str, *tracks: tuple[str, str]) -> list[dict[str, Any]]:
    """One whole download of ``url``: each ``(title, status)`` track, then yubal's closing lines.

    ``status`` is the file line's (``success``, ``skipped``) or ``failed`` for none.
    """
    lines = _download_header(url)
    failed: list[str] = []
    for number, (title, status) in enumerate(tracks, 1):
        lines.append(_start(number, len(tracks), title))
        if status == "failed":
            lines.append(_entry(f"Track '{title}' failed: {_REASON}", level="ERROR"))
            failed.append(title)
        else:
            lines.append(_wrote(status, title))
    lines.append(_stats_line())
    lines.append(_entry("Saving cover", "phase", phase="composing", phase_num=3))
    if failed:
        lines.extend(_failed_summary(*failed))
    lines.append(_entry("Album download complete", "status", status="success"))
    return lines


def _finished(success: int, failed: int, file_exists: int = 0, **overrides: Any) -> dict[str, Any]:
    reasons = {"file_exists": file_exists} if file_exists else {}
    stats = {"success": success, "failed": failed, "skipped_by_reason": reasons}
    return _job(download_stats=stats, **overrides)


def _track(title: str, outcome: str | None) -> YubalLiveTrack:
    return YubalLiveTrack.model_validate({"title": title, "artist": "Artist A", "outcome": outcome})


def test_a_finished_download_keeps_its_marks_in_the_shape_yubal_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Measured on the owner's yubal v0.10.0, 2026-12-12: track 1 retried and
    # failed with no file line, the rest downloaded, then the loop's stats, the
    # cover and ReplayGain phases, the "Failed Downloads" block naming track 1
    # again, and the closing line.
    log = [
        *_download_header(_URL),
        _start(1, 3, "Overture"),
        _entry("Transient error (attempt 1/4), retrying", level="WARNING"),
        _entry("Transient error (attempt 2/4), retrying", level="WARNING"),
        _entry(f"Failed to download after 4 attempts: {_REASON}", level="ERROR"),
        _entry(f"Track 'Overture' failed: {_REASON}", level="ERROR"),
        _start(2, 3, "Sarajevo"),
        _entry("Found lyrics from lrclib for 'Sarajevo'"),
        _wrote("success", "Sarajevo"),
        _start(3, 3, "I Am"),
        _wrote("success", "I Am"),
        _stats_line(),
        _entry("Saving cover", "phase", phase="composing", phase_num=3),
        _entry("Applying ReplayGain to 2 file(s)", "phase", phase="normalizing", phase_num=4),
        *_failed_summary("Overture"),
        _entry("Album download complete", "status", status="success"),
    ]
    seen = _serve_yubal(monkeypatch, [_finished(2, 1)], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=3,
        tracks=[
            _track("Overture", "failed"),
            _track("Sarajevo", "downloaded"),
            _track("I Am", "downloaded"),
        ],
    )
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


@pytest.mark.parametrize(
    "job",
    [
        _finished(2, 0),
        _finished(0, 0, file_exists=2),
        _job(download_stats=None),
        # Only a completed job keeps marks; yubal sets counts on no other
        # (``services/job_executor.py:257-263``).
        _finished(1, 1, status="failed"),
        _finished(1, 1, status="cancelled"),
    ],
    ids=["no-failed", "all-already-there", "no-counts", "status-failed", "status-cancelled"],
)
def test_a_finished_download_without_a_failed_track_reads_no_log(
    monkeypatch: pytest.MonkeyPatch, job: dict[str, Any]
) -> None:
    log = _closed_download(_URL, ("One", "failed"), ("Two", "success"))
    seen = _serve_yubal(monkeypatch, [job], log)
    (listed,) = service.list_jobs(_configured())
    assert listed.live is None
    assert [r.url.path for r in seen] == ["/api/jobs"]


def test_a_finished_download_keeps_its_marks_after_later_downloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = [
        *_closed_download(_URL, ("One", "failed"), ("Two", "skipped"), ("Three", "success")),
        *_closed_download(_OTHER_URL, ("Elsewhere", "success")),
        # A link that only starts with this job's, with the same counts: not its.
        *_closed_download(_URL + "x", ("X1", "failed"), ("X2", "skipped"), ("X3", "success")),
    ]
    _serve_yubal(monkeypatch, [_finished(1, 1, file_exists=1)], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=3,
        tracks=[
            _track("One", "failed"),
            _track("Two", "already_there"),
            _track("Three", "downloaded"),
        ],
    )


def test_the_same_link_twice_gives_each_job_the_run_that_matches_its_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sending an album again after a failure is the natural thing to do, so the
    # log holds two downloads of one link. Each job's counts pick its own.
    log = [
        *_closed_download(_URL, ("One", "failed"), ("Two", "success")),
        *_closed_download(_URL, ("One", "failed"), ("Two", "skipped")),
    ]
    jobs = [
        _finished(1, 1, id="first", created_at="2026-12-04T10:00:00Z"),
        _finished(0, 1, file_exists=1, id="again", created_at="2026-12-05T10:00:00Z"),
    ]
    seen = _serve_yubal(monkeypatch, jobs, log)
    listed = service.list_jobs(_configured())
    assert _live_of(listed, "first") == YubalLive(
        total=2, tracks=[_track("One", "failed"), _track("Two", "downloaded")]
    )
    assert _live_of(listed, "again") == YubalLive(
        total=2, tracks=[_track("One", "failed"), _track("Two", "already_there")]
    )
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


def test_two_runs_with_the_same_counts_give_the_latest_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The log cannot tell two runs of one link with the same counts apart. The
    # latest is the newest job's own; an older job of that link would show it too.
    log = [
        *_closed_download(_URL, ("One", "failed"), ("Two", "success")),
        *_closed_download(_URL, ("One", "success"), ("Two", "failed")),
    ]
    _serve_yubal(monkeypatch, [_finished(1, 1)], log)
    (job,) = service.list_jobs(_configured())
    assert job.live == YubalLive(
        total=2, tracks=[_track("One", "downloaded"), _track("Two", "failed")]
    )


@pytest.mark.parametrize(
    ("job", "log"),
    [
        # yubal counted two downloaded; the log's run downloaded one.
        (_finished(2, 1), _closed_download(_URL, ("One", "failed"), ("Two", "success"))),
        # yubal counted two failed.
        (_finished(1, 2), _closed_download(_URL, ("One", "failed"), ("Two", "success"))),
        # yubal counted a third track, already there; the run has no such track.
        # Only that count differs.
        (
            _finished(1, 1, file_exists=1),
            _closed_download(_URL, ("One", "failed"), ("Two", "success")),
        ),
        # A run cut off while on its third track (the next download starts):
        # the two tracks it ended agree with the counts, the open one does not.
        (
            _finished(1, 1),
            [
                *_download_header(_URL),
                _start(1, 3, "One"),
                _start(2, 3, "Two"),
                _wrote("success", "Two"),
                _start(3, 3, "Three"),
                *_closed_download(_OTHER_URL, ("Elsewhere", "success")),
            ],
        ),
    ],
    ids=["downloaded-differs", "failed-differs", "already-there-differs", "cut-off-run"],
)
def test_a_finished_download_whose_counts_disagree_with_the_log_has_no_marks(
    monkeypatch: pytest.MonkeyPatch, job: dict[str, Any], log: list[dict[str, Any]]
) -> None:
    _serve_yubal(monkeypatch, [job], log)
    (listed,) = service.list_jobs(_configured())
    assert listed.live is None


@pytest.mark.parametrize(
    "log",
    [
        # The whole download rolled out of yubal's 500-entry buffer.
        _closed_download(_OTHER_URL, ("Elsewhere", "success")),
        # Its start rolled out: the tracks are there, its URL line is not.
        _closed_download(_URL, ("One", "failed"), ("Two", "success"))[2:],
        [],
        # A track line without a title: that download is not read. (The guard
        # itself is pinned on the active path; here the counts would disagree too.)
        [
            {**entry, "track_title": None} if entry.get("event_type") else entry
            for entry in _closed_download(_URL, ("One", "failed"), ("Two", "success"))
        ],
    ],
    ids=["rolled-out", "start-rolled-out", "empty-log", "untitled-track"],
)
def test_a_finished_download_the_log_cannot_place_has_no_marks(
    monkeypatch: pytest.MonkeyPatch, log: list[dict[str, Any]]
) -> None:
    _serve_yubal(monkeypatch, [_finished(1, 1)], log)
    (job,) = service.list_jobs(_configured())
    assert job.live is None


@pytest.mark.parametrize(
    "logs",
    [lambda r: httpx.Response(500, text="Traceback: boom"), lambda r: _refuse(r)],
    ids=["500", "unreachable"],
)
def test_a_finished_download_with_an_unreadable_log_still_lists(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, logs: Handler
) -> None:
    caplog.set_level(logging.DEBUG, logger="app.yubal")
    seen = _serve_yubal(monkeypatch, [_finished(1, 1)], logs)
    (job,) = service.list_jobs(_configured())
    assert job.live is None
    assert job.totals == YubalTotals(downloaded=1, already_there=0, skipped=0, failed=1)
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]
    (record,) = caplog.records
    assert record.levelno == logging.DEBUG


def test_one_log_read_serves_the_active_job_and_a_finished_one_of_the_same_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The album failed a track, and the owner sent it again: the new run is
    # the active job's (the last URL line), the earlier one the finished job's.
    log = [
        *_closed_download(_URL, ("One", "failed"), ("Two", "success")),
        *_download_header(_URL),
        _start(1, 2, "One"),
        _wrote("success", "One"),
        _start(2, 2, "Two"),
    ]
    jobs = [
        _finished(1, 1, id="done", created_at="2026-12-04T10:00:00Z"),
        _active(id="now"),
    ]
    seen = _serve_yubal(monkeypatch, jobs, log)
    listed = service.list_jobs(_configured())
    assert _live_of(listed, "done") == YubalLive(
        total=2, tracks=[_track("One", "failed"), _track("Two", "downloaded")]
    )
    assert _live_of(listed, "now") == YubalLive(
        total=2, tracks=[_track("One", "downloaded"), _track("Two", None)]
    )
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


def test_one_log_read_serves_the_active_job_and_finished_ones_of_other_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log = [
        *_closed_download(_URL, ("One", "failed"), ("Two", "success")),
        *_closed_download(_OTHER_URL, ("Elsewhere", "failed")),
        *_download_header(_URL + "x"),
        _start(1, 1, "Now"),
    ]
    jobs = [
        _finished(1, 1, id="done", created_at="2026-12-04T10:00:00Z"),
        _finished(0, 1, id="other", url=_OTHER_URL, created_at="2026-12-05T10:00:00Z"),
        _active(id="now", url=_URL + "x"),
    ]
    seen = _serve_yubal(monkeypatch, jobs, log)
    listed = service.list_jobs(_configured())
    assert _live_of(listed, "done") == YubalLive(
        total=2, tracks=[_track("One", "failed"), _track("Two", "downloaded")]
    )
    assert _live_of(listed, "other") == YubalLive(total=1, tracks=[_track("Elsewhere", "failed")])
    assert _live_of(listed, "now") == YubalLive(total=1, tracks=[_track("Now", None)])
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]


def _refuse(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


def _time_out(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("timed out", request=request)


@pytest.mark.parametrize(
    ("logs", "error"),
    [
        (lambda r: httpx.Response(500, text="Traceback: boom"), "HTTPStatusError"),
        (lambda r: httpx.Response(404, json={"detail": "Not Found"}), "HTTPStatusError"),
        # An error status is not a log, even with a body shaped like one.
        (
            lambda r: httpx.Response(503, json=[*_download_header(_URL), _start(1, 1, "One")]),
            "HTTPStatusError",
        ),
        (_refuse, "ConnectError"),
        (_time_out, "ReadTimeout"),
        # yubal's single-page app answers 200 HTML for an /api/* path it lacks.
        (lambda r: httpx.Response(200, html="<!doctype html><html></html>"), "ValidationError"),
        (lambda r: httpx.Response(200, json={"entries": []}), "ValidationError"),
        (
            lambda r: httpx.Response(200, json=[{**_entry(f"URL: {_URL}"), "total": "many"}]),
            "ValidationError",
        ),
    ],
    ids=[
        "500",
        "404",
        "503-with-a-log",
        "unreachable",
        "timeout",
        "html",
        "not-a-list",
        "bad-entry",
    ],
)
def test_a_log_that_cannot_be_read_leaves_live_null_and_the_rest_as_it_was(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, logs: Handler, error: str
) -> None:
    jobs = [_job(id="done", created_at="2026-12-04T10:00:00Z"), _active(id="now")]
    _serve_yubal(monkeypatch, jobs, [])
    baseline = service.list_jobs(_configured())

    caplog.set_level(logging.DEBUG, logger="app.yubal")
    seen = _serve_yubal(monkeypatch, jobs, logs)
    assert service.list_jobs(_configured()) == baseline
    assert [j.live for j in baseline] == [None, None]
    # Asked once: no retry.
    assert [r.url.path for r in seen] == ["/api/jobs", "/api/logs"]
    # The page polls every 2 s while a download runs: DEBUG, never a WARNING.
    (record,) = caplog.records
    assert record.levelno == logging.DEBUG
    # The exception's class only: no traceback, which would carry the request
    # URL or pieces of yubal's reply.
    assert record.exc_info is None
    assert record.getMessage() == f"yubal's log could not be read ({error}); no live tracks"


def test_the_unread_log_line_carries_no_password_and_no_reply(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/logs":
            return httpx.Response(403, text="forbidden-reply-text")
        return httpx.Response(200, json={"jobs": [_active()]})

    _serve(monkeypatch, handle)
    # ``app`` logs at uvicorn's level, so at DEBUG under ``--log-level debug``
    # (``app/main.py``).
    caplog.set_level(logging.DEBUG, logger="app")
    (job,) = service.list_jobs(YubalConfig(base_url="http://owner:s3cret-pw@yubal:3010"))
    assert job.live is None
    assert caplog.records
    assert all(record.exc_info is None for record in caplog.records)
    for leak in ("s3cret-pw", "owner:", "/api/logs", "forbidden-reply-text"):
        assert leak not in caplog.text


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
        (lambda: client.read_logs(_BASE), []),
    ],
    ids=["health", "create_job", "list_jobs", "read_logs"],
)
def test_every_request_has_a_timeout(
    monkeypatch: pytest.MonkeyPatch, call: Callable[[], object], reply: object
) -> None:
    seen = _serve(monkeypatch, lambda r: httpx.Response(200, json=reply))
    call()
    (request,) = seen
    assert request.extensions["timeout"] == _TEN_SECONDS
