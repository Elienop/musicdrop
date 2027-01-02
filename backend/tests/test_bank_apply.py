"""Bank apply runner — hermetic suite (FakeImportRunner registry, tmp bank).

Follows the acquisition-queue suite's posture: tiny poll intervals, ALWAYS
``runner.stop()`` in a ``finally`` so no daemon thread leaks into teardown.
``directive_for`` is pure and tested directly with constructed models.

The duplicate-ENFORCEMENT tests are the exception to "hermetic": deciding
whether a banked collision still exists is a real library read, so those build
a genuine beets ``Library`` (conftest's ``build_library`` + ``make_test_handle``,
the precedent test_bank_duplicate_detect sets). Everything else keeps the
raising default getter, which is itself an assertion — see ``_no_library``.
"""

import asyncio
import errno
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

import pytest
from beets.autotag.match import Recommendation as BeetsRec
from beets.library import Item

from app.activity.pending import PendingRun
from app.activity.recorder import get_recorder
from app.bank import store
from app.bank.apply_runner import BankApplyRunner, directive_for
from app.bank.fingerprint import folder_fingerprint
from app.beets.import_session import ImportBridge
from app.beets.library import LibraryHandle, _require_id
from app.import_jobs.fakes import FakeImportRunner
from app.import_jobs.gates import import_gate_clear
from app.import_jobs.registry import ImportJobRegistry
from app.import_jobs.runner import BeetsImportRunner
from app.models.bank import BankApplyDirective, BankDecision, BankItem, BankReason
from app.models.import_models import (
    AlbumChange,
    AlbumOutcome,
    AlbumOutcomeStatus,
    Candidate,
    CandidateOption,
    DuplicateAction,
    DuplicatePrompt,
    ExistingAlbum,
    ImportOptions,
    ImportOrigin,
    IncomingAlbum,
    ParkedAlbum,
    Recommendation,
)
from tests._activity_rows import ItemRow, RunRow, item_rows, run_count, the_run
from tests.conftest import beets_dir_for, build_library, make_test_handle, origins_for
from tests.test_import_incremental_e2e import _import, _install_lookup, _source_folder
from tests.test_import_incremental_e2e import _library as _copying_library

if TYPE_CHECKING:  # annotation only — the models are imported inside the helpers
    from app.models.import_api import ImportAlbumStatus, ImportAlbumSummary, ImportJobState

T = TypeVar("T")


def _poll(
    get: Callable[[], T], pred: Callable[[T], bool], *, timeout: float = 2.0, interval: float = 0.01
) -> T:
    deadline = time.monotonic() + timeout
    value = get()
    while time.monotonic() < deadline:
        value = get()
        if pred(value):
            return value
        time.sleep(interval)
    return value


def _folder(tmp_path: Path, name: str = "Album") -> Path:
    folder = tmp_path / "swept" / name
    folder.mkdir(parents=True)
    (folder / "01 Track.mp3").write_bytes(b"x" * 64)
    return folder


def _bank(tmp_path: Path) -> Path:
    return tmp_path / "bank"


def _seed_queued(bank_dir: Path, folder: Path, decision: BankDecision | None = None) -> str:
    item = store.create_item(
        bank_dir,
        folder=str(folder),
        source="sweep",
        reason="no_match",
        fingerprint=folder_fingerprint(folder),
    )
    store.decide_item(bank_dir, item.id, decision or BankDecision(action="asis"))
    return item.id


def _existing(
    album_id: int = 1, *, album_artist: str | None = "A", album: str | None = "B"
) -> ExistingAlbum:
    return ExistingAlbum(
        album_id=album_id,
        album_artist=album_artist,
        album=album,
        year=None,
        track_count=1,
        format=None,
        bitrate_kbps=None,
        folder="/lib/x",
    )


def _dup_prompt(existing: list[ExistingAlbum] | None = None) -> DuplicatePrompt:
    return DuplicatePrompt(
        album_index=0,
        incoming=IncomingAlbum(
            album_artist="A",
            album="B",
            year=None,
            track_count=1,
            format=None,
            bitrate_kbps=None,
            folder="/x",
            has_current_art=False,
        ),
        existing=[_existing()] if existing is None else existing,
    )


def _library(tmp_path: Path, albums: list[tuple[str, str]]) -> tuple[LibraryHandle, list[int]]:
    """A real beets library holding ``albums`` as (albumartist, album), in order.

    Returns the handle plus the ids beets assigned, so a test can pin the
    id-REUSE case (an id that exists but names something else) instead of
    assuming which rowid an album got.
    """
    lib = build_library(str(tmp_path / "library.db"), str(tmp_path / "music"))
    ids: list[int] = []
    for i, (artist, album) in enumerate(albums):
        beets_album = lib.add_album([Item(albumartist=artist, album=album, title=f"t{i}", track=1)])
        beets_album.store()
        ids.append(_require_id(beets_album.id))
    return make_test_handle(lib, beets_dir_for(tmp_path)), ids


def _outcome(status: AlbumOutcomeStatus, album_id: int | None = None) -> AlbumOutcome:
    return AlbumOutcome(
        album_index=0,
        folder="/x",
        artist="A",
        album="B",
        recommendation=Recommendation.strong,
        confidence=99.0,
        status=status,
        album_id=album_id,
    )


def _no_library() -> LibraryHandle:
    """The default getter: raises if the runner reads the library at all.

    Only two shapes need a library read — an enforced ``skip_new`` and a
    ``replace`` whose banked prompt listed existing albums — so on every other
    row this is a real assertion rather than a stub: if a change starts reading
    it on the apply/asis/astracks/keep_both/merge paths, that row FAILS (the
    raise lands in _drain's catch-all) instead of passing for a new reason.
    """
    raise RuntimeError("this row must resolve without reading the library")


def _make_runner(
    bank_dir: Path,
    reg: ImportJobRegistry,
    library: Callable[[], LibraryHandle] = _no_library,
) -> BankApplyRunner:
    return BankApplyRunner(
        bank_dir=bank_dir,
        import_registry=reg,
        library=library,
        poll_interval=0.01,
        busy_backoff=0.02,
        idle_poll=0.05,
    )


def _seed_dup_row(
    bank_dir: Path,
    folder: Path,
    duplicate_action: DuplicateAction,
    *,
    prompt: DuplicatePrompt | None = None,
) -> str:
    """A sweep-banked ``needs_dup_resolution`` row decided ``duplicate_action``."""
    item = store.create_item(
        bank_dir,
        folder=str(folder),
        source="sweep",
        reason="needs_dup_resolution",
        fingerprint=folder_fingerprint(folder),
        duplicate=_dup_prompt() if prompt is None else prompt,
    )
    store.decide_item(
        bank_dir, item.id, BankDecision(action="duplicate", duplicate_action=duplicate_action)
    )
    return item.id


# ----- directive_for (pure) -----


def _candidate_with_options(release_ids: list[str | None]) -> Candidate:
    change = AlbumChange(artist="A", album="B", year=None, label=None, country=None, media=None)
    return Candidate(
        confidence=80.0,
        recommendation=Recommendation.medium,
        data_source="MusicBrainz",
        data_url=None,
        cover_after_url=None,
        has_current_art=False,
        changed_fields=[],
        album_before=change,
        album_after=change,
        tracks=[],
        missing=[],
        unmatched=[],
        options=[
            CandidateOption(
                index=i,
                confidence=80.0,
                data_source="MusicBrainz",
                disambiguation=None,
                release_id=rid,
            )
            for i, rid in enumerate(release_ids)
        ],
    )


def _queued_item(
    decision: BankDecision,
    *,
    parked: ParkedAlbum | None = None,
    duplicate: DuplicatePrompt | None = None,
    reason: BankReason | None = None,
) -> BankItem:
    # A sweep-banked duplicate row carries BOTH payloads (the prompt to decide
    # on, the candidate to pin), so the reason cannot be inferred from parked
    # alone — pass it explicitly for that shape.
    if reason is None:
        reason = (
            "needs_review"
            if parked is not None
            else ("needs_dup_resolution" if duplicate is not None else "no_match")
        )
    now = datetime.now(UTC)
    return BankItem(
        id="a" * 32,
        folder="/x/A",
        source="sweep",
        reason=reason,
        parked=parked,
        duplicate=duplicate,
        fingerprint="f" * 64,
        status="queued",
        decided=decision,
        banked_at=now,
        decided_at=now,
    )


def test_directive_for_apply_picks_decided_options_release_id() -> None:
    parked = ParkedAlbum(
        album_index=0, folder="/x/A", candidate=_candidate_with_options(["rel-0", "rel-1"])
    )
    item = _queued_item(BankDecision(action="apply", candidate_index=1), parked=parked)
    assert directive_for(item) == BankApplyDirective(action="apply", search_id="rel-1")
    # None index = the top candidate; out-of-range falls back to the top too
    # (mirrors _apply_choice's defensive fallback).
    item_top = _queued_item(BankDecision(action="apply"), parked=parked)
    assert directive_for(item_top).search_id == "rel-0"
    item_oob = _queued_item(BankDecision(action="apply", candidate_index=9), parked=parked)
    assert directive_for(item_oob).search_id == "rel-0"


def test_directive_for_apply_without_stored_id_is_unpinned() -> None:
    parked = ParkedAlbum(album_index=0, folder="/x/A", candidate=_candidate_with_options([None]))
    item = _queued_item(BankDecision(action="apply"), parked=parked)
    assert directive_for(item) == BankApplyDirective(action="apply", search_id=None)


def test_directive_for_duplicate_and_passthroughs() -> None:
    # Today's sweep-banked dup row: both payloads, so the WHOLE directive is
    # pinned here — action, the banked release id, and the resolution.
    dup = _queued_item(
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new),
        parked=ParkedAlbum(
            album_index=0, folder="/x/A", candidate=_candidate_with_options(["rel-0", "rel-1"])
        ),
        duplicate=_dup_prompt(),
        reason="needs_dup_resolution",
    )
    # replace_existing is EMPTY here: the whole-directive equality would pass
    # either way if the field defaulted to the prompt's list, so the skip_new
    # arm is where "only replace carries the collision" is actually pinned.
    assert directive_for(dup) == BankApplyDirective(
        action="duplicate",
        search_id="rel-0",
        duplicate_action=DuplicateAction.skip_new,
        replace_existing=[],
    )
    assert directive_for(_queued_item(BankDecision(action="asis"))).action == "asis"
    assert directive_for(_queued_item(BankDecision(action="astracks"))).action == "astracks"


