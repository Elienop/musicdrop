"""The credentials in the running beets config, read by value.

``app/activity/masking.py`` blanks these out of text, which needs the values;
``BEETS_DECLARED_SECRETS`` has only the paths, and beets itself redacts by key
when it prints its config (``View.flatten(redact=True)``), never inside a text.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Final

import beets

from app.activity.masking import url_password
from app.beets.declared_secrets import BEETS_DECLARED_SECRETS

#: Declared secrets that name a user. Not credentials, and blanking them by value
#: would blank ordinary words: beets' own defaults are ``kodi`` and ``admin``.
#: ``discogs.user_token`` is not here, it is a personal access token.
#: ``tests/test_declared_credentials.py`` lists the rest, so a beets upgrade that
#: declares a new secret fails there until it is put on one side.
NOT_CREDENTIALS: Final[frozenset[tuple[str, ...]]] = frozenset(
    {
        ("emby", "userid"),
        ("emby", "username"),
        ("kodi", "user"),
        ("lastfm", "user"),
        ("subsonic", "user"),
    }
)

#: Declared secret only because it "may contain username/password"
#: (``beetsplug/smartplaylist.py:79``). It is put in front of every path in a
#: playlist, so it is usually a music folder, which must stay readable.
SECRET_ONLY_FOR_A_URL_PASSWORD: Final = ("smartplaylist", "prefix")


def declared_credential_values() -> list[str]:
    """Every credential the running beets config holds at a declared path.

    Nothing before beets is set up: its config reads the files on first access,
    and until ``BEETSDIR`` is set those are the personal ``~/.config/beets``.
    """
    if not beets.config._materialized:
        return []
    flat = beets.config.flatten()
    return [
        url_password(value) if path == SECRET_ONLY_FOR_A_URL_PASSWORD else value
        for path in BEETS_DECLARED_SECRETS - NOT_CREDENTIALS
        for value in _values_at(flat, path)
    ]


# ``Any``: a parsed YAML value, as in ``config_snapshot._plain_redacted``.
def _values_at(value: Any, path: tuple[str, ...]) -> Iterator[str]:
    """The scalars at ``path``, as text. A list adds no path component, so
    ``kodi`` reads the same as one mapping or as a list of them."""
    if isinstance(value, list):
        for item in value:
            yield from _values_at(item, path)
    elif isinstance(value, dict):
        children = [value.get(path[0])] if path else value.values()
        for child in children:
            yield from _values_at(child, path[1:])
    elif not path and value is not None:
        yield str(value)
