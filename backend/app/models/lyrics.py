"""Models for the lyrics completeness view (presence + fetch-into-files).

MusicDrop never renders lyrics text — these carry the per-track fetch OUTCOME,
album/library coverage and the hand-set instrumental mark, not the lyrics
themselves.
"""

from typing import Literal

from pydantic import BaseModel, Field

from app.models.album import AlbumDetail

#: Per-track fetch outcome. found -> written (if writes on); the rest leave the
#: file untouched. instrumental = a backend answered "this track has no lyrics by
#: nature" (definitive, so the search stops there); skipped_instrumental = already
#: flagged as one, so no sweep re-searches it. skipped_existing = already had
#: lyrics (skip-existing default); skipped_no_metadata = no usable artist/title.
ItemLyricsStatus = Literal[
    "found",
    "instrumental",
    "not_found",
    "fetch_failed",
    "skipped_existing",
    "skipped_checked",
    "skipped_instrumental",
    "skipped_no_metadata",
]


class ItemLyricsOutcome(BaseModel):
    item_id: int
    status: ItemLyricsStatus
    source: str | None  # backend name (e.g. "lrclib") on found; else None
    written: bool  # try_write() ran (writes enabled AND found)
    synced: bool | None = None  # on found: whether the lyrics carry timings
    error: str | None = None  # on fetch_failed: each backend that raised, and why
    # Backend name -> its first error. Set on a found track too, when one backend
    # raised before another had the lyrics.
    backend_errors: dict[str, str] = Field(default_factory=dict)


class LyricsCoverage(BaseModel):
    """Mutually exclusive buckets over every library track.

    A track lands in at most one of with_lyrics / instrumental /
    checked_no_lyrics; the remainder has simply never been searched.
    """

    total: int
    with_lyrics: int
    instrumental: int  # no lyrics BY NATURE (beets' lyrics_instrumental flag)
    checked_no_lyrics: int  # no lyrics, already searched, not instrumental
    percent: float  # with_lyrics/total, 0.0-100.0, rounded to 1 dp


#: idle = never run / reset; running = sweeping; done/stopped/failed = terminal.
LyricsBackfillPhase = Literal["idle", "running", "done", "stopped", "failed"]


class LyricsBackfillStatus(BaseModel):
    phase: LyricsBackfillPhase
    job_id: str | None
    total: int
    processed: int
    found: int
    instrumental: int  # answered "instrumental" this run (not a miss)
    not_found: int
    failed: int
    skipped: int
    current: str | None  # "artist - album - title" of the in-flight track
    writes_enabled: bool
    error: str | None
    album_id: int | None  # None = library-wide; else the scoped album
    scope_label: str  # "library" or "artist - album" (banner/label text)


class InstrumentalMarkRequest(BaseModel):
    """Mark tracks of one album as instrumental, or take the mark back."""

    instrumental: bool = Field(description="True to mark, false to take the mark back.")
    # Required, though it may be null: a client that forgets the key must not
    # mark a whole album.
    track_ids: list[int] | None = Field(
        description=(
            "The tracks to change. Null means every track without lyrics when marking,"
            " and every marked track when taking the mark back."
        ),
    )


class InstrumentalMarkResult(BaseModel):
    """The album after the change, and how many tracks changed."""

    album: AlbumDetail
    changed: int = Field(description="Tracks whose mark changed.")
    skipped_with_lyrics: int = Field(
        description=(
            "Tracks named in the request that were not marked because they have lyrics text."
        ),
    )
