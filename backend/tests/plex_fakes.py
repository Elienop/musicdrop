"""One faithful test double for the plexapi playlist surface MusicDrop touches.

Semantics are copied from the INSTALLED plexapi 4.18.3 (playlist.py, base.py,
server.py, mixins/edit.py). Where the two could differ, the fake takes the
STRICTER branch: a fake that forgives more than Plex does is worse than no fake.

- ``items()`` is a cached property that returns the cached LIST OBJECT itself
  (``playlist.py:220-230`` returns ``self._items``). It stays STALE until
  ``reload()`` — no mutator refreshes it — and mutating the returned list
  corrupts the very list ``_getPlaylistItemID`` walks.
- Each fetched row is its OWN object carrying that row's ``playlistItemID``
  (``base.py:857-865``); two rows of one track are distinct objects that compare
  EQUAL, because plexapi compares by ``key`` and hashes by ``repr``
  (``base.py:639-645, 122-126``).
- ``removeItems``/``moveItem`` resolve the row to act on via the FIRST cached
  row whose ``ratingKey`` matches (``_getPlaylistItemID``, ``playlist.py:131-136``);
  the argument's own row identity is ignored. A key absent from the cache ->
  NotFound. A DELETE of a row the server no longer has -> NotFound (HTTP 404,
  ``server.py:749-756``).
- ``moveItem(item)`` with no ``after`` moves to the front; ``after=x`` places it
  right after the FIRST cached row of x. Moving a row after ITSELF (what a
  duplicate ratingKey resolves to) is refused: plexapi sends the request and PMS
  behaviour is undefined, so production must not rely on it.
- A playlist read out of a listing is PARTIAL, and plexapi casts a ``smart``
  attrib the row did not carry to ``None`` (``playlist.py:70``). Reading such an
  attribute PLAINLY fires ``PlexPartialObject.__getattribute__``'s auto-reload —
  a full HTTP GET that returns the TRUE value (``base.py:650-668``) — while a
  ``__dict__`` read sees the ``None`` and reads a smart playlist as normal. The
  fake models both halves (``reads`` records the hidden GET); setting ``smart``
  eagerly would make the two reads indistinguishable.
- ``editTitle``/``editSummary`` only PUT (``mixins/edit.py:8-30`` ->
  ``base.py:716-726``): the in-memory attribute stays STALE until ``reload()``.
  ``PlexServer.playlists()`` however BUILDS ITS OBJECTS FROM A FRESH FETCH
  (``server.py:700`` -> ``fetchItems``), so a playlist read out of a new listing
  already carries Plex's current title/summary and an unfetched item list. The
  fake refreshes what it hands back for that reason — and does NOT record a
  ``reload`` call, because no client-side reload happened.
- ``addItems``/``createPlaylist`` comma-join their items into ONE uri
  (``playlist.py:255-263``; ``server.py:550`` -> ``playlist.py:379-380``).
  Whether PMS honours the same ratingKey twice in one such uri is unknowable
  from the client, so the fake records the per-call key lists (``add_calls``,
  ``FakeServer.create_calls``) and production is expected never to send a
  repeat inside one call.
- Whether a server holds one track on two rows AT ALL is the same unknown, one
  step further out: an ``addItems`` naming a key the playlist already has may be
  honoured or silently collapsed, and PMS answers 200 either way. The fake models
  BOTH as an explicit ``duplicates`` mode ("honour" / "dedupe") rather than
  picking one, so every duplicate-path test runs under each. Seeding rows through
  the ``FakePlaylist`` constructor is server STATE, not a request, and is never
  deduped — that is how a copy that already holds duplicates is stood up.
- Row-precise requests: ``DELETE {playlist.key}/items/{playlistItemID}`` and
  ``PUT {playlist.key}/items/{playlistItemID}/move[?after={playlistItemID}]``,
  reached through ``playlist._server.query(key, method=server._session.<verb>)``
  — exactly the URLs plexapi's own ``removeItems``/``moveItem`` build
  (``playlist.py:285-317``), with the id chosen by the caller instead of by a
  first-ratingKey-match. They act on SERVER rows and, like every other mutator,
  leave the client's ``items()`` cache stale.
- Smart playlists raise BadRequest on all three item mutators; a DELETED
  playlist's key 404s, so every mutator raises NotFound.
- ``createPlaylist`` matches ``PlexServer.createPlaylist(title, section=None,
  items=None, ...)`` (``server.py:488``), so a second POSITIONAL argument binds
  to ``section`` and creates nothing, exactly as it would against a real server.
  ratingKeys come from ONE server-global space shared with every ``switchUser``
  server, because a playlist ratingKey is unique across accounts on a PMS.
- A SHARE-RESTRICTED account (``hidden``: the ratingKeys its share filter hides,
  e.g. "allow only label X") is modelled as measured against a live PMS on
  2026-12-07, read as that user through ``switchUser``: a batched metadata read
  ``fetchItems('/library/metadata/k1,k2')`` that names a visible key answers
  200 with only the visible ones; one whose keys are ALL hidden answers 404,
  which plexapi raises as NotFound (``server.py:755-756``); ``fetchItem(hidden)``
  raises NotFound; a playlist re-read hides the rows of hidden tracks; and
  ``addItems``/``createPlaylist`` answer 200 while the row never appears on this
  account's reads. Whether PMS stores such a row is not visible from the
  account, so the fake keeps none. A row stored BEFORE the restriction stays
  server state (``live_keys``) and is simply invisible to ``items()``. ``fetchItems`` takes a
  list of ints the way plexapi does, joining it into ONE path
  (``base.py:334-335``). It pages the way plexapi's loop does
  (``base.py:337-377``): by the call's ``container_size``, else ``page_size``
  (plexapi's ``X_PLEX_CONTAINER_SIZE``, 100 unless configured,
  ``__init__.py:23``); a server with ``reports_total_size`` off answers with
  ``size`` only, which ends plexapi's read after the first page.
- Reaching a SHARED account goes through plex.tv: ``myPlexAccount().users()``
  (``myplex.py:693-697``, ONE request listing ``friends``) and then
  ``get_token(machineIdentifier)`` (``myplex.py:1254-1260``), which returns
  ``None`` for a uid in ``tokenless`` or for another server's machine id, never
  raising. The roster is strict: an account is on it only once a test adds it
  (``add_friend``) or gives it a server (``switchUser``), so a lookup of an id
  nobody shares with finds nothing. ``user(name)`` is plexapi's own rule,
  title first (``myplex.py:675-691``), kept so a regression to it is caught.
  ``server_for_token`` is what a ``PlexServer`` built with a token sees: that
  user's server for a token ``get_token`` issued, and the ADMIN's for anything
  else, ``None`` included. That last arm models the dangerous case — a server
  that lets MusicDrop's address in without auth — so a request sent with no
  token lands on the admin's playlists where a test can see it. Test helpers
  route ``client.connect`` through it.

Method and attribute names are camelCase because they mirror plexapi's own
surface — production code calls them by those names.

Every fake in the test suite that stands in for a Plex playlist MUST come from
here — a fake whose ``removeItems`` clears everything lets a wrong diff pass.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from plexapi.exceptions import NotFound


class FakeNotFound(NotFound):
    """``plexapi.exceptions.NotFound`` as the fake raises it: a subclass, so a
    production ``except NotFound`` catches it exactly as it catches the real
    one, while a test can still tell the fake's raise apart."""


