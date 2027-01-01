"""Which of beets' declared secrets are credentials, and reading their live values."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import beets
import pytest

from app.beets.declared_credentials import NOT_CREDENTIALS, declared_credential_values
from app.beets.declared_secrets import BEETS_DECLARED_SECRETS
from app.beets.library import LibraryHandle, close_library
from app.beets.setup import setup_beets

#: Every declared secret the masker blanks by value. Written out so that a beets
#: upgrade adding a declared secret fails here until someone classifies it.
CREDENTIALS = {
    ("acoustid", "apikey"),
    ("beatport", "apikey"),
    ("beatport", "apisecret"),
    ("bpd", "password"),
    ("discogs", "apikey"),
    ("discogs", "apisecret"),
    ("discogs", "user_token"),
    ("emby", "apikey"),
    ("emby", "password"),
    ("fetchart", "fanarttv_key"),
    ("fetchart", "google_engine"),
    ("fetchart", "google_key"),
    ("fetchart", "lastfm_key"),
    ("kodi", "pwd"),
    ("lastfm", "api_key"),
    ("listenbrainz", "token"),
    ("lyrics", "genius_api_key"),
    ("lyrics", "google_API_key"),
    ("lyrics", "google_engine_ID"),
    ("lyrics", "translate", "api_key"),
    ("mpd", "password"),
    ("musicbrainz", "pass"),
    ("plex", "token"),
    ("smartplaylist", "prefix"),
    ("spotify", "client_id"),
    ("spotify", "client_secret"),
    ("subsonic", "pass"),
    ("subsonicplaylist", "password"),
    ("tidal", "client_id"),
}

#: Named like a user, but a credential: Discogs' personal access token.
USER_IN_THE_NAME_BUT_A_CREDENTIAL = {("discogs", "user_token")}

Boot = Callable[..., None]


@pytest.fixture
def boot(tmp_path: Path) -> Iterator[Boot]:
    """Load a config.yaml whose tail the test writes, the way the app's boot does."""
    handles: list[LibraryHandle] = []

    def _boot(tail: str, plugins: str = "[]") -> None:
        beets_dir = tmp_path / "beets"
        beets_dir.mkdir(exist_ok=True)
        (beets_dir / "config.yaml").write_text(
            f"library: library.db\ndirectory: {tmp_path / 'music'}\nplugins: {plugins}\n{tail}",
            encoding="utf-8",
        )
        handles.append(setup_beets(str(beets_dir)))

    yield _boot
    for handle in handles:
        close_library(handle.lib)


def test_every_declared_secret_is_classified() -> None:
    assert NOT_CREDENTIALS <= BEETS_DECLARED_SECRETS
    assert BEETS_DECLARED_SECRETS - NOT_CREDENTIALS == CREDENTIALS
    named_like_a_user = {
        path for path in BEETS_DECLARED_SECRETS if "user" in path[-1] or "name" in path[-1]
    }
    assert named_like_a_user - USER_IN_THE_NAME_BUT_A_CREDENTIAL <= NOT_CREDENTIALS


@pytest.mark.parametrize("plugins", ["[]", "[kodiupdate]"], ids=["not-loaded", "loaded"])
@pytest.mark.parametrize(
    "section",
    [
        "kodi:\n  - {user: fake-kodi-user, pwd: fake-kodi-pwd-1}\n  - {pwd: fake-kodi-pwd-2}\n",
        "kodi:\n  user: fake-kodi-user\n  pwd: [fake-kodi-pwd-1, fake-kodi-pwd-2]\n",
    ],
    ids=["list", "mapping"],
)
def test_kodi_as_a_list_and_as_a_mapping_both_yield_its_password(
    boot: Boot, section: str, plugins: str
) -> None:
    boot(section, plugins)

    values = declared_credential_values()

    assert {"fake-kodi-pwd-1", "fake-kodi-pwd-2"} <= set(values)
    assert "fake-kodi-user" not in values


def test_a_nested_path_and_an_unquoted_number_are_read(boot: Boot) -> None:
    boot("lyrics:\n  translate:\n    api_key: fake-translate-key\nmpd:\n  password: 4815162342\n")

    assert {"fake-translate-key", "4815162342"} <= set(declared_credential_values())


def test_an_unset_credential_yields_nothing(boot: Boot) -> None:
    """A YAML null must not put the word ``None`` in the masker."""
    boot("plex:\n  token:\nlyrics:\nkodi: just-text\n")

    assert declared_credential_values() == []


def test_a_config_that_was_never_loaded_is_not_read() -> None:
    """beets reads its files on first access, and with BEETSDIR unset that is the
    personal ``~/.config/beets``. Asking for credentials must not set that off."""
    assert beets.config._materialized is False  # the control

    assert declared_credential_values() == []
    assert beets.config._materialized is False