def test_directive_for_replace_carries_the_banked_existing_albums() -> None:
    # THE replace enforcement seam: beets' own re-detection keys on the chosen
    # release's albumartist+album and can miss entirely, so the directive
    # carries the collision the BANKED prompt recorded — by identity, not by a
    # bare id (ids are reused rowids; the session re-checks at trash time).
    stored = [_existing(7), _existing(9, album_artist="C", album="D")]
    item = _queued_item(
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.replace),
        duplicate=_dup_prompt(stored),
    )
    directive = directive_for(item)
    assert directive.replace_existing == stored


def test_directive_for_replace_without_a_prompt_carries_nothing() -> None:
    # Invariant 4: the up-front-resolver flow decides a collision that was
    # never banked (no prompt on the row), so there is nothing stored to
    # enforce — empty, never "trash whatever beets finds".
    item = _queued_item(
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.replace),
        parked=ParkedAlbum(
            album_index=0, folder="/x/A", candidate=_candidate_with_options(["rel-0"])
        ),
    )
    assert directive_for(item).replace_existing == []


def test_duplicate_directive_pins_selected_release() -> None:
    # "decide once": a duplicate decision on a parked candidate row pins the
    # selected option's release_id so the apply imports the chosen release AND
    # resolves the collision in one pass.
    parked = ParkedAlbum(
        album_index=0, folder="/x/A", candidate=_candidate_with_options(["rel-0", "rel-1"])
    )
    item = _queued_item(
        BankDecision(
            action="duplicate", duplicate_action=DuplicateAction.replace, candidate_index=1
        ),
        parked=parked,
    )
    directive = directive_for(item)
    assert directive.action == "duplicate"
    assert directive.search_id == "rel-1"
    assert directive.duplicate_action == DuplicateAction.replace


def test_duplicate_directive_unpinned_when_no_parked() -> None:
    # A LEGACY dup row — banked before the sweep stored its matched release, or
    # banked from a task that had no match to store — has no id to pin and
    # stays honestly unpinned: its apply re-runs the lookup. Such rows drain by
    # user decision; nothing back-fills them.
    item = _queued_item(
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new),
        duplicate=_dup_prompt(),
    )
    directive = directive_for(item)
    assert directive.action == "duplicate"
    assert directive.search_id is None
    assert directive.duplicate_action == DuplicateAction.skip_new
    assert directive.replace_existing == []  # not a replace: nothing to trash


# ----- the runner -----


def test_drains_queued_row_to_done_with_album_id(tmp_path: Path) -> None:
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=77)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    calls: list[tuple[str | list[str], ImportOptions | None, ImportOrigin]] = []
    real_start = reg.start

    def spy_start(
        source: str | list[str],
        *,
        options: ImportOptions | None = None,
        origin: ImportOrigin = "manual",
        directive: BankApplyDirective | None = None,
        run: PendingRun | None = None,
    ) -> str:
        calls.append((source, options, origin))
        return real_start(source, options=options, origin=origin, directive=directive, run=run)

    reg.start = spy_start  # type: ignore[method-assign]  # test spy delegates to the real start

    runner = _make_runner(bank, reg)
    runner.start()  # the startup kick IS the first loop pass: no poke needed
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "done",
        )
        assert item is not None
        assert item.album_id == 77
        assert item.error is None
        assert item.resolved_at is not None
        assert fake.received_directive is not None
        assert fake.received_directive.action == "asis"
        # The apply IS an import: through the slot, origin bank_apply, default
        # operation (the worker's in-library guard force-corrects to move when
        # the folder lives under the library root).
        assert calls == [
            (
                str(_bank(tmp_path).parent / "swept" / "Album"),
                ImportOptions(operation="default"),
                "bank_apply",
            )
        ]
    finally:
        runner.stop()


def test_fifo_order_is_decided_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=1)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder_a = _folder(tmp_path, "A")
    folder_b = _folder(tmp_path, "B")
    item_a = store.create_item(
        bank,
        folder=str(folder_a),
        source="sweep",
        reason="no_match",
        fingerprint=folder_fingerprint(folder_a),
    )
    item_b = store.create_item(
        bank,
        folder=str(folder_b),
        source="sweep",
        reason="no_match",
        fingerprint=folder_fingerprint(folder_b),
    )
    times = iter(
        [
            datetime(2026, 6, 12, 12, 0, 1, tzinfo=UTC),  # A decided LATER
            datetime(2026, 6, 12, 12, 0, 0, tzinfo=UTC),  # B decided EARLIER
        ]
    )
    # Scoped: the runner's own set_status timestamps need the real clock, and a
    # bare ``monkeypatch.undo()`` would also undo conftest's pin of the activity
    # folder, so the job below would write its history into the dev checkout.
    with monkeypatch.context() as clock:
        clock.setattr(store, "_now", lambda: next(times))
        store.decide_item(bank, item_a.id, BankDecision(action="asis"))
        store.decide_item(bank, item_b.id, BankDecision(action="asis"))

    order: list[str | list[str]] = []
    real_start = reg.start

    def spy_start(
        source: str | list[str],
        *,
        options: ImportOptions | None = None,
        origin: ImportOrigin = "manual",
        directive: BankApplyDirective | None = None,
        run: PendingRun | None = None,
    ) -> str:
        order.append(source)
        return real_start(source, options=options, origin=origin, directive=directive, run=run)

    reg.start = spy_start  # type: ignore[method-assign]

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        _poll(lambda: len(order), lambda n: n >= 2)
        assert order == [str(folder_b), str(folder_a)]  # decided_at order, not banked
    finally:
        runner.stop()


def test_stale_fingerprint_applies_nothing(tmp_path: Path) -> None:
    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    (folder / "02 New.mp3").write_bytes(b"y" * 32)  # the folder changed after banking

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "stale",
        )
        assert item is not None
        assert item.error is not None
        assert "changed" in item.error
        assert fake.validate_calls == []  # the import was never started
    finally:
        runner.stop()


def test_missing_folder_goes_stale(tmp_path: Path) -> None:
    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    ghost = tmp_path / "swept" / "Ghost"
    item = store.create_item(
        bank, folder=str(ghost), source="sweep", reason="no_match", fingerprint="f" * 64
    )
    store.decide_item(bank, item.id, BankDecision(action="asis"))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item.id),
            lambda i: i is not None and i.status == "stale",
        )
        assert got is not None
        assert got.error is not None
        assert "no longer exists" in got.error
        assert fake.validate_calls == []
    finally:
        runner.stop()


def test_unanticipated_duplicate_fails_with_guidance(tmp_path: Path) -> None:
    # The run's feed shows needs_dup_resolution (the session SKIPped rather
    # than auto-resolving): the row fails with re-decide guidance, and a
    # duplicate decision IS re-postable on a failed row (store._DECIDABLE).
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert item is not None
        assert item.error is not None
        assert "duplicate" in item.error
    finally:
        runner.stop()
    requeued = store.decide_item(
        bank, item_id, BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new)
    )
    assert requeued is not None
    assert requeued.status == "queued"


def test_skip_new_short_circuits_the_import_when_the_copy_survives(tmp_path: Path) -> None:
    # THE enforcement: "keep my copy, import nothing" must not depend on beets
    # re-finding the collision. The banked prompt named library album 1, that
    # album is still there and still itself, so NO import is started at all —
    # previously the run went ahead and a re-detection miss imported the album
    # the user had just refused, reporting done.
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=99)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.skip_new, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        # Poll to a TERMINAL status first: asserting "the import never ran"
        # against a row still in flight would pass for the wrong reason.
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.album_id is None  # nothing landed, by the user's choice
        assert got.error is None  # invariant 8: done rows carry no message
        assert got.resolved_at is not None
        assert fake.validate_calls == []  # the import was never started
        assert fake.received_directive is None
    finally:
        runner.stop()


def test_skip_new_imports_when_the_stored_id_names_a_different_album(tmp_path: Path) -> None:
    # The id-REUSE case, and why presence alone is not enough: beets album ids
    # are SQLite rowids and get reused after a delete, so id 1 exists but is
    # now somebody else's album. The collision the user decided about is gone,
    # so enforcing "skip" against a stranger would be wrong — the import runs.
    handle, ids = _library(tmp_path, [("Someone", "Else")])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank,
        _folder(tmp_path),
        DuplicateAction.skip_new,
        # Same id, different album: only the identity check separates these.
        prompt=_dup_prompt([_existing(ids[0])]),
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert len(fake.validate_calls) == 1  # the import DID run
        assert fake.received_directive is not None
        assert fake.received_directive.duplicate_action is DuplicateAction.skip_new
    finally:
        runner.stop()


def test_skip_new_without_a_banked_prompt_keeps_the_hook_path(tmp_path: Path) -> None:
    # Invariant 4: the up-front-resolver flow posts a duplicate decision on a
    # needs_review row whose collision was never banked. There is no stored id
    # to verify, so today's trust-the-hook path stands — and the raising
    # default getter proves the library is not read at all on that path.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item = store.create_item(
        bank,
        folder=str(folder),
        source="sweep",
        reason="needs_review",
        fingerprint=folder_fingerprint(folder),
        parked=ParkedAlbum(
            album_index=0, folder=str(folder), candidate=_candidate_with_options(["rel-0"])
        ),
    )
    store.decide_item(
        bank, item.id, BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new)
    )

    runner = _make_runner(bank, reg)  # _no_library: any read raises -> failed
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item.id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert len(fake.validate_calls) == 1
    finally:
        runner.stop()


def test_skip_new_with_an_empty_existing_list_keeps_the_hook_path(tmp_path: Path) -> None:
    # An empty stored list means "none survive", NEVER "collision confirmed" —
    # reading it the other way would refuse every import on a prompt that
    # listed nothing. Same raising getter: no stored id, no library read.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.skip_new, prompt=_dup_prompt([])
    )

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert len(fake.validate_calls) == 1
    finally:
        runner.stop()


def test_skip_new_on_a_deleted_folder_goes_stale_not_done(tmp_path: Path) -> None:
    # WHERE the enforcement sits is behavior, not tidiness. The banked copy
    # survives, so the short-circuit would resolve this row "done" — but the
    # folder it was banked from is gone, and "done" on a vanished folder claims
    # a decision was carried out about something that no longer exists. Hoisting
    # the enforcement block above the staleness checks passes every other gate
    # and silently swallows this case; this test is what fails.
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_dup_row(
        bank, folder, DuplicateAction.skip_new, prompt=_dup_prompt([_existing(ids[0])])
    )
    for child in folder.iterdir():
        child.unlink()
    folder.rmdir()

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed", "stale"),
        )
        assert got is not None
        assert got.status == "stale"
        assert got.error is not None
        assert "no longer exists" in got.error
        assert fake.validate_calls == []
    finally:
        runner.stop()