class FakeBadRequest(Exception):
    """Stands in for ``plexapi.exceptions.BadRequest``."""


# What a server does with an ``addItems`` naming a track the playlist already
# holds (or naming one twice inside a single comma-joined uri): keep both rows,
# or keep one. The client cannot tell which server it is talking to — the
# response is 200 either way — so the fake refuses to choose and the tests run
# both ways.
DuplicateAdds = Literal["honour", "dedupe"]


class _PlexIdentity:
    """Identity as plexapi does it: equal and hash-equal by ``key``.

    ``PlexPartialObject.__eq__`` compares ``self.key`` (``base.py:639-645``), so
    two objects standing for one track are interchangeable in ``in``, ``==``,
    ``set()`` and dict keys. Comparing by object identity instead would hide
    every reconcile bug that leans on those. (Real ``__hash__`` is
    ``hash(repr(self))`` — ratingKey + title, ``base.py:122-126`` — which we
    simplify to the key alone; the two differ only when two objects for one
    track disagree on title, which nothing here does.)
    """

    ratingKey: int

    @property
    def key(self) -> str:
        return f"/library/metadata/{self.ratingKey}"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _PlexIdentity):
            return self.key == other.key
        return NotImplemented

    def __hash__(self) -> int:
        return hash(self.key)


