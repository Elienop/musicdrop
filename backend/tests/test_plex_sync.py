import json
import random
import zlib
from collections.abc import Sequence
from pathlib import Path

import pytest
from plexapi.exceptions import BadRequest, NotFound, Unauthorized
from requests import Response
from requests.exceptions import ConnectionError as ReqConnectionError
from requests.exceptions import HTTPError, ReadTimeout

from app.activity import store as activity_store
from app.activity.recorder import get_recorder
from app.config import settings
from app.models.plex import MISSING_TRACKS_CAP, PlexTargetState
from app.plex import sync
from app.plex.config import PlexConfig
from app.plex.errors import PlexConnectionError, PlexNotConfigured
from app.plex.mapping import PlexTrackSpec
from app.plex.sync import PlexArtwork
from tests.plex_fakes import (
    DuplicateAdds,
    FakeItem,
    FakePlaylist,
    FakeSection,
    FakeServer,
    FakeTrack,
)

CONFIG = PlexConfig(base_url="http://plex:32400", token="t")


def _patch(monkeypatch: pytest.MonkeyPatch, server: object) -> None:
    """Point every ``PlexServer`` the sync builds at ``server``: the admin's
    for the admin token, and a user's own for the token ``get_token`` issued it
    (``FakeServer.server_for_token``). A stand-in that is not a ``FakeServer``
    answers every token as itself."""

    def _connect(base_url: str, token: str) -> object:
        if isinstance(server, FakeServer):
            return server.server_for_token(token)
        return server

    monkeypatch.setattr(sync.client, "connect", _connect)


def _p(path: str) -> PlexTrackSpec:
    """A path-only spec (no metadata) — exercises the exact-path branch.

    ``item_id`` is a crc32, not ``hash()``: the builtin is salted per process
    (``PYTHONHASHSEED``), so an assertion on a reported miss would pass or fail
    by run.
    """
    return PlexTrackSpec(
        item_id=zlib.crc32(path.encode()) % 10_000,
        path=path,
        albumartist="",
        album="",
        title="",
        track=None,
        length_seconds=None,
    )


def _marked(playlist: FakePlaylist, playlist_id: str = "p1") -> FakePlaylist:
    """Seed the MusicDrop id marker the way the SERVER would hold it.

    ``editSummary`` only sends the PUT — the fetched ``summary`` attribute stays
    stale until ``reload()`` — so assigning ``playlist.summary`` would set a
    value the next reload wipes, and a test would pass (or fail) for the wrong
    reason. The seeding calls are then dropped from ``calls`` so a test can
    assert on what the SYNC did to this playlist and nothing else.
    """
    playlist.editSummary(f"MusicDrop-id:{playlist_id}").reload()
    playlist.calls.clear()
    return playlist


def test_creates_playlist_with_matched_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(CONFIG, "Mix", [_p("/m/a.flac"), _p("/m/b.flac")], playlist_id="p1")
    assert state.status == "ok"
    assert state.missing == 0
    assert state.rating_key == "500"
    assert server.created[0].live_keys() == [10, 20]
    assert server.created[0].live_summary() == "MusicDrop-id:p1"  # stamped for later identity


def test_partial_when_some_paths_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac"), _p("/m/gone.flac")], playlist_id="p1"
    )
    assert state.status == "partial"
    assert state.missing == 1


def test_the_recorded_state_says_which_rung_matched_each_track(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "ok" and "ok, but nothing matched by path any more" are the same status and
    # very different news — this app ran for its whole life on a fallback while
    # every sync reported "ok". The tally is what a UI can show instead, so it
    # has to survive the trip out of the matcher and into the recorded state.
    server = FakeServer(
        [
            FakeTrack(10, ["/m/a.flac"]),
            FakeTrack(20, ["/plex/renamed.flac"], grandparentTitle="Adele", title="Hello"),
        ]
    )
    _patch(monkeypatch, server)
    by_metadata = PlexTrackSpec(
        item_id=2,
        path="/m/b.flac",  # Plex holds this file under another name
        albumartist="Adele",
        album="19",
        title="Hello",
        track=None,
        length_seconds=None,
    )
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac"), by_metadata, _p("/m/gone.flac")], playlist_id="p1"
    )
    assert state.status == "partial"
    assert state.missing == 1
    assert state.matched_by.model_dump() == {"path": 1, "artist_title": 1, "album_length": 0}


def test_an_in_place_update_records_the_rung_tally_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A playlist is CREATED once and UPDATED on every sync afterwards, so a tally
    # that only rides out of the create path is a tally the user never sees. It
    # would also fail in the direction that hides the problem: an all-zero
    # `matched_by` on a healthy sync reads exactly like the misconfiguration this
    # count exists to expose. All three rungs at once, so a site that dropped one
    # shows up as a rung rather than as a smaller number.
    plex_arabic_wael = "وائل كفوري"  # what Plex's agent writes for beets' "Wael Kfoury"
    server = FakeServer(
        [
            FakeTrack(10, ["/m/a.flac"]),
            FakeTrack(20, ["/plex/renamed.flac"], grandparentTitle="Adele", title="Hello"),
            FakeTrack(
                30,
                ["/plex/habibi.flac"],
                grandparentTitle=plex_arabic_wael,
                parentTitle="Habibi",
                title="Habibi",
                duration=212_000,
            ),
        ]
    )
    existing = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])]))
    _patch(monkeypatch, server)
    by_metadata = PlexTrackSpec(
        item_id=2,
        path="/m/b.flac",  # Plex holds this file under another name
        albumartist="Adele",
        album="19",
        title="Hello",
        track=None,
        length_seconds=None,
    )
    by_album_and_length = PlexTrackSpec(
        item_id=3,
        path="/m/habibi.flac",
        albumartist="Wael Kfoury",  # Plex rewrote it into Arabic: only the album key bridges it
        album="Habibi",
        title="Habibi",
        track=None,
        length_seconds=212.0,
    )
    state = sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/a.flac"), by_metadata, by_album_and_length, _p("/m/gone.flac")],
        playlist_id="p1",
    )
    # The marked copy was updated IN PLACE — no second create, so this really is
    # the update path and not the create path wearing a different key.
    assert len(server.created) == 1
    assert state.rating_key == str(existing.ratingKey)
    assert existing.live_keys() == [10, 20, 30]
    assert state.status == "partial"
    assert state.missing == 1
    assert state.matched_by.model_dump() == {"path": 1, "artist_title": 1, "album_length": 1}


def test_stamp_failure_does_not_orphan_the_playlist(monkeypatch: pytest.MonkeyPatch) -> None:
    # editSummary is a SEPARATE Plex PUT after createPlaylist; a transient failure
    # there must NOT fail the whole reconcile. What this test checks is that one
    # sync: the playlist is created exactly once and its real ratingKey comes
    # back. Failing here (status "failed", rating_key None) would orphan the
    # just-created playlist and duplicate it on every subsequent sync — the very
    # thing the identity marker is meant to prevent. That the NEXT sync really
    # does re-find this unmarked copy by its recorded key is a round trip through
    # the router, pinned by
    # test_playlists_api.py::test_a_copy_whose_marker_never_landed_is_re_found_by_its_recorded_key.
    def _boom(self: FakePlaylist, summary: str, locked: bool = True) -> FakePlaylist:
        raise RuntimeError("transient stamp failure")

    monkeypatch.setattr(FakePlaylist, "editSummary", _boom)
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG, "Mix", [_p("/m/a.flac")], [], playlist_id="p1", priors={}
    )
    assert states["admin"].status == "ok"
    assert states["admin"].rating_key == "500"
    assert len(server.created) == 1  # created exactly once — not orphaned and re-made


def test_reconciles_existing_playlist_in_place_by_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    existing = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])]))
    _patch(monkeypatch, server)
    state = sync.sync_playlist(CONFIG, "Mix", [_p("/m/b.flac")], playlist_id="p1")
    # The marked playlist is UPDATED IN PLACE: same ratingKey, no delete, no second create.
    assert existing.deleted is False
    assert len(server.created) == 1
    assert state.rating_key == str(existing.ratingKey)
    assert existing.live_keys() == [20]
    assert existing.reload().summary == "MusicDrop-id:p1"  # edits are stale until reload()


def test_successful_reconcile_keeps_the_prior_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # The recorded key IS the playlist; a successful in-place sync returns it unchanged.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = _marked(FakePlaylist("Mix", [], 999))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="999")
    )
    assert state.status == "ok"
    assert state.rating_key == "999"
    assert server.created == []


def test_empty_resolve_never_deletes_the_existing_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    # REGRESSION: a transient resolve miss used to DELETE the Plex playlist and erase the key.
    server = FakeServer([])  # nothing resolves
    existing = _marked(FakePlaylist("Mix", [FakeTrack(10, ["/m/a.flac"])], 999))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        playlist_id="p1",
        prior=PlexTargetState(rating_key="999", artwork_hash="h1"),
    )
    assert state.status == "empty"
    assert state.rating_key == "999"  # preserved, so a later delete/retry can still find it
    assert state.artwork_hash == "h1"  # preserved too, else the next sync re-uploads the poster
    assert state.missing == 1
    assert existing.deleted is False
    assert existing.live_keys() == [10]  # untouched
    assert existing.calls == []  # NO mutation at all


