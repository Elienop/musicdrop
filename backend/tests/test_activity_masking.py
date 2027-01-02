"""Credential values are blanked out of text before it is stored.

Every secret here is an obvious fake.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import requests
import respx
from fastapi.testclient import TestClient

from app.activity import masking
from app.activity.masking import MASK, mask
from app.artwork.spotify import SpotifyArtistImageSource
from app.auth.source import write_password_hash
from app.beets.library import close_library
from app.config import settings
from app.main import app
from app.plex import client as plex_client
from tests.plex_fakes import FakeServer

pytestmark = pytest.mark.usefixtures("beets_dir_in_tmp")


def is_masked(secret: str) -> bool:
    return mask(f"before {secret} after") == f"before {MASK} after"


def test_a_token_inside_exception_text_is_masked() -> None:
    masking.note("tok-ABCDEF123")

    masked = mask("GET http://h/x?X-Plex-Token=tok-ABCDEF123 failed")

    assert masked == "GET http://h/x?X-Plex-Token=*** failed"


def test_a_short_credential_is_left_alone() -> None:
    masking.note("fake5")
    masking.note("fake-6")

    assert mask("fake5 fake-6") == "fake5 ***"


def test_a_short_configured_credential_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same floor for a value ``refresh`` reads as for one ``note`` is handed."""
    monkeypatch.setattr(settings, "plex_token", "fake5")
    monkeypatch.setattr(settings, "slskd_token", "fake-6")

    masking.refresh()

    assert mask("fake5 fake-6") == "fake5 ***"


def test_the_longer_value_wins_when_one_contains_another() -> None:
    masking.note("fake-token")
    masking.note("fake-token-with-a-tail")

    assert mask("x fake-token-with-a-tail y fake-token z") == "x *** y *** z"


def test_a_value_noted_again_and_again_does_not_push_others_out() -> None:
    """A per-user Plex token is learned anew on every sync; the Spotify one hourly."""
    masking.note("fake-spotify-token")
    for _ in range(masking.MAX_NOTED + 1):
        masking.note("fake-plex-user-token")

    assert is_masked("fake-spotify-token")
    assert is_masked("fake-plex-user-token")


def test_the_noted_values_are_bounded_and_keep_the_newest() -> None:
    for n in range(masking.MAX_NOTED + 1):
        masking.note(f"fake-noted-{n:04}")

    assert mask("fake-noted-0000") == "fake-noted-0000"
    assert is_masked("fake-noted-0001")
    assert is_masked(f"fake-noted-{masking.MAX_NOTED:04}")


@pytest.mark.parametrize(
    "setting",
    [
        "artist_image_fanarttv_api_key",
        "artist_image_fanarttv_client_key",
        "artist_image_spotify_client_id",
        "artist_image_spotify_client_secret",
        "password_hash",
        "plex_token",
        "slskd_token",
        "slskd_webhook_secret",
    ],
)
def test_refresh_reads_each_credential_setting(
    setting: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, setting, "fake-value-of-this-setting")
    masking.refresh()
    assert is_masked("fake-value-of-this-setting")


def test_an_env_token_a_saved_one_replaces_is_still_masked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "plex_token", "fake-env-plex-token")
    client.put("/api/plex/settings", json={"token": "fake-saved-plex-token"})

    assert is_masked("fake-env-plex-token")
    assert is_masked("fake-saved-plex-token")


def test_spaces_around_a_configured_value_do_not_hide_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "plex_token", " fake-plex-token\n")
    masking.refresh()
    assert is_masked("fake-plex-token")


def test_refresh_picks_up_a_changed_slskd_key_without_restart(client: TestClient) -> None:
    client.put("/api/slskd/settings", json={"token": "fake-slskd-key-old"})
    assert is_masked("fake-slskd-key-old")

    response = client.put(
        "/api/slskd/settings",
        json={"token": "fake-slskd-key-new", "webhook_secret": "fake-hook-secret"},
    )

    assert response.status_code == 200
    assert is_masked("fake-slskd-key-new")
    assert is_masked("fake-hook-secret")