class FakeTrack(_PlexIdentity):
    """``duration`` is MILLISECONDS, as plexapi's ``Track.duration`` is:
    ``audio.py:504`` documents "Length of the track in milliseconds" and
    ``audio.py:543`` sets ``utils.cast(int, data.attrib.get('duration'))``. The
    unit is the trap the fake exists to keep honest -- beets' ``length`` is
    seconds, so a matcher that forgot the conversion would still see two
    plausible numbers.

    It is typed ``int | float | None`` because ``utils.cast`` has THREE
    outcomes, not two (``utils.py:171-184``): ``None`` when the server carried
    no such attrib (an unanalysed file), the int, or ``float('nan')`` when the
    attrib was there but would not parse. NaN loses every comparison it takes
    part in, so a matcher must rule it out rather than compare with it.
    """

    def __init__(
        self,
        rating_key: int,
        locations: list[str],
        *,
        grandparentTitle: str = "",
        parentTitle: str = "",
        title: str = "",
        index: int | None = None,
        duration: int | float | None = None,
    ) -> None:
        self.ratingKey = rating_key
        self.locations = locations
        self.grandparentTitle = grandparentTitle
        self.parentTitle = parentTitle
        self.title = title
        self.index = index
        self.duration = duration


class FakePlaylistItem(_PlexIdentity):
    """One row as ``items()`` hands it back: a track object carrying this row's
    ``playlistItemID``. Fetching snapshots the track's fields, as building the
    object from that response's XML does."""

    playlistItemID: int
    ratingKey: int
    locations: list[str]
    grandparentTitle: str
    parentTitle: str
    title: str
    index: int | None
    duration: int | float | None

    def __init__(self, track: FakeItem, playlist_item_id: int) -> None:
        self.playlistItemID = playlist_item_id
        self.ratingKey = track.ratingKey
        self.locations = track.locations
        self.grandparentTitle = track.grandparentTitle
        self.parentTitle = track.parentTitle
        self.title = track.title
        self.index = track.index
        self.duration = track.duration


# What plexapi accepts wherever it wants "an item": a Track fetched from the
# library OR a row fetched from the playlist — both resolve by ratingKey.
FakeItem = FakeTrack | FakePlaylistItem


@dataclass
class _Row:
    """One server-side playlist row: a track plus its per-row playlistItemID."""

    track: FakeItem
    row_id: int


@dataclass
class _KeyAllocator:
    """The server's metadata id space, shared by every account's view of it."""

    next_key: int = 500

    def take(self) -> int:
        key = self.next_key
        self.next_key += 1
        return key


_ItemT = TypeVar("_ItemT", bound=_PlexIdentity)


def _appended(present: list[int], items: Sequence[_ItemT], mode: DuplicateAdds) -> list[_ItemT]:
    """The items a server in ``mode`` really appends to rows already holding
    ``present``.

    ``honour`` takes the uri as sent, repeats and all. ``dedupe`` keeps at most
    one row per key, which covers BOTH ways one call can name a key twice: a key
    the playlist already holds, and a key repeated inside the single comma-joined
    uri (the later items are weighed against the rows the earlier ones just
    made). Neither branch touches what was SENT — ``add_calls`` records that.
    """
    if mode == "honour":
        return list(items)
    keys = set(present)
    kept: list[_ItemT] = []
    for item in items:
        if item.ratingKey in keys:
            continue
        keys.add(item.ratingKey)
        kept.append(item)
    return kept


class _Verb:
    """One HTTP verb as ``requests.Session`` exposes it.

    plexapi never names a verb as a string: it picks the bound session method and
    hands it to ``query`` (``server.py:738-748``), which is the shape production
    has to reach for too. The fake's verbs are inert markers — its ``query``
    dispatches on which one it was given — but they carry ``__name__`` because
    plexapi's real ``query`` logs it (``server.py:746``), so anything that works
    here works there.
    """

    def __init__(self, name: str) -> None:
        self.__name__ = name


class _FakeSession:
    """``PlexServer._session`` — the private attribute plexapi reads its own
    verbs off, and the only way to name one."""

    def __init__(self) -> None:
        self.get = _Verb("get")
        self.put = _Verb("put")
        self.delete = _Verb("delete")


# The two row-precise playlist requests, split so a PUT to the delete URL (or the
# reverse) is refused rather than quietly doing the other thing.
_DELETE_ROW = re.compile(r"^/items/(\d+)$")
_MOVE_ROW = re.compile(r"^/items/(\d+)/move(?:\?after=(\d+))?$")