def test_adds_before_removes_so_playlist_never_empties(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    existing = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/b.flac")], playlist_id="p1")
    assert existing.live_keys() == [20]
    assert existing.calls.index("addItems") < existing.calls.index("removeItems")


def test_reorders_in_place_with_moves(monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"]), FakeTrack(3, ["/m/c"])
    server = FakeServer([a, b, c])
    existing = _marked(server.createPlaylist("Mix", items=[a, b, c]))
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/c"), _p("/m/a"), _p("/m/b")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert existing.live_keys() == [3, 1, 2]
    assert "addItems" not in existing.calls
    assert "removeItems" not in existing.calls
    assert existing.deleted is False


def test_added_track_can_be_moved_to_front(monkeypatch: pytest.MonkeyPatch) -> None:
    # A freshly added row is invisible to moveItem until reload() — pins the reload.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(server.createPlaylist("Mix", items=[a]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/b"), _p("/m/a")], playlist_id="p1")
    assert existing.live_keys() == [2, 1]


def test_no_op_when_plex_already_matches(monkeypatch: pytest.MonkeyPatch) -> None:
    # A settled playlist costs NOTHING — not even the reload a diff would need.
    # Filtering `calls` down to the three mutators would let the whole diff path
    # run (it issues none of them for an already-equal unique playlist) and still
    # pass, so the early return would be unpinned.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(server.createPlaylist("Mix", items=[a, b]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/a"), _p("/m/b")], playlist_id="p1")
    assert existing.calls == []


def test_unchanged_duplicate_playlist_is_not_churned(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the equality short-circuit a duplicate-holding playlist is torn down
    # and rebuilt on EVERY sync (add + a reload/remove pair per existing row), so
    # the no-op case has to be pinned on the duplicate path too.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(server.createPlaylist("Mix", items=[a, a, b]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/a"), _p("/m/a"), _p("/m/b")], playlist_id="p1")
    assert existing.calls == []
    assert existing.live_keys() == [1, 1, 2]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_a_track_added_twice_reconciles_through_the_duplicate_path(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # A user re-adds a track already in the playlist: current is UNIQUE, desired
    # holds a duplicate. Only the desired-side duplicate check routes this away
    # from the diff path, which cannot see the difference between a track that
    # needs a second row and one already there — it would add nothing and then
    # fail the multiset check.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b], duplicates=mode)
    existing = _marked(server.createPlaylist("Mix", items=[a, b]))
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a"), _p("/m/a"), _p("/m/b")], playlist_id="p1"
    )
    # The repeat is asked for ALONE, so the answer is about that one occurrence.
    assert existing.add_calls == [[1]]
    if mode == "honour":
        assert state.status == "ok"
        assert existing.live_keys() == [1, 1, 2]
        return
    assert state.status == "partial"
    assert existing.live_keys() == [1, 2]  # the distinct playlist, intact
    assert [(m.item_id, m.reason) for m in state.missing_tracks] == [
        (_p("/m/a").item_id, "duplicate_collapsed")
    ]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_duplicate_tracks_reconcile_to_the_desired_multiset_and_order(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b], duplicates=mode)
    existing = _marked(server.createPlaylist("Mix", items=[a, a, b]))  # 1,1,2
    _patch(monkeypatch, server)
    # Desired: 2, 1, 2  (drops one 'a', adds a second 'b', reorders)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/b"), _p("/m/a"), _p("/m/b")], playlist_id="p1"
    )
    assert existing.deleted is False
    assert state.rating_key == str(existing.ratingKey)
    if mode == "honour":
        assert state.status == "ok"
        assert existing.live_keys() == [2, 1, 2]
        return
    # The surplus 'a' still goes and the order is still rebuilt — everything
    # this server CAN do it does, and the one thing it won't is reported.
    assert state.status == "partial"
    assert existing.live_keys() == [2, 1]
    assert [(m.item_id, m.reason) for m in state.missing_tracks] == [
        (_p("/m/b").item_id, "duplicate_collapsed")
    ]


# The owner's "Pop Essentials": 246 rows, two library items each listed twice
# among the uniques, the repeats far apart. Scaled down to the same SHAPE —
# what matters is that the copy on Plex was created from the DISTINCT tracks
# (that is what the first sync does) and that every sync since has had to hold
# two tracks twice.
_OWNERS_SHAPE = [1, 2, 3, 4, 2, 5, 6, 7, 4, 8]
_OWNERS_DISTINCT = [1, 2, 3, 4, 5, 6, 7, 8]


def _shape_server(mode: DuplicateAdds) -> tuple[FakeServer, FakePlaylist]:
    """A server in ``mode`` holding the owner's playlist as his really is: the
    distinct tracks, in first-occurrence order, stamped with our marker."""
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in _OWNERS_DISTINCT}
    server = FakeServer(list(tracks.values()), duplicates=mode)
    existing = _marked(
        server.createPlaylist("Pop", items=[tracks[key] for key in _OWNERS_DISTINCT])
    )
    return server, existing


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_the_owners_duplicate_playlist_syncs_instead_of_failing_flat(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    """REGRESSION (the live incident): every sync of a playlist listing one track
    twice died with "Plex did not apply the playlist changes." — on both targets,
    every time, since v0.35.0.

    The old duplicate strategy re-appended EVERY desired key after the current
    rows and then demanded to see old + desired; a server that will not hold a
    track twice answers that add with 200 and changes nothing, so the check
    failed and the whole playlist — 244 tracks of it already correct — was
    reported failed. Neither answer may fail the sync now: with duplicates
    honoured the copy is the full list, and with them collapsed the copy is the
    distinct list and the sync SAYS which occurrences Plex would not hold.
    """
    server, existing = _shape_server(mode)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Pop", [_p(f"/m/{key}") for key in _OWNERS_SHAPE], playlist_id="p1"
    )
    assert state.rating_key == str(existing.ratingKey)  # updated in place, as ever
    if mode == "honour":
        assert state.status == "ok"
        assert state.missing == 0
        assert existing.live_keys() == _OWNERS_SHAPE
        return
    assert state.status == "partial"  # NOT "failed", and NOT a silent "ok"
    assert existing.live_keys() == _OWNERS_DISTINCT
    assert state.missing == 2
    assert [(miss.item_id, miss.reason) for miss in state.missing_tracks] == [
        (_p("/m/2").item_id, "duplicate_collapsed"),
        (_p("/m/4").item_id, "duplicate_collapsed"),
    ]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_the_owners_shape_on_a_fresh_create_lands_the_same_way(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # The create path routes its repeats through the same reconcile, so a brand
    # new copy has to answer the duplicate question exactly as an existing one
    # does — including reporting the collapse. A create that silently dropped
    # the repeats would report "ok" over a playlist that is two rows short from
    # its first minute.
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in _OWNERS_DISTINCT}
    server = FakeServer(list(tracks.values()), duplicates=mode)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Pop", [_p(f"/m/{key}") for key in _OWNERS_SHAPE], playlist_id="p1"
    )
    created = server.created[0]
    assert server.create_calls == [_OWNERS_DISTINCT]  # one uri, each key once
    assert state.rating_key == str(created.ratingKey)
    if mode == "honour":
        assert state.status == "ok"
        assert created.live_keys() == _OWNERS_SHAPE
        return
    assert state.status == "partial"
    assert created.live_keys() == _OWNERS_DISTINCT
    assert [(miss.item_id, miss.reason) for miss in state.missing_tracks] == [
        (_p("/m/2").item_id, "duplicate_collapsed"),
        (_p("/m/4").item_id, "duplicate_collapsed"),
    ]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_a_copy_left_holding_junk_by_a_failed_attempt_reconciles_down(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # What the owner's server may actually be holding after months of failed
    # syncs: rows nobody wants (9), a track on more rows than the playlist asks
    # for, a track missing entirely (4), and the order wrong. An arbitrary
    # multiset has to reconcile down in ONE pass — an add, precise removals, a
    # repeat asked for, and the order rebuilt.
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in (1, 3, 4, 9)}
    server = FakeServer(list(tracks.values()), duplicates=mode)
    junk = [tracks[key] for key in (1, 9, 3, 1)]
    existing = _marked(FakePlaylist("Mix", junk, 700, duplicates=mode))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/3"), _p("/m/1"), _p("/m/4"), _p("/m/1"), _p("/m/1")],
        playlist_id="p1",
    )
    assert state.rating_key == "700"
    assert 9 not in existing.live_keys()  # the junk row is gone either way
    if mode == "honour":
        assert state.status == "ok"
        assert existing.live_keys() == [3, 1, 4, 1, 1]
        return
    # The third '1' is the only thing this server would not do; everything else
    # still happened.
    assert state.status == "partial"
    assert existing.live_keys() == [3, 1, 4, 1]
    assert [(m.item_id, m.reason) for m in state.missing_tracks] == [
        (_p("/m/1").item_id, "duplicate_collapsed")
    ]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_reordering_a_duplicate_playlist_costs_moves_only(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # Same rows, different order. Nothing is added and nothing is removed, so
    # neither server has a duplicate question to answer and both land the same
    # list — a reorder must never go near the add path just because a key
    # repeats.
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in (1, 2, 3)}
    server = FakeServer(list(tracks.values()), duplicates=mode)
    existing = _marked(FakePlaylist("Mix", [tracks[k] for k in (1, 2, 1, 3)], 700, duplicates=mode))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/3"), _p("/m/1"), _p("/m/1"), _p("/m/2")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert state.missing == 0
    assert existing.live_keys() == [3, 1, 1, 2]
    assert existing.add_calls == []
    # Two rows are genuinely out of place and two move — the same minimum the
    # unique path pays, now counted over rows instead of keys.
    assert len(existing.queries) == 2
    assert all(query.startswith("PUT") for query in existing.queries)  # moves, nothing else


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_moving_one_row_past_a_run_of_its_twins_costs_one_move(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # Which row of a repeated track fills which position is free — they are
    # interchangeable — but it decides how much has to MOVE. Filling the
    # positions from the rows in the order Plex already holds them leaves three
    # identical rows exactly where they are and moves the odd one out; pairing
    # them the other way round reverses that run and costs a move per row. The
    # unique path pays this same minimum, and a playlist with duplicates must
    # not pay more just for having them.
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in (1, 2)}
    server = FakeServer(list(tracks.values()), duplicates=mode)
    rows = [tracks[1], tracks[1], tracks[1], tracks[2]]
    existing = _marked(FakePlaylist("Mix", rows, 700, duplicates=mode))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/2"), _p("/m/1"), _p("/m/1"), _p("/m/1")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert existing.live_keys() == [2, 1, 1, 1]
    assert existing.queries == ["PUT /playlists/700/items/4/move"]  # one row, to the front


def test_the_unique_key_path_still_reconciles_through_plexapi_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # INVARIANT: the unique-key path is the one proven against the owner's live
    # server, and the duplicate work must not have moved it a millimetre. It
    # still costs one addItems, one removeItems, one reload and one moveItem, in
    # that order, and issues no row-precise request at all — those exist for the
    # rows plexapi cannot name, and a unique playlist has none.
    tracks = [FakeTrack(key, [f"/m/{key}"]) for key in (1, 2, 3, 4)]
    server = FakeServer(tracks)
    existing = _marked(server.createPlaylist("Mix", items=tracks[:3]))  # 1,2,3
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/3"), _p("/m/4"), _p("/m/1")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert existing.live_keys() == [3, 4, 1]
    assert existing.calls == ["addItems", "removeItems", "reload", "moveItem"]
    assert existing.queries == []


def test_a_collapsed_duplicate_is_re_reported_and_re_asked_every_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The second sync of the owner's playlist, and every one after it. It must
    # not settle into reporting "ok" over a copy that is two rows short, and it
    # must not give up asking either — a PMS that starts honouring duplicates
    # fixes itself on the next sync. The cost of asking is ONE add: the first
    # refusal answers for every remaining repeat.
    server, existing = _shape_server("dedupe")
    _patch(monkeypatch, server)
    specs = [_p(f"/m/{key}") for key in _OWNERS_SHAPE]
    first = sync.sync_playlist(CONFIG, "Pop", specs, playlist_id="p1")
    existing.calls.clear()
    existing.queries.clear()
    existing.add_calls.clear()
    second = sync.sync_playlist(CONFIG, "Pop", specs, playlist_id="p1", prior=first)
    assert second.status == "partial"
    assert [(m.item_id, m.reason) for m in second.missing_tracks] == [
        (m.item_id, m.reason) for m in first.missing_tracks
    ]
    assert existing.live_keys() == _OWNERS_DISTINCT  # not churned
    assert existing.add_calls == [[2]]  # asked once, for the first repeat only
    assert existing.calls == ["addItems", "reload"]
    assert existing.queries == []  # nothing to remove, nothing to move


def test_every_fan_out_target_reports_its_own_collapsed_duplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The incident hit admin AND the shared user, because each account holds its
    # own copy and each one is reconciled on its own. Both have to come back
    # partial with the same two rows named — a report that only rode out of the
    # admin arm would leave the user's copy silently short.
    tracks = {key: FakeTrack(key, [f"/m/{key}"]) for key in _OWNERS_DISTINCT}
    server = FakeServer(list(tracks.values()), duplicates="dedupe")
    server.add_friend("7")
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Pop",
        [_p(f"/m/{key}") for key in _OWNERS_SHAPE],
        ["7"],
        playlist_id="p1",
        priors={},
    )
    assert {target: state.status for target, state in states.items()} == {
        "admin": "partial",
        "7": "partial",
    }
    for state in states.values():
        assert state.missing == 2
        assert [miss.reason for miss in state.missing_tracks] == [
            "duplicate_collapsed",
            "duplicate_collapsed",
        ]
    assert server.created[0].live_keys() == _OWNERS_DISTINCT
    assert server.users["7"].created[0].live_keys() == _OWNERS_DISTINCT


def test_smart_playlist_is_reported_failed_not_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = _marked(FakePlaylist("Mix", [], 999, smart=True))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="999")
    )
    assert state.status == "failed"
    assert state.rating_key == "999"
    assert state.error == (
        "This Plex playlist is a smart playlist; MusicDrop can't update it in place."
    )
    assert existing.deleted is False
    assert server.created == []
    # The resolution SUCCEEDED — Plex just won't let us apply it — and the
    # recorded state says so. Zeroing the tally here would report "nothing
    # matched", which is a different diagnosis pointing at the library rather
    # than at the playlist being smart.
    assert state.matched_by.model_dump() == {"path": 1, "artist_title": 0, "album_length": 0}