def test_a_replaced_slskd_key_stays_masked(client: TestClient) -> None:
    """A job keeps the settings it started with, so it can still quote the old key."""
    client.put("/api/slskd/settings", json={"token": "fake-slskd-key-old"})
    client.put("/api/slskd/settings", json={"token": "fake-slskd-key-new"})

    assert is_masked("fake-slskd-key-old")
    assert is_masked("fake-slskd-key-new")


def test_replaced_values_never_push_a_current_one_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "plex_token", "fake-plex-token")
    masking.refresh()
    # Noted as well, so it is also the oldest entry of the bounded list.
    masking.note("fake-plex-token")
    for n in range(masking.MAX_NOTED + 2):
        monkeypatch.setattr(settings, "slskd_token", f"fake-slskd-key-{n:04}")
        masking.refresh()

    assert is_masked("fake-plex-token")
    assert is_masked(f"fake-slskd-key-{masking.MAX_NOTED + 1:04}")
    # The controls: the list did fill up, and it holds the newest of them.
    assert not is_masked("fake-slskd-key-0000")
    assert is_masked("fake-slskd-key-0001")


def test_a_saved_plex_token_is_masked_without_restart(client: TestClient) -> None:
    assert not is_masked("fake-plex-token")
    client.put("/api/plex/settings", json={"token": "fake-plex-token"})
    assert is_masked("fake-plex-token")


@pytest.mark.parametrize(
    "url",
    [
        "http://u:hunter2secret@host",
        "https://u:hunter2secret@host:5030/base",
        # Neither works as a URL, which is when an error quotes one.
        "http://u:hunter2/secret@host",
        "u:hunter2secret@host:5030",
    ],
    ids=["plain", "port-and-path", "slash-in-the-password", "no-scheme"],
)
@pytest.mark.parametrize("service", ["plex", "slskd", "yubal"])
def test_a_url_password_is_masked(client: TestClient, service: str, url: str) -> None:
    response = client.put(f"/api/{service}/settings", json={"base_url": url})

    assert response.status_code == 200
    masked = mask(f"cannot reach {url}")
    assert "secret" not in masked
    assert masked == f"cannot reach {url.split('u:')[0]}u:{MASK}@{url.rpartition('@')[2]}"


def test_an_at_sign_in_the_path_does_not_widen_the_password(client: TestClient) -> None:
    client.put("/api/slskd/settings", json={"base_url": "http://u:hunter2secret@host/a@b"})
    assert is_masked("hunter2secret")


@pytest.mark.parametrize(
    "url",
    [
        "http://someuser@slskd-host:5030",
        "http://slskd-host:32400/@music",
        "http://slskd-host/some:folder-name@music",
    ],
    ids=["user-only", "port-then-an-at-sign", "colon-and-at-sign-in-the-path"],
)
def test_a_url_without_a_password_blanks_nothing(client: TestClient, url: str) -> None:
    client.put("/api/slskd/settings", json={"base_url": url})
    text = f"cannot reach {url}"
    assert mask(text) == text


def _httpx_error(url: str) -> Exception:
    transport = httpx.MockTransport(lambda _request: httpx.Response(401))
    with httpx.Client(transport=transport) as client:
        response = client.get(url)
    with pytest.raises(httpx.HTTPError) as caught:
        response.raise_for_status()
    return caught.value


def _requests_error(url: str) -> Exception:
    response = requests.Response()
    response.status_code = 401
    response.url = str(requests.Request("GET", url).prepare().url)
    with pytest.raises(requests.HTTPError) as caught:
        response.raise_for_status()
    return caught.value