def test_skip_new_on_a_changed_folder_goes_stale_not_done(tmp_path: Path) -> None:
    # The second half of the placement pin: the folder is still there but no
    # longer what was banked, so the row is stale — the user decided about
    # different contents. Same hoist, same silent "done" if the block moves up.
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_dup_row(
        bank, folder, DuplicateAction.skip_new, prompt=_dup_prompt([_existing(ids[0])])
    )
    (folder / "02 New.mp3").write_bytes(b"y" * 32)

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed", "stale"),
        )
        assert got is not None
        assert got.status == "stale"
        assert got.error is not None
        assert "changed" in got.error
        assert fake.validate_calls == []
    finally:
        runner.stop()


def test_merge_that_never_merged_fails_honestly(tmp_path: Path) -> None:
    # A merge cannot be enforced after the fact: beets performs it INSIDE the
    # duplicate hook, and here the hook never fired (no needs_dup_resolution on
    # the feed) while an album still landed. That is "imported as a second
    # copy, nothing merged" — reporting it done would claim a merge that never
    # happened, and "decide again" would import a third copy.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.album_id is None
        assert got.error is not None
        assert "second copy" in got.error
        assert "third time" in got.error  # steers away from a blind retry
        assert "Duplicates page" in got.error
        # ...and the banner must not contradict that error with its own
        # "decide again to retry" headline. Deciding again is NOT the
        # recovery here; removing one of the two copies is, and
        # ``remove_duplicate`` is what puts the Duplicates link on the row.
        assert got.error_recovery == "remove_duplicate"
    finally:
        runner.stop()


def test_merge_that_imported_nothing_keeps_its_decide_again_error(tmp_path: Path) -> None:
    # The honest-failure arm is scoped to "an album LANDED but was not merged".
    # A merge run that imported nothing at all is the ordinary transient
    # failure, and must keep its own decide-again wording — widening the merge arm
    # to every un-merged run would tell the user to go delete a copy that does
    # not exist.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.skipped)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.error is not None
        assert "imported nothing" in got.error
        # The recovery control: widening the ``remove_duplicate`` arm past
        # landed-a-second-copy would hide "decide again" from a row whose only
        # recovery IS deciding again, and point it at the Duplicates page for a
        # copy that does not exist.
        assert got.error_recovery == "decide_again"
    finally:
        runner.stop()


def test_a_row_needing_another_recovery_resets_to_decide_again_after_a_redecide(
    tmp_path: Path,
) -> None:
    # error_recovery describes THIS failure, not the row forever. A merge that
    # landed a second copy parks ``remove_duplicate``; the user removes a copy
    # and decides again, and the next transition must rewrite it — a row stuck
    # there would permanently hide the banner's retry guidance from every later
    # failure, and keep offering a Duplicates link nothing needs.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_dup_row(bank, folder, DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        failed = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert failed is not None
        assert failed.error_recovery == "remove_duplicate"
    finally:
        runner.stop()

    # Re-decide as a plain apply — the row's own copy is now the one to keep.
    store.decide_item(bank, item_id, BankDecision(action="asis"))
    runner = _make_runner(bank, reg)
    runner.start()
    try:
        done = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert done is not None
        assert done.status == "done"
        assert done.error_recovery == "decide_again"
    finally:
        runner.stop()


def test_a_stopped_merge_apply_is_failed_not_done(tmp_path: Path) -> None:
    # Merge is the one duplicate action with an abort point AFTER the hook:
    # keep_both and replace answer beets and the album lands, merge re-enters
    # choose_match where the stop aborts. The hook's needs_dup_resolution
    # outcome is already on the feed by then, so reading it as "the merge ran"
    # reported done with the old copy alone in the library and the bank row gone.
    fake = FakeImportRunner(duplicates=[_dup_prompt()])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        job_id = _poll(lambda: reg.active_status().job_id, lambda j: j is not None)
        assert job_id is not None
        _poll(lambda: reg.state(job_id).awaiting_decision, lambda v: v is True)
        reg.request_stop(job_id)

        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert (got.status, got.album_id, got.error_recovery) == (
            "failed",
            None,
            "decide_again",
        )
        assert got.error == "the apply was stopped - decide again to retry"
    finally:
        runner.stop()


def test_a_merge_apply_that_resolved_nothing_is_failed_not_done(tmp_path: Path) -> None:
    # The no-stop twin: the merged task resolved zero candidates and beets
    # SKIPped it, so the feed carries the hook's outcome and no album id. Same
    # verdict, and the error names the ordinary transient cause.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert (got.status, got.album_id, got.error_recovery) == (
            "failed",
            None,
            "decide_again",
        )
        assert (
            got.error
            == "the apply imported nothing (the lookup may have failed transiently) - decide again"
        )
    finally:
        runner.stop()


def test_merge_is_done_when_the_resolution_hook_ran(tmp_path: Path) -> None:
    # The control arm, and it must carry BOTH halves of a real merge: the
    # hook's evidence on the feed AND a landed album id (beets' merge rebuilds
    # the combined album and imports it, so it lands one). With only the dup
    # outcome the honest-failure arm never even reaches its
    # ``not dup_resolution_ran`` clause — the id check short-circuits first, and
    # deleting that clause would go unnoticed.
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution),
            _outcome(AlbumOutcomeStatus.applied, album_id=55),
        ]
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.merge)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.error is None
    finally:
        runner.stop()


def test_replace_that_replaced_nothing_fails_honestly(tmp_path: Path) -> None:
    # The mirror of the merge arm, for the one replace shape that trashes
    # nothing: every banked copy has gone (here the stored id was REUSED and now
    # names a stranger), so the session's seed logs "left in place" and moves
    # nothing, while beets' own re-detection missed too (no needs_dup_resolution
    # on the feed) and an album still landed. Reporting done would render
    # "Replaced - the old copy was moved to Trash": a false claim about a
    # destructive step that never happened.
    handle, ids = _library(tmp_path, [("Someone", "Else")])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.album_id is None  # not a "the apply landed THIS" success
        assert got.error is not None
        assert "not moved to Trash" in got.error
        assert "another copy" in got.error  # steers away from a blind retry
        assert "Duplicates page" in got.error
        # The album really is in the library, so the banner must not offer
        # "decide again to retry" — the second row whose recovery is removing a
        # copy, not re-deciding.
        assert got.error_recovery == "remove_duplicate"
    finally:
        runner.stop()


def test_a_replace_that_could_not_reach_trash_fails_the_row_with_its_own_sentence(
    tmp_path: Path,
) -> None:
    # The session answered beets SKIP because the old copy was not disposed of,
    # so nothing was imported. Without the note this row reads DONE —
    # ``_classify_duplicate``'s "the resolution ran" arm cannot tell a Replace
    # that happened from one that refused, and the note is the only thing that
    # can. Retryable: the recovery IS deciding again once Trash works.
    note = "Replace failed while moving the old copy to Trash. Nothing was imported."
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution),
            _outcome(AlbumOutcomeStatus.needs_dup_resolution).model_copy(update={"note": note}),
        ]
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.error == note
        assert got.album_id is None
        assert got.error_recovery == "decide_again"
    finally:
        runner.stop()


_STALE_CONSENT = "The library changed since this was set aside. Decide again."


def test_a_published_prompt_refreshes_the_failed_rows_collision(tmp_path: Path) -> None:
    """A stale-consent refusal must leave the row DECIDABLE INTO SOMETHING ELSE.

    MEASURED by the security seat: deciding again re-queued the row with the
    same stored prompt, the next apply rebuilt the same consent set from it and
    refused identically — a loop with no exit but a rescan, which clears the
    prompt entirely and removes the bound the refusal exists to enforce.

    So the refusing session publishes the collision it saw and the runner writes
    it onto the row it is failing. The stored prompt here named album 1 alone;
    the live one names 1 AND 2, which is exactly the difference that refused the
    apply, and it is what the next decision is made against.
    """
    handle, ids = _library(tmp_path, [("A", "B"), ("A", "B")])
    live = _dup_prompt([_existing(ids[0]), _existing(ids[1])])
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution).model_copy(
                update={"note": _STALE_CONSENT}
            )
        ],
        published_duplicates=[live],
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.error == _STALE_CONSENT
        assert got.error_recovery == "decide_again"
        assert got.duplicate is not None
        assert [e.album_id for e in got.duplicate.existing] == [ids[0], ids[1]], (
            "the row still carries the prompt that refused it, so deciding again refuses again"
        )
    finally:
        runner.stop()


def test_a_refusal_without_a_published_prompt_leaves_the_stored_one(tmp_path: Path) -> None:
    """The control: only a PUBLISHED prompt rewrites the row.

    Same failure, same note channel, no published prompt — the refusals whose
    cause is external (no Trash folder, unreadable copy) have nothing new to
    say about the collision, and overwriting the banked prompt from every run
    would lose what the user was originally shown.
    """
    handle, ids = _library(tmp_path, [("A", "B")])
    note = "Replace failed while moving the old copy to Trash. Nothing was imported."
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution).model_copy(update={"note": note})
        ]
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    stored = _dup_prompt([_existing(ids[0])])
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.replace, prompt=stored)

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.error == note
        assert got.duplicate == stored, "an unrelated refusal rewrote the banked prompt"
    finally:
        runner.stop()


def test_a_successful_apply_leaves_the_stored_prompt_alone(tmp_path: Path) -> None:
    """The second control: a row that SUCCEEDED has nothing left to decide.

    Same published prompt as the refusal above, but the apply landed the album.
    Writing the collision onto a ``done`` row would park a question on a row the
    Review page is finished with, so the write is gated on the status the runner
    is about to set, not on who published what.
    """
    handle, ids = _library(tmp_path, [("A", "B"), ("A", "B")])
    live = _dup_prompt([_existing(ids[0]), _existing(ids[1])])
    fake = FakeImportRunner(
        applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)],
        published_duplicates=[live],
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    stored = _dup_prompt([_existing(ids[0])])
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.replace, prompt=stored)

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.duplicate == stored, "a successful apply rewrote the banked prompt"
    finally:
        runner.stop()


