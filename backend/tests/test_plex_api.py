import json
import logging

import pytest
import requests
from fastapi.testclient import TestClient
from plexapi.exceptions import Unauthorized

from app.api.plex import get_plex_store
from app.main import app
from app.plex import service
from app.plex.errors import PlexNotConfigured
from tests._activity_rows import item_rows, run_count, the_run
from tests.conftest import served_as_uvicorn_does


class _FakeUser:
    def __init__(self, uid: int, title: str, home: bool, filter_music: str = "") -> None:
        self.id = uid
        self.title = title
        self.username = title
        self.email = f"{title}@example.com"
        self.home = home
        self.filterMusic = filter_music


class _FakeAccount:
    # The owner's MyPlexAccount: a full-name title beside the username.
    title = "Sam Example"
    username = "samx"
    email = "sam@example.com"
    home = True

    def users(self) -> list[_FakeUser]:
        return [_FakeUser(1, "alice", True, "label=Alice"), _FakeUser(2, "bob", False)]


class _FakeServer:
    friendlyName = "Living Room"

    def myPlexAccount(self) -> _FakeAccount:
        return _FakeAccount()


def test_settings_round_trip_redacts_token(client: TestClient) -> None:
    r = client.get("/api/plex/settings")
    assert r.status_code == 200
    assert r.json() == {
        "base_url": "",
        "library_path": "",
        "library_section": "",
        "has_token": False,
    }

    r = client.put(
        "/api/plex/settings",
        json={"base_url": "http://plex:32400", "token": "secret", "library_path": "/data/music"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["base_url"] == "http://plex:32400"
    assert body["library_path"] == "/data/music"
    assert body["has_token"] is True
    assert "token" not in body
    assert "secret" not in r.text


@pytest.mark.parametrize("field", ["base_url", "token", "library_path", "library_section"])
def test_a_lone_surrogate_is_refused_and_nothing_is_saved(
    client: TestClient, caplog: pytest.LogCaptureFixture, field: str
) -> None:
    """JSON can spell one. Saved, it would break whatever uses the setting.

    The kept value has a space at each end: the check must not trim what it lets through.
    """
    client.put("/api/plex/settings", json={field: " kept "})
    before = get_plex_store().get()
    assert getattr(before, field) == " kept "

    with caplog.at_level(logging.WARNING):
        resp = served_as_uvicorn_does(app).put(
            "/api/plex/settings",
            content=json.dumps({field: "made-up\udce9word"}),
            headers={"content-type": "application/json"},
        )

    assert caplog.text == ""
    assert resp.status_code == 422
    assert [row["loc"] for row in resp.json()["detail"]] == [["body", field]]
    assert "made-up" not in resp.text
    assert get_plex_store().get() == before


def test_test_endpoint_ok(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.client, "connect", lambda base_url, token: _FakeServer())
    client.put("/api/plex/settings", json={"base_url": "http://plex:32400", "token": "t"})
    r = client.post("/api/plex/test")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "server_name": "Living Room", "error": None}


def test_test_endpoint_unconfigured(client: TestClient) -> None:
    r = client.post("/api/plex/test")
    assert r.status_code == 200
    assert r.json()["ok"] is False


def test_users_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service.client, "connect", lambda base_url, token: _FakeServer())
    client.put("/api/plex/settings", json={"base_url": "http://plex:32400", "token": "t"})
    r = client.get("/api/plex/users")
    assert r.status_code == 200
    # The owner first, under the key its copy has in a playlist's `plex` map and
    # named by the same rule as every account (title first); then each shared
    # account with its share's labels.
    assert r.json() == {
        "users": [
            {
                "id": "admin",
                "name": "Sam Example",
                "home": True,
                "owner": True,
                "labels": [],
                "excluded_labels": [],
            },
            {
                "id": "1",
                "name": "alice",
                "home": True,
                "owner": False,
                "labels": ["Alice"],
                "excluded_labels": [],
            },
            {
                "id": "2",
                "name": "bob",
                "home": False,
                "owner": False,
                "labels": [],
                "excluded_labels": [],
            },
        ]
    }