def test_a_smart_playlist_found_in_a_listing_still_names_the_smart_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``smart`` read is the PLAIN one, on the object a listing hands back.

    Identity lookup only ever sees listing rows, and a ``/playlists`` row need
    not carry ``smart`` — plexapi casts the missing attrib to None, so reading it
    out of ``__dict__`` calls a smart playlist normal: ``addItems`` then raises
    ``BadRequest`` and this precise message degrades to the generic sync failure.
    The plain read costs one GET on one playlist per sync and is what keeps the
    message (and the untouched playlist) right.
    """
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = _marked(FakePlaylist("Mix", [], 999, smart=True))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    assert vars(server.playlists()[0])["smart"] is None  # the trap's precondition

    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        [],
        playlist_id="p1",
        priors={"admin": PlexTargetState(rating_key="999")},
    )
    assert states["admin"].status == "failed"
    assert states["admin"].error == (
        "This Plex playlist is a smart playlist; MusicDrop can't update it in place."
    )
    assert states["admin"].rating_key == "999"
    assert existing.reads == ["smart"]  # the plain read, paid exactly once
    assert existing.calls == []  # and not one mutator was attempted


def test_rename_propagates_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = _marked(server.createPlaylist("Old Name", items=[FakeTrack(10, ["/m/a.flac"])]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "New Name", [_p("/m/a.flac")], playlist_id="p1")
    # editTitle only PUTs; the attribute is stale until reload().
    assert existing.reload().title == "New Name"
    assert len(server.created) == 1


def test_missing_marker_is_restamped_in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])])  # summary ""
    _patch(monkeypatch, server)
    sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        playlist_id="p1",
        prior=PlexTargetState(rating_key=str(existing.ratingKey)),
    )
    assert existing.reload().summary == "MusicDrop-id:p1"


def test_poster_uploaded_on_create_and_only_when_hash_changes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    art = tmp_path / "cover.jpg"
    art.write_bytes(b"x")
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    s1 = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", artwork=PlexArtwork(file=art, hash="h1")
    )
    pl = server.created[0]
    assert pl.poster_uploads == [str(art)]
    assert s1.artwork_hash == "h1"
    # Same hash -> no re-upload (in-place keeps the Plex poster).
    s2 = sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        playlist_id="p1",
        prior=s1,
        artwork=PlexArtwork(file=art, hash="h1"),
    )
    assert pl.poster_uploads == [str(art)]
    assert s2.artwork_hash == "h1"
    # Changed hash -> re-upload.
    s3 = sync.sync_playlist(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        playlist_id="p1",
        prior=s2,
        artwork=PlexArtwork(file=art, hash="h2"),
    )
    assert pl.poster_uploads == [str(art), str(art)]
    assert s3.artwork_hash == "h2"


def test_missing_tracks_are_reported_and_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/keep.flac"])])
    _patch(monkeypatch, server)
    specs = [_p("/m/keep.flac")] + [
        PlexTrackSpec(
            item_id=i,
            path=f"/m/gone{i}.flac",
            albumartist="A",
            album="B",
            title=f"t{i}",
            track=None,
            length_seconds=None,
        )
        for i in range(MISSING_TRACKS_CAP + 5)
    ]
    state = sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert state.status == "partial"
    assert state.missing == MISSING_TRACKS_CAP + 5  # true total
    assert len(state.missing_tracks) == MISSING_TRACKS_CAP
    assert state.missing_tracks[0].item_id == 0
    assert state.missing_tracks[0].reason == "not_found"


def test_failed_target_carries_prior_key_and_artwork_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])

    class _Boom(FakeServer):
        def playlists(self) -> list[FakePlaylist]:
            raise RuntimeError("plex down")

    server.users["u1"] = _Boom([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        ["u1"],
        playlist_id="p1",
        priors={"u1": PlexTargetState(rating_key="42", artwork_hash="h9")},
    )
    assert states["u1"].status == "failed"
    assert states["u1"].rating_key == "42"
    assert states["u1"].artwork_hash == "h9"
    # The other half of the rule every applying site follows: a target that
    # never got as far as applying the resolution reports NO matches, even
    # though the resolution itself succeeded (the admin copy matched a track by
    # path). A tally here would describe a Plex copy that was never written.
    assert states["u1"].matched_by.model_dump() == {"path": 0, "artist_title": 0, "album_length": 0}
    assert states["admin"].matched_by.model_dump() == {
        "path": 1,
        "artist_title": 0,
        "album_length": 0,
    }


def test_leaves_same_titled_stranger_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # A same-titled Plex playlist that is NOT ours (no marker, unknown ratingKey)
    # must survive — reconcile creates a fresh copy instead of stomping it.
    server = FakeServer([FakeTrack(20, ["/m/b.flac"])])
    stranger = FakePlaylist("Mix", [FakeTrack(99, ["/m/old.flac"])], 42)
    server._playlists.append(stranger)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(CONFIG, "Mix", [_p("/m/b.flac")], playlist_id="p1")
    assert stranger.deleted is False  # the unrelated same-titled playlist is untouched
    assert len(server.created) == 1
    assert state.rating_key == "500"


def test_empty_when_no_tracks(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nothing resolved AND no Plex copy exists: there is nothing to preserve, and
    # Plex refuses an empty create — so no key is recorded.
    server = FakeServer([])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(CONFIG, "Mix", [_p("/m/gone.flac")], playlist_id="p1")
    assert state.status == "empty"
    assert state.rating_key is None
    assert server.created == []


def test_not_configured() -> None:
    config, specs = PlexConfig(), [_p("/m/a.flac")]
    with pytest.raises(PlexNotConfigured):
        sync.sync_playlist(config, "Mix", specs, playlist_id="p1")


def test_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from requests.exceptions import ConnectionError as ReqConnErr

    def boom(base_url: str, token: str) -> object:
        raise ReqConnErr("no route")

    monkeypatch.setattr(sync.client, "connect", boom)
    specs = [_p("/m/a.flac")]
    with pytest.raises(PlexConnectionError):
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")


def test_unexpected_error_translated(monkeypatch: pytest.MonkeyPatch) -> None:
    # Any non-plexapi/non-requests failure is still surfaced as PlexConnectionError.
    def boom(base_url: str, token: str) -> object:
        raise RuntimeError("kaboom")

    monkeypatch.setattr(sync.client, "connect", boom)
    specs = [_p("/m/a.flac")]
    with pytest.raises(PlexConnectionError):
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")


def test_fan_out_to_admin_and_users(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    server.add_friend("7")
    server.add_friend("8")
    _patch(monkeypatch, server)

    states = sync.sync_playlist_to_targets(
        CONFIG, "Mix", [_p("/m/a.flac")], ["7", "8"], playlist_id="p1", priors={}
    )
    assert set(states) == {"admin", "7", "8"}
    assert states["admin"].status == "ok"
    assert states["7"].status == "ok"
    # each user server actually got a playlist created, stamped with our marker
    assert len(server.users["7"].created) == 1
    assert server.users["7"].created[0].live_summary() == "MusicDrop-id:p1"


# Production never calls ``switchUser``: it connects as the user with the token
# plex.tv issued (``client.connect_as_user``). In the fake that connection lands
# in ``server_for_token``, which hands back ``switchUser(uid)``, so overriding
# ``switchUser`` here makes CONNECTING AS THAT USER fail, after the token step.


class _NoAccessServer(FakeServer):
    """Connecting as the one uid we have no access to fails."""

    def switchUser(self, uid: str) -> FakeServer:
        if uid == "bad":
            raise RuntimeError("no access")
        return super().switchUser(uid)


class _SwitchFailsServer(FakeServer):
    """Every connection as a user hits a transient network failure."""

    def switchUser(self, uid: str) -> FakeServer:
        raise ReqConnectionError("transient network blip")


class _FlakySwitchServer(FakeServer):
    """Connecting as a user fails while ``broken``, then lands on ``stand_in``."""

    broken: bool = True
    stand_in: FakeServer | None = None

    def switchUser(self, uid: str) -> FakeServer:
        if self.broken:
            raise ReqConnectionError("transient network blip")
        if self.stand_in is None:
            return super().switchUser(uid)
        return self.stand_in


def test_fan_out_isolates_a_failing_user(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _NoAccessServer([FakeTrack(10, ["/m/a.flac"])])
    server.add_friend("bad")
    server.add_friend("ok")
    _patch(monkeypatch, server)

    states = sync.sync_playlist_to_targets(
        CONFIG, "Mix", [_p("/m/a.flac")], ["bad", "ok"], playlist_id="p1", priors={}
    )
    assert states["admin"].status == "ok"
    assert states["bad"].status == "failed"
    assert states["bad"].error
    assert states["ok"].status == "ok"


def test_our_own_plex_error_reaches_the_caller_but_a_raw_failure_stays_generic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``PlexConnectionError`` raised inside one target's reconcile is its message.

    Every target's reconcile exits through the same per-account catch, so a
    blanket "Couldn't sync to this Plex account." there tells the user the
    account was unreachable when the connection was fine and Plex simply refused
    the change — and the precise message this module raises would never reach a
    caller at all. Ours are written for the user and ride through; a raw
    plexapi/requests failure does not (its text is not ours to show).
    """

    def _swallow(self: FakePlaylist, items: object) -> FakePlaylist:
        self.calls.append("addItems")
        return self  # the PUT "succeeded" and changed nothing

    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = _NoAccessServer([a, b])  # connecting as "bad" raises a RuntimeError
    existing = _marked(server.createPlaylist("Mix", items=[a]))
    monkeypatch.setattr(FakePlaylist, "addItems", _swallow)
    _patch(monkeypatch, server)

    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a"), _p("/m/b")],
        ["bad"],
        playlist_id="p1",
        priors={"admin": PlexTargetState(rating_key=str(existing.ratingKey))},
    )
    assert states["admin"].status == "failed"
    assert states["admin"].error == "Plex did not apply the playlist changes."
    assert states["admin"].rating_key == str(existing.ratingKey)  # still ours to retry
    # Control arm: a plain RuntimeError out of connecting as the user keeps the
    # generic text.
    assert states["bad"].status == "failed"
    assert states["bad"].error == "Couldn't sync to this Plex account."


def test_failed_reconcile_carries_forward_prior_rating_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A transient reconcile failure must NOT erase a target's recorded ratingKey.
    # The caller replaces the WHOLE state map with what we return, so dropping the
    # key here would orphan the still-existing Plex copy: a later delete/de-target
    # short-circuits on a None key and never removes it. Carry the prior key
    # forward so a retry (or delete) can still find the copy by identity.
    server = _SwitchFailsServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)

    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        ["7"],
        playlist_id="p1",
        priors={"admin": PlexTargetState(), "7": PlexTargetState(rating_key="600")},
    )
    assert states["7"].status == "failed"
    assert states["7"].rating_key == "600"  # preserved, NOT erased to None


def test_delete_with_none_rating_key_falls_back_to_id_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A record whose ratingKey was lost (e.g. erased by a prior transient-failure
    # bug) but whose Plex copy still exists under our id marker must STILL be
    # deleted — not short-circuited to "absent" and orphaned on Plex forever.
    orphan = _marked(FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 777))
    server = FakeServer([])
    server._playlists.append(orphan)
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": None}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert orphan.deleted is True


def test_carried_forward_key_lets_a_later_delete_remove_the_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # End-to-end of the fix: a target fails to sync (its prior key is preserved),
    # then is unticked/deleted — the delete finds the copy by the carried-forward
    # ratingKey instead of short-circuiting to "absent" and orphaning it.
    user7 = FakeServer([FakeTrack(2, ["/m/b.flac"])])
    user7_pl = FakePlaylist("Mix", [FakeTrack(2, ["/m/b.flac"])], 600)
    user7._playlists.append(user7_pl)

    server = _FlakySwitchServer([FakeTrack(10, ["/m/a.flac"])])
    server.stand_in = user7
    server.add_friend("7")
    _patch(monkeypatch, server)

    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        ["7"],
        playlist_id="p1",
        priors={"7": PlexTargetState(rating_key="600")},
    )
    assert states["7"].rating_key == "600"  # key survived the failure

    # Now the user is unticked; connecting works again and delete uses the key.
    server.broken = False
    results = sync.delete_playlist_on_targets(
        CONFIG, {"7": states["7"].rating_key}, playlist_id="p1"
    )
    assert results == {"7": "deleted"}
    assert user7_pl.deleted is True


def test_fan_out_not_configured() -> None:
    config, specs = PlexConfig(), [_p("/m/a.flac")]
    with pytest.raises(PlexNotConfigured):
        sync.sync_playlist_to_targets(config, "Mix", specs, ["7"], playlist_id="p1", priors={})


def test_sync_metadata_fallback_populates(monkeypatch: pytest.MonkeyPatch) -> None:
    # Plex has the song at a different filename; only metadata bridges it.
    track = FakeTrack(
        42,
        ["/plex/Adele_19_01_Daydreamer.flac"],
        grandparentTitle="Adele",
        parentTitle="19",
        title="Daydreamer",
        index=1,
    )
    server = FakeServer([track])
    _patch(monkeypatch, server)
    spec = PlexTrackSpec(
        item_id=7,
        path="/beets/Adele/19/01 Daydreamer.flac",
        albumartist="Adele",
        album="19",
        title="Daydreamer",
        track=1,
        length_seconds=None,
    )
    state = sync.sync_playlist(CONFIG, "Mix", [spec], playlist_id="p1")
    assert state.status == "ok"
    assert state.missing == 0
    assert server.created[0].live_keys() == [42]


def test_delete_on_targets_admin_and_user(monkeypatch: pytest.MonkeyPatch) -> None:
    # Deletion targets the RECORDED ratingKey, not the title, so it can never
    # stomp a same-titled playlist belonging to a different MusicDrop playlist.
    admin_pl = FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500)
    server = FakeServer([])
    server._playlists.append(admin_pl)

    user7 = FakeServer([])
    user7_pl = FakePlaylist("Mix", [FakeTrack(2, ["/m/b.flac"])], 600)
    user7._playlists.append(user7_pl)
    server.users["7"] = user7
    server.add_friend("7")
    _patch(monkeypatch, server)

    results = sync.delete_playlist_on_targets(
        CONFIG, {"admin": "500", "7": "600"}, playlist_id="p1"
    )
    assert results == {"admin": "deleted", "7": "deleted"}
    assert admin_pl.deleted is True
    assert user7_pl.deleted is True


