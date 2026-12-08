"""The python-plexapi seam.

``connect`` is the SOLE place a ``PlexServer`` is constructed, so unit tests
monkeypatch it to return a fake server and never touch the network. All
plexapi access for the app lives under ``app/plex/``.
"""

from __future__ import annotations

from typing import Any

from plexapi.server import PlexServer

from app.plex.errors import PlexConnectionError

#: Why a shared account was not reached. Static on purpose: it rides out of the
#: sync to the UI verbatim (see ``_safe_reconcile`` in ``app/plex/sync.py``).
NO_USER_TOKEN_ERROR = "Plex gave no access token for this account."


def connect(base_url: str, token: str) -> Any:
    """Construct a PlexServer (network call in production; patched in tests)."""
    return PlexServer(base_url, token)


def connect_as_user(admin: Any, base_url: str, user_id: str) -> Any:
    """The server as the shared account ``user_id`` sees it — ``switchUser``
    without its one hazard.

    ``PlexServer.switchUser`` (plexapi 4.18.3, ``server.py:263-269``) looks the
    user up on plex.tv, asks plex.tv for that user's token on this server, and
    builds a ``PlexServer`` from whatever came back. ``MyPlexUser.get_token``
    returns ``None`` when plex.tv errors (it logs and swallows the exception) or
    lists no share for this server (``myplex.py:1254-1260``), and a
    ``PlexServer`` built with no token sends no ``X-Plex-Token`` header
    (``server.py:159-160``) — starting with the ``GET /`` its constructor makes
    (``server.py:109``). On a server that lets MusicDrop's address in without
    auth, every request after that runs as the ADMIN.

    Same two plex.tv calls here, the same lookup rule, then a refusal where
    plexapi would carry on: no token means no request is sent at all, and only
    this account's sync or delete fails.
    """
    user = admin.myPlexAccount().user(user_id)
    token = user.get_token(admin.machineIdentifier)
    if not token:
        raise PlexConnectionError(NO_USER_TOKEN_ERROR)
    return connect(base_url, str(token))


def music_section(server: Any, title: str = "") -> Any | None:
    """The music library section: the artist-type section titled ``title``
    (case-insensitive). When ``title`` is empty we fall back to the sole
    artist-type section, but REFUSE (``PlexConnectionError``) when more than one
    exists — silently taking the first would land on the wrong library in a
    two-library setup. None when nothing matches — the caller owns that message."""
    wanted = title.strip().casefold()
    artist_sections = [
        section
        for section in server.library.sections()
        if getattr(section, "TYPE", None) == "artist"
    ]
    if wanted:
        for section in artist_sections:
            if str(getattr(section, "title", "")).casefold() == wanted:
                return section
        return None
    if len(artist_sections) > 1:
        raise PlexConnectionError(
            "Multiple Plex music libraries found. Set the library section in Settings."
        )
    return artist_sections[0] if artist_sections else None