class _PlaylistServer:
    """The sliver of ``PlexServer`` a row-precise request goes through, bound to
    one playlist.

    Production reaches it as ``playlist._server`` and uses exactly two things —
    ``query`` and ``_session`` — which is all plexapi's own ``removeItems`` and
    ``moveItem`` use. Binding it per playlist keeps the rows next to the code
    that mutates them; a real server would route by the ratingKey in the URL, so
    a request for a DIFFERENT playlist is refused here rather than misapplied.
    """

    def __init__(self, playlist: FakePlaylist) -> None:
        self._playlist = playlist
        self._session = _FakeSession()

    def query(self, key: str, method: Any = None) -> None:
        playlist = self._playlist
        verb = getattr(method, "__name__", None)
        if verb not in ("put", "delete"):
            raise NotImplementedError(f"the fake models row PUT/DELETE only, not {method!r}")
        if not key.startswith(f"{playlist.key}/"):
            raise NotImplementedError(f"{key} is not a request for playlist {playlist.ratingKey}")
        path = key[len(playlist.key) :]
        deleting, moving = _DELETE_ROW.match(path), _MOVE_ROW.match(path)
        if verb == "delete" and deleting is not None:
            playlist.queries.append(f"DELETE {key}")
            playlist._apply_delete_row(int(deleting.group(1)))
            return
        if verb == "put" and moving is not None:
            playlist.queries.append(f"PUT {key}")
            after = moving.group(2)
            playlist._apply_move_row(int(moving.group(1)), None if after is None else int(after))
            return
        raise NotImplementedError(f"the fake models no {verb.upper()} on {path}")