def test_delete_on_targets_wrong_rating_key_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    # A same-titled playlist with a DIFFERENT ratingKey is left untouched.
    other = FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 999)
    server = FakeServer([])
    server._playlists.append(other)
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "absent"}
    assert other.deleted is False  # the unrelated same-titled playlist survives


def test_delete_falls_back_to_id_marker_when_rating_key_is_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # After a Plex DB rebuild the recorded ratingKey changes, so lookup by the
    # RECORDED ratingKey ("500") misses. The playlist still carries our id marker,
    # so we re-find and delete it by marker instead of orphaning the copy.
    stale = _marked(FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 999))
    server = FakeServer([])
    server._playlists.append(stale)
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert stale.deleted is True


def test_delete_on_targets_none_rating_key_is_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    # A target that never got a playlist (rating_key None) is simply "absent" —
    # no lookup, nothing to remove.
    server = FakeServer([])
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": None}, playlist_id="p1")
    assert results == {"admin": "absent"}


def test_delete_on_targets_isolates_a_failing_account(monkeypatch: pytest.MonkeyPatch) -> None:
    admin_pl = FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500)
    server = _NoAccessServer([])
    server._playlists.append(admin_pl)
    _patch(monkeypatch, server)

    results = sync.delete_playlist_on_targets(
        CONFIG, {"admin": "500", "bad": "700"}, playlist_id="p1"
    )
    assert results["admin"] == "deleted"  # the failing user never aborts the others
    assert results["bad"] == "failed"
    assert admin_pl.deleted is True


def test_delete_on_targets_not_configured() -> None:
    config = PlexConfig()
    with pytest.raises(PlexNotConfigured):
        sync.delete_playlist_on_targets(config, {"admin": "500"}, playlist_id="p1")


def test_delete_prefers_our_marked_copy_over_a_stale_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # The recorded key now resolves to a playlist belonging to a DIFFERENT
    # MusicDrop playlist (a Plex DB rebuild reassigned ratingKeys). Deleting what
    # the key points at would destroy a stranger's playlist AND leave ours behind.
    stranger = _marked(FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500), "OTHER")
    ours = _marked(FakePlaylist("Mix", [FakeTrack(2, ["/m/b.flac"])], 777), "p1")
    server = FakeServer([])
    server._playlists.extend([stranger, ours])
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert ours.deleted is True
    assert stranger.deleted is False
    assert stranger.calls == []


def test_delete_leaves_a_foreign_marked_playlist_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    # Same stale key, but we have no copy left to delete: report "absent" rather
    # than remove somebody else's playlist.
    stranger = _marked(FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500), "OTHER")
    server = FakeServer([])
    server._playlists.append(stranger)
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "absent"}
    assert stranger.deleted is False
    assert stranger.calls == []


def test_delete_prefers_our_marker_over_an_unmarked_playlist_at_the_recorded_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Our copy kept its marker but was given a NEW ratingKey (a Plex DB rebuild),
    # and the key we recorded now belongs to a playlist made by hand in Plex.
    # That one is UNMARKED, so the foreign-marker refusal cannot see it — only
    # searching the marker FIRST saves it. Key-first deletes the bystander and
    # orphans ours, with both playlists still on the server afterwards.
    bystander = FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500)  # no marker
    ours = _marked(FakePlaylist("Mix", [FakeTrack(2, ["/m/b.flac"])], 777), "p1")
    server = FakeServer([])
    server._playlists.extend([bystander, ours])
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert ours.deleted is True
    assert bystander.deleted is False
    assert bystander.calls == []


def test_delete_still_adopts_an_unmarked_playlist_by_key(monkeypatch: pytest.MonkeyPatch) -> None:
    # An UNMARKED playlist at the recorded key is our own copy whose stamp PUT
    # failed transiently — still ours to delete. Only a FOREIGN marker disqualifies.
    unmarked = FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 500)  # summary ""
    server = FakeServer([])
    server._playlists.append(unmarked)
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "500"}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert unmarked.deleted is True


def test_two_copies_wearing_our_marker_tie_break_on_the_recorded_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two copies can BOTH carry our marker (a listing that failed mid-sync leaves
    # a stamped playlist behind and the next sync creates another). Taking the
    # listing-first one splits the identity: the sync updates 800 while the
    # delete — reading the same rule with the same recorded key — removes 800 and
    # leaves the copy the user's Plex clients actually hold. The recorded key
    # breaks the tie, so both sides land on the same playlist.
    first = _marked(FakePlaylist("Mix", [FakeTrack(1, ["/m/a.flac"])], 800), "p1")
    recorded = _marked(FakePlaylist("Mix", [FakeTrack(2, ["/m/b.flac"])], 900), "p1")
    server = FakeServer([FakeTrack(1, ["/m/a.flac"])])
    server._playlists.extend([first, recorded])
    _patch(monkeypatch, server)

    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="900")
    )
    assert state.rating_key == "900"  # the recorded copy, not the listing-first one
    assert first.calls == []

    results = sync.delete_playlist_on_targets(CONFIG, {"admin": "900"}, playlist_id="p1")
    assert results == {"admin": "deleted"}
    assert recorded.deleted is True
    assert first.deleted is False


def test_sync_uses_the_configured_section(monkeypatch: pytest.MonkeyPatch) -> None:
    wanted = FakeTrack(1, ["/music/a/b/01 x.mp3"], title="x")
    first = FakeSection([], title="Music")
    second = FakeSection([wanted], title="MusicDrop")
    server = FakeServer([wanted], sections=[first, second])
    _patch(monkeypatch, server)
    config = PlexConfig(base_url="http://plex:32400", token="t", library_section="musicdrop")
    state = sync.sync_playlist(
        config,
        "P",
        [
            PlexTrackSpec(
                item_id=1,
                path="/music/a/b/01 x.mp3",
                albumartist="",
                album="",
                title="x",
                track=None,
                length_seconds=None,
            )
        ],
        playlist_id="p1",
    )
    assert state.status == "ok"  # resolved against the SECOND (named) section


def test_sync_errors_when_the_configured_section_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = FakeServer([])  # only a section titled "Music"
    _patch(monkeypatch, server)
    config = PlexConfig(base_url="http://plex:32400", token="t", library_section="MusicDrop")
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(config, "P", [], playlist_id="p1")
    assert "Plex music section 'MusicDrop' not found." in str(err.value)


def test_same_title_playlists_do_not_clobber(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two DIFFERENT MusicDrop playlists share the title "Road Trip". Syncing them
    # against the same Plex account must produce two INDEPENDENT Plex playlists,
    # each reconciled against its own identity — never by title.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    _patch(monkeypatch, server)

    # Playlist A syncs first (no recorded ratingKey) -> creates Plex #1 w/ A's marker.
    states_a = sync.sync_playlist_to_targets(
        CONFIG, "Road Trip", [_p("/m/a.flac")], [], playlist_id="A", priors={}
    )
    plex_a = server.created[0]
    assert plex_a.live_summary() == "MusicDrop-id:A"

    # Playlist B (same title, different id, no recorded key) -> a SECOND distinct
    # Plex playlist; A's copy is NOT deleted.
    states_b = sync.sync_playlist_to_targets(
        CONFIG, "Road Trip", [_p("/m/b.flac")], [], playlist_id="B", priors={}
    )
    plex_b = server.created[1]
    assert plex_a.deleted is False  # B did not clobber A
    assert plex_b.live_summary() == "MusicDrop-id:B"
    assert states_a["admin"].rating_key != states_b["admin"].rating_key

    # Re-syncing A (now WITH its recorded ratingKey) updates A's OWN playlist
    # in place (found by ratingKey) and never touches B's.
    states_a2 = sync.sync_playlist_to_targets(
        CONFIG,
        "Road Trip",
        [_p("/m/a.flac")],
        [],
        playlist_id="A",
        priors={"admin": PlexTargetState(rating_key=states_a["admin"].rating_key)},
    )
    assert plex_a.deleted is False  # A's own copy was UPDATED, not recreated
    assert plex_b.deleted is False  # B's copy was left alone
    assert len(server.created) == 2  # no third playlist
    assert states_a2["admin"].rating_key == states_a["admin"].rating_key


def test_uploads_poster_when_artwork_given(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    art = Path("/data/playlists/artwork/p1.jpg")
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", artwork=PlexArtwork(file=art, hash="h1")
    )
    assert state.status == "ok"
    assert server.created[0].poster_uploads == [str(art)]


def test_no_poster_upload_when_artwork_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1")
    assert state.status == "ok"
    assert server.created[0].poster_uploads == []  # no art => no upload attempted
    assert state.artwork_hash is None


def test_poster_upload_via_fan_out(monkeypatch: pytest.MonkeyPatch) -> None:
    # The sync endpoint drives the fan-out entry point, so the poster path must
    # thread through it too.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    art = Path("/data/playlists/artwork/p1.png")
    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        [_p("/m/a.flac")],
        [],
        playlist_id="p1",
        priors={},
        artwork=PlexArtwork(file=art, hash="h1"),
    )
    assert states["admin"].status == "ok"
    assert states["admin"].artwork_hash == "h1"
    assert server.created[0].poster_uploads == [str(art)]


def test_poster_upload_failure_leaves_status_ok_and_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # uploadPoster is a SEPARATE best-effort Plex PUT; a transient failure there
    # must NOT fail the reconcile — the playlist and its tracks are already
    # synced. The hash is recorded ONLY when the PUT landed, so the next sync
    # retries instead of skipping the poster forever on an unchanged hash.
    def _boom(
        self: FakePlaylist, url: str | None = None, filepath: str | None = None
    ) -> FakePlaylist:
        raise RuntimeError("transient poster failure")

    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    art = Path("/data/playlists/artwork/p1.jpg")
    artwork = PlexArtwork(file=art, hash="h1")
    # Scoped so ONLY the poster recovers below — a bare monkeypatch.undo() would
    # also drop the connect patch this test still depends on.
    with pytest.MonkeyPatch.context() as broken_poster:
        broken_poster.setattr(FakePlaylist, "uploadPoster", _boom)
        state = sync.sync_playlist(
            CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", artwork=artwork
        )
    assert state.status == "ok"
    assert state.rating_key == "500"
    assert state.artwork_hash is None  # not recorded, so the next sync tries again

    retry = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=state, artwork=artwork
    )
    assert server.created[0].poster_uploads == [str(art)]  # retried and landed
    assert retry.artwork_hash == "h1"


def test_a_failed_poster_on_the_update_path_keeps_the_prior_hash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The UPDATE arm of the rule the test above pins for CREATE, and the one with
    # the silent failure: recording the NEW hash after an upload that did not
    # land makes every later sync see "art unchanged" and skip it, so a REPLACED
    # cover never reaches Plex again — with the sync still reporting ok and
    # nothing in the UI saying so. Keep the prior hash and the next sync retries.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    existing = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])]))
    _patch(monkeypatch, server)
    art = Path("/data/playlists/artwork/p1.jpg")
    replaced = PlexArtwork(file=art, hash="h2")
    prior = PlexTargetState(rating_key=str(existing.ratingKey), artwork_hash="h1")

    def _boom(
        self: FakePlaylist, url: str | None = None, filepath: str | None = None
    ) -> FakePlaylist:
        raise RuntimeError("transient poster failure")

    with pytest.MonkeyPatch.context() as broken_poster:
        broken_poster.setattr(FakePlaylist, "uploadPoster", _boom)
        state = sync.sync_playlist(
            CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=prior, artwork=replaced
        )
    assert state.status == "ok"  # a poster hiccup never fails the reconcile
    assert state.rating_key == str(existing.ratingKey)
    assert state.artwork_hash == "h1"  # the OLD hash: h2 is NOT on Plex
    assert existing.poster_uploads == []

    retry = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=state, artwork=replaced
    )
    assert existing.poster_uploads == [str(art)]  # the next sync tries again...
    assert retry.artwork_hash == "h2"  # ...and only now is it recorded
    assert len(server.created) == 1  # all in place, no second copy


