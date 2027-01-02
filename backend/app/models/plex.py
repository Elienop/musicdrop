"""Plex settings + connection + user contract."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints

#: ``min_length=0`` bounds nothing: it makes Pydantic refuse a lone surrogate, as in
#: ``app/models/slskd.py``.
_SettingText = Annotated[str, StringConstraints(min_length=0)]


class PlexSettings(BaseModel):
    """GET /plex/settings — the token is never returned, only whether one is set."""

    base_url: str
    library_path: str
    library_section: str
    has_token: bool


class PlexSettingsUpdate(BaseModel):
    """PUT body — any omitted field is left unchanged; token is write-only."""

    base_url: _SettingText | None = None
    library_path: _SettingText | None = None
    library_section: _SettingText | None = None
    token: _SettingText | None = None


class PlexSectionInfo(BaseModel):
    """One music (artist-type) library section on the Plex server.

    ``locations`` are the folder paths PLEX reports for that library — the truth
    the ``library_path`` setting has to agree with, since ``translate_path``
    rebases every beets path onto it. A library can span several folders, so
    this is a list; it is empty only when the server listed none.
    """

    title: str
    locations: list[str]


class PlexSectionList(BaseModel):
    """GET /plex/sections — the server's music (artist-type) sections."""

    sections: list[PlexSectionInfo]


class PlexPlaylistInfo(BaseModel):
    """One audio playlist on the Plex server (import source listing).

    ``rating_key`` is the playlist's Plex identity (``ratingKey``, stringified).
    Titles are NOT unique on Plex — two playlists may share one — so every
    selection travels by key; ``name`` is display only.
    """

    name: str
    track_count: int
    rating_key: str


class PlexPlaylistList(BaseModel):
    playlists: list[PlexPlaylistInfo]


class PlexConnection(BaseModel):
    ok: bool
    server_name: str | None = None
    error: str | None = None


class PlexUserInfo(BaseModel):
    """One account a playlist can sync to.

    ``owner`` marks the Plex owner's own account, whose ``id`` is "admin" (its
    key in a playlist's ``plex`` map). Every ``name`` follows one rule: the
    account's Plex title, else its username, else its email.
    ``home`` differs by kind: a shared account is a member of the owner's Plex
    Home; the owner runs a Plex Home.
    ``labels`` / ``excluded_labels`` are a shared account's Music share filter
    ("allow only label X" / "exclude label Y"), for display only; both are empty
    for the owner and for an unfiltered share.
    """

    id: str
    name: str
    home: bool
    owner: bool = False
    labels: list[str] = []
    excluded_labels: list[str] = []


class PlexUserList(BaseModel):
    users: list[PlexUserInfo]


SyncStatus = Literal["ok", "partial", "empty", "failed", "pending"]

# How many missing-track identities a target state carries. ``missing`` is always
# the TRUE total; this only bounds the per-record JSON for a huge all-missing sync.
MISSING_TRACKS_CAP = 200


# Why one playlist row is not on Plex after a sync. The first three are the
# MATCHER's verdicts (``app/plex/mapping.py``); the last two are the SYNC's, and
# are a different kind of news — the track resolved and IS in the Plex library
# (``app/plex/sync.py``). ``duplicate_collapsed``: it is in the Plex playlist
# once, but the playlist lists it twice and this server would not hold a second
# row. ``not_shared``: this ACCOUNT's Plex share hides it (e.g. "allow only label
# X"), so its copy cannot hold it; the admin's copy and an open share's still do.
# Unlike the others it is per account, so two targets' lists can differ.
#
# ``claimed_by_other_track`` exists because the matcher cannot otherwise tell
# "Plex has nothing like this" apart from "Plex had a candidate and another
# library track already took it". Both used to report ``not_found``, which sent
# the user to check whether the file was in their Plex library — the wrong place
# to look, since the pool was not empty, it was spoken for.
PlexMissReason = Literal[
    "not_found", "ambiguous", "claimed_by_other_track", "duplicate_collapsed", "not_shared"
]