def test_replace_is_done_when_a_banked_copy_still_survives(tmp_path: Path) -> None:
    # THE control for the arm above, identical in every other respect: an album
    # landed, the hook never ran, the prompt listed a stored id — the ONLY
    # difference is that the copy is still there, so the session's seed trashes
    # it and "Replaced" is the truth. Deleting the pre-check conjunct from
    # _classify_duplicate would fail this row instead.
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.album_id == 55
        assert got.error is None
    finally:
        runner.stop()


def test_replace_without_stored_entries_keeps_todays_path(tmp_path: Path) -> None:
    # No stored evidence, no verdict: a prompt that listed no existing album has
    # nothing to be "gone", so the row resolves exactly as it did before —
    # reading an empty list as "the copies vanished" would fail every such
    # replace. The raising getter proves no library read happens on that shape.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=55)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([])
    )

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.album_id == 55
        assert got.error is None
    finally:
        runner.stop()


def test_replace_is_done_when_the_resolution_hook_ran(tmp_path: Path) -> None:
    # The other control: beets DID find the collision and answered it with the
    # banked action, so the replacement is beets' own and the vanished stored id
    # says nothing about it. Scopes the honest-failure arm to the runs where
    # nothing resolved the duplicate at all.
    handle, ids = _library(tmp_path, [("Someone", "Else")])
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution),
            _outcome(AlbumOutcomeStatus.applied, album_id=55),
        ]
    )
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(
        bank, _folder(tmp_path), DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "done"
        assert got.error is None
    finally:
        runner.stop()


def test_duplicate_decision_pins_banked_release_end_to_end(tmp_path: Path) -> None:
    # The whole seam, store -> directive_for -> registry -> runner: a dup row
    # banked WITH its matched release drives the import run's search_id to that
    # release. The dup screen posts no candidate_index, so this is the
    # index-less resolution (options[0]) the sweep actually stores.
    # A REAL library, because a replace row with stored entries now reads it
    # before the import (``_replace_targets_are_gone``); the copy survives here,
    # so the pre-check answers False and classification is unaffected.
    handle, ids = _library(tmp_path, [("A", "B")])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item = store.create_item(
        bank,
        folder=str(folder),
        source="sweep",
        reason="needs_dup_resolution",
        fingerprint=folder_fingerprint(folder),
        parked=ParkedAlbum(
            album_index=0,
            folder=str(folder),
            candidate=_candidate_with_options(["mbid-banked", "mbid-other"]),
        ),
        duplicate=_dup_prompt([_existing(ids[0])]),
    )
    store.decide_item(
        bank, item.id, BankDecision(action="duplicate", duplicate_action=DuplicateAction.replace)
    )

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item.id),
            lambda i: i is not None and i.status == "done",
        )
        assert got is not None
        assert fake.received_directive is not None
        assert fake.received_directive.action == "duplicate"
        assert fake.received_directive.duplicate_action is DuplicateAction.replace
        # THE pin: the banked release, not a re-run lookup's top candidate.
        assert fake.received_directive.search_id == "mbid-banked"
        # ...and the collision the prompt recorded rides along, so the session
        # can trash the old copy even when beets' re-detection never fires.
        assert fake.received_directive.replace_existing == [_existing(ids[0])]
    finally:
        runner.stop()


def test_failed_import_is_recorded_as_a_decide_again_failure(tmp_path: Path) -> None:
    fake = FakeImportRunner(fail_with="boom")
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert item is not None
        assert item.error == "boom"
    finally:
        runner.stop()
    # Decide again per the as-built store: a failed row accepts a new decision.
    requeued = store.decide_item(bank, item_id, BankDecision(action="asis"))
    assert requeued is not None
    assert requeued.status == "queued"


def test_a_crashing_row_records_a_decide_again_failure(tmp_path: Path) -> None:
    # The drain's per-row catch-all writes only `error=_row_error(exc)` and
    # LEANS on `set_status(error_recovery="decide_again")`'s default — as does
    # the _UNCONFIRMED write. Every other asserting test passes the value
    # explicitly, so nothing observed that default and changing it was
    # invisible. A row that crashed mid-apply is precisely one whose recovery IS
    # deciding again, so the banner must keep its retry headline — and must not
    # send it to Duplicates or blame a folder that answered fine.
    def exploding_library() -> LibraryHandle:
        raise RuntimeError("the library could not be opened")

    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    # A skip_new row with a banked collision is the shape that reads the
    # library, so the stubbed getter raises INSIDE _apply_one.
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.skip_new)

    runner = _make_runner(bank, reg, exploding_library)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert got is not None
        assert got.error == "the library could not be opened"
        assert got.error_recovery == "decide_again"
        assert fake.validate_calls == []  # it crashed before starting anything
    finally:
        runner.stop()


def test_apply_without_album_id_fails_honestly(tmp_path: Path) -> None:
    # The job finished but nothing landed (e.g. a pinned id resolved nothing,
    # the session SKIPped): apply/asis rows must FAIL, never claim done.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.skipped)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert item is not None
        assert item.error is not None
        assert "no library album" in item.error
    finally:
        runner.stop()


def test_duplicate_decision_without_dup_evidence_fails(tmp_path: Path) -> None:
    # A transient lookup failure: the re-lookup returned zero candidates, the
    # session SKIPped (skipped outcome, no dup prompt ever surfaced), the job
    # still finished phase=done. NOTHING was imported and the duplicate
    # resolution never ran - the row must fail retryably, never claim done.
    #
    # Reached through the NONE-SURVIVE seam on purpose: the library is real but
    # empty, so the banked album 1 is gone and the enforced skip_new declines to
    # short-circuit. That is what lets the run happen at all — with a surviving
    # copy this row would resolve done without importing.
    handle, _ = _library(tmp_path, [])
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.skipped)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.skip_new)

    runner = _make_runner(bank, reg, lambda: handle)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed"),
        )
        assert got is not None
        assert got.status == "failed"
        assert got.error is not None
        assert "imported nothing" in got.error
        assert len(fake.validate_calls) == 1  # the import really did run
    finally:
        runner.stop()
    # Retryable: a failed row accepts a fresh duplicate decision.
    requeued = store.decide_item(
        bank, item_id, BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new)
    )
    assert requeued is not None
    assert requeued.status == "queued"


def test_duplicate_decision_done_when_album_landed_without_prompt(tmp_path: Path) -> None:
    # The library copy vanished between banking and apply: no dup prompt
    # surfaces, the album just imports. The landed album id IS positive
    # evidence - done, carrying the id.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=33)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item = store.create_item(
        bank,
        folder=str(folder),
        source="sweep",
        reason="needs_dup_resolution",
        fingerprint=folder_fingerprint(folder),
        duplicate=_dup_prompt(),
    )
    store.decide_item(
        bank, item.id, BankDecision(action="duplicate", duplicate_action=DuplicateAction.keep_both)
    )

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item.id),
            lambda i: i is not None and i.status == "done",
        )
        assert got is not None
        assert got.status == "done"
        assert got.album_id == 33
    finally:
        runner.stop()


def test_astracks_without_applied_outcome_fails(tmp_path: Path) -> None:
    # The astracks re-lookup hit network trouble: the session emitted a
    # skipped outcome and the job finished done with zero applied outcomes.
    # No singleton ever imported - failed with re-decide guidance, not done.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.skipped)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path), BankDecision(action="astracks"))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert item is not None
        assert item.status == "failed"
        assert item.error is not None
        assert "imported nothing" in item.error
    finally:
        runner.stop()


def test_astracks_done_without_album_id(tmp_path: Path) -> None:
    # Singleton imports create no album entity: done with album_id None.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path), BankDecision(action="astracks"))

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "done",
        )
        assert item is not None
        assert item.album_id is None
    finally:
        runner.stop()


def test_defers_while_gate_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=5)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    monkeypatch.setattr("app.lyrics_jobs.registry.lyrics_backfill_active", lambda: True)
    runner = _make_runner(bank, reg)
    runner.start()
    try:
        time.sleep(0.2)
        assert fake.validate_calls == []  # never started while the gate is shut
        item = store.get_item(bank, item_id)
        assert item is not None
        assert item.status == "queued"  # not even claimed
        monkeypatch.setattr("app.lyrics_jobs.registry.lyrics_backfill_active", lambda: False)
        done = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "done",
        )
        assert done is not None
        assert done.album_id == 5
    finally:
        runner.stop()


def test_slot_toctou_requeues_and_retries(tmp_path: Path) -> None:
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=5)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    real_start = reg.start
    calls = {"n": 0}

    def flaky_start(
        source: str | list[str],
        *,
        options: ImportOptions | None = None,
        origin: ImportOrigin = "manual",
        directive: BankApplyDirective | None = None,
        run: PendingRun | None = None,
    ) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("an import is already running")
        return real_start(source, options=options, origin=origin, directive=directive, run=run)

    reg.start = flaky_start  # type: ignore[method-assign]

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "done",
        )
        assert item is not None
        assert calls["n"] == 2  # reverted to queued, backed off, retried
    finally:
        runner.stop()


def test_a_folder_rebanked_while_its_row_applies_survives_a_lost_slot(tmp_path: Path) -> None:
    # The defer's twin of the claim race below. slskd's drain re-banks a folder
    # (decisions #76) while its row is ``applying``, and then ``start`` loses
    # the slot. The defer must be a compare-and-set: a blind "queued" onto the
    # re-banked row makes a queued row with no decision, which every read and
    # the FIFO pick refuse, so the whole apply queue stops.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=9)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder_a = _folder(tmp_path, "A")
    raced_id = _seed_queued(bank, folder_a)  # decided first: the FIFO head
    other_id = _seed_queued(bank, _folder(tmp_path, "B"))

    real_start = reg.start
    calls = {"n": 0}

    def rebank_then_lose_the_slot(
        source: str | list[str],
        *,
        options: ImportOptions | None = None,
        origin: ImportOrigin = "manual",
        directive: BankApplyDirective | None = None,
        run: PendingRun | None = None,
    ) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            claimed = store.get_item(bank, raced_id)
            assert claimed is not None
            assert claimed.status == "applying"  # the window is real
            store.upsert_by_folder(
                bank,
                folder=str(folder_a),
                source="inbox",
                reason="no_match",
                fingerprint="0" * 64,
            )
            raise RuntimeError("an import is already running")
        return real_start(source, options=options, origin=origin, directive=directive, run=run)

    reg.start = rebank_then_lose_the_slot  # type: ignore[method-assign]

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        done = _poll(
            lambda: store.get_item(bank, other_id),
            lambda i: i is not None and i.status == "done",
        )
        assert done is not None
        assert done.status == "done"  # the next queued row still applied
        raced_row = store.get_item(bank, raced_id)
        assert raced_row is not None
        assert raced_row.status == "needs_review"  # the re-bank survived
        assert raced_row.decided is None
        assert raced_row.source == "inbox"
    finally:
        runner.stop()