def test_a_settled_playlist_is_not_restamped_or_renamed(monkeypatch: pytest.MonkeyPatch) -> None:
    # A fetched playlist carries Plex's CURRENT title and summary, so once a copy
    # is stamped a repeat sync must cost no PUT at all — not the marker, not the
    # title. (Only visible because the fake's playlists() re-fetches like the real
    # server's does; against stale objects every sync re-stamps unnoticed.)
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    _patch(monkeypatch, server)
    first = sync.sync_playlist(CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1")
    created = server.created[0]
    created.calls.clear()
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=first)
    assert created.calls == []
    # What a settled sync DOES cost on that copy: the one `smart` refetch a plain
    # attribute read on a partial listing object triggers, and nothing else.
    assert created.reads == ["smart"]


def test_a_stale_key_never_hijacks_a_stranger_carrying_a_foreign_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A Plex DB rebuild reassigns ratingKeys, so a recorded key can resolve to a
    # playlist belonging to a DIFFERENT MusicDrop playlist. Adopting it would
    # rewrite that playlist in place AND re-record its key, so every later sync
    # keeps rewriting it while our own copy is orphaned forever.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    stranger = _marked(FakePlaylist("Mix", [FakeTrack(20, ["/m/b.flac"])], 900), "OTHER")
    ours = _marked(FakePlaylist("Mix", [], 777), "p1")
    server._playlists.extend([stranger, ours])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="900")
    )
    assert state.rating_key == "777"  # OUR copy, found by its marker
    assert ours.live_keys() == [10]
    assert stranger.live_keys() == [20]  # untouched
    assert stranger.calls == []
    assert server.created == []


def test_sync_prefers_our_marker_over_an_unmarked_playlist_at_the_recorded_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The same rebuild, seen from the sync side: our marked copy moved to a new
    # key and an UNMARKED hand-made playlist inherited the recorded one. No
    # foreign marker to refuse here, so only the marker-FIRST order stops us
    # rewriting a stranger's rows and re-recording their key.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    bystander = FakePlaylist("Mix", [FakeTrack(20, ["/m/b.flac"])], 500)  # no marker
    ours = _marked(FakePlaylist("Mix", [], 777), "p1")
    server._playlists.extend([bystander, ours])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="500")
    )
    assert state.rating_key == "777"
    assert ours.live_keys() == [10]
    assert bystander.live_keys() == [20]
    assert bystander.calls == []


def test_a_stale_key_pointing_at_a_foreign_marker_creates_a_fresh_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same hijack, but we have no copy left to find: create a fresh one rather
    # than adopt somebody else's.
    server = FakeServer([FakeTrack(10, ["/m/a.flac"])])
    stranger = _marked(FakePlaylist("Mix", [FakeTrack(20, ["/m/b.flac"])], 900), "OTHER")
    server._playlists.append(stranger)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a.flac")], playlist_id="p1", prior=PlexTargetState(rating_key="900")
    )
    assert len(server.created) == 1
    assert state.rating_key == str(server.created[0].ratingKey)
    assert server.created[0].live_keys() == [10]
    assert stranger.live_keys() == [20]
    assert stranger.calls == []
    assert stranger.deleted is False


def test_rotating_one_track_costs_one_move(monkeypatch: pytest.MonkeyPatch) -> None:
    # Only what actually MOVED may be moved: dragging one row of a 10-row playlist
    # to the end is one PUT, not nine. On a 500-track playlist the naive walk is
    # 499 sequential PUTs, and a failure part-way leaves Plex half-reordered.
    tracks = [FakeTrack(key, [f"/m/{key}"]) for key in range(1, 11)]
    server = FakeServer(tracks)
    existing = _marked(server.createPlaylist("Mix", items=tracks))
    _patch(monkeypatch, server)
    order = [*range(2, 11), 1]
    sync.sync_playlist(CONFIG, "Mix", [_p(f"/m/{key}") for key in order], playlist_id="p1")
    assert existing.live_keys() == order
    assert existing.calls.count("moveItem") == 1


@pytest.mark.parametrize(
    ("order", "moves"),
    [
        # A full reversal: no two rows are in the right relative order, so the LIS
        # is one row and the cost is the N-1 worst case — a bound, never exceeded.
        ([5, 4, 3, 2, 1], 4),
        # Only rows 3 and 4 broke rank (1,2,5 already ascend), so the minimum is 2.
        # An EXACT count is what separates "moves only what moved" from any walk
        # that reshuffles rows already in place: a walk that moves every row not
        # sitting at its final index costs 5 here and 4 on the reversal, so the
        # reversal alone cannot tell the two apart.
        ([3, 1, 2, 5, 4], 2),
    ],
)
def test_reordering_costs_exactly_the_rows_that_moved(
    monkeypatch: pytest.MonkeyPatch, order: list[int], moves: int
) -> None:
    tracks = [FakeTrack(key, [f"/m/{key}"]) for key in range(1, 6)]
    server = FakeServer(tracks)
    existing = _marked(server.createPlaylist("Mix", items=tracks))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p(f"/m/{key}") for key in order], playlist_id="p1")
    assert existing.live_keys() == order
    assert existing.calls.count("moveItem") == moves


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_reconcile_lands_on_the_desired_rows_for_arbitrary_shapes(mode: DuplicateAdds) -> None:
    # Property sweep over add/remove/reorder/duplicate shapes at once: whatever
    # the playlist holds and whatever is wanted, the rows end up EXACTLY the
    # desired list minus what the reconcile SAID it could not place — which ties
    # the report to the state on every shape, in both directions. A reconcile
    # that dropped a row silently, or claimed a collapse it did not need, fails
    # here. Seeded, so a failure is replayable.
    rng = random.Random(1234)
    pool = [FakeTrack(key, [f"/m/{key}"]) for key in range(1, 9)]
    for _ in range(300):
        current = [rng.choice(pool) for _ in range(rng.randrange(0, 7))]
        desired = [rng.choice(pool) for _ in range(rng.randrange(1, 7))]
        playlist = FakePlaylist("Mix", current, 500, duplicates=mode)
        collapsed = sync._reconcile_items(playlist, desired)
        dropped = set(collapsed)
        expected = [t.ratingKey for i, t in enumerate(desired) if i not in dropped]
        assert playlist.live_keys() == expected, f"{[t.ratingKey for t in current]} -> {expected}"
        assert all(len(set(keys)) == len(keys) for keys in playlist.add_calls)
        # A server that holds duplicates never has one collapsed on it, so the
        # dedupe arm is the only one that may report anything at all.
        assert mode == "dedupe" or collapsed == []


def test_no_plex_call_ever_carries_the_same_key_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # plexapi comma-joins one addItems/createPlaylist into a single
    # /library/metadata/2,1,2 uri. Whether PMS honours the repeat is unknowable
    # from here, so we never ask: each call carries a key at most once.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(server.createPlaylist("Mix", items=[a, a, b]))
    _patch(monkeypatch, server)
    sync.sync_playlist(CONFIG, "Mix", [_p("/m/b"), _p("/m/a"), _p("/m/b")], playlist_id="p1")
    assert existing.live_keys() == [2, 1, 2]
    assert existing.add_calls  # it really went through the add path
    assert all(len(set(keys)) == len(keys) for keys in existing.add_calls)


def test_creating_a_playlist_with_a_repeat_splits_the_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Same hazard on the create path: createPlaylist takes the first occurrence of
    # each key, and the repeats are appended afterwards.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a"), _p("/m/a"), _p("/m/b")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert server.create_calls == [[1, 2]]
    assert server.created[0].live_keys() == [1, 1, 2]
    assert all(len(set(keys)) == len(keys) for keys in server.created[0].add_calls)


def test_a_server_that_silently_drops_an_add_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # If the rows after the reload are not what we asked for, say so. Walking the
    # desired order against a short list would IndexError into the generic
    # "Plex sync failed." and hide which step went wrong.
    def _swallow(self: FakePlaylist, items: object) -> FakePlaylist:
        self.calls.append("addItems")
        return self  # the PUT "succeeded" and changed nothing

    server = FakeServer([FakeTrack(10, ["/m/a.flac"]), FakeTrack(20, ["/m/b.flac"])])
    existing = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/a.flac"])]))
    monkeypatch.setattr(FakePlaylist, "addItems", _swallow)
    _patch(monkeypatch, server)
    specs = [_p("/m/a.flac"), _p("/m/b.flac")]
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert "Plex did not apply the playlist changes." in str(err.value)
    assert existing.live_keys() == [10]


