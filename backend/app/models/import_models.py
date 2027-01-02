"""Pydantic contract for the beets import flow.

These models are the stable surface the API/UI will consume. They are mapped
from beets' AlbumMatch/Distance/AlbumInfo/TrackInfo in app/beets/import_mapping.py
so beets internals never leak past the adapter boundary. No beets imports here.
"""

from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from app.models.album import ReleaseIdentity

ImportOrigin = Literal["manual", "inbox", "sweep", "bank_apply"]


class ImportOptions(BaseModel):
    """Per-import overrides for one import request."""

    # This docstring is published VERBATIM as the OpenAPI schema description, so
    # it stays one sentence and the detail lives here:
    #
    # ``operation`` "default" falls through to the user's beets config (the
    # manual-import default); "move"/"copy" force that operation for this import
    # only. ``unattended`` True is slskd's drain: no human review — uncertain,
    # unmatched and duplicate albums are set aside rather than parked, and BANKED
    # (with their candidate payload) when the runner has a bank. ``sweep`` True
    # is the banking sweep: an unattended, beets-incremental run, recorded as
    # origin="sweep".
    # A sweep is unattended by definition (the session enforces ``unattended or
    # sweep``) and forces no file operation.
    #
    # ``incremental`` admits False and null only. False is ``beet import -I``.
    # There is no True: under a ``hardlink: yes`` config it would turn history on
    # WITHOUT the ``incremental_skip_later`` guard null installs, so it is weaker
    # than sending nothing. Widening to bool later is a non-breaking contract
    # change; narrowing after a release is not.
    operation: Literal["default", "move", "copy"] = "default"
    unattended: bool = False
    sweep: bool = False
    incremental: Literal[False] | None = Field(
        default=None,
        description=(
            "false imports folders beets' import history already has; null follows the defaults."
        ),
    )

    @model_validator(mode="after")
    def _sweep_owns_incremental(self) -> Self:
        if self.sweep and self.incremental is not None:
            raise ValueError("A sweep sets incremental itself.")
        return self


class Recommendation(StrEnum):
    """Mirror of beets' Recommendation enum (beets/autotag/match.py).

    Beets uses an IntEnum (none=0..strong=3); we expose the names as strings so
    the JSON contract is self-describing for the frontend.
    """

    none = "none"
    low = "low"
    medium = "medium"
    strong = "strong"


class TrackChangeStatus(StrEnum):
    """How a matched track row differs from the current file."""

    unchanged = "unchanged"
    changed = "changed"


class AlbumChange(BaseModel):
    """Album-level identity fields for one side of the before/after diff.

    Built for both the current files (``album_before``) and the matched release
    (``album_after``); the UI marks the fields named in ``Candidate.changed_fields``.
    """

    artist: str | None
    album: str | None
    year: int | None
    label: str | None
    country: str | None
    media: str | None


class TrackChange(BaseModel):
    """One matched track row, current (``*_before``) vs proposed (``*_after``)."""

    index: int | None
    status: TrackChangeStatus
    title_before: str | None
    title_after: str | None
    track_before: int | None
    track_after: int | None
    # Current file's audio format ("FLAC", "MP3", ...). Defaults to None so
    # rows banked before this field existed still validate on load.
    format: str | None = None


class MissingTrack(BaseModel):
    """A track present on the matched release but absent from the folder.

    Maps from ``AlbumMatch.extra_tracks`` (beets' name for release-only tracks).
    """

    index: int | None
    title: str | None


class UnmatchedItem(BaseModel):
    """A local file with no counterpart on the matched release.

    Maps from ``AlbumMatch.extra_items`` (beets' name for folder-only files).
    """

    title: str | None
    track: int | None
    format: str | None = None