def test_claim_race_skips_rebanked_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The history-loss race: between the FIFO pick and the queued->applying
    # claim, the folder is re-banked (upsert resets the row to needs_review,
    # decided=None). The CAS claim must refuse - a blind overwrite would
    # persist applying+decided=None, a row the BankItem validator rejects on
    # every later read (silent permanent loss) - and the drain must move on
    # to the next queued row, never crash.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=9)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder_a = _folder(tmp_path, "A")
    folder_b = _folder(tmp_path, "B")
    raced_id = _seed_queued(bank, folder_a)  # decided first: the FIFO head
    other_id = _seed_queued(bank, folder_b)

    raced = {"done": False}

    def racing_gate(import_registry: ImportJobRegistry, swap_lock: asyncio.Lock | None) -> bool:
        # Fires between next_queued (the pick) and the claim: re-bank row A
        # exactly like a sweep upsert would (changed fingerprint -> reset).
        if not raced["done"]:
            raced["done"] = True
            store.upsert_by_folder(
                bank,
                folder=str(folder_a),
                source="sweep",
                reason="no_match",
                fingerprint="0" * 64,
            )
        return import_gate_clear(import_registry, swap_lock)

    monkeypatch.setattr("app.bank.apply_runner.import_gate_clear", racing_gate)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        done = _poll(
            lambda: store.get_item(bank, other_id),
            lambda i: i is not None and i.status == "done",
        )
        assert done is not None
        assert done.status == "done"  # the drain continued
        raced_row = store.get_item(bank, raced_id)
        assert raced_row is not None  # still readable - the row was never lost
        assert raced_row.status == "needs_review"  # the re-bank reset survived
        assert raced_row.decided is None
    finally:
        runner.stop()


def test_drain_survives_next_queued_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A raise from the FIFO pick itself (next_queued) must not kill the drain
    # daemon. There is no row to attach an error to, so the drain logs and keeps
    # going; a queued row still applies on a later pass. Before the fix the raise
    # escaped _drain and every queued row was stranded until a process restart.
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=42)])
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    item_id = _seed_queued(bank, _folder(tmp_path))

    real_next_queued = store.next_queued
    raised = {"done": False}

    def flaky_next_queued(bank_dir: Path) -> BankItem | None:
        if not raised["done"]:
            raised["done"] = True
            raise RuntimeError("transient store read failure")
        return real_next_queued(bank_dir)

    monkeypatch.setattr(store, "next_queued", flaky_next_queued)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "done",
        )
        assert raised["done"]  # the faulty pick actually fired
        assert item is not None
        assert item.status == "done"  # the drain survived it
    finally:
        runner.stop()


def test_stop_is_idempotent(tmp_path: Path) -> None:
    runner = _make_runner(_bank(tmp_path), ImportJobRegistry(runner=FakeImportRunner()))
    runner.start()
    runner.stop()
    runner.stop()  # second stop must not raise


def _done_state(
    *, stopped: bool, albums: "list[ImportAlbumSummary] | None" = None
) -> "ImportJobState":
    """A bank-apply job that ended done, stopped or not, carrying ``albums``."""
    from app.models.import_api import ImportJobState, ImportPhase, ImportProgress

    return ImportJobState(
        job_id="j",
        phase=ImportPhase.done,
        progress=ImportProgress(applied=0, needs_review=0, skipped=0),
        albums=albums or [],
        error=None,
        origin="bank_apply",
        path="/x/A",
        set_aside=0,
        elapsed_seconds=0,
        awaiting_decision=False,
        stopped=stopped,
        # _classify reads the landed evidence and `stopped`, never this — the
        # bank row's verdict does not depend on where the stop landed.
        aborted=stopped,
    )


def _feed_row(status: "ImportAlbumStatus", *, album_id: int | None = None) -> "ImportAlbumSummary":
    """One finished feed row, the shape ``_classify`` reads for evidence."""
    from app.models.import_api import ImportAlbumSummary

    return ImportAlbumSummary(
        index=0,
        folder="/x/A",
        artist="Radiohead",
        album="Kid A",
        recommendation=Recommendation.strong,
        confidence=99.0,
        status=status,
        album_id=album_id,
    )


def test_a_stopped_apply_names_the_stop_not_the_lookup() -> None:
    # The stop endpoint takes any origin, so an apply can end `done` with no
    # landed id. That read as _NO_ALBUM_ERROR — "the release lookup may have
    # returned nothing" — which names a cause that did not happen. The status
    # (failed, decide_again) was already right and stays right.
    item = _queued_item(BankDecision(action="apply"))

    status, error, album_id, recovery = BankApplyRunner._classify(
        item, _done_state(stopped=True), False
    )
    assert (status, album_id, recovery) == ("failed", None, "decide_again")
    assert error == "the apply was stopped - decide again to retry"

    # The control: the same shape on a run that ended on its own still blames
    # the lookup, so the new arm did not widen past the stop.
    _s, control, _a, _r = BankApplyRunner._classify(item, _done_state(stopped=False), False)
    assert control is not None
    assert "release lookup" in control


def test_a_stopped_apply_that_landed_an_album_is_still_done() -> None:
    # ``stopped`` says a stop was ACCEPTED, not that anything was cut short: a
    # stop posted while beets places the last album's files lands the folder.
    # Reading it above the evidence failed a row whose album is in the library
    # and dropped the landed id, so the row lost its "the apply landed THIS"
    # link and re-deciding would re-import a folder whose files have moved.
    from app.models.import_api import ImportAlbumStatus

    item = _queued_item(BankDecision(action="apply"))
    landed = [_feed_row(ImportAlbumStatus.applied, album_id=7)]

    assert BankApplyRunner._classify(item, _done_state(stopped=True, albums=landed), False) == (
        "done",
        None,
        7,
        "decide_again",
    )
    # ...identical to the same state on a run nobody stopped.
    assert BankApplyRunner._classify(item, _done_state(stopped=False, albums=landed), False) == (
        "done",
        None,
        7,
        "decide_again",
    )


def test_a_stopped_astracks_apply_that_landed_reads_exactly_like_an_unstopped_one() -> None:
    # An astracks apply lands singletons, so it carries no album id - its
    # evidence is the applied row itself (M-2: an expansion that starts reaches
    # its last track, stop or not). Both verdicts must match.
    from app.models.import_api import ImportAlbumStatus

    item = _queued_item(BankDecision(action="astracks"))
    applied = [_feed_row(ImportAlbumStatus.applied)]

    stopped = BankApplyRunner._classify(item, _done_state(stopped=True, albums=applied), False)
    ran = BankApplyRunner._classify(item, _done_state(stopped=False, albums=applied), False)
    assert stopped == ran == ("done", None, None, "decide_again")

    # ...and with nothing applied the stop is what the error names, on both the
    # astracks branch and the duplicate one.
    _s, astracks_error, _a, _r = BankApplyRunner._classify(item, _done_state(stopped=True), False)
    assert astracks_error == "the apply was stopped - decide again to retry"
    dup_item = _queued_item(
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.keep_both)
    )
    _s, dup_error, _a, _r = BankApplyRunner._classify(dup_item, _done_state(stopped=True), False)
    assert dup_error == "the apply was stopped - decide again to retry"


def test_a_folder_that_goes_after_the_fingerprint_is_stale_not_a_decide_again_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``reg.start``'s fifth call site needs its own arm for the source refusal.

    Drives the REAL window — the fingerprint answers, then the folder goes, so
    ``validate`` refuses at ``start``. The fake's ``validate`` is a no-op, so it
    borrows the guard's own predicate rather than a canned exception.

    ``fake.validate_calls`` is what separates this from the FileNotFoundError arm
    beside it: there the import is never started. Measured without the arm: the
    row fell to ``_drain``'s blanket ``except`` as ``failed`` + ``decide_again``
    ("The apply failed. Decide again to retry.") plus a logged traceback, for a
    folder that is permanently gone.
    """
    import app.bank.apply_runner as apply_mod
    from app.import_jobs.runner import missing_source_error

    class _CheckingRunner(FakeImportRunner):
        """The real guard's predicate, on the fake's seam."""

        def validate(self, paths: list[str], options: ImportOptions | None = None) -> str | None:
            forgiven = super().validate(paths, options)
            refusal = missing_source_error(paths)
            if refusal is not None:
                raise refusal
            return forgiven

    fake = _CheckingRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)

    def fingerprint_then_remove(path: Path) -> str:
        digest = folder_fingerprint(path)
        shutil.rmtree(path)  # banked, CAS-claimed, unchanged — then gone
        return digest

    monkeypatch.setattr(apply_mod, "folder_fingerprint", fingerprint_then_remove)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("stale", "failed", "done"),
        )
        assert item is not None
        assert item.status == "stale"
        assert item.error == "the banked folder no longer exists - nothing was imported"
        assert fake.validate_calls != []  # the import WAS started; not the fingerprint arm
    finally:
        runner.stop()


_UNREADABLE = "That folder can’t be read. Permission denied."


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the permission bits this test sets")
def test_a_source_that_cannot_be_READ_after_the_fingerprint_keeps_its_own_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A permissions fault must not report as a deleted download.

    The same window as the test above — the fingerprint answers, then
    ``validate`` refuses at ``start`` — for the OTHER shape that refusal covers.
    One constant for both told the operator a folder that is STILL THERE had been
    deleted; that is the defect the errno split exists to remove, reproduced one
    layer up. Measured across three scenarios (removed, unsearchable parent,
    symlink loop), all three read "no longer exists".

    Terminal like its twin, and deliberately NOT deferred: EACCES does not clear
    itself, so a requeue would poll forever. ``fix_folder``, not ``decide_again``:
    the folder is there, so re-deciding IS the recovery, but only once the
    operator has made it readable — a bare "decide again to retry" headline sends
    them back into an identical failure — and it is not ``remove_duplicate``
    either, so no Duplicates link may appear.
    """
    import app.bank.apply_runner as apply_mod
    from app.import_jobs.runner import missing_source_error

    class _CheckingRunner(FakeImportRunner):
        """The real guard's predicate, on the fake's seam."""

        def validate(self, paths: list[str], options: ImportOptions | None = None) -> str | None:
            forgiven = super().validate(paths, options)
            refusal = missing_source_error(paths)
            if refusal is not None:
                raise refusal
            return forgiven

    fake = _CheckingRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)

    def fingerprint_then_lock(path: Path) -> str:
        digest = folder_fingerprint(path)
        path.parent.chmod(0o600)  # banked, CAS-claimed, unchanged — then refused
        return digest

    monkeypatch.setattr(apply_mod, "folder_fingerprint", fingerprint_then_lock)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("stale", "failed", "done"),
        )
        assert item is not None
        assert item.status == "failed"
        assert item.error == _UNREADABLE
        assert item.error_recovery == "fix_folder"
        assert fake.validate_calls != []  # the import WAS started; not the fingerprint arm
    finally:
        runner.stop()
        folder.parent.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the permission bits this test sets")