class PlexMissingTrack(BaseModel):
    """One playlist track the last sync could not fully place on Plex.

    ``reason``: ``not_found`` — no Plex track at that path and no metadata
    candidate; ``ambiguous`` — several Plex tracks matched the metadata and
    album/track-number could not single one out (never guessed);
    ``claimed_by_other_track`` — candidates existed but every one was already
    matched to a DIFFERENT library track in this playlist, and reusing one would
    put a single Plex recording in the playlist twice (see ``_free`` in
    ``app/plex/mapping.py``); ``duplicate_collapsed`` — the track is on Plex and
    in the playlist, but this playlist lists it more than once and Plex kept a
    single row; ``not_shared`` — the track is on Plex, but this account's Plex
    share hides it (a library filter such as "allow only label X"), so Plex will
    not put it in this account's copy. Labelling the album in Plex, or widening
    the share, is what changes it; MusicDrop never labels anything.

    Each row carries ONE reason. A row the matcher gave up on never reaches the
    share check, and a hidden track is never pushed, so the question of a second
    row never arises for it: a hidden track listed twice is two ``not_shared``
    rows, not a ``duplicate_collapsed`` one.

    The third and fourth are easy to confuse and are not the same event.
    ``duplicate_collapsed`` is ONE library track the playlist lists twice;
    ``claimed_by_other_track`` is TWO library tracks whose tags lead to one Plex
    recording. The first is about this playlist repeating itself, the second
    about two of its tracks being indistinguishable to Plex.

    ``item_id`` is the beets library item, so two rows for one item report under
    one id — which is exactly right for every reason but ``duplicate_collapsed``
    (both rows are missing) and is what makes that one readable: the item is
    there, the second listing of it is not.
    """

    item_id: int
    title: str
    albumartist: str
    album: str
    reason: PlexMissReason


# Which rung of the matcher resolved a track — see ``app/plex/mapping.py``, whose
# docstring explains why there are three and why their ORDER is contract.
PlexMatchMethod = Literal["path", "artist_title", "album_length"]


class PlexMatchCounts(BaseModel):
    """How many of a sync's tracks each matching rung accounted for.

    A flat "ok" hides which rung did the work, and that blind spot has already
    cost this app once: path matching was broken for the app's whole life while
    the metadata fallback silently carried 100% of every sync, and every sync
    still reported "ok". These counts are what makes that visible — a library
    whose ``path`` count is suddenly zero is misconfigured, not fine.

    Every field DEFAULTS to zero, which is also how a new rung is added without
    breaking the wire: a reader that predates the new field ignores it, and a
    reader that postdates a record written without it sees zero. A rung missing
    from here would be counted nowhere, so ``PlexMatchMethod`` and these field
    names are pinned equal by a test.
    """

    path: int = 0  # exact file path — the strongest evidence
    artist_title: int = 0  # (album-artist, title) — separate copies of one library
    album_length: int = 0  # (album, title) + duration — a Plex-rewritten artist


class PlexTargetState(BaseModel):
    """Per-target Plex sync bookkeeping recorded on a playlist.

    Keyed by target in ``StoredPlaylist.plex`` — ``"admin"`` for the owner's
    account, per-user account ids for fan-out targets. ``rating_key`` is the
    Plex playlist this target's copy IS — a sync updates that playlist in place
    and never mints a new key while it exists. ``artwork_hash`` is the poster
    last pushed to that copy (so a sync re-uploads only when the art changed).
    ``matched_by`` breaks the resolved tracks down by which rung found them.
    """

    rating_key: str | None = None
    status: SyncStatus = "pending"
    missing: int = 0  # TRUE count of tracks not found in Plex
    missing_tracks: list[PlexMissingTrack] = []  # first MISSING_TRACKS_CAP of them
    # All-zero on a target that never got as far as applying a resolution (a
    # per-target failure), which is why the counts sit beside `status` rather
    # than standing in for it. One deliberate exception: a SMART-playlist
    # failure keeps the resolution's real tally and misses — the resolution
    # succeeded and Plex merely refused to apply it, so zeroing would report
    # "nothing matched", a different diagnosis (see test_plex_sync.py,
    # test_smart_playlist_is_reported_failed_not_deleted).
    matched_by: PlexMatchCounts = Field(default_factory=PlexMatchCounts)
    artwork_hash: str | None = None
    synced_at: str | None = None
    error: str | None = None