class CandidateOption(BaseModel):
    """A ranked alternative release from ``task.candidates``.

    The switcher in the review screen lists these; ``index`` is the position in
    the beets candidate list and is what a choice references. ``release_id`` is
    the metadata backend's id for the release (``AlbumInfo.album_id`` — an
    MBID for MusicBrainz, the deezer id for Deezer): the bank's apply runner
    pins ``import.search_ids`` to it so the apply imports exactly the release
    the user chose. None for sources without an id (the apply then falls back
    to an unpinned lookup's top candidate).
    """

    index: int
    confidence: float
    data_source: str | None
    disambiguation: str | None
    release_id: str | None = None
    # This option's own matched-release identity — mirrors ``album_after`` but
    # per candidate, so the bank's up-front duplicate check keys on the SELECTED
    # release (not the top match) and equals what the apply does. Optional +
    # defaulting to None keeps rows banked before these fields existed valid;
    # the endpoint falls back to ``album_after`` field-by-field when absent.
    album_artist: str | None = None
    album: str | None = None
    year: int | None = None
    # This option's own FULL before/after diff, so the review screen can
    # re-render the whole preview (header %, after panel, change chips,
    # tracklist) for the SELECTED release — not just the top match. Computed
    # at park/sweep time from the same AlbumMatch the apply would pin (the
    # lookups were already paid for), so switching the dropdown never needs a
    # new lookup. ``album_before``/``has_current_art``/``recommendation`` stay
    # on ``Candidate`` (selection-invariant). Every field is Optional/defaulted:
    # the same back-compat as the identity fields above — rows banked before
    # this change carry bare options, and the frontend falls back to the top
    # match when ``album_after`` is absent. ``options[0]`` is the canonical top
    # and its diff equals ``Candidate``'s top diff.
    album_after: AlbumChange | None = None
    changed_fields: list[str] = []
    tracks: list[TrackChange] = []
    missing: list[MissingTrack] = []
    unmatched: list[UnmatchedItem] = []
    cover_after_url: str | None = None
    data_url: str | None = None


class Candidate(BaseModel):
    """The full mapped payload for the top match of one album.

    Everything the review screen renders: confidence/recommendation, the album
    before/after diff, the per-track diff, missing/unmatched tracks, and the
    ranked alternative releases.
    """

    confidence: float
    recommendation: Recommendation
    data_source: str | None
    data_url: str | None
    # The matched release's Cover Art Archive front-image URL (MusicBrainz only),
    # or None. The browser fetches it directly and falls back to a placeholder on
    # error - so a release with no CAA art degrades gracefully.
    cover_after_url: str | None
    # Whether the current files carry embedded cover art. Drives the "+ cover art"
    # change chip and whether the "before" panel attempts to load an image.
    has_current_art: bool
    changed_fields: list[str]
    album_before: AlbumChange
    album_after: AlbumChange
    tracks: list[TrackChange]
    missing: list[MissingTrack]
    unmatched: list[UnmatchedItem]
    options: list[CandidateOption]
    # A short human note describing the LAST search done on this parked album,
    # or None on the initial park. Display only.
    search_feedback: str | None = None
    # Monotonic counter, bumped on every in-place re-park caused by a search
    # (success OR empty). The initial park is 0. The client captures it before a
    # search and polls until it increases — the only reliable "my search landed"
    # signal (the re-park is asynchronous and results can look identical).
    search_revision: int = 0


class ParkedAlbum(BaseModel):
    """An album whose match is uncertain and is waiting for a user decision.

    Pushed onto the import bridge's out-queue; ``album_index`` keys the reply.
    """

    album_index: int
    folder: str
    candidate: Candidate


class AlbumOutcomeStatus(StrEnum):
    """What the worker did with one album, for the live import feed.

    applied              -> a strong match auto-applied (beets applied it inline)
    needs_review         -> an uncertain match was parked and awaits a decision
    needs_dup_resolution -> the album duplicates one already in the library and
                            awaits the user's skip/keep/replace/merge decision
    skipped              -> nothing to apply (no candidates), so it was skipped
    """

    applied = "applied"
    needs_review = "needs_review"
    needs_dup_resolution = "needs_dup_resolution"
    skipped = "skipped"