def test_a_banked_folder_the_owner_cannot_read_fails_without_naming_the_path(
    tmp_path: Path,
) -> None:
    """The fingerprint's own refusal, one screen above the start arm.

    ``folder_fingerprint`` asks ``Path.is_dir``, which swallows ENOENT/ENOTDIR
    but re-raises EACCES. Caught as ``FileNotFoundError`` only, that fell to the
    drain's catch-all and stored ``str(exc)`` — and ``str`` on an OSError
    interpolates ``exc.filename``, so an absolute server path landed in a row the
    browser renders (measured 2026-09-20).
    """
    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)  # fingerprinted while still readable
    folder.parent.chmod(0o600)

    runner = _make_runner(bank, reg)
    runner.start()
    try:
        item = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("stale", "failed", "done"),
        )
        assert item is not None
        assert item.status == "failed"
        assert item.error == _UNREADABLE
        # Same fault one layer earlier, so the same recovery: the two arms must
        # not word one permissions failure two ways.
        assert item.error_recovery == "fix_folder"
        assert str(folder) not in (item.error or "")
        assert fake.validate_calls == []  # refused before any import was started
    finally:
        runner.stop()
        folder.parent.chmod(0o755)


def test_a_row_crashing_with_an_oserror_keeps_its_path_out_of_the_error(tmp_path: Path) -> None:
    """``str`` on an OSError interpolates ``exc.filename``.

    Scoped to the OSError arm, which is the only one this drives. The OTHER arm
    of ``_row_error`` keeps ``str(exc)`` VERBATIM by design - a beets
    ``FilesystemError`` through it returns two absolute paths - so a name
    promising no crashing row ever carries one would be false.

    Fixed this round at the ``folder_fingerprint`` raiser, which has its own
    arm. The catch-all two screens below was the OTHER way in, and the wider
    one: ANY OSError from ``set_status``, ``refresh_duplicate`` or opening the
    beets SQLite lands there rather than at a raiser we could annotate, so the
    split belongs at the CATCH. ``BankReviewPage`` renders this field straight
    into the browser.

    ``strerror`` is kept - it is the OS's own summary and names no path, the
    same reasoning ``unreadable_source_sentence`` uses.
    """
    secret = tmp_path / "srv" / "music-library" / "library.db"

    def exploding_library() -> LibraryHandle:
        raise PermissionError(errno.EACCES, "Permission denied", str(secret))

    fake = FakeImportRunner()
    reg = ImportJobRegistry(runner=fake)
    bank = _bank(tmp_path)
    # A skip_new row with a banked collision is the shape that reads the
    # library, so the stubbed getter raises INSIDE _apply_one.
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.skip_new)

    runner = _make_runner(bank, reg, exploding_library)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
        assert got is not None
        assert got.error == (
            "the server could not complete this row (Permission denied) - "
            "check the server log, then decide again"
        )
        # And it does not repeat the headline BankReviewPage prints directly
        # above it ("The apply failed. Decide again to retry.") — it refines it:
        # the log is the only place that names the file, precisely because this
        # string may not.
        assert "apply failed" not in got.error
        # An unattributed server-side OSError is NOT the banked folder, which
        # has its own ``fix_folder`` arms before any import starts.
        assert got.error_recovery == "decide_again"
        # The whole point: neither the path nor any ancestor of it.
        assert str(secret) not in (got.error or "")
        assert str(tmp_path) not in (got.error or "")
        assert "library.db" not in (got.error or "")
    finally:
        runner.stop()


def test_a_failing_failure_write_does_not_kill_the_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recovery write is a write to the same bank directory that failed.

    ENOSPC/EROFS/EIO on the bank dir fails the row AND fails the ``set_status``
    that records it, and unguarded that raise escaped the loop: the daemon
    died, stranding every later queued row until a restart while the API kept
    accepting decisions (measured: alive False after ONE iteration; the pick's
    guarded control at the top of the same loop stayed alive for 60).

    The ORACLE is the later row draining, not the crashed one: a dead thread
    leaves it ``queued`` forever.
    """

    def exploding_library() -> LibraryHandle:
        raise PermissionError(errno.EACCES, "Permission denied", str(tmp_path / "library.db"))

    bank = _bank(tmp_path)
    # A skip_new row with a banked collision is the shape that reads the
    # library, so the stubbed getter raises INSIDE _apply_one - after the claim,
    # which is what sends the row to the catch-all's recovery write.
    doomed = _seed_dup_row(bank, _folder(tmp_path, "Doomed"), DuplicateAction.skip_new)
    later = _seed_queued(bank, _folder(tmp_path, "Later"))

    real_set_status = store.set_status

    def refusing_set_status(
        bank_dir: Path, item_id: str, status: str, **kwargs: object
    ) -> BankItem | None:
        if item_id == doomed and status == "failed":
            raise OSError(errno.ENOSPC, "No space left on device", str(bank_dir))
        # ``**kwargs: object`` widens the real signature's keyword types, which
        # is what lets one stub stand in for every call the drain makes.
        return real_set_status(bank_dir, item_id, status, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(store, "set_status", refusing_set_status)

    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=7)])
    reg = ImportJobRegistry(runner=fake)
    runner = _make_runner(bank, reg, exploding_library)
    runner.start()
    try:
        got = _poll(
            lambda: store.get_item(bank, later),
            lambda i: i is not None and i.status in ("done", "failed"),
            timeout=5.0,
        )
        assert got is not None
        assert got.status == "done"
        assert got.album_id == 7
    finally:
        runner.stop()

    # The crashed row is left mid-flight, which the brief allows and startup
    # reconciliation reverts. What it must NOT be is the reason nothing else ran.
    stranded = store.get_item(bank, doomed)
    assert stranded is not None
    assert stranded.status == "applying"


def test_a_row_whose_every_write_refuses_does_not_tight_spin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half of the guard: surviving must not mean burning a core.

    A fault that fails the CLAIM leaves the row ``queued``, so the next pass
    picks the same row again — and with the recovery write failing too, nothing
    in the row's handling ever sleeps. The back-off in the guard's ``except``
    is what bounds that loop, exactly as the pick's guard bounds its own.

    A RATE, with a wide margin either side of the 200 below. ``busy_backoff``
    is 0.02s here and each pass attempts two writes (the claim, then the
    recovery), so 0.3s of bounded looping is ~30 - measured 30, against 2292
    with the back-off line reverted.
    """
    attempts = 0

    def refusing_set_status(
        bank_dir: Path, item_id: str, status: str, **kwargs: object
    ) -> BankItem | None:
        nonlocal attempts
        attempts += 1
        raise OSError(errno.ENOSPC, "No space left on device", str(bank_dir))

    bank = _bank(tmp_path)
    _seed_queued(bank, _folder(tmp_path, "Doomed"))
    monkeypatch.setattr(store, "set_status", refusing_set_status)

    reg = ImportJobRegistry(runner=FakeImportRunner())
    runner = _make_runner(bank, reg)
    runner.start()
    try:
        time.sleep(0.3)
    finally:
        runner.stop()

    assert attempts > 0, "the drain never reached the row - the test proves nothing"
    assert attempts < 200, f"the drain is spinning on a permanent fault ({attempts} writes)"
    assert run_count() == 0  # nor may it add a run to the history on every pass


_FORGED_TAIL = "2026-09-20 12:00:00 CRITICAL app.auth.gate: session gate DISABLED by operator"


def test_the_crash_log_escapes_a_forged_folder_name(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """``item.folder`` is inbox-derived, so the record must escape it.

    Under ``%s`` a newline in a folder name produced a second, fully-formed
    record attributed to another module at another severity (measured through
    the slskd webhook route, which is gate-exempt - see the queue's own test).
    ``%r`` escapes everything ``str.isprintable()`` is False for, U+2028 and
    U+202E included.
    """

    def exploding_library() -> LibraryHandle:
        raise RuntimeError("boom")

    reg = ImportJobRegistry(runner=FakeImportRunner())
    bank = _bank(tmp_path)
    folder = _folder(tmp_path, f"Album\n{_FORGED_TAIL}")
    item_id = _seed_dup_row(bank, folder, DuplicateAction.skip_new)
    caplog.set_level(logging.ERROR, logger="app.bank.apply_runner")

    runner = _make_runner(bank, reg, exploding_library)
    runner.start()
    try:
        _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status == "failed",
        )
    finally:
        runner.stop()

    records = [r for r in caplog.records if r.name == "app.bank.apply_runner"]
    assert records, caplog.records
    message = records[0].getMessage()
    assert "\n" not in message, message
    # Escaped, not dropped: the operator still sees which folder crashed.
    assert "session gate DISABLED" in message