class _SwallowsAdds(FakePlaylist):
    """A PMS that answers the ``addItems`` PUT with 200 and changes nothing."""

    def addItems(self, items: Sequence[FakeItem] | FakeItem) -> FakePlaylist:
        self.calls.append("addItems")
        return self


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_a_dropped_add_on_the_duplicate_path_removes_nothing_and_fails_loudly(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    # The never-destroy rule, on the path that has rows to destroy: this shape
    # needs a track ADDED (key 3) and two surplus rows REMOVED, and an add Plex
    # quietly ignored must stop the removals dead. Confirm-then-remove is the
    # only ordering that survives it; the other one strips rows off a playlist
    # that never got its replacement and calls the sync ok.
    a, b, c = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"]), FakeTrack(3, ["/m/c"])
    server = FakeServer([a, b, c], duplicates=mode)
    existing = _marked(_SwallowsAdds("Mix", [a, a, b], 500, duplicates=mode))  # 1,1,2
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    specs = [_p("/m/c"), _p("/m/b"), _p("/m/c")]
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert "Plex did not apply the playlist changes." in str(err.value)
    assert existing.live_keys() == [1, 1, 2]  # untouched — nothing was removed
    assert existing.queries == []  # not one row request was issued


class _PrependsAdds(FakePlaylist):
    """A PMS that honours every add but puts the new row at the FRONT."""

    def addItems(self, items: Sequence[FakeItem] | FakeItem) -> FakePlaylist:
        self.calls.append("addItems")
        tracks = list(items) if isinstance(items, Sequence) else [items]
        for track in reversed(tracks):
            self._append(track)  # mint a real row id...
            self._rows.insert(0, self._rows.pop())  # ...but land it at the FRONT
        return self


def test_a_misplaced_add_is_moved_into_place_rather_than_failing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Where a server PUTS an added row is its business: rows are placed by their
    # playlistItemID afterwards, so an append that landed at the front costs one
    # move and nothing else. (The strategy this replaced could not survive it —
    # it removed the first row per key, which would have been the new one.)
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(_PrependsAdds("Mix", [a, a, b], 500))  # 1,1,2
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    state = sync.sync_playlist(
        CONFIG, "Mix", [_p("/m/a"), _p("/m/b"), _p("/m/b")], playlist_id="p1"
    )
    assert state.status == "ok"
    assert existing.live_keys() == [1, 2, 2]


class _AddsTwice(FakePlaylist):
    """A PMS that answers ONE add by making two rows.

    The bonus row is appended directly rather than through a second
    ``addItems``, so ``add_calls`` still counts what production SENT.
    """

    def addItems(self, items: Sequence[FakeItem] | FakeItem) -> FakePlaylist:
        super().addItems(items)
        for track in self._as_list(items):
            self._append(track)
        return self


def test_an_add_that_lands_more_than_asked_for_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The repeat probe reads Plex's answer off the row count, so it has to rule
    # out the third answer: not "honoured" (+1) and not "collapsed" (+0) but
    # something else — a server that doubled the row, or another client writing
    # to the same playlist. Reading only "did it grow?" would take this for a
    # yes and keep writing to a playlist that is doing something we don't
    # understand, which is why the giveaway is the SECOND repeat never being
    # asked for: this stops at the first answer it cannot read.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(_AddsTwice("Mix", [a, b], 500))
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    specs = [_p("/m/a"), _p("/m/a"), _p("/m/b"), _p("/m/b")]
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert "Plex did not apply the playlist changes." in str(err.value)
    assert existing.add_calls == [[1]]  # the second repeat was never asked for
    assert existing.queries == []  # and not one row was touched


class _IgnoresDeletes(FakePlaylist):
    """A PMS that answers the row DELETE with 200 and keeps the row."""

    def _apply_delete_row(self, row_id: int) -> None:
        return None


def test_a_server_that_ignores_the_removals_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A removal Plex quietly refused leaves a row nobody asked for, and the copy
    # is then not the playlist. The ordering pass counts the rows before it
    # touches them, so the sync stops on the DELETE that did not take — rather
    # than reordering a playlist it already knows is wrong and finding out at
    # the end.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(_IgnoresDeletes("Mix", [b, a, a], 500))  # 2,1,1
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    specs = [_p("/m/a"), _p("/m/b")]  # one 'a' too many on the server
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert "Plex did not apply the playlist changes." in str(err.value)
    assert existing.live_keys() == [2, 1, 1]
    assert existing.queries == ["DELETE /playlists/500/items/3"]  # asked, refused, stopped


class _IgnoresMoves(FakePlaylist):
    """A PMS that answers the move PUT with 200 and reorders nothing."""

    def _apply_move_row(self, row_id: int, after_row_id: int | None) -> None:
        return None


def test_a_server_that_ignores_the_moves_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The duplicate path holds the whole desired ORDER, not just its contents:
    # every row is right and in the wrong place is still not what the user
    # asked for. Only the closing reload can tell — the moves themselves are
    # answered 200 — so dropping it would report "ok" over a playlist Plex
    # never reordered.
    a, b = FakeTrack(1, ["/m/a"]), FakeTrack(2, ["/m/b"])
    server = FakeServer([a, b])
    existing = _marked(_IgnoresMoves("Mix", [a, a, b], 500))  # 1,1,2
    server._playlists.append(existing)
    _patch(monkeypatch, server)
    specs = [_p("/m/b"), _p("/m/a"), _p("/m/a")]
    with pytest.raises(PlexConnectionError) as err:
        sync.sync_playlist(CONFIG, "Mix", specs, playlist_id="p1")
    assert "Plex did not apply the playlist changes." in str(err.value)
    assert existing.live_keys() == [1, 1, 2]  # every desired row is there...
    assert existing.queries  # ...the moves were issued and simply did nothing


class _AutoReloadTrap:
    """A stand-in for a PARTIAL plexapi playlist object.

    Reading a plain (non-underscore) attribute is exactly what fires
    ``PlexPartialObject.__getattribute__``'s auto-``_reload()`` — an HTTP GET —
    when the value is ``None``; reading it out of ``__dict__`` never can, because
    that name hits the ``attr.startswith('_')`` early return. This records which
    of the two the production code did.
    """

    def __init__(self, summary: str | None, reads: list[str]) -> None:
        self.__dict__["summary"] = summary
        self.__dict__["_reads"] = reads

    def __getattribute__(self, attr: str) -> object:
        if not attr.startswith("_"):
            object.__getattribute__(self, "__dict__")["_reads"].append(attr)
        return object.__getattribute__(self, attr)


def test_a_summary_is_read_without_a_plex_round_trip() -> None:
    # Identity lookup reads EVERY playlist's summary, on every sync, for every
    # target. plexapi turns a None summary on a partial object into a full
    # reload, so an attribute read here costs one hidden GET per summary-less
    # playlist. See _summary_of for the cited plexapi lines.
    reads: list[str] = []
    assert sync._summary_of(_AutoReloadTrap("MusicDrop-id:p1", reads)) == "MusicDrop-id:p1"
    assert reads == []

    missing: list[str] = []
    assert sync._summary_of(_AutoReloadTrap(None, missing)) == ""  # absent reads as empty
    assert missing == []


def test_summary_of_reads_a_real_plexapi_listing_object_without_a_query() -> None:
    # Pins the assumption _summary_of rests on: plexapi 4.18.x keeps `summary`
    # in the instance __dict__ (a plain attribute set in Playlist._loadData), so
    # a dunder read sees it and never trips PlexPartialObject.__getattribute__'s
    # auto-reload. If a future plexapi turned it into a cached property, this
    # test — not a green suite — is what would say so (the marker would silently
    # never match, and every no-key sync would create a duplicate playlist).
    from xml.etree import ElementTree as ET

    from plexapi.playlist import Playlist

    class _CountingServer:
        _baseurl = "http://plex:32400"

        def __init__(self) -> None:
            self.queries: list[str] = []

        def query(self, key: str, *args: object, **kwargs: object) -> ET.Element:
            self.queries.append(key)
            return ET.fromstring(
                '<MediaContainer><Playlist ratingKey="500" key="/playlists/500/items" '
                'title="Mix" summary="" playlistType="audio"/></MediaContainer>'
            )

    server = _CountingServer()
    listed_no_summary = Playlist(
        server,
        ET.fromstring(
            '<Playlist ratingKey="500" key="/playlists/500/items" title="Mix" '
            'playlistType="audio"/>'
        ),
        initpath="/playlists",
    )
    listed_marked = Playlist(
        server,
        ET.fromstring(
            '<Playlist ratingKey="501" key="/playlists/501/items" title="Mix" '
            'summary="MusicDrop-id:p1" playlistType="audio"/>'
        ),
        initpath="/playlists",
    )
    assert listed_no_summary.isFullObject() is False  # the trap's precondition holds
    assert "summary" in vars(listed_no_summary)  # the read path we rely on
    assert sync._summary_of(listed_no_summary) == ""
    assert sync._summary_of(listed_marked) == "MusicDrop-id:p1"
    assert server.queries == []  # zero round trips
    # Control arm: the plain read on the same object DOES fetch (the trap is real).
    _ = listed_no_summary.summary
    assert len(server.queries) == 1


def test_a_real_plexapi_listing_row_hides_smart_from_a_dict_read() -> None:
    # The other half of the same trap, and the reason sync.py reads `smart`
    # PLAINLY where it reads `summary` out of __dict__: a /playlists row that
    # omits `smart` leaves None in the instance dict, so the cheap read calls a
    # SMART playlist normal — while the attribute read pays one GET and answers
    # truthfully. tests/plex_fakes.py models this; here it is checked against the
    # installed plexapi rather than asserted by fiat.
    from xml.etree import ElementTree as ET

    from plexapi.playlist import Playlist

    class _CountingServer:
        _baseurl = "http://plex:32400"

        def __init__(self) -> None:
            self.queries: list[str] = []

        def query(self, key: str, *args: object, **kwargs: object) -> ET.Element:
            self.queries.append(key)
            return ET.fromstring(  # the FULL object: this one really is smart
                '<MediaContainer><Playlist ratingKey="500" key="/playlists/500/items" '
                'title="Smart" summary="" smart="1" playlistType="audio"/></MediaContainer>'
            )

    server = _CountingServer()
    listed = Playlist(
        server,
        ET.fromstring(
            '<Playlist ratingKey="500" key="/playlists/500/items" title="Smart" '
            'summary="" playlistType="audio"/>'
        ),
        initpath="/playlists",
    )
    assert listed.isFullObject() is False  # the auto-reload's precondition
    assert vars(listed)["smart"] is None  # a __dict__ read would say "not smart"
    assert server.queries == []
    assert listed.smart is True  # the plain read refetches and tells the truth
    assert len(server.queries) == 1
    assert vars(listed)["smart"] is True  # resolved now, so a re-read is free
    assert listed.smart is True
    assert len(server.queries) == 1


# -- a share-restricted target account -----------------------------------------
#
# A Plex share can filter Music ("allow only label X"). Read AS that user, Plex
# hides what the filter excludes: the batched metadata read omits the key, a
# playlist re-read hides the row, and addItems drops it with a 200 (measured on
# the live install, 2026-12-07; modelled in tests/plex_fakes.py). Pushing the
# admin's resolution unfiltered therefore failed every update with "Plex did not
# apply" and let a first create report `ok` over a short copy.


def _library(*keys: int, duplicates: DuplicateAdds = "honour") -> FakeServer:
    """A server holding ``keys``, shared with accounts "7" and "8" (the ones
    ``_fan_out`` ticks)."""
    server = FakeServer([FakeTrack(key, [f"/m/{key}"]) for key in keys], duplicates=duplicates)
    server.add_friend("7")
    server.add_friend("8")
    return server


def _specs(*keys: int) -> list[PlexTrackSpec]:
    return [_p(f"/m/{key}") for key in keys]


def _id(key: int) -> int:
    return _p(f"/m/{key}").item_id


def _fan_out(
    keys: Sequence[int],
    *,
    priors: dict[str, PlexTargetState] | None = None,
    users: Sequence[str] = ("7",),
) -> dict[str, PlexTargetState]:
    return sync.sync_playlist_to_targets(
        CONFIG, "Mix", _specs(*keys), list(users), playlist_id="p1", priors=priors or {}
    )


def _misses_of(state: PlexTargetState) -> list[tuple[int, str]]:
    return [(miss.item_id, miss.reason) for miss in state.missing_tracks]


def test_a_restricted_user_gets_every_track_it_may_see_on_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _library(10, 20, 30)
    server.switchUser("7").hidden.add(20)
    _patch(monkeypatch, server)
    specs = [_p("/m/10"), _p("/m/gone"), _p("/m/20"), _p("/m/30")]
    states = sync.sync_playlist_to_targets(CONFIG, "Mix", specs, ["7"], playlist_id="p1", priors={})
    user = states["7"]
    assert user.status == "partial"
    assert user.missing == 2
    # The matcher's verdict first, then what this account may not see.
    assert _misses_of(user) == [(_p("/m/gone").item_id, "not_found"), (_id(20), "not_shared")]
    # Never asked to create what it cannot see, and the copy holds the rest.
    assert server.users["7"].create_calls == [[10, 30]]
    assert server.users["7"].created[0].live_keys() == [10, 30]
    # The tally is the shared resolution's, the same on every target.
    assert user.matched_by == states["admin"].matched_by
    assert user.matched_by.path == 3
    assert states["admin"].status == "partial"
    assert _misses_of(states["admin"]) == [(_p("/m/gone").item_id, "not_found")]
    assert server.created[0].live_keys() == [10, 20, 30]


def test_a_restricted_copy_keeps_syncing_through_adds_removes_and_a_reorder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The incident's sequence: the first sync creates the copy, every later one
    # used to fail. Here the second one adds (60), removes (40), reorders, and
    # names two tracks this account may not see.
    server = _library(10, 20, 30, 40, 50, 60)
    server.switchUser("7").hidden.update({20, 50})
    _patch(monkeypatch, server)
    first = _fan_out([10, 20, 30, 40])
    assert first["7"].status == "partial"
    copy = server.users["7"].created[0]
    assert copy.live_keys() == [10, 30, 40]

    second = _fan_out([30, 50, 60, 20, 10], priors=first)
    user = second["7"]
    assert user.status == "partial"
    assert user.error is None
    assert user.rating_key == first["7"].rating_key
    assert _misses_of(user) == [(_id(50), "not_shared"), (_id(20), "not_shared")]
    assert copy.live_keys() == [30, 60, 10]
    assert all(20 not in call and 50 not in call for call in copy.add_calls)
    assert second["admin"].status == "ok"
    assert server.created[0].live_keys() == [30, 50, 60, 20, 10]


def test_a_share_narrowed_after_the_copy_was_made_still_reconciles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The copy still STORES the now-hidden row; this account just cannot see
    # it, so it can neither be counted, moved nor removed — and must not be.
    server = _library(10, 20, 30)
    _patch(monkeypatch, server)
    first = _fan_out([10, 20, 30])
    assert first["7"].status == "ok"
    server.switchUser("7").hidden.add(20)
    second = _fan_out([30, 20, 10], priors=first)
    assert second["7"].status == "partial"
    assert _misses_of(second["7"]) == [(_id(20), "not_shared")]
    copy = server.users["7"].created[0]
    assert [key for key in copy.live_keys() if key != 20] == [30, 10]


@pytest.mark.parametrize("mode", ["honour", "dedupe"])
def test_a_hidden_track_listed_twice_is_two_not_shared_rows_never_a_collapse(
    monkeypatch: pytest.MonkeyPatch, mode: DuplicateAdds
) -> None:
    server = _library(10, 20, 30, duplicates=mode)
    server.switchUser("7").hidden.add(20)
    _patch(monkeypatch, server)
    user = _fan_out([10, 20, 30, 20, 10])["7"]
    copy = server.users["7"].created[0]
    assert user.status == "partial"
    hidden_rows = [(_id(20), "not_shared")] * 2
    if mode == "honour":
        assert copy.live_keys() == [10, 30, 10]
        assert _misses_of(user) == hidden_rows
    else:
        # The visible repeat is still asked for, and still reported when refused.
        assert copy.live_keys() == [10, 30]
        assert _misses_of(user) == [*hidden_rows, (_id(10), "duplicate_collapsed")]
    assert user.missing == len(user.missing_tracks)


def test_a_user_who_may_see_none_of_the_tracks_gets_no_new_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _library(10, 20)
    server.switchUser("7").hidden.update({10, 20})
    _patch(monkeypatch, server)
    states = _fan_out([10, 20])
    user = states["7"]
    assert user.status == "empty"
    assert user.rating_key is None
    assert user.missing == 2
    assert _misses_of(user) == [(_id(10), "not_shared"), (_id(20), "not_shared")]
    assert server.users["7"].create_calls == []
    assert states["admin"].status == "ok"


def test_an_existing_copy_is_untouched_when_the_user_may_see_none_of_the_tracks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The empty-resolve rule, per account: nothing to push never empties a copy.
    server = _library(10, 20, 30)
    _patch(monkeypatch, server)
    first = _fan_out([10, 30])
    copy = server.users["7"].created[0]
    copy.calls.clear()
    server.switchUser("7").hidden.update({10, 20, 30})
    second = _fan_out([20, 10], priors=first)
    user = second["7"]
    assert user.status == "empty"
    assert user.rating_key == first["7"].rating_key
    assert _misses_of(user) == [(_id(20), "not_shared"), (_id(10), "not_shared")]
    assert copy.calls == []
    assert copy.add_calls == []
    assert copy.queries == []
    assert copy.live_keys() == [10, 30]


class _LookupFails(FakeServer):
    """A user server whose batched metadata read fails on call ``fail_at``."""

    def __init__(self, base: FakeServer, *, fail_at: int) -> None:
        super().__init__(base._tracks, _library=base.library, _keys=base._keys)
        self._fail_at = fail_at

    def fetchItems(
        self, ekey: str | list[int], *, container_size: int | None = None
    ) -> list[FakeTrack]:
        from requests.exceptions import ConnectionError as ReqConnErr

        if len(self.fetch_calls) == self._fail_at:
            raise ReqConnErr("connection reset")
        return super().fetchItems(ekey, container_size=container_size)


@pytest.mark.parametrize(
    ("fail_at", "first_chunk_hidden"),
    [(0, False), (1, False), (1, True)],
    ids=["first-chunk", "second-chunk", "after-a-404-chunk"],
)
def test_a_failed_visibility_lookup_fails_that_user_and_pushes_nothing(
    monkeypatch: pytest.MonkeyPatch, fail_at: int, first_chunk_hidden: bool
) -> None:
    # fail_at=1: the first chunk answered, the second did not. Pushing what the
    # first chunk said would be a guess about the rest. "after-a-404-chunk": the
    # first chunk's 404 is an answer (all hidden), the second's network error is
    # not, so the 404 handling must not swallow it.
    keys = list(range(1000, 1150))
    server = _library(*keys)
    stand_in = _LookupFails(server, fail_at=fail_at)
    if first_chunk_hidden:
        stand_in.hidden.update(keys[:100])
    server.users["7"] = stand_in
    copy = _marked(FakePlaylist("Mix", [FakeTrack(1000, ["/m/1000"])], 900))
    stand_in._playlists.append(copy)
    _patch(monkeypatch, server)
    prior = PlexTargetState(rating_key="900", status="ok", artwork_hash="h")
    states = _fan_out(keys, priors={"7": prior})
    user = states["7"]
    assert user.status == "failed"
    assert user.error == "Couldn't sync to this Plex account."
    assert (user.rating_key, user.artwork_hash) == ("900", "h")
    assert user.missing == 0
    assert copy.calls == []
    assert copy.live_keys() == [1000]
    assert stand_in.create_calls == []
    assert states["admin"].status == "ok"


@pytest.mark.parametrize("keys", [[10, 20, 30], [10, 20, 30, 10]], ids=["unique", "duplicate"])
def test_a_visible_row_plex_drops_still_fails_a_restricted_user(
    monkeypatch: pytest.MonkeyPatch, keys: list[int]
) -> None:
    # The count checks now compare against what this account may see. A row it
    # MAY see that Plex still did not add is a real "did not apply".
    server = _library(10, 20, 30)
    user_server = server.switchUser("7")
    user_server.hidden.add(20)
    copy = _marked(_SwallowsAdds("Mix", [FakeTrack(10, ["/m/10"])], 900))
    user_server._playlists.append(copy)
    _patch(monkeypatch, server)
    states = _fan_out(keys)
    assert states["7"].status == "failed"
    assert states["7"].error == "Plex did not apply the playlist changes."
    assert copy.live_keys() == [10]
    assert copy.add_calls == []  # _SwallowsAdds records nothing; the call happened
    assert "addItems" in copy.calls


def test_the_admin_copy_skips_the_lookup_and_an_open_share_syncs_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _library(10, 20, 30)
    server.switchUser("7").hidden.add(20)
    open_share = server.switchUser("8")
    _patch(monkeypatch, server)
    states = _fan_out([10, 20, 30], users=("7", "8"))
    # The admin's own section resolved these keys, so asking again would only
    # add a request and a way to fail.
    assert server.fetch_calls == []
    assert states["admin"].status == "ok"
    assert states["admin"].missing_tracks == []
    assert server.created[0].live_keys() == [10, 20, 30]
    assert states["8"].status == "ok"
    assert open_share.fetch_calls == ["/library/metadata/10,20,30"]
    assert open_share.created[0].live_keys() == [10, 20, 30]


def test_a_wholly_hidden_chunk_beside_a_mixed_one_is_partial_not_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Measured: a read whose keys are ALL hidden is a 404, not an empty 200. So
    # the first chunk (all hidden) raises NotFound while the second answers with
    # its visible half; the copy gets exactly the visible rows.
    keys = list(range(1000, 1150))
    hidden = set(keys[:100]) | set(keys[100::2])
    server = _library(*keys)
    user_server = server.switchUser("7")
    user_server.hidden.update(hidden)
    _patch(monkeypatch, server)
    state = _fan_out(keys)["7"]
    assert state.status == "partial"
    assert state.error is None
    assert state.missing == len(hidden)
    assert _misses_of(state) == [(_id(key), "not_shared") for key in keys if key in hidden]
    assert user_server.created[0].live_keys() == [key for key in keys if key not in hidden]


def test_the_visibility_lookup_is_chunked_and_the_misses_still_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = list(range(1000, 1000 + MISSING_TRACKS_CAP + 50))
    server = _library(*keys)
    user_server = server.switchUser("7")
    user_server.hidden.update(keys[1:])
    _patch(monkeypatch, server)
    # The playlist lists its first track twice: one lookup per DISTINCT key.
    state = _fan_out(keys + keys[:1])["7"]
    asked = [
        int(key)
        for call in user_server.fetch_calls
        for key in call.removeprefix("/library/metadata/").split(",")
    ]
    assert sorted(asked) == keys
    # Per-call key counts, so a chunk of 101 fails here rather than passing on a
    # call count. The last two chunks are all hidden: each is a 404 (NotFound).
    assert [len(call.split(",")) for call in user_server.fetch_calls] == [100, 100, 50]
    assert max(len(call) for call in user_server.fetch_calls) < 1024
    assert state.status == "partial"
    assert state.missing == len(keys) - 1
    assert len(state.missing_tracks) == MISSING_TRACKS_CAP
    assert {miss.reason for miss in state.missing_tracks} == {"not_shared"}
    assert user_server.created[0].live_keys() == [1000, 1000]


# --- The owner's copy is optional; a shared user is reached only with its token ---


def test_an_unticked_owner_gets_no_copy_while_users_still_resolve_through_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The owner's connection still resolves the tracks (the section scan), but
    # nothing is written to the owner's account: no state, no create, and an
    # existing owner copy is left for the caller's de-target step.
    server = _library(10, 20)
    owner_copy = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])]))
    server.created.clear()
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        _specs(10, 20),
        ["7"],
        playlist_id="p1",
        priors={"admin": PlexTargetState(rating_key=str(owner_copy.ratingKey))},
        include_owner=False,
    )
    assert set(states) == {"7"}
    assert states["7"].status == "ok"
    assert server.users["7"].created[0].live_keys() == [10, 20]
    assert server.created == []
    assert owner_copy.calls == []
    assert owner_copy.live_keys() == [10]