class FakePlaylist:
    def __init__(
        self,
        title: str,
        items: list[FakeTrack],
        rating_key: int,
        *,
        smart: bool = False,
        duplicates: DuplicateAdds = "honour",
    ) -> None:
        self.title = title
        self.ratingKey = rating_key
        self.summary = ""
        # PARTIAL until a (auto)reload: a listing row need not carry `smart`, and
        # plexapi casts the missing attrib to None. Server truth lives in
        # `_live_smart`; see __getattribute__ for what a plain read costs.
        self.smart: bool | None = None
        self.deleted = False
        self.poster_uploads: list[str | None] = []
        self.calls: list[str] = []
        # Attribute reads that cost a hidden GET (plexapi's auto-reload). Kept
        # apart from `calls`, which is what production CALLED on this object.
        self.reads: list[str] = []
        # ratingKeys per addItems call. A key repeated inside ONE call rides in a
        # single comma-joined uri, where PMS's behaviour is unknown — tests assert
        # production never does it.
        self.add_calls: list[list[int]] = []
        # Row-precise requests, verb and URL, in the order they were issued. They
        # go through `_server.query`, not through a method on this object, so
        # they stay out of `calls`.
        self.queries: list[str] = []
        self._server = _PlaylistServer(self)
        self._duplicates = duplicates
        self._live_title = title
        self._live_summary = ""
        self._live_smart = smart
        # The ratingKeys the VIEWING account's share hides. The server that lists
        # or creates this playlist points it at its own set, so a key hidden
        # after the copy was made hides its stored row too.
        self.hidden: set[int] = set()
        self._next_row_id = 1
        self._rows: list[_Row] = []
        # Seeded rows are server STATE, not an add request: a copy that already
        # holds a track twice (an earlier PMS, a hand-made playlist, a prior sync)
        # has to be expressible under every duplicates mode.
        for track in items:
            self._append(track)
        # What items() returns until reload(): None = not fetched yet.
        self._cache: list[FakePlaylistItem] | None = None

    @property
    def key(self) -> str:
        """``/playlists/{ratingKey}`` — plexapi strips the listing key's
        ``/items`` suffix (``playlist.py:62``), and every row-precise URL is
        built by appending to what is left."""
        return f"/playlists/{self.ratingKey}"

    # -- server truth (test-only helpers) ------------------------------------
    def live_keys(self) -> list[int]:
        return [row.track.ratingKey for row in self._rows]

    def live_row_ids(self) -> list[int]:
        """The playlistItemIDs in server order. Two rows of one track are
        indistinguishable in ``live_keys``, so anything about WHICH row moved or
        went has to be read here."""
        return [row.row_id for row in self._rows]

    def live_title(self) -> str:
        return self._live_title

    def live_summary(self) -> str:
        return self._live_summary

    def live_smart(self) -> bool:
        return self._live_smart

    def _append(self, track: FakeItem) -> None:
        self._rows.append(_Row(track, self._next_row_id))
        self._next_row_id += 1

    def _live_index(self, row_id: int) -> int | None:
        for position, row in enumerate(self._rows):
            if row.row_id == row_id:
                return position
        return None

    # -- plexapi surface ------------------------------------------------------
    def __getattribute__(self, attr: str) -> Any:
        value = object.__getattribute__(self, attr)
        if attr != "smart" or value is not None:
            return value
        # The trap production is written around: on a PARTIAL object a plain read
        # of a None attribute fires _reload(_overwriteNone=False) — a full GET
        # that returns the TRUE value (base.py:650-668). Reading `smart` out of
        # __dict__ instead sees the None and calls a smart playlist normal.
        # Recorded in `reads`, not `calls`: production asked for an attribute,
        # not for a reload.
        object.__getattribute__(self, "reads").append(attr)
        object.__getattribute__(self, "_refresh_from_server")(full=True)
        return object.__getattribute__(self, attr)

    def items(self) -> list[FakePlaylistItem]:
        if self._cache is None:
            self._cache = [
                FakePlaylistItem(row.track, row.row_id)
                for row in self._rows
                if row.track.ratingKey not in self.hidden
            ]
        return self._cache

    def _refresh_from_server(self, *, full: bool) -> None:
        """Point the fetched attributes and the item cache back at server truth.

        What both an explicit ``reload()`` and a fresh ``playlists()`` fetch do;
        only ``reload()`` is a client-side call worth recording. ``full`` marks a
        whole-object GET (``reload()``, or the auto-reload a plain attribute read
        triggers): a ``/playlists`` LISTING row need not carry ``smart``, so it
        goes back to the partial ``None`` there and only a full fetch resolves it.
        """
        self._cache = None
        self.title = self._live_title
        self.summary = self._live_summary
        self.smart = self._live_smart if full else None

    def reload(self) -> FakePlaylist:
        self.calls.append("reload")
        self._refresh_from_server(full=True)
        return self

    def _first_cached_row_id(self, item: FakeItem) -> int:
        # plexapi's _getPlaylistItemID walks self.items() (fetching if cold) and
        # takes the FIRST ratingKey match.
        for row in self.items():
            if row.ratingKey == item.ratingKey:
                return row.playlistItemID
        raise FakeNotFound(f"Item with ratingKey {item.ratingKey} not found in the playlist")

    def _guard_smart(self) -> None:
        # Server truth, not the fetched attribute: the guard stands in for what
        # PMS answers, so it must not depend on (or trigger) a client-side read.
        if self._live_smart:
            raise FakeBadRequest("Cannot add or remove items from a smart playlist.")

    def _guard_deleted(self) -> None:
        # The smart check is client-side and fires first in plexapi; this one
        # stands in for the server's 404 on a key that no longer exists.
        if self.deleted:
            raise FakeNotFound(f"(404) not_found; playlist {self.ratingKey} no longer exists")

    @staticmethod
    def _as_list(
        items: Sequence[FakeItem] | FakeItem,
    ) -> list[FakeItem]:
        # plexapi coerces only what is neither list nor tuple (playlist.py:249-250);
        # a single item (the only other thing the hint admits) gets wrapped.
        if isinstance(items, (FakeTrack, FakePlaylistItem)):
            return [items]
        return list(items)

    def addItems(self, items: Sequence[FakeItem] | FakeItem) -> FakePlaylist:
        self._guard_smart()
        self._guard_deleted()
        self.calls.append("addItems")
        added = self._as_list(items)
        self.add_calls.append([track.ratingKey for track in added])
        # A track this account may not see is dropped with a 200, as measured.
        shown = [track for track in added if track.ratingKey not in self.hidden]
        for track in _appended(self.live_keys(), shown, self._duplicates):
            self._append(track)
        return self

    def removeItems(self, items: Sequence[FakeItem] | FakeItem) -> FakePlaylist:
        self._guard_smart()
        self._guard_deleted()
        self.calls.append("removeItems")
        for track in self._as_list(items):
            row_id = self._first_cached_row_id(track)
            position = self._live_index(row_id)
            if position is None:
                raise FakeNotFound(f"(404) not_found; playlist item {row_id} is already gone")
            del self._rows[position]
        return self

    def moveItem(self, item: FakeItem, after: FakeItem | None = None) -> FakePlaylist:
        self._guard_smart()
        self._guard_deleted()
        self.calls.append("moveItem")
        # plexapi resolves BOTH ids before it sends anything (playlist.py:310-317).
        row_id = self._first_cached_row_id(item)
        after_id = self._first_cached_row_id(after) if after is not None else None
        if after_id == row_id:
            raise FakeBadRequest(
                "moveItem after itself: PMS behaviour is undefined; the fake refuses it"
            )
        position = self._live_index(row_id)
        if position is None:
            raise FakeNotFound(f"(404) not_found; playlist item {row_id} is already gone")
        if after_id is not None and self._live_index(after_id) is None:
            raise FakeNotFound(f"(404) not_found; playlist item {after_id} is already gone")
        row = self._rows.pop(position)
        if after_id is None:
            self._rows.insert(0, row)
            return self
        anchor = self._live_index(after_id)
        assert anchor is not None  # checked above, and the pop cannot have removed it
        self._rows.insert(anchor + 1, row)
        return self

    # -- row-precise endpoints (reached via _server.query, never called directly) --
    def _row_index(self, row_id: int) -> int:
        position = self._live_index(row_id)
        if position is None:
            raise FakeNotFound(f"(404) not_found; playlist item {row_id} is already gone")
        return position

    def _apply_delete_row(self, row_id: int) -> None:
        """``DELETE {key}/items/{row_id}``: drop THAT row, whatever else shares
        its ratingKey.

        The smart guard stands in for PMS refusing to edit a smart playlist's
        rows — the stricter branch, since production never reaches here on one
        (a smart copy is reported failed long before the reconcile). Like every
        other mutator this leaves the client's item cache stale.
        """
        self._guard_smart()
        self._guard_deleted()
        del self._rows[self._row_index(row_id)]

    def _apply_move_row(self, row_id: int, after_row_id: int | None) -> None:
        """``PUT {key}/items/{row_id}/move[?after={after_row_id}]``: place THAT
        row, no ``after`` meaning the front.

        Both ids are resolved before anything moves, as ``moveItem`` resolves
        both of its arguments first; a row after ITSELF is refused for the same
        reason it is there — PMS behaviour is undefined and production must not
        lean on it.
        """
        self._guard_smart()
        self._guard_deleted()
        if after_row_id == row_id:
            raise FakeBadRequest(
                "move a row after itself: PMS behaviour is undefined; the fake refuses it"
            )
        position = self._row_index(row_id)
        if after_row_id is not None:
            self._row_index(after_row_id)
        row = self._rows.pop(position)
        if after_row_id is None:
            self._rows.insert(0, row)
            return
        anchor = self._live_index(after_row_id)
        assert anchor is not None  # checked above, and the pop cannot have removed it
        self._rows.insert(anchor + 1, row)

    def editTitle(self, title: str, locked: bool = True) -> FakePlaylist:
        self._guard_deleted()
        self.calls.append("editTitle")
        self._live_title = title  # the attribute stays stale until reload()
        return self

    def editSummary(self, summary: str, locked: bool = True) -> FakePlaylist:
        self._guard_deleted()
        self.calls.append("editSummary")
        self._live_summary = summary  # the attribute stays stale until reload()
        return self

    def uploadPoster(self, url: str | None = None, filepath: str | None = None) -> FakePlaylist:
        self._guard_deleted()
        self.calls.append("uploadPoster")
        self.poster_uploads.append(filepath)
        return self

    def delete(self) -> None:
        self.calls.append("delete")
        self._rows = []
        self.deleted = True


