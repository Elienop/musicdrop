"""Blanks credential values out of text before it is stored in a history or a log.

An exception quotes what it was working on: a Plex URL carries ``X-Plex-Token``,
a Google lyrics URL carries the API key. So the FINISHED text is masked, by
value. plexapi's ``SecretsFilter`` (``plexapi/utils.py:111``) does this for the
``str`` arguments of its own log records only, never for an exception.

Two limits, both deliberate: a credential under :data:`MIN_SECRET_LENGTH`
characters and a user name are left alone, because blanking ``kodi`` or
``admin`` would eat ordinary words. And a value is only known as configured and
fully percent-encoded: mask a text before cutting, wrapping or encoding it.

The password of a URL is the one thing blanked by its place, known or not. An
HTTP client encodes only some of its characters, and quotes the result: httpx
hides it in ``repr(URL)`` alone (``httpx/_urls.py:382``), not in its error text
(``httpx/_models.py:816``), and requests quotes it too (``requests/models.py:1158``).
"""

from __future__ import annotations

import logging
import re
import threading
from collections import deque
from collections.abc import Callable
from typing import Final
from urllib.parse import quote

from app.config import settings

logger = logging.getLogger(__name__)

MASK: Final = "***"
MIN_SECRET_LENGTH: Final = 6
#: The password in ``scheme://user:password@``. It runs to the LAST ``@`` before
#: the path, since one typed by hand can hold an ``@``, as can a user name that is
#: a mail address.
_URL_PASSWORD: Final = re.compile(r"(?<=://)([^\s/?#:]*):[^\s/?#]+@")
#: How many values learned at runtime or since replaced are kept; the oldest is
#: forgotten first. The configured ones are held apart and never pushed out.
MAX_NOTED: Final = 256

#: Held for a WHOLE refresh, reading included: of two saves at once, the refresh
#: that read first could otherwise publish last and leave the new value only in
#: the bounded list.
_lock = threading.Lock()
_configured: frozenset[str] = frozenset()
_noted: deque[str] = deque(maxlen=MAX_NOTED)
#: What :func:`mask` reads. Replaced whole, never changed, so it needs no lock.
_longest_first: tuple[str, ...] = ()


def mask(text: str) -> str:
    """``text`` with every known credential and every URL password replaced by :data:`MASK`."""
    for secret in _longest_first:
        text = text.replace(secret, MASK)
    return _URL_PASSWORD.sub(rf"\1:{MASK}@", text)


def note(secret: str) -> None:
    """Remember a credential learned at runtime, before its first use."""
    value = secret.strip()
    if len(value) < MIN_SECRET_LENGTH:
        return
    with _lock:
        _remember(value)
        _publish()


def refresh() -> None:
    """Read every configured credential again. Never raises.

    Runs at boot and after every save that can change one. A source that cannot
    be read adds nothing and the rest still load. A value no longer found is
    still remembered: a running job keeps the settings it started with, and can
    fail with the replaced token in its text.
    """
    global _configured
    with _lock:
        values: list[str] = []
        for name, read in _SOURCES:
            try:
                values.extend(read())
            except Exception as exc:
                # The type only: a parse error quotes the value it failed on.
                logger.warning("masking: could not read %s (%s)", name, type(exc).__name__)
        stripped = (value.strip() for value in values)
        current = frozenset(v for v in stripped if len(v) >= MIN_SECRET_LENGTH)
        for replaced in _configured - current:
            _remember(replaced)
        _configured = current
        _publish()


def reset() -> None:
    """Forget everything. For tests."""
    global _configured
    with _lock:
        _configured = frozenset()
        _noted.clear()
        _publish()


def _remember(value: str) -> None:
    """Put ``value`` at the newest end of the bounded list. The caller holds the lock.

    Moved, not added twice: one user's token is learned again on every sync and
    would push the others out.
    """
    if value in _noted:
        _noted.remove(value)
    _noted.append(value)


def _publish() -> None:
    """Rebuild what :func:`mask` reads. The caller holds the lock."""
    global _longest_first
    known = _configured.union(_noted)
    # ``replace``: a value that is not UTF-8 must not stop the others from loading.
    encoded = {quote(value, safe="", errors="replace") for value in known}
    _longest_first = tuple(sorted(known | encoded, key=len, reverse=True))


# The imports below are local because these modules call ``refresh`` themselves.


def _from_settings() -> list[str]:
    return [
        settings.artist_image_fanarttv_api_key,
        settings.artist_image_fanarttv_client_key,
        settings.artist_image_spotify_client_id,
        settings.artist_image_spotify_client_secret,
        settings.password_hash,
        settings.plex_token,
        settings.slskd_token,
        settings.slskd_webhook_secret,
    ]


def _from_password() -> list[str]:
    from app.auth.source import effective_password

    return [effective_password()[0]]


def _from_plex() -> list[str]:
    from app.api.plex import get_plex_store

    config = get_plex_store().get()
    return [config.token, url_password(config.base_url)]


def _from_slskd() -> list[str]:
    from app.api.slskd import get_slskd_store

    config = get_slskd_store().get()
    return [config.token, config.webhook_secret, url_password(config.base_url)]


def _from_yubal() -> list[str]:
    from app.api.yubal import get_yubal_store

    return [url_password(get_yubal_store().get().base_url)]


def _from_beets() -> list[str]:
    from app.beets.declared_credentials import declared_credential_values

    return declared_credential_values()


def url_password(url: str) -> str:
    """The password part of ``user:pass@`` in a URL, or an empty string.

    Not ``urlsplit``: it finds no password in ``http://u:a/b@host`` or in
    ``u:pass@host``. Neither works as a URL, which is when an error quotes one.
    An ``@`` after a plain ``host`` or ``host:port`` is part of the path.
    """
    rest = url.split("//", 1)[-1]
    authority = re.split("[/?#]", rest, maxsplit=1)[0]
    port = authority.partition(":")[2]
    if "@" not in authority and (not port or port.isdigit()):
        return ""
    userinfo = (authority if "@" in authority else rest).rpartition("@")[0]
    return userinfo.partition(":")[2]


_SOURCES: Final[tuple[tuple[str, Callable[[], list[str]]], ...]] = (
    ("the app settings", _from_settings),
    ("the password hash", _from_password),
    ("the Plex settings", _from_plex),
    ("the slskd settings", _from_slskd),
    ("the yubal settings", _from_yubal),
    ("the beets config", _from_beets),
)