@pytest.mark.parametrize("fail", [_httpx_error, _requests_error], ids=["httpx", "requests"])
@pytest.mark.parametrize(
    "password",
    ["fakepass", "fake@pass", "fake:pass", "fake pass", "fake<pass", 'fake"pass', "fake%40pass"],
    ids=["plain", "at-sign", "colon", "space", "angle", "quote", "already-encoded"],
)
def test_a_url_password_nothing_configured_is_masked(
    fail: Callable[[str], Exception], password: str
) -> None:
    """beets' own service addresses are no source, and a client encodes what it quotes."""
    masked = mask(str(fail(f"http://someuser:{password}@host:81/x")))

    assert f"http://someuser:{MASK}@host:81/x" in masked
    assert "fake" not in masked
    assert "pass" not in masked


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("http://u:fake@pass@host/a", "http://u:***@host/a"),
        ("http://me@mail.test:fakepass@host/a", "http://me@mail.test:***@host/a"),
        ("http://:fakepass@host/a", "http://:***@host/a"),
        ("http://a:1 and https://u:fakepass@b", "http://a:1 and https://u:***@b"),
        ("http://u:***@host", "http://u:***@host"),
    ],
    ids=["at-sign-not-encoded", "mail-address-as-user", "no-user", "second-url", "masked-already"],
)
def test_the_password_ends_at_the_last_at_sign_before_the_path(text: str, masked: str) -> None:
    assert mask(text) == masked


@pytest.mark.parametrize(
    "text",
    [
        "http://someuser@host:5030/a",
        "http://host:32400/@music/",
        "http://host/some:folder-name@music",
        "http://host:80?next=a@b",
        "http://host:80#a@b",
        "http://host:80 wrote to a@b",
        "/music/some:folder-name@home/",
        "C:/music/@home/",
    ],
)
def test_a_url_with_no_password_is_left_whole(text: str) -> None:
    assert mask(text) == text


def test_a_known_value_is_masked_as_a_request_encodes_it() -> None:
    """A Google engine id holds a ``:``, which a request's address spells ``%3A``."""
    masking.note("fake:engine/id")

    url = requests.Request("GET", "http://host", params={"cx": "fake:engine/id"}).prepare().url

    assert mask(f"500 for url: {url}") == "500 for url: http://host/?cx=***"
    assert is_masked("fake:engine/id")


def test_a_configured_value_is_masked_as_a_request_encodes_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "plex_token", "fake:plex/token")
    masking.refresh()
    assert is_masked("fake%3Aplex%2Ftoken")


def test_a_value_that_cannot_be_encoded_does_not_stop_a_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An environment variable that is not UTF-8 arrives as lone surrogates."""
    monkeypatch.setattr(settings, "plex_token", "fake-\udcf6-token")
    monkeypatch.setattr(settings, "slskd_token", "fake-slskd-key")

    masking.refresh()
    masking.note("fake-\udcf7-noted")

    assert is_masked("fake-\udcf6-token")
    assert is_masked("fake-\udcf7-noted")
    assert is_masked("fake-slskd-key")


def test_a_new_password_hash_is_masked_as_soon_as_it_is_written() -> None:
    write_password_hash("scrypt$fake-stored-hash")
    assert is_masked("scrypt$fake-stored-hash")


def _push_out_what_was_only_noted() -> None:
    """Opening beets notes its keys in the bounded list; a refresh keeps them for good."""
    for n in range(masking.MAX_NOTED):
        masking.note(f"fake-noted-{n:04}")


def test_a_changed_beets_key_is_masked_after_apply(
    client: TestClient, beets_library_config_path: Path
) -> None:
    with beets_library_config_path.open("a", encoding="utf-8") as config:
        config.write("lyrics:\n  google_API_key: fake-google-key\n")
    assert not is_masked("fake-google-key")

    assert client.post("/api/config/apply").status_code == 200

    _push_out_what_was_only_noted()
    assert is_masked("fake-google-key")


@pytest.mark.parametrize(
    "prefix",
    [
        "/mnt/music/",
        "/mnt/music/some:folder-name@home/",
        "C:/music/@home/",
        "http://media-host:32400/@music/",
    ],
)
def test_a_playlist_prefix_without_a_password_blanks_nothing(
    client: TestClient, beets_library_config_path: Path, prefix: str
) -> None:
    with beets_library_config_path.open("a", encoding="utf-8") as config:
        config.write(f"smartplaylist:\n  prefix: {prefix}\nlyrics:\n  google_API_key: fake-key\n")
    assert client.post("/api/config/apply").status_code == 200
    assert is_masked("fake-key")  # the control: this config was read

    assert mask("/mnt/music/Artist/Album") == "/mnt/music/Artist/Album"
    assert mask(f"{prefix}Artist/Album") == f"{prefix}Artist/Album"


def test_only_the_password_of_a_playlist_prefix_is_masked(
    client: TestClient, beets_library_config_path: Path
) -> None:
    with beets_library_config_path.open("a", encoding="utf-8") as config:
        config.write("smartplaylist:\n  prefix: http://someuser:fake-pass@media-host/files/\n")
    assert client.post("/api/config/apply").status_code == 200

    assert (
        mask("no answer from http://someuser:fake-pass@media-host/files/a.mp3")
        == "no answer from http://someuser:***@media-host/files/a.mp3"
    )


def test_a_key_apply_installed_before_it_failed_is_masked(
    client: TestClient, beets_library_config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rebuild and a restore that both fail leave a new config in the process."""
    with beets_library_config_path.open("a", encoding="utf-8") as config:
        config.write("lyrics:\n  google_API_key: fake-google-key\n")

    def no_plugins() -> None:
        raise RuntimeError("plugins did not load")

    monkeypatch.setattr("app.beets.setup.plugins.load_plugins", no_plugins)
    # Only the first install runs, so the new config is what is left behind.
    from app.beets import setup

    install = setup._install_config
    installs: list[object] = []

    def install_once(fresh: object) -> None:
        installs.append(fresh)
        if len(installs) == 1:
            install(fresh)  # type: ignore[arg-type]  # a pass-through spy

    monkeypatch.setattr(setup, "_install_config", install_once)

    assert client.post("/api/config/apply").status_code == 500

    _push_out_what_was_only_noted()
    assert is_masked("fake-google-key")