def test_users_unconfigured_409(client: TestClient) -> None:
    r = client.get("/api/plex/users")
    assert r.status_code == 409


def test_settings_round_trips_library_section(client: TestClient) -> None:
    # The ``client`` fixture routes the Plex store into the tmp beets_dir, so the
    # PUT persists and a fresh GET reads it back (mirrors the base_url/library_path
    # round-trip above).
    r = client.put("/api/plex/settings", json={"library_section": "MusicDrop"})
    assert r.status_code == 200
    assert r.json()["library_section"] == "MusicDrop"
    assert client.get("/api/plex/settings").json()["library_section"] == "MusicDrop"


def test_sections_endpoint_lists_titles_with_their_folders(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The folders ride along on the wire so Settings can show the user what Plex
    # actually reports instead of asking them to retype it from memory.
    from app.models.plex import PlexSectionInfo

    monkeypatch.setattr(
        "app.api.plex.service.list_music_sections",
        lambda config: [
            PlexSectionInfo(title="Music", locations=["/data/music"]),
            PlexSectionInfo(title="MusicDrop", locations=["/musicdrop", "/mnt/spill"]),
        ],
    )
    r = client.get("/api/plex/sections")
    assert r.status_code == 200
    assert r.json() == {
        "sections": [
            {"title": "Music", "locations": ["/data/music"]},
            {"title": "MusicDrop", "locations": ["/musicdrop", "/mnt/spill"]},
        ]
    }


def test_sections_endpoint_409_when_unconfigured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(config: object) -> list[object]:
        raise PlexNotConfigured("Plex is not configured.")

    monkeypatch.setattr("app.api.plex.service.list_music_sections", _raise)
    assert client.get("/api/plex/sections").status_code == 409


def test_playlists_endpoint_lists_audio(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.plex import PlexPlaylistInfo

    monkeypatch.setattr(
        "app.api.plex.playlists_pull.list_audio_playlists",
        lambda config: [
            PlexPlaylistInfo(name="Road", track_count=2, rating_key="11"),
            # Plex allows duplicate titles — the listing must keep both, each
            # carrying its own identity so the picker can tell them apart.
            PlexPlaylistInfo(name="Road", track_count=5, rating_key="22"),
        ],
    )
    r = client.get("/api/plex/playlists")
    assert r.status_code == 200
    assert r.json() == {
        "playlists": [
            {"name": "Road", "track_count": 2, "rating_key": "11"},
            {"name": "Road", "track_count": 5, "rating_key": "22"},
        ]
    }


def test_playlists_endpoint_409_when_unconfigured(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(config: object) -> list[object]:
        raise PlexNotConfigured("Plex is not configured.")

    monkeypatch.setattr("app.api.plex.playlists_pull.list_audio_playlists", _raise)
    assert client.get("/api/plex/playlists").status_code == 409


def _refuse_plex(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def refuse(base_url: str, token: str) -> _FakeServer:
        raise error

    monkeypatch.setattr(service.client, "connect", refuse)


@pytest.mark.parametrize(
    ("error", "reason"),
    [(requests.ConnectTimeout("slow"), "ConnectTimeout"), (Unauthorized("no"), "Unauthorized")],
    ids=["no answer", "refused"],
)
def test_a_failed_plex_test_writes_one_connection_run(
    error: Exception, reason: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_plex(monkeypatch, error)
    client.put("/api/plex/settings", json={"base_url": "http://plex:32400", "token": "t"})

    assert client.post("/api/plex/test").json()["ok"] is False

    run = the_run()
    assert (run.kind, run.trigger, run.outcome) == ("connection", "manual", "failed")
    assert run.subject == "Plex test"
    [line] = item_rows()
    assert (line.kind, line.label, line.detail) == ("connection", "Plex", reason)


@pytest.mark.parametrize("path", ["users", "sections", "playlists"])
def test_the_plex_lists_a_page_loads_write_nothing(
    path: str, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_plex(monkeypatch, requests.ConnectTimeout("slow"))
    client.put("/api/plex/settings", json={"base_url": "http://plex:32400", "token": "t"})

    assert client.get(f"/api/plex/{path}").status_code == 502
    assert run_count() == 0