class FakeSection:
    TYPE = "artist"

    def __init__(
        self,
        tracks: list[FakeTrack],
        *,
        title: str = "Music",
        locations: list[str] | None = None,
    ) -> None:
        self._tracks = tracks
        self.title = title
        # The folder paths Plex holds for this library (``locations``,
        # ``library.py:457``). Defaults to ONE folder, never to none: PMS refuses
        # to leave a library with zero folders (``library.py:620-621``), so an
        # empty default would make the degenerate case the norm every test sees.
        self.locations = list(locations) if locations is not None else ["/data/music"]

    def searchTracks(self) -> list[FakeTrack]:
        return self._tracks


@dataclass
class _Library:
    _sections: list[FakeSection] = field(default_factory=list)

    def sections(self) -> list[FakeSection]:
        return self._sections


class FakeServer:
    def __init__(
        self,
        tracks: list[FakeTrack],
        *,
        section_title: str = "Music",
        sections: list[FakeSection] | None = None,
        duplicates: DuplicateAdds = "honour",
        _library: _Library | None = None,
        _keys: _KeyAllocator | None = None,
    ) -> None:
        # ``sections`` is for the multi-library case; the default is the one
        # artist section holding ``tracks``.
        self.library = _library or _Library(
            list(sections) if sections is not None else [FakeSection(tracks, title=section_title)]
        )
        self._tracks = tracks
        self._duplicates = duplicates
        self._keys = _keys or _KeyAllocator()
        self.created: list[FakePlaylist] = []
        # ratingKeys per createPlaylist call — same one-uri hazard as add_calls.
        self.create_calls: list[list[int]] = []
        self._playlists: list[FakePlaylist] = []
        self.users: dict[str, FakeServer] = {}
        self.machineIdentifier = "fake-machine"
        # Shared accounts plex.tv returns no token for (a removed share, or a
        # plex.tv error get_token swallowed).
        self.tokenless: set[str] = set()
        # plex.tv's list of the accounts this owner shares with, by id.
        self.friends: dict[str, FakeUser] = {}
        # The plex.tv requests reaching an account cost, in order: one
        # "user <uid>" lookup and one "token <uid>" request per account.
        self.plex_tv_calls: list[str] = []
        # How plexapi pages a read when the call names no container_size, and
        # whether the server reports totalSize (else only size). Set them on
        # the account whose reads the test is about, as with `hidden`.
        self.page_size = 100
        self.reports_total_size = True
        # This account's share filter: the ratingKeys it may NOT see. Empty for
        # the admin and for an unrestricted user. A test restricts a user with
        # ``server.switchUser(uid).hidden.update(...)``; every playlist this
        # server lists or creates views its rows through this same set.
        self.hidden: set[int] = set()
        # The metadata paths ``fetchItems`` was asked for, in order — one entry
        # per request, so a test can bound both the count and the URL.
        self.fetch_calls: list[str] = []

    def playlists(self) -> list[FakePlaylist]:
        # A listing is a FETCH: every object is built from the server's current
        # state, so titles/summaries are fresh and no item list is carried over.
        # It is not a reload() of anyone's object, so nothing lands in `calls`.
        alive = [pl for pl in self._playlists if not pl.deleted]
        for playlist in alive:
            playlist._refresh_from_server(full=False)  # a listing row is PARTIAL
            playlist.hidden = self.hidden  # read AS this account
        return alive

    def fetchItems(
        self, ekey: str | list[int], *, container_size: int | None = None
    ) -> list[FakeTrack]:
        """``PlexObject.fetchItems`` on ``/library/metadata/k1,k2,...``, as THIS
        account reads it: a hidden key is absent from the answer, and when no
        named key is left PMS answers 404, raised as NotFound (measured for
        all-hidden; an unknown key is assumed to behave the same). One request is
        recorded per page plexapi asks for. A list of ints becomes that one path
        exactly as plexapi builds it (``base.py:334-335``); anything else plexapi
        would send on as a raw key, which the fake refuses rather than guess at.
        No keyword but ``container_size`` is modelled, so production passing
        another one fails here first.
        """
        if isinstance(ekey, list) and all(isinstance(key, int) for key in ekey):
            ekey = f"/library/metadata/{','.join(str(key) for key in ekey)}"
        prefix = "/library/metadata/"
        if not isinstance(ekey, str) or not ekey.startswith(prefix):
            raise NotImplementedError(f"the fake models batched metadata reads only: {ekey!r}")
        library = {
            track.ratingKey: track
            for section in self.library.sections()
            for track in section.searchTracks()
        }
        wanted = [int(key) for key in ekey[len(prefix) :].split(",")]
        found = [library[key] for key in wanted if key in library and key not in self.hidden]
        if not found:
            self.fetch_calls.append(ekey)
            raise FakeNotFound(f"(404) not_found; {ekey}")
        # plexapi's loop: container_size or X_PLEX_CONTAINER_SIZE (base.py:338).
        # With totalSize (the FILTERED count, as measured) it reads page after
        # page until it has them all; with only `size`, the first page's own
        # length is the total and the loop ends there (base.py:353-377).
        page = container_size or self.page_size
        pages = -(-len(found) // page) if self.reports_total_size else 1
        self.fetch_calls.extend([ekey] * pages)
        return found[: pages * page]

    def fetchItem(self, ekey: int | str) -> FakeTrack:
        """``PlexObject.fetchItem``: the first of ``fetchItems`` (``base.py:399-406``).
        A hidden key's read is a 404, so NotFound comes from ``fetchItems``."""
        path = f"/library/metadata/{ekey}" if isinstance(ekey, int) else ekey
        return self.fetchItems(path)[0]

    def createPlaylist(
        self,
        title: str,
        section: object = None,
        items: list[FakeTrack] | tuple[FakeTrack, ...] | None = None,
        **kwargs: object,
    ) -> FakePlaylist:
        if kwargs:
            raise NotImplementedError(f"the fake models regular playlists only: {sorted(kwargs)}")
        if not items:
            raise FakeBadRequest("Must include items to add when creating new playlist.")
        self.create_calls.append([track.ratingKey for track in items])
        # One create uri carries the same hazard one addItems uri does, so a
        # deduping server keeps the first row per key here too. A track this
        # account may not see is dropped with a 200, as ``addItems`` drops it.
        shown = [track for track in items if track.ratingKey not in self.hidden]
        pl = FakePlaylist(
            title,
            _appended([], shown, self._duplicates),
            self._keys.take(),
            duplicates=self._duplicates,
        )
        pl.hidden = self.hidden
        self.created.append(pl)
        self._playlists.append(pl)
        return pl

    def myPlexAccount(self) -> FakeAccount:
        return FakeAccount(self)

    def server_for_token(self, token: str | None) -> FakeServer:
        """What a ``PlexServer`` built on this server with ``token`` reads as:
        the user's own server for a token ``get_token`` issued, else the
        ADMIN's — which is what PMS serves a request with no token from an
        address it lets in without auth."""
        if token is not None and token.startswith(_USER_TOKEN):
            return self.switchUser(token.removeprefix(_USER_TOKEN))
        return self

    def add_friend(
        self,
        uid: str,
        *,
        title: str | None = None,
        username: str | None = None,
        email: str | None = None,
    ) -> FakeUser:
        """Put an account on plex.tv's roster with the fields plexapi matches
        on. ``None`` keeps a plain default; pass ``""`` for a managed Home user,
        which has no username or email. Its server is not touched, so a test
        whose ``switchUser`` raises can still list the account."""
        user = FakeUser(
            self,
            uid,
            title=f"user {uid}" if title is None else title,
            username=f"user{uid}" if username is None else username,
            email=f"{uid}@example.com" if email is None else email,
        )
        self.friends[uid] = user
        return user

    def switchUser(self, uid: str) -> FakeServer:
        # Real plexapi returns a NEW PlexServer per call (server.py:269); the fake
        # keeps one per uid so a test can reach the playlists it created. The
        # library, the ratingKey space and how the server treats a duplicate add
        # are the SERVER's, so all three are shared. An account with a server
        # here is one the owner shares with, so it joins the roster.
        if uid not in self.friends:
            self.add_friend(uid)
        if uid not in self.users:
            self.users[uid] = FakeServer(
                self._tracks,
                duplicates=self._duplicates,
                _library=self.library,
                _keys=self._keys,
            )
        return self.users[uid]


# The token ``FakeUser.get_token`` issues; ``FakeServer.server_for_token`` reads
# the uid back out of it.
_USER_TOKEN = "user-token:"


class FakeUser:
    """``MyPlexUser`` as plex.tv lists it: the fields plexapi matches on, and
    ``get_token``. ``id`` is an int, as ``utils.cast(int, ...)`` makes it
    (``myplex.py:1241``) when the id is numeric."""

    def __init__(
        self, server: FakeServer, uid: str, *, title: str, username: str, email: str
    ) -> None:
        self._server = server
        self.id: int | str = int(uid) if uid.isdigit() else uid
        self.title = title
        self.username = username
        self.email = email

    def get_token(self, machineIdentifier: str) -> str | None:
        # plexapi swallows every failure here and returns None, as it does when
        # plex.tv lists no share of THIS server for the user (myplex.py:1254-1260).
        self._server.plex_tv_calls.append(f"token {self.id}")
        if machineIdentifier != self._server.machineIdentifier:
            return None
        if str(self.id) in self._server.tokenless:
            return None
        return f"{_USER_TOKEN}{self.id}"


class FakeAccount:
    """``MyPlexAccount``: ``users()`` and plexapi's own ``user()`` lookup."""

    def __init__(self, server: FakeServer) -> None:
        self._server = server

    def users(self) -> list[FakeUser]:
        self._server.plex_tv_calls.append("users")
        return list(self._server.friends.values())

    def user(self, username: str) -> FakeUser:
        """plexapi's rule (``myplex.py:675-691``): a TITLE match first, and an
        id match only for a user with a username AND an email."""
        wanted = str(username).lower()
        for user in self.users():
            if wanted == user.title.lower():
                return user
            if (
                user.username
                and user.email
                and user.id
                and wanted in (user.username.lower(), user.email.lower(), str(user.id))
            ):
                return user
        raise FakeNotFound(f"Unable to find user {username}")