class AlbumOutcome(BaseModel):
    """A compact per-album record the worker emits for every album it processes.

    Pushed onto the import bridge's non-blocking outcome channel so the API can
    render the live feed (auto-applied + skipped + the current parked album) and
    truthful counts. The full Candidate (for the review screen) travels
    separately on the parked album; this stays small on purpose.
    """

    album_index: int
    folder: str
    artist: str | None
    album: str | None
    recommendation: Recommendation
    confidence: float
    status: AlbumOutcomeStatus
    # The beets library album id, attached by a FOLLOW-UP outcome (same
    # album_index) once beets' task.add() has run — choose_match emits the
    # original outcome BEFORE the album exists, so it is always None there.
    # Follow-ups force status=applied: by then the album IS in the library,
    # however it was chosen (strong auto-apply or a user apply/asis decision),
    # and a non-applied follow-up status could regress a decided feed row.
    album_id: int | None = None
    # Why an album the user asked to Replace imported nothing: the old copy was
    # not disposed of (unreadable, no Trash wired, a refused store layout, a
    # failed move), so beets was answered SKIP. Carried on its own follow-up
    # outcome (same album_index) and attached to the feed row without touching
    # its status. None on every other outcome.
    note: str | None = None
    # How many files the album has in the folder being imported.
    track_count: int | None = None
    # Why an album was ``skipped`` without anyone asking for it: no metadata
    # source offered a release. None on every other outcome.
    reason: Literal["no_match"] | None = None


class ImportAction(StrEnum):
    """The decisions the user can return for a parked album.

    ``apply`` selects a ranked option by index; ``search`` re-looks-up the album
    against a user-supplied release id/URL or a forced-non-VA name search and
    re-parks (it does not resolve the park).

    ``rescan`` re-reads the album's folder from disk (the user changed the
    files on purpose) and re-runs beets' default lookup, re-parking like
    ``search``; it carries no payload.

    Every action here answers ONE album. Ending the whole run is
    ``POST /import/{job_id}/stop``, which the registry arms on the bridge.
    """

    apply = "apply"
    skip = "skip"
    asis = "asis"
    astracks = "astracks"
    search = "search"
    rescan = "rescan"


class ImportSearch(BaseModel):
    """Re-lookup parameters carried by an ``ImportAction.search`` choice.

    Either a release id/URL — the reliable escape from beets' Various-Artists
    filter (``tag_album(search_ids=...)`` never computes ``va_likely``) — OR an
    artist+album name search. ``force_non_va`` only affects the name search: it
    pins beets' ``va_likely=False`` so a single-artist album is not filtered to
    Various-Artists releases. ``release_id`` wins when both are provided.
    """

    release_id: str | None = None  # MB release URL/MBID or Deezer album URL/id
    artist: str | None = None
    album: str | None = None
    force_non_va: bool = True

    @model_validator(mode="after")
    def _require_target(self) -> Self:
        if self.release_id and self.release_id.strip():
            return self
        if self.artist and self.artist.strip() and self.album and self.album.strip():
            return self
        raise ValueError("provide a release id/URL, or both an artist and album to search")


class ImportChoice(BaseModel):
    """A user's decision for one parked album, pushed back over the bridge."""

    action: ImportAction
    # Index into Candidate.options; only meaningful when action == apply.
    # None means "apply the top candidate" — the session resolves None -> 0.
    candidate_index: int | None = None
    # Re-lookup parameters; required iff action == search, forbidden otherwise.
    search: ImportSearch | None = None
    # The ``search_revision`` of the parked Candidate the client was LOOKING AT
    # when it submitted. Only checked for apply (an index into a list the client
    # may be rendering stale); a mismatch re-parks instead of importing a
    # release the user never chose. None = a legacy/non-echoing client — the
    # server degrades to the length-only (index-in-range) guard.
    search_revision: int | None = None

    @model_validator(mode="after")
    def _search_matches_action(self) -> Self:
        if (self.action is ImportAction.search) != (self.search is not None):
            raise ValueError("the search payload is required iff action is 'search'")
        return self


class ExistingTrack(BaseModel):
    """One track of an in-library duplicate copy — the up-front comparison row.

    ``item_id`` is the beets library id: the row's stable identity (list keys,
    future link-outs) — never index-derived.
    """

    item_id: int
    track: int | None
    disc: int | None
    title: str | None
    format: str | None
    bitrate_kbps: int | None


class ExistingAlbum(BaseModel):
    """A slim view of one in-library album that the incoming import duplicates.

    Built from a beets ``Album`` (the ``found_duplicates`` set). ``album_id`` is
    the library id (so the FE can fetch its cover via ``/api/albums/{id}/cover``
    and so Replace can target it by stable id).
    """

    album_id: int
    album_artist: str | None
    album: str | None
    year: int | None
    track_count: int
    format: str | None
    bitrate_kbps: int | None
    folder: str
    release: ReleaseIdentity | None = None  # which release this library copy is
    # Per-track view for the up-front comparison ("your copy has 1 track").
    # Defaulted so rows banked before this field existed still parse.
    tracks: list[ExistingTrack] = []