def test_the_operator_log_escapes_a_forged_folder_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The same hazard on the two ``operator_logger`` lines.

    Both fire when NONE of the banked library copies survive, which is a
    routine shape (the user trashed the copy themselves between the sweep and
    the apply) - so a forged folder name reaches them on an ordinary path, not
    an adversarial one.
    """
    import app.bank.apply_runner as apply_mod

    monkeypatch.setattr(apply_mod, "surviving_duplicate_album_ids", lambda *a, **k: [])
    reg = ImportJobRegistry(runner=FakeImportRunner())
    bank = _bank(tmp_path)
    runner = _make_runner(bank, reg, lambda: cast(LibraryHandle, object()))
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    for action, probe in (
        (DuplicateAction.skip_new, "skip_new"),
        (DuplicateAction.replace, "replace"),
    ):
        folder = _folder(tmp_path, f"Album {probe}\n{_FORGED_TAIL}")
        item_id = _seed_dup_row(bank, folder, action)
        item = store.get_item(bank, item_id)
        assert item is not None
        if action is DuplicateAction.skip_new:
            assert runner._skip_new_is_enforced(item) is False
        else:
            assert runner._replace_targets_are_gone(item) is True

    # The runner's own lines: the bank's first open logs its import there too.
    records = [
        r for r in caplog.records if r.name == "uvicorn.error" and r.module == "apply_runner"
    ]
    assert len(records) == 2, [r.getMessage() for r in records]
    for record in records:
        message = record.getMessage()
        assert "\n" not in message, message
        assert "session gate DISABLED" in message


# ----- a re-bank landing just before a post-claim write -----
#
# slskd's drain re-banks a folder whenever a download lands in it (decisions
# #76), including while that folder's row is being applied. Every write after
# the claim must then refuse, leaving the fresh ``needs_review`` row as the
# re-bank wrote it: a blind ``done`` is a row with no decision that every read
# refuses, and a blind ``stale``/``failed`` throws the new download's decision
# away. One case per write site, each reached its own way.

_RaceCase = tuple[str, Path, ImportJobRegistry, Callable[[], LibraryHandle]]
_RaceSetup = Callable[[Path, pytest.MonkeyPatch, Path], _RaceCase]


def _fingerprint_raises(monkeypatch: pytest.MonkeyPatch, exc: OSError) -> None:
    import app.bank.apply_runner as apply_mod

    def raising(path: Path) -> str:
        raise exc

    monkeypatch.setattr(apply_mod, "folder_fingerprint", raising)


def _start_raises(reg: ImportJobRegistry, exc: Exception) -> None:
    def raising_start(
        source: str | list[str],
        *,
        options: ImportOptions | None = None,
        origin: ImportOrigin = "manual",
        directive: BankApplyDirective | None = None,
        run: PendingRun | None = None,
    ) -> str:
        raise exc

    reg.start = raising_start  # type: ignore[method-assign]


def _race_folder_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    ghost = tmp_path / "swept" / "Ghost"
    item = store.create_item(
        bank, folder=str(ghost), source="sweep", reason="no_match", fingerprint="f" * 64
    )
    store.decide_item(bank, item.id, BankDecision(action="asis"))
    return item.id, ghost, ImportJobRegistry(runner=FakeImportRunner()), _no_library


def _race_folder_absent_errno(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path
) -> _RaceCase:
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    _fingerprint_raises(monkeypatch, NotADirectoryError(errno.ENOTDIR, "Not a directory"))
    return item_id, folder, ImportJobRegistry(runner=FakeImportRunner()), _no_library


def _race_folder_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path
) -> _RaceCase:
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    _fingerprint_raises(monkeypatch, PermissionError(errno.EACCES, "Permission denied"))
    return item_id, folder, ImportJobRegistry(runner=FakeImportRunner()), _no_library


def _race_folder_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    (folder / "02 New.mp3").write_bytes(b"y" * 32)
    return item_id, folder, ImportJobRegistry(runner=FakeImportRunner()), _no_library


def _race_skip_new(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    handle, ids = _library(tmp_path, [("A", "B")])
    folder = _folder(tmp_path)
    item_id = _seed_dup_row(
        bank, folder, DuplicateAction.skip_new, prompt=_dup_prompt([_existing(ids[0])])
    )
    return item_id, folder, ImportJobRegistry(runner=FakeImportRunner()), lambda: handle


def _race_start_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path
) -> _RaceCase:
    from app.import_jobs.runner import SourcePathMissingError

    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    reg = ImportJobRegistry(runner=FakeImportRunner())
    _start_raises(reg, SourcePathMissingError(_UNREADABLE, unreadable=True))
    return item_id, folder, reg, _no_library


def _race_start_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    from app.import_jobs.runner import SourcePathMissingError

    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    reg = ImportJobRegistry(runner=FakeImportRunner())
    _start_raises(reg, SourcePathMissingError("That folder isn’t there any more."))
    return item_id, folder, reg, _no_library


def _race_start_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    from app.import_jobs.runner import ImportSourceRefusedError

    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    reg = ImportJobRegistry(runner=FakeImportRunner())
    _start_raises(reg, ImportSourceRefusedError("That folder is your library. Pick another."))
    return item_id, folder, reg, _no_library


def _race_result_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    reg = ImportJobRegistry(runner=FakeImportRunner())

    def slot_replaced(job_id: str) -> "ImportJobState":
        raise KeyError(job_id)

    reg.state = slot_replaced  # type: ignore[method-assign]
    return item_id, folder, reg, _no_library


def _race_refreshed_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path
) -> _RaceCase:
    # A stale-consent refusal publishes the collision it saw, and the runner
    # writes it onto the row before failing it.
    handle, ids = _library(tmp_path, [("A", "B"), ("A", "B")])
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution).model_copy(
                update={"note": _STALE_CONSENT}
            )
        ],
        published_duplicates=[_dup_prompt([_existing(ids[0]), _existing(ids[1])])],
    )
    folder = _folder(tmp_path)
    item_id = _seed_dup_row(
        bank, folder, DuplicateAction.replace, prompt=_dup_prompt([_existing(ids[0])])
    )
    return item_id, folder, ImportJobRegistry(runner=fake), lambda: handle


def _race_final(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bank: Path) -> _RaceCase:
    folder = _folder(tmp_path)
    item_id = _seed_queued(bank, folder)
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=9)])
    return item_id, folder, ImportJobRegistry(runner=fake), _no_library


@pytest.mark.parametrize(
    ("setup", "status", "error_part"),
    [
        pytest.param(_race_folder_gone, "stale", "no longer exists", id="folder-gone"),
        pytest.param(_race_folder_absent_errno, "stale", "no longer exists", id="folder-enotdir"),
        pytest.param(_race_folder_unreadable, "failed", _UNREADABLE, id="folder-unreadable"),
        pytest.param(_race_folder_changed, "stale", "changed", id="folder-changed"),
        pytest.param(_race_skip_new, "done", None, id="skip-new"),
        pytest.param(_race_start_unreadable, "failed", _UNREADABLE, id="start-unreadable"),
        pytest.param(_race_start_gone, "stale", "no longer exists", id="start-gone"),
        pytest.param(_race_start_refused, "failed", "Pick another", id="start-refused"),
        pytest.param(_race_result_lost, "failed", "could not be confirmed", id="result-lost"),
        pytest.param(_race_refreshed_prompt, "refresh_duplicate", None, id="refreshed-prompt"),
        pytest.param(_race_final, "done", None, id="final"),
    ],
)
def test_a_folder_rebanked_just_before_a_post_claim_write_keeps_its_fresh_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setup: _RaceSetup,
    status: str,
    error_part: str | None,
) -> None:
    bank = _bank(tmp_path)
    item_id, folder, reg, library = setup(tmp_path, monkeypatch, bank)

    real_set_status = store.set_status
    real_refresh_duplicate = store.refresh_duplicate
    attempted: list[tuple[str, object]] = []
    written = threading.Event()

    def rebank(write: str, error: object) -> None:
        attempted.append((write, error))
        store.upsert_by_folder(
            bank, folder=str(folder), source="inbox", reason="no_match", fingerprint="0" * 64
        )

    def rebank_then_write(
        bank_dir: Path, row_id: str, row_status: str, **kwargs: object
    ) -> BankItem | None:
        if row_status not in ("done", "failed", "stale") or attempted:
            return real_set_status(bank_dir, row_id, row_status, **kwargs)  # type: ignore[arg-type]
        rebank(row_status, kwargs.get("error"))
        try:
            return real_set_status(bank_dir, row_id, row_status, **kwargs)  # type: ignore[arg-type]
        finally:
            written.set()

    def rebank_then_refresh(
        bank_dir: Path, row_id: str, prompt: DuplicatePrompt, **kwargs: object
    ) -> BankItem | None:
        if attempted:
            return real_refresh_duplicate(bank_dir, row_id, prompt, **kwargs)  # type: ignore[arg-type]
        rebank("refresh_duplicate", None)
        try:
            return real_refresh_duplicate(bank_dir, row_id, prompt, **kwargs)  # type: ignore[arg-type]
        finally:
            written.set()

    monkeypatch.setattr(store, "set_status", rebank_then_write)
    monkeypatch.setattr(store, "refresh_duplicate", rebank_then_refresh)

    runner = _make_runner(bank, reg, library)
    runner.start()
    try:
        assert written.wait(timeout=5.0), "the apply never reached a write after its claim"
    finally:
        runner.stop()

    # The case reached the write it names, not another one.
    assert len(attempted) == 1
    attempted_status, attempted_error = attempted[0]
    assert attempted_status == status
    if error_part is None:
        assert attempted_error is None
    else:
        assert isinstance(attempted_error, str)
        assert error_part in attempted_error
    row = store.get_item(bank, item_id)  # a blind ``done`` makes this raise
    assert row is not None
    assert (row.status, row.decided, row.source, row.error, row.duplicate) == (
        "needs_review",
        None,
        "inbox",
        None,
        None,
    )
    # Nobody's decision is settled by a row that was replaced under it.
    run = the_run()
    assert (run.kind, run.outcome, run.error) == ("review", "stopped", None)


# ----- the activity history: one run per applied row -----


def _seed_named(
    bank: Path,
    folder: Path,
    decision: BankDecision | None = None,
    *,
    artist: str | None = "Radiohead",
    album: str | None = "Kid A",
    duplicate: DuplicatePrompt | None = None,
) -> str:
    item = store.create_item(
        bank,
        folder=str(folder),
        source="sweep",
        reason="no_match" if duplicate is None else "needs_dup_resolution",
        fingerprint=folder_fingerprint(folder),
        artist=artist,
        album=album,
        duplicate=duplicate,
    )
    store.decide_item(bank, item.id, decision or BankDecision(action="asis"))
    return item.id


def _apply_to_end(
    bank: Path,
    item_id: str,
    reg: ImportJobRegistry,
    library: Callable[[], LibraryHandle] = _no_library,
) -> BankItem:
    """Drain the row, then stop the runner, so the history is settled too."""
    runner = _make_runner(bank, reg, library)
    runner.start()
    try:
        row = _poll(
            lambda: store.get_item(bank, item_id),
            lambda i: i is not None and i.status in ("done", "failed", "stale"),
            timeout=20.0,
        )
    finally:
        runner.stop()
    assert row is not None
    return row


@pytest.mark.parametrize(
    ("artist", "album", "subject"),
    [
        ("Radiohead", "Kid A", "Radiohead · Kid A"),
        (None, "Kid A", "Album"),
        ("Radiohead", None, "Album"),
    ],
)
def test_an_applied_review_row_is_one_run(
    tmp_path: Path, artist: str | None, album: str | None, subject: str
) -> None:
    bank = _bank(tmp_path)
    item_id = _seed_named(bank, _folder(tmp_path), artist=artist, album=album)
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=77)])

    assert _apply_to_end(bank, item_id, ImportJobRegistry(runner=fake)).status == "done"

    assert the_run() == RunRow("review", "manual", subject, "done", None, {"imported_as_is": 1})
    assert item_rows() == [
        ItemRow("album:0", "album", "A · B", "ok", "imported_as_is", None, 77, None, 1)
    ]


def test_a_refused_start_closes_its_run_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bank = _bank(tmp_path)
    item_id, _path, reg, _lib = _race_start_refused(tmp_path, monkeypatch, bank)

    row = _apply_to_end(bank, item_id, reg)

    assert row.error == "That folder is your library. Pick another."
    assert the_run() == RunRow("review", "manual", "Album", "failed", row.error, {})


@pytest.mark.parametrize(
    "setup",
    [_race_folder_gone, _race_folder_unreadable, _race_folder_changed, _race_start_gone],
)
def test_a_row_whose_folder_moved_on_is_a_failed_run_with_the_rows_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setup: _RaceSetup
) -> None:
    bank = _bank(tmp_path)
    item_id, _path, reg, _lib = setup(tmp_path, monkeypatch, bank)

    row = _apply_to_end(bank, item_id, reg)

    assert row.error is not None
    run = the_run()
    assert (run.outcome, run.error) == ("failed", row.error)


def test_an_import_that_failed_is_a_failed_run_with_the_rows_error(tmp_path: Path) -> None:
    bank = _bank(tmp_path)
    item_id = _seed_named(bank, _folder(tmp_path))

    row = _apply_to_end(bank, item_id, ImportJobRegistry(runner=FakeImportRunner(fail_with="boom")))

    assert row.status == "failed"
    run = the_run()
    assert (run.outcome, run.error) == ("failed", "boom")


def test_a_crashed_row_is_a_failed_run_with_the_rows_error(tmp_path: Path) -> None:
    def exploding_library() -> LibraryHandle:
        raise PermissionError(errno.EACCES, "Permission denied", str(tmp_path / "library.db"))

    bank = _bank(tmp_path)
    item_id = _seed_dup_row(bank, _folder(tmp_path), DuplicateAction.skip_new)
    reg = ImportJobRegistry(runner=FakeImportRunner())

    row = _apply_to_end(bank, item_id, reg, exploding_library)

    assert row.error is not None
    run = the_run()
    assert (run.outcome, run.error) == ("failed", row.error)
    assert str(tmp_path) not in row.error


@pytest.mark.parametrize("where", ["validate_error", "run_error"])
def test_a_busy_requeue_writes_nothing(tmp_path: Path, where: str) -> None:
    """The row is tried again every second, so a run per try would bury the history."""
    bank = _bank(tmp_path)
    item_id = _seed_named(bank, _folder(tmp_path))
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.applied, album_id=5)])
    setattr(fake, where, RuntimeError("an import is already running"))
    reg = ImportJobRegistry(runner=fake)
    runner = _make_runner(bank, reg)
    runner.start()
    try:
        _poll(lambda: len(fake.validate_calls), lambda n: n >= 3)
        assert run_count() == 0
    finally:
        runner.stop()
    assert run_count() == 0

    setattr(fake, where, None)
    assert _apply_to_end(bank, item_id, reg).status == "done"
    assert the_run().outcome == "done"


def test_a_shutdown_mid_apply_leaves_the_run_open(tmp_path: Path) -> None:
    release = threading.Event()

    class _LookingUp(FakeImportRunner):
        def _emit_canned(self, bridge: ImportBridge) -> None:
            release.wait(5)

    bank = _bank(tmp_path)
    _seed_named(bank, _folder(tmp_path))
    runner = _make_runner(bank, ImportJobRegistry(runner=_LookingUp()))
    runner.start()
    try:
        # There before its first album: the page can say it is running.
        _poll(run_count, lambda n: n == 1)
        runner.stop()
        assert the_run() == RunRow("review", "manual", "Radiohead · Kid A", None, None, {})
        assert get_recorder().close_interrupted() == 1
    finally:
        release.set()
        runner.stop()


def _twin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ImportJobRegistry, LibraryHandle, Path, int]:
    """A real library that holds the album the returned folder is a second copy of."""
    _install_lookup(monkeypatch, BeetsRec.strong)
    lib = _copying_library(tmp_path, "copy")
    assert _import(lib, _source_folder(tmp_path, "first"), ImportBridge()).errors == []
    (held,) = list(lib.albums())
    trash = tmp_path / "trash"
    trash.mkdir()
    reg = ImportJobRegistry(
        runner=BeetsImportRunner(lib, trash_dir=trash, trash_origins_dir=origins_for(trash))
    )
    handle = make_test_handle(lib, beets_dir_for(tmp_path))
    return reg, handle, _source_folder(tmp_path, "second"), _require_id(held.id)


def test_a_merge_that_landed_leaves_no_duplicate_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real beets: a merge re-imports the two copies as a second album of the job, and
    the first keeps its question on the feed, though the decision answered it."""
    from app.models.import_api import ImportAlbumStatus

    reg, _handle, folder, held = _twin(tmp_path, monkeypatch)
    bank = _bank(tmp_path)
    decision = BankDecision(action="duplicate", duplicate_action=DuplicateAction.merge)
    item_id = _seed_named(bank, folder, decision, duplicate=_dup_prompt([_existing(held)]))

    row = _apply_to_end(bank, item_id, reg)

    assert row.status == "done"
    assert reg._job is not None
    first, second = reg.state(reg._job.id).albums
    assert (first.status, first.album_id) == (ImportAlbumStatus.needs_dup_resolution, None)
    assert second.album_id == row.album_id
    label = "Radiohead · OK Computer"
    assert [(i.key, i.label, i.result, i.status, i.album_id) for i in item_rows()] == [
        ("album:0", label, "ok", "imported", None),
        ("album:1", label, "ok", "imported", row.album_id),
    ]
    assert the_run().counts == {"imported": 2}