def test_a_user_plex_gives_no_token_fails_alone_and_nothing_is_sent_as_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # plexapi would build a token-less server for this user and carry on; a
    # server that lets MusicDrop's address in without auth then serves every
    # request as the ADMIN (the fake models exactly that). So without a token no
    # request may go out for the user: that target fails, keeps its prior key,
    # and the owner's account sees nothing.
    server = _library(10)
    server.tokenless.add("7")
    _patch(monkeypatch, server)
    states = _fan_out([10], users=("7", "8"), priors={"7": PlexTargetState(rating_key="600")})
    assert states["7"].status == "failed"
    assert states["7"].error == "Plex gave no access token for this account."
    assert states["7"].rating_key == "600"
    assert states["8"].status == "ok"
    assert states["admin"].status == "ok"
    # Only the owner's own create reached the owner's server.
    assert [pl.live_keys() for pl in server.created] == [[10]]
    assert server.fetch_calls == []


def test_with_the_owner_unticked_a_tokenless_user_writes_nothing_to_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _library(10)
    server.tokenless.add("7")
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG, "Mix", _specs(10), ["7"], playlist_id="p1", priors={}, include_owner=False
    )
    assert set(states) == {"7"}
    assert states["7"].status == "failed"
    assert server.created == []
    assert server.fetch_calls == []


def test_reaching_a_user_costs_one_lookup_and_one_token_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The same two plex.tv requests switchUser makes (the users list, then the
    # token), never more: picking the account by id and refusing a missing token
    # must not cost a second lookup or a second token request per account.
    server = _library(10)
    _patch(monkeypatch, server)
    _fan_out([10], users=("7", "8"))
    assert server.plex_tv_calls == ["users", "token 7", "users", "token 8"]


def test_deleting_a_tokenless_users_copy_sends_nothing_and_spares_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The owner's copy wears the same marker. A token-less delete served as the
    # admin would find it and destroy it, so the delete must not be sent at all.
    server = _library(10)
    owner_copy = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])]))
    user_copy = _marked(
        server.switchUser("7").createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])])
    )
    server.tokenless.add("7")
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(
        CONFIG, {"7": str(user_copy.ratingKey), "8": None}, playlist_id="p1"
    )
    assert results == {"7": "failed", "8": "absent"}
    assert owner_copy.deleted is False
    assert user_copy.deleted is False


def test_a_delete_without_an_owner_entry_never_touches_the_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A playlist whose owner copy was already removed has no "admin" key; its
    # delete reaches only the accounts it names, even with a marked copy on the
    # owner's server (one the owner made by hand from an old copy, say).
    server = _library(10)
    owner_copy = _marked(server.createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])]))
    user_copy = _marked(
        server.switchUser("7").createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])])
    )
    _patch(monkeypatch, server)
    results = sync.delete_playlist_on_targets(
        CONFIG, {"7": str(user_copy.ratingKey)}, playlist_id="p1"
    )
    assert results == {"7": "deleted"}
    assert user_copy.deleted is True
    assert owner_copy.deleted is False


def test_a_small_page_size_never_splits_a_visibility_chunk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # PLEXAPI_PLEXAPI_CONTAINER_SIZE=50 on a server that reports only `size`:
    # plexapi would stop after the first 50 keys of a 100-key chunk and the other
    # 49 visible ones would read as not shared. Each chunk is asked as one page.
    keys = list(range(1000, 1100))
    server = _library(*keys)
    user_server = server.switchUser("7")
    user_server.hidden.add(1099)
    user_server.page_size = 50
    user_server.reports_total_size = False
    _patch(monkeypatch, server)
    state = _fan_out(keys)["7"]
    assert state.status == "partial"
    assert _misses_of(state) == [(_id(1099), "not_shared")]
    assert len(user_server.fetch_calls) == 1
    assert user_server.created[0].live_keys() == keys[:-1]


# --- A ticked id reaches exactly the account with that id -----------------------


def test_a_title_equal_to_another_accounts_id_never_takes_its_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # plexapi's user("222") would answer with the account TITLED "222" (id 111).
    server = _library(10)
    server.add_friend("111", title="222")
    server.add_friend("222", title="bob")
    _patch(monkeypatch, server)
    states = _fan_out([10], users=("222",))
    assert states["222"].status == "ok"
    assert [pl.live_keys() for pl in server.users["222"].created] == [[10]]
    assert "111" not in server.users


def test_a_home_user_with_no_username_or_email_is_found_by_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # plexapi matches an id only when the user has a username AND an email. This
    # pins the lookup only: whether plex.tv issues a managed Home user a token
    # for this server is unmeasured.
    server = _library(10)
    server.add_friend("333", title="Kid", username="", email="")
    _patch(monkeypatch, server)
    states = _fan_out([10], users=("333",))
    assert states["333"].status == "ok"
    assert [pl.live_keys() for pl in server.users["333"].created] == [[10]]


