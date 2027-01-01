"""High-level Plex operations: connection test + user discovery.

The boundary that turns python-plexapi (untyped, exception-throwing) into typed
Pydantic results + our ``PlexError`` types. Constructs servers ONLY through
``client.connect`` (the patchable seam), so this module is unit-tested with a
fake server and no network.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from plexapi.exceptions import PlexApiException, Unauthorized
from requests.exceptions import RequestException

from app.activity.reasons import failure_reason
from app.activity.recorder import get_recorder
from app.models.plex import PlexConnection, PlexSectionInfo, PlexUserInfo
from app.plex import client as client  # explicit re-export: the patchable seam (service.client)
from app.plex.config import PlexConfig
from app.plex.errors import PlexConnectionError, PlexNotConfigured

_PLEX_NOT_CONFIGURED = "Plex is not configured."


def _friendly(exc: Exception) -> str:
    if isinstance(exc, Unauthorized):
        return "Plex rejected the token."
    if isinstance(exc, RequestException):
        return "Couldn't reach the Plex server."
    return "Plex request failed."


def test_connection(config: PlexConfig) -> PlexConnection:
    """Connect and report the server name, or a friendly error (never raises).

    For the Test button only: a failure goes in the history as one.
    """
    if not (config.base_url and config.token):
        return PlexConnection(ok=False, error=_PLEX_NOT_CONFIGURED)
    try:
        server = client.connect(config.base_url, config.token)
        name = str(getattr(server, "friendlyName", "") or "Plex")
        return PlexConnection(ok=True, server_name=name)
    except (PlexApiException, RequestException) as exc:
        get_recorder().note_connection("Plex", "Plex test", failure_reason(exc))
        return PlexConnection(ok=False, error=_friendly(exc))


def _share_labels(filter_music: object) -> tuple[list[str], list[str]]:
    """The labels a share's Music filter allows and excludes.

    ``MyPlexUser.filterMusic`` (``myplex.py:1236``) is the string plexapi itself
    writes with ``_filterDictToStr`` (``myplex.py:756-763``): ``key=v1%2Cv2``
    segments joined by ``|``, the key one of ``label``, ``label!``,
    ``contentRating``, ``contentRating!``. plexapi has no reader for it. Content
    ratings are not returned. Values are split on the encoded comma, then
    percent-decoded.
    """
    allowed: list[str] = []
    excluded: list[str] = []
    for segment in str(filter_music or "").split("|"):
        key, _, values = segment.partition("=")
        wanted = {"label": allowed, "label!": excluded}.get(key)
        if wanted is None:
            continue
        wanted.extend(unquote(v) for v in re.split("%2c", values, flags=re.IGNORECASE) if v)
    return allowed, excluded


def _owner_info(account: Any) -> PlexUserInfo:
    """The owner's own account, named by the same rule as every shared account
    (title, then username, then email): the owner's choice was "use what Plex
    provides naturally"."""
    return PlexUserInfo(
        id="admin",
        name=str(
            getattr(account, "title", "")
            or getattr(account, "username", "")
            or getattr(account, "email", "")
            or "Owner"
        ),
        # MyPlexAccount.home (myplex.py:177): this owner runs a Plex Home.
        home=bool(getattr(account, "home", False)),
        owner=True,
    )


def _user_info(user: Any) -> PlexUserInfo:
    labels, excluded = _share_labels(getattr(user, "filterMusic", None))
    return PlexUserInfo(
        id=str(user.id),
        name=str(
            getattr(user, "title", "")
            or getattr(user, "username", "")
            or getattr(user, "email", "")
            or user.id
        ),
        home=bool(getattr(user, "home", False)),
        labels=labels,
        excluded_labels=excluded,
    )


def discover_users(config: PlexConfig) -> list[PlexUserInfo]:
    """List the Plex accounts for the per-playlist target picker: the owner
    first, then every shared account."""
    if not (config.base_url and config.token):
        raise PlexNotConfigured(_PLEX_NOT_CONFIGURED)
    try:
        server = client.connect(config.base_url, config.token)
        account = server.myPlexAccount()
        return [_owner_info(account), *(_user_info(user) for user in account.users())]
    except (PlexApiException, RequestException) as exc:
        raise PlexConnectionError(_friendly(exc)) from exc


def _section_locations(section: object) -> list[str]:
    """The folder paths Plex reports for a section, defensively coerced.

    ``LibrarySection.locations`` is built from the ``<Location>`` children the
    server already sent with the section listing, so reading it costs no extra
    request. It is still read off whatever arrived: a section listed without any
    degrades to "no folders known" rather than breaking the whole listing.
    """
    raw = getattr(section, "locations", None)
    if not isinstance(raw, (list, tuple)):
        return []
    return [str(path) for path in raw if str(path)]


def list_music_sections(config: PlexConfig) -> list[PlexSectionInfo]:
    """The server's music (artist-type) sections with their folders, in server order."""
    if not (config.base_url and config.token):
        raise PlexNotConfigured(_PLEX_NOT_CONFIGURED)
    try:
        server = client.connect(config.base_url, config.token)
        return [
            PlexSectionInfo(
                title=str(getattr(section, "title", "")),
                locations=_section_locations(section),
            )
            for section in server.library.sections()
            if getattr(section, "TYPE", None) == "artist"
        ]
    except (PlexApiException, RequestException) as exc:
        raise PlexConnectionError(_friendly(exc)) from exc