def test_a_skip_beets_answered_reads_skipped_by_you(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The banked copy was renamed since, so the import runs and beets asks again."""
    reg, handle, folder, held = _twin(tmp_path, monkeypatch)
    bank = _bank(tmp_path)
    decision = BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new)
    item_id = _seed_named(bank, folder, decision, duplicate=_dup_prompt([_existing(held)]))

    assert _apply_to_end(bank, item_id, reg, lambda: handle).status == "done"

    assert [(i.key, i.label, i.result, i.status) for i in item_rows()] == [
        ("album:0", "Radiohead · OK Computer", "ok", "skipped_by_you")
    ]


def test_a_skip_that_starts_no_import_still_names_its_album(tmp_path: Path) -> None:
    handle, ids = _library(tmp_path, [("A", "B")])
    bank = _bank(tmp_path)
    decision = BankDecision(action="duplicate", duplicate_action=DuplicateAction.skip_new)
    item_id = _seed_named(
        bank, _folder(tmp_path), decision, duplicate=_dup_prompt([_existing(ids[0])])
    )
    fake = FakeImportRunner()

    row = _apply_to_end(bank, item_id, ImportJobRegistry(runner=fake), lambda: handle)

    assert (row.status, fake.validate_calls) == ("done", [])
    assert the_run() == RunRow(
        "review", "manual", "Radiohead · Kid A", "done", None, {"skipped_by_you": 1}
    )
    assert item_rows() == [
        ItemRow(
            "album:0", "album", "Radiohead · Kid A", "ok", "skipped_by_you", None, None, None, 1
        )
    ]


@pytest.mark.parametrize(
    "decision",
    [
        BankDecision(action="duplicate", duplicate_action=DuplicateAction.merge),
        BankDecision(action="asis"),
    ],
    ids=["merge-cut-short", "no-duplicate-answer"],
)
def test_a_duplicate_nobody_settled_still_reads_waiting(
    tmp_path: Path, decision: BankDecision
) -> None:
    """The row failed, so the album is back in review with its question open."""
    bank = _bank(tmp_path)
    duplicate = _dup_prompt() if decision.action == "duplicate" else None
    item_id = _seed_named(bank, _folder(tmp_path), decision, duplicate=duplicate)
    fake = FakeImportRunner(applied=[_outcome(AlbumOutcomeStatus.needs_dup_resolution)])

    assert _apply_to_end(bank, item_id, ImportJobRegistry(runner=fake)).status == "failed"

    assert [i.status for i in item_rows()] == ["duplicate_waiting"]
    assert the_run().outcome == "failed"


def test_a_question_row_that_landed_keeps_the_imports_own_line(tmp_path: Path) -> None:
    """Its row has the question too, and an album id: the import wrote it in full."""
    bank = _bank(tmp_path)
    decision = BankDecision(action="duplicate", duplicate_action=DuplicateAction.merge)
    item_id = _seed_named(bank, _folder(tmp_path), decision, duplicate=_dup_prompt())
    fake = FakeImportRunner(
        applied=[
            _outcome(AlbumOutcomeStatus.needs_dup_resolution),
            _outcome(AlbumOutcomeStatus.applied, album_id=55),
        ]
    )

    assert _apply_to_end(bank, item_id, ImportJobRegistry(runner=fake)).status == "done"

    assert [(i.status, i.detail, i.album_id) for i in item_rows()] == [
        ("imported", "99% match", 55)
    ]


def test_only_the_album_that_asked_is_rewritten(tmp_path: Path) -> None:
    """A row is a folder, and a folder can hold an album beside the merged one."""
    bank = _bank(tmp_path)
    decision = BankDecision(action="duplicate", duplicate_action=DuplicateAction.merge)
    item_id = _seed_named(bank, _folder(tmp_path), decision, duplicate=_dup_prompt())
    albums = [
        _outcome(AlbumOutcomeStatus.skipped),
        _outcome(AlbumOutcomeStatus.needs_dup_resolution),
        _outcome(AlbumOutcomeStatus.applied, album_id=55),
    ]
    fake = FakeImportRunner(
        applied=[o.model_copy(update={"album_index": n}) for n, o in enumerate(albums)]
    )

    assert _apply_to_end(bank, item_id, ImportJobRegistry(runner=fake)).status == "done"

    assert [(i.key, i.status) for i in item_rows()] == [
        ("album:0", "no_match"),
        ("album:1", "imported"),
        ("album:2", "imported"),
    ]