def test_an_id_no_account_has_fails_that_target_and_reaches_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # "admin" as a USER id (a hand-edited record) would find a friend titled
    # "Admin" through plexapi's lookup. No account has that id, so the target
    # fails with the account error. The delete half asks for "999" with a friend
    # TITLED "999" holding a copy, so plexapi's title-first lookup would reach it
    # and delete that friend's copy; by exact id nobody is reached.
    server = _library(10)
    admins_namesake = server.add_friend("444", title="Admin")
    assert admins_namesake.id == 444
    _patch(monkeypatch, server)
    states = sync.sync_playlist_to_targets(
        CONFIG, "Mix", _specs(10), ["admin"], playlist_id="p1", priors={}, include_owner=False
    )
    assert states["admin"].status == "failed"
    assert states["admin"].error == "Couldn't sync to this Plex account."
    assert "444" not in server.users
    namesake_999 = server.add_friend("555", title="999")
    assert namesake_999.id == 555
    copy = _marked(server.switchUser("555").createPlaylist("Mix", items=[FakeTrack(10, ["/m/10"])]))
    results = sync.delete_playlist_on_targets(CONFIG, {"999": None}, playlist_id="p1")
    assert results == {"999": "failed"}
    assert copy.deleted is False


# --- What a sync writes to the activity history --------------------------------


def _sql(statement: str) -> list[tuple[object, ...]]:
    """One statement on the history's own connection; the store allows no second."""
    conn = activity_store.open_store(Path(settings.activity_dir))
    assert conn is not None
    with activity_store._LOCK:
        return conn.execute(statement).fetchall()


def _history_items() -> list[tuple[object, ...]]:
    return _sql("SELECT key, kind, label, result, status, detail, item_id FROM item ORDER BY id")


def _recorded_fan_out(
    specs: list[PlexTrackSpec], users: Sequence[str] = ("7",), *, include_owner: bool = True
) -> tuple[dict[str, PlexTargetState], dict[str, int]]:
    """Sync with an open history run, close it, and return the states and its counts."""
    run = get_recorder().open_run("plex_sync", trigger="manual", subject="Mix")
    states = sync.sync_playlist_to_targets(
        CONFIG,
        "Mix",
        specs,
        list(users),
        playlist_id="p1",
        priors={},
        include_owner=include_owner,
        run=run,
    )
    run.close("done")
    ((counts,),) = _sql("SELECT counts_json FROM run")
    return states, json.loads(str(counts))


def _named(item_id: int, path: str, albumartist: str, title: str) -> PlexTrackSpec:
    return PlexTrackSpec(
        item_id=item_id,
        path=path,
        albumartist=albumartist,
        album="",
        title=title,
        track=None,
        length_seconds=None,
    )


def test_a_track_two_accounts_missed_is_one_item(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _library(10))

    _, counts = _recorded_fan_out(
        [
            _p("/m/10"),
            _named(5, "/m/gone", "Nina Simone", "Sinnerman"),
            _named(6, "/m/gone2", "", ""),
        ]
    )

    assert _history_items() == [
        (
            "track:5",
            "track",
            "Nina Simone · Sinnerman",
            "attention",
            "not_matched",
            "2 accounts",
            5,
        ),
        ("track:6", "track", "Track 6", "attention", "not_matched", "2 accounts", 6),
    ]
    assert counts == {"matched": 1, "not_matched": 2}


def test_a_track_one_account_missed_names_that_account(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _library(10))

    _recorded_fan_out([_p("/m/10"), _named(5, "/m/gone", "Nina Simone", "Sinnerman")], users=())

    ((detail,),) = _sql("SELECT detail FROM item")
    assert detail == "Owner's account"


def test_a_hidden_track_is_not_shared_and_counts_the_accounts_it_is_hidden_from(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _library(10, 20, 30)
    server.switchUser("7").hidden.update([20, 30])
    server.switchUser("8").hidden.update([30])
    _patch(monkeypatch, server)

    _, counts = _recorded_fan_out(_specs(10, 20, 30, 30), users=("7", "8"))

    assert _sql("SELECT key, result, status, detail FROM item ORDER BY id") == [
        (f"track:{_id(20)}", "attention", "not_shared", "Account 7"),
        (f"track:{_id(30)}", "attention", "not_shared", "2 accounts"),
    ]
    assert counts == {"matched": 1, "not_shared": 2}


def test_a_track_plex_keeps_once_of_two_listings_is_matched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It is in Plex and in the playlist, so neither miss word would be true of it."""
    _patch(monkeypatch, _library(10, 20, duplicates="dedupe"))

    states, counts = _recorded_fan_out(_specs(10, 20, 10))

    assert _misses_of(states["admin"]) == [(_id(10), "duplicate_collapsed")]
    assert _history_items() == []
    assert counts == {"matched": 2}


def test_misses_past_200_are_still_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, _library(10))
    gone = [_named(i, f"/m/gone/{i}", "A", f"T{i}") for i in range(MISSING_TRACKS_CAP + 5)]

    states, counts = _recorded_fan_out([_p("/m/10"), *gone])

    assert _sql("SELECT item_id FROM item ORDER BY id") == [(spec.item_id,) for spec in gone]
    assert counts == {"matched": 1, "not_matched": MISSING_TRACKS_CAP + 5}
    assert states["admin"].missing == MISSING_TRACKS_CAP + 5
    assert len(states["admin"].missing_tracks) == MISSING_TRACKS_CAP


def test_hidden_tracks_past_200_are_still_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = list(range(1000, 1000 + MISSING_TRACKS_CAP + 5))
    server = _library(*keys)
    server.switchUser("7").hidden.update(keys)
    _patch(monkeypatch, server)

    # Not ``_specs``: its hashed ids collide over this many tracks.
    states, counts = _recorded_fan_out([_named(key, f"/m/{key}", "A", f"T{key}") for key in keys])

    assert counts == {"matched": 0, "not_shared": len(keys)}
    assert _sql("SELECT DISTINCT detail FROM item") == [("Account 7",)]
    assert len(states["7"].missing_tracks) == MISSING_TRACKS_CAP


def test_an_account_error_is_a_connection_row_with_no_token_in_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The token becomes known where the sync fetches it, not by the test's hand."""
    server = _library(10)
    token = server.friends["7"].get_token(server.machineIdentifier)
    assert token is not None

    def _connect(base_url: str, used: str) -> object:
        if used == token:
            raise ReqConnectionError(f"Max retries exceeded with url: /?X-Plex-Token={used}")
        return server

    monkeypatch.setattr(sync.client, "connect", _connect)

    states, counts = _recorded_fan_out([_p("/m/10"), _named(5, "/m/gone", "A", "T")])

    reason = "ConnectionError"
    assert _history_items() == [
        ("conn:Plex", "connection", "Plex", "failed", "connection_failed", reason, None),
        ("account:7", "account", "Account 7", "failed", "account_failed", reason, None),
        ("track:5", "track", "A · T", "attention", "not_matched", "Owner's account", 5),
    ]
    assert counts == {"connection_failed": 1, "account_failed": 1, "matched": 1, "not_matched": 1}
    assert states["7"].error == "Couldn't sync to this Plex account."
    stored = [
        path.read_bytes() for path in Path(settings.activity_dir).iterdir() if "wal" in path.name
    ]
    assert len(stored) == 1
    assert reason.encode() in stored[0]  # the control: the rows are in these bytes
    assert token.encode() not in stored[0]


def _refused_by_plex() -> HTTPError:
    """Nothing tells the masker these values, so masking cannot be what hides them."""
    response = Response()
    response.status_code = 503
    url = "http://someuser:fakepass@plex/?X-Plex-Token=fake-unknown-token"
    return HTTPError(f"503 Server Error for url: {url}", response=response)


def test_a_failed_account_is_stored_as_the_status(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _library(10)

    def _connect(base_url: str, token: str) -> object:
        if token == "t":
            return server
        raise _refused_by_plex()

    monkeypatch.setattr(sync.client, "connect", _connect)

    _recorded_fan_out([_p("/m/10")])

    assert _sql("SELECT kind, detail FROM item ORDER BY id") == [
        ("connection", "HTTP 503"),
        ("account", "HTTP 503"),
    ]


def test_a_plex_that_refuses_the_owner_is_stored_as_the_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _connect(base_url: str, token: str) -> object:
        raise _refused_by_plex()

    monkeypatch.setattr(sync.client, "connect", _connect)
    specs = [_p("/m/10")]

    with pytest.raises(PlexConnectionError, match=r"^Plex sync failed\.$"):
        _recorded_fan_out(specs)

    assert _sql("SELECT kind, detail FROM item") == [("connection", "HTTP 503")]


def test_our_own_sentence_for_a_failed_account_is_stored_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _no_token(base_url: str, token: str) -> object:
        if token == "t":
            return server
        raise PlexConnectionError("Plex gave no access token for this account.")

    server = _library(10)
    monkeypatch.setattr(sync.client, "connect", _no_token)

    _recorded_fan_out([_p("/m/10")])

    sentence = "Plex gave no access token for this account."
    assert _sql("SELECT kind, detail FROM item") == [("account", sentence)]


@pytest.mark.parametrize(
    ("error", "connection"),
    [
        (ReqConnectionError("down"), True),
        (ReadTimeout("slow"), True),
        # plexapi raises these itself, for an error status (``server.py:749-758``).
        (BadRequest("(500) internal_server_error; http://plex/"), True),
        (Unauthorized("(401) unauthorized; http://plex/"), True),
        (NotFound("(404) not_found; http://plex/"), False),
        (PlexConnectionError("Plex did not apply the playlist changes."), False),
        (KeyError("a bug of ours"), False),
    ],
    ids=lambda value: type(value).__name__ if isinstance(value, Exception) else "",
)
def test_only_a_failed_request_is_a_connection_problem(
    error: Exception, connection: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account failed either way; "Connection problems" must not report an outage."""
    server = _library(10)

    def _connect(base_url: str, token: str) -> object:
        if token == "t":
            return server
        raise error

    monkeypatch.setattr(sync.client, "connect", _connect)

    _recorded_fan_out([_p("/m/10")])

    expected = ["connection", "account"] if connection else ["account"]
    assert _sql("SELECT kind FROM item ORDER BY id") == [(kind,) for kind in expected]


def test_an_account_plex_does_not_list_is_no_connection_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch(monkeypatch, _library(10))

    _recorded_fan_out([_p("/m/10")], users=("404",))

    assert _sql("SELECT key, detail FROM item") == [("account:404", "NotFound")]


def test_changes_plex_did_not_apply_are_no_connection_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the reconcile itself: Plex answered every request and kept its own rows."""
    server = _library(10, 20)
    _patch(monkeypatch, server)
    monkeypatch.setattr(FakePlaylist, "addItems", lambda _self, _items: None)
    server._playlists.append(_marked(FakePlaylist("Mix", [FakeTrack(20, ["/m/20"])], 999)))

    states, _ = _recorded_fan_out(_specs(10, 20), users=())

    sentence = "Plex did not apply the playlist changes."
    assert states["admin"].error == sentence
    assert _sql("SELECT kind, detail FROM item") == [("account", sentence)]


def test_two_failed_accounts_are_two_items_and_one_connection_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _SwitchFailsServer([FakeTrack(10, ["/m/10"])])
    server.add_friend("7")
    server.add_friend("8")
    _patch(monkeypatch, server)

    _recorded_fan_out([_p("/m/10")], users=("7", "8"))

    assert _sql("SELECT key, hits FROM item ORDER BY id") == [
        ("conn:Plex", 2),
        ("account:7", 1),
        ("account:8", 1),
    ]


def test_misses_are_recorded_when_every_account_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _SwitchFailsServer([FakeTrack(10, ["/m/10"])])
    server.add_friend("7")
    _patch(monkeypatch, server)

    _recorded_fan_out([_named(5, "/m/gone", "A", "T")], include_owner=False)

    assert ("track:5", "track", "A · T", "attention", "not_matched", None, 5) in _history_items()


def test_an_error_with_no_text_is_recorded_by_its_type(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _library(10)

    def _connect(base_url: str, token: str) -> object:
        if token == "t":
            return server
        raise TimeoutError

    monkeypatch.setattr(sync.client, "connect", _connect)

    _recorded_fan_out([_p("/m/10")])

    assert _sql("SELECT detail FROM item") == [("TimeoutError",), ("TimeoutError",)]


def test_a_smart_playlist_is_a_failed_account_but_not_a_connection_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plex answered; the copy is one MusicDrop may not edit."""
    server = _library(10)
    server._playlists.append(_marked(FakePlaylist("Mix", [], 999, smart=True)))
    _patch(monkeypatch, server)

    _recorded_fan_out([_p("/m/10")], users=())

    assert _history_items() == [
        (
            "account:admin",
            "account",
            "Owner's account",
            "failed",
            "account_failed",
            "This Plex playlist is a smart playlist; MusicDrop can't update it in place.",
            None,
        )
    ]