class DuplicatesCheckResponse(BaseModel):
    """Up-front library-collision check: albums the SELECTED candidate would
    duplicate (empty = clean import). Shared by the bank and live import
    endpoints — a heads-up, not a resolution surface."""

    existing: list[ExistingAlbum]


class IncomingAlbum(BaseModel):
    """A slim view of the album being imported — symmetric with ExistingAlbum.

    Built from the import task's current files (works for both an APPLY match and
    an ASIS import, neither of which is needed to render the duplicate decision).
    ``has_current_art`` drives whether the FE attempts the current-files cover.
    """

    album_artist: str | None
    album: str | None
    year: int | None
    track_count: int
    format: str | None
    bitrate_kbps: int | None
    folder: str
    has_current_art: bool
    release: ReleaseIdentity | None = None  # the release this import resolves to


class DuplicateAction(StrEnum):
    """beets' four faithful duplicate-resolution actions (importer/stages.py).

    skip_new  -> don't import the new album (beets 's' -> Action.SKIP)
    keep_both -> import alongside the existing copy (beets 'k' -> no-op)
    replace   -> import the new album, move the existing copy to Trash (beets
                 'r' is a hard delete; we divert to the reversible Trash)
    merge     -> combine into one album; beets rebuilds + re-runs the match, so
                 it reappears as a normal candidate review (beets 'm')
    """

    skip_new = "skip_new"
    keep_both = "keep_both"
    # 'replace' shadows str.replace under StrEnum (str subclass); the member is a
    # plain enum value, so mypy's incompatible-override is a false positive here.
    replace = "replace"  # type: ignore[assignment]
    merge = "merge"


class DuplicateTrackState(StrEnum):
    """Per release-position relationship between the library copy and the import.

    added         -> import has it, library does not (merge would fold it in)
    library_only  -> library has it, import does not (kept, untouched)
    upgrade       -> both have it, the import is higher quality (replace wins)
    downgrade     -> both have it, the import is lower quality
    same          -> both have it, equal quality
    missing       -> neither has it (still missing after any action)
    """

    added = "added"
    library_only = "library_only"
    upgrade = "upgrade"
    downgrade = "downgrade"
    same = "same"
    missing = "missing"


class DuplicateTrackRow(BaseModel):
    """One release position compared across your library copy and the import."""

    position: int  # album-global track index (release order)
    disc: int  # disc number (1 when single-disc)
    title: str
    state: DuplicateTrackState
    library_format: str | None  # e.g. "FLAC"/"MP3"; None when absent that side
    library_bitrate_kbps: int | None
    import_format: str | None
    import_bitrate_kbps: int | None


class MergePreview(BaseModel):
    """The per-track before/after comparison rendered as the duplicate table.

    Counts feed the summary line so the frontend stays a pure renderer;
    ``in_library_count + added_count + missing_count == total``.
    """

    rows: list[DuplicateTrackRow]
    total: int  # len(release tracks)
    in_library_count: int  # tracks you already have (any in-library state)
    added_count: int  # tracks the import would fold in
    upgrade_count: int  # shared tracks the import improves
    missing_count: int  # tracks neither side has


class DuplicatePrompt(BaseModel):
    """A parked import album that duplicates one or more already in the library.

    Pushed onto the import bridge's duplicate channel; ``album_index`` keys the
    reply (the SAME index the album's candidate outcome already carries).
    ``merge_preview`` is the per-track comparison table; ``None`` when it cannot
    be built (an as-is import has no matched release to anchor positions on).
    """

    album_index: int
    incoming: IncomingAlbum
    existing: list[ExistingAlbum]
    merge_preview: MergePreview | None = None


class DuplicateDecision(BaseModel):
    """The user's resolution for a parked duplicate, pushed back over the bridge.

    No payload beyond the action: skip/keep/merge are global to the prompt and
    replace removes the whole ``existing`` set (beets resolves duplicates as a
    set). Per-existing selection is deferred (see the spec's out-of-scope).
    """

    action: DuplicateAction