def _write_beets_config(beets_dir: Path, lyrics: str) -> None:
    beets_dir.mkdir(exist_ok=True)
    (beets_dir / "config.yaml").write_text(
        f"directory: {beets_dir.parent / 'music'}\nlibrary: library.db\nplugins: []\n{lyrics}",
        encoding="utf-8",
    )


def test_the_masker_knows_the_config_keys_before_plugins_load(
    beets_dir_in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """beets logs a plugin that fails to load, with its traceback."""
    from app.beets import setup

    _write_beets_config(beets_dir_in_tmp, "lyrics:\n  google_API_key: fake-google-key\n")
    (beets_dir_in_tmp / "plex").mkdir()
    (beets_dir_in_tmp / "plex" / "plex.json").write_text('{"token": "fake-plex-token"}')
    seen: list[str] = []
    monkeypatch.setattr(
        "app.beets.setup.plugins.load_plugins", lambda: seen.append(mask("fake-google-key"))
    )

    close_library(setup.open_beets(setup.read_beets_config(str(beets_dir_in_tmp))).lib)

    assert seen == [MASK]
    # beets' config only: the other sources are read through ``settings.beets_dir``,
    # which for a direct ``open_beets`` can be the dev checkout's own.
    assert not is_masked("fake-plex-token")
    masking.refresh()
    assert is_masked("fake-plex-token")  # the control: the token was there to be read


def test_apply_tells_the_masker_the_new_keys_before_plugins_load(
    client: TestClient, beets_library_config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with beets_library_config_path.open("a", encoding="utf-8") as config:
        config.write("lyrics:\n  google_API_key: fake-google-key\n")
    seen: list[str] = []
    monkeypatch.setattr(
        "app.beets.setup.plugins.load_plugins", lambda: seen.append(mask("fake-google-key"))
    )

    assert client.post("/api/config/apply").status_code == 200

    assert seen == [MASK]


@pytest.mark.parametrize(
    ("lyrics", "error"),
    [
        ("lyrics: &a\n  again: *a\n", "RecursionError"),
        (f"lyrics:\n  google_API_key: 0x{'f' * 5000}\n", "ValueError"),
    ],
    ids=["an-alias-to-itself", "a-number-too-long-to-print"],
)
def test_keys_that_cannot_be_read_do_not_stop_beets(
    beets_dir_in_tmp: Path, caplog: pytest.LogCaptureFixture, lyrics: str, error: str
) -> None:
    """beets itself opens with both."""
    from app.beets import setup

    _write_beets_config(beets_dir_in_tmp, lyrics)

    close_library(setup.open_beets(setup.read_beets_config(str(beets_dir_in_tmp))).lib)

    assert [r.getMessage() for r in caplog.records if r.name == "app.beets.setup"] == [
        f"masking: could not read the beets config before its plugins load ({error}),"
        " so the keys in it are not blanked in the log"
    ]


def test_boot_loads_the_credentials(
    tmp_path: Path, beets_dir_in_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Opening beets tells the masker beets' own keys; only the refresh reads this one.
    monkeypatch.setattr(settings, "plex_token", "fake-plex-token")
    beets_dir_in_tmp.mkdir()
    (beets_dir_in_tmp / "config.yaml").write_text(
        f"directory: {tmp_path / 'music'}\nlibrary: library.db\nplugins: []\n"
        "lyrics:\n  google_API_key: fake-google-key\n",
        encoding="utf-8",
    )
    with TestClient(app):
        assert is_masked("fake-google-key")
        assert is_masked("fake-plex-token")


def test_a_user_token_is_known_before_it_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """The constructor makes a request, so its error can already carry the token."""
    server = FakeServer([])
    server.add_friend("7")
    monkeypatch.setattr(type(server.friends["7"]), "get_token", lambda *_: "fake-user-7-token")
    seen: list[bool] = []
    monkeypatch.setattr(plex_client, "connect", lambda _url, token: seen.append(is_masked(token)))

    plex_client.connect_as_user(server, "http://plex", "7")

    assert seen == [True]


@pytest.mark.anyio
@respx.mock
async def test_a_spotify_access_token_is_masked() -> None:
    respx.post("https://accounts.spotify.com/api/token").mock(
        return_value=httpx.Response(200, json={"access_token": "fake-spotify-access"})
    )
    async with httpx.AsyncClient() as client:
        source = SpotifyArtistImageSource(client=client, client_id="ID", client_secret="SECRET")
        await source._access_token()

    assert is_masked("fake-spotify-access")


def test_one_unreadable_store_does_not_cost_the_others(
    client: TestClient, beets_dir_in_tmp: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (beets_dir_in_tmp / "plex").mkdir()
    (beets_dir_in_tmp / "plex" / "plex.json").write_bytes(b'{"token": "fake-plex-token\xff"}')

    with caplog.at_level(logging.WARNING):
        response = client.put("/api/slskd/settings", json={"token": "fake-slskd-key"})

    assert response.status_code == 200
    assert is_masked("fake-slskd-key")
    assert "the Plex settings" in caplog.text


def test_a_failed_source_is_named_without_quoting_its_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A parse error quotes the value it failed on."""

    def unreadable() -> tuple[str, str]:
        raise ValueError("bad value 'fake-quoted-secret'")

    monkeypatch.setattr("app.auth.source.effective_password", unreadable)

    with caplog.at_level(logging.WARNING):
        masking.refresh()

    assert caplog.messages == ["masking: could not read the password hash (ValueError)"]


def test_a_refresh_that_read_earlier_cannot_publish_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two saves at once: the one that started first must not restore the old value
    as the current one, which would leave the new one in the bounded list only."""
    first_has_read = threading.Event()
    second_is_done = threading.Event()
    calls: list[None] = []

    def password() -> tuple[str, str]:
        calls.append(None)
        if len(calls) > 1:
            return "fake-hash-new", "file"
        first_has_read.set()
        second_is_done.wait(0.3)
        return "fake-hash-old", "file"

    monkeypatch.setattr("app.auth.source.effective_password", password)

    def second() -> None:
        first_has_read.wait(5)
        masking.refresh()
        second_is_done.set()

    threads = [threading.Thread(target=masking.refresh), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert len(calls) == 2
    for n in range(masking.MAX_NOTED):
        masking.note(f"fake-noted-{n:04}")
    assert is_masked("fake-hash-new")


def test_reset_forgets_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "plex_token", "fake-plex-token")
    masking.refresh()
    masking.note("fake-noted-token")

    masking.reset()

    assert mask("fake-plex-token fake-noted-token") == "fake-plex-token fake-noted-token"
