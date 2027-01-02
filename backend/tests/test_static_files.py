"""The production static seam: SPA + hashed assets from FastAPI.

Tests build their OWN app (router + mount_static against a tmp dist dir)
so they don't depend on the real app's import-time settings. One test
checks the real app: with static_dir unset (the test default), no SPA
catch-all is registered.
"""

import asyncio
import logging
import os
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from app.auth.gate import SessionGateMiddleware
from app.static_files import mount_static
from tests.conftest import TEST_SESSION_SECRET, served_as_uvicorn_does


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<!doctype html><div id="root"></div>')
    (dist / "assets" / "index-abc123.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg></svg>")
    return dist


def _app(tmp_path: Path) -> FastAPI:
    app = FastAPI()
    api = APIRouter()

    @api.get("/ping")
    def ping() -> dict[str, str]:
        return {"pong": "ok"}

    app.include_router(api, prefix="/api")
    mount_static(app, str(_dist(tmp_path)))
    return app


def test_index_served_at_root_with_no_cache(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'id="root"' in resp.text
    assert resp.headers["cache-control"] == "no-cache"


def test_deep_link_falls_back_to_index(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/artists/Adele")
    assert resp.status_code == 200
    assert 'id="root"' in resp.text


def test_assets_are_immutable(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/assets/index-abc123.js")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_root_level_build_file_served_directly(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/favicon.svg")
    assert resp.status_code == 200
    assert "<svg>" in resp.text


def test_api_routes_untouched(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    assert client.get("/api/ping").json() == {"pong": "ok"}
    missing = client.get("/api/nonexistent")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/json")


def test_missing_dir_is_a_noop(tmp_path: Path) -> None:
    app = FastAPI()
    mount_static(app, str(tmp_path / "absent"))
    client = TestClient(app)
    assert client.get("/").status_code == 404


def test_dir_without_index_warns_naming_path_and_cure(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # A truthy static_dir already flipped the app to the production posture
    # (dev origins refused) — an empty dist dir must not stay silent about
    # the consequence (no SPA served). One WARNING naming the configured
    # path and the realistic stale-env cause; still nothing mounted.
    dist = tmp_path / "dist"
    dist.mkdir()
    app = FastAPI()
    with caplog.at_level(logging.WARNING, logger="app.static_files"):
        mount_static(app, str(dist))
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert str(dist) in warnings[0].message
    assert "MUSICDROP_STATIC_DIR" in warnings[0].message
    assert "dev origins" in warnings[0].message  # the consequence: prod posture, no SPA
    client = TestClient(app)
    assert client.get("/").status_code == 404  # fail-closed, as before


def test_dir_with_index_logs_no_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="app.static_files"):
        mount_static(FastAPI(), str(_dist(tmp_path)))
    assert not [r for r in caplog.records if r.levelno == logging.WARNING]


def test_real_app_has_no_spa_catchall_in_dev() -> None:
    from app.main import app as real_app

    paths = {getattr(r, "path", "") for r in real_app.routes}
    assert "/{path:path}" not in paths


def test_null_byte_path_is_404_not_500(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/foo%00bar")
    assert resp.status_code == 404


def test_literal_index_html_gets_no_cache(tmp_path: Path) -> None:
    client = TestClient(_app(tmp_path))
    resp = client.get("/index.html")
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("signed_in", [True, False], ids=["session", "no-session"])
@pytest.mark.parametrize("length", [300, 20_000])
def test_an_address_too_long_for_the_file_system_is_not_an_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, length: int, signed_in: bool
) -> None:
    """300 is over the limit for one name, 20,000 over the limit for a whole path."""
    app = _app(tmp_path)
    app.add_middleware(SessionGateMiddleware)
    app.state.session_secret = TEST_SESSION_SECRET
    client = served_as_uvicorn_does(app)
    if not signed_in:
        client.cookies.clear()

    with caplog.at_level(logging.WARNING):
        resp = client.get("/" + "a" * length)

    assert caplog.text == ""
    # 404 while ``Path.is_file`` raises for it, as in Python 3.12. The page is as good.
    assert resp.status_code in (200, 404)


def test_an_address_of_many_short_parts_is_answered_quickly(tmp_path: Path) -> None:
    """One long address must not cost seconds of processor time.

    A containment check that builds each parent folder grows with the square of the
    number of parts. Processor time, so a busy machine does not fail this.
    """
    client = TestClient(_app(tmp_path))

    started = time.process_time()
    resp = client.get("/" + "a/" * 32_000)
    spent = time.process_time() - started

    assert resp.status_code in (200, 404)
    assert spent < 1


@pytest.mark.anyio
async def test_a_page_lookup_that_waits_does_not_hold_another_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A folder that does not answer, such as a sleeping network share.

    ``woken`` is set only once the other request has its answer, so a lookup that
    holds the event loop always gives up waiting instead, however fast the machine is.
    """
    app = _app(tmp_path)
    asked, woken = threading.Event(), threading.Event()
    woken_in_time: list[bool] = []
    real_lstat = os.lstat

    def lstat(path: str, *, dir_fd: int | None = None) -> os.stat_result:
        if os.path.basename(path) == "sleeping":
            asked.set()
            woken_in_time.append(woken.wait(timeout=10))
        return real_lstat(path, dir_fd=dir_fd)

    monkeypatch.setattr(os, "lstat", lstat)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        page = asyncio.create_task(client.get("/sleeping"))
        await asyncio.to_thread(asked.wait, 10)
        other = await client.get("/api/ping")
        woken.set()
        answer = await page

    assert other.json() == {"pong": "ok"}
    assert woken_in_time == [True]
    assert 'id="root"' in answer.text


def test_a_long_non_ascii_artist_address_opens_the_page(tmp_path: Path) -> None:
    resp = TestClient(_app(tmp_path)).get("/artists/" + "\u97f3" * 90)
    assert resp.status_code == 200
    assert 'id="root"' in resp.text


@pytest.mark.parametrize("address", ["/..%2Foutside.txt", "/%2F{folder}/outside.txt"])
def test_a_file_outside_the_build_is_never_served(tmp_path: Path, address: str) -> None:
    """By a parent segment, and by an absolute path, which ``root / path`` becomes."""
    (tmp_path / "outside.txt").write_text("outside")
    resp = TestClient(_app(tmp_path)).get(address.format(folder=tmp_path))
    assert resp.status_code == 200
    assert 'id="root"' in resp.text


@pytest.mark.parametrize("address", ["/link_out", "/loop/..%2Flink_out"])
def test_a_link_in_the_build_to_a_file_outside_it_is_never_served(
    tmp_path: Path, address: str
) -> None:
    """Asked for by name, and by stepping back over a symlink loop."""
    (tmp_path / "outside.txt").write_text("outside")
    app = _app(tmp_path)
    (tmp_path / "dist" / "link_out").symlink_to(tmp_path / "outside.txt")
    (tmp_path / "dist" / "loop").symlink_to("loop")

    resp = TestClient(app).get(address)

    assert resp.status_code == 200
    assert 'id="root"' in resp.text


@pytest.mark.parametrize("after", ["%00", "..%2Fdist/favicon.svg"])
def test_an_answer_never_tells_whether_a_path_outside_the_build_exists(
    tmp_path: Path, after: str
) -> None:
    """By what follows the path: a NUL, and a step back into the build."""
    (tmp_path / "there").write_text("outside")
    client = TestClient(_app(tmp_path))

    there = client.get(f"/%2F{tmp_path}/there/{after}")
    missing = client.get(f"/%2F{tmp_path}/other/{after}")

    assert (there.status_code, there.content) == (missing.status_code, missing.content)


@pytest.mark.parametrize("address", ["/loop", "/loop/artists", "/%2F{folder}/loop"])
def test_an_address_that_meets_a_symlink_loop_opens_the_page(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, address: str
) -> None:
    """Inside the build and outside it: not a build file, so the page, like any other."""
    client = served_as_uvicorn_does(_app(tmp_path))
    for folder in (tmp_path, tmp_path / "dist"):
        (folder / "loop").symlink_to("loop")

    with caplog.at_level(logging.WARNING):
        resp = client.get(address.format(folder=tmp_path))

    assert caplog.text == ""
    assert resp.status_code == 200
    assert 'id="root"' in resp.text
