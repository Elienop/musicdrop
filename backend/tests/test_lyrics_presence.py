"""A track with a lyrics file beside it has lyrics, on every surface that says so.

The import half is real beets, real FLACs and a real ``Library``, driven through
the app's own ``WebImportSession`` as in ``test_import_sidecars.py``. The fetch half
asks the gate both sweeps share. Only the web lookups are canned.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from beets import config
from beets.autotag.match import Recommendation as BeetsRec
from beets.library import Item as BeetsItem
from beets.util import get_max_filename_length
from beets.util.lyrics import Lyrics
from mediafile import MediaFile

from app.beets.browse import browse_facets, invalidate_browse_cache
from app.beets.disk_sync import run_disk_sync
from app.beets.library import _require_id, get_album_detail
from app.beets.lyrics import fetch_item_lyrics, lyrics_coverage, mark_instrumental
from app.beets.lyrics_presence import LYRICS_FILE_FIELD, lyrics_files_beside
from app.lyrics_jobs.registry import LyricsBackfillRegistry
from app.lyrics_jobs.runner import sweep
from app.models.import_models import DuplicateAction, ImportAction
from app.models.lyrics import InstrumentalMarkRequest, InstrumentalMarkResult
from tests.conftest import beets_dir_for, make_test_handle
from tests.test_import_incremental_e2e import _install_lookup, _library, _source_folder
from tests.test_import_sidecars import _FILED, _lyrics, _no_file_over, _run

if TYPE_CHECKING:
    from beets.library import Item, Library


def _items(lib: Library) -> list[Item]:
    return sorted(lib.items(), key=lambda it: int(it.track))


def _says(lib: Library) -> list[bool]:
    """Each track's answer on its album page, once every other surface agrees with it."""
    invalidate_browse_cache()  # as every job does when it ends
    (album,) = lib.albums()
    detail = get_album_detail(lib, _require_id(album.id))
    assert detail is not None
    tracks = sorted(detail.tracks, key=lambda t: t.track)
    page = [t.has_lyrics for t in tracks]
    marked = [t.instrumental for t in tracks]
    # An instrumental is an answer too, so it completes an album in Browse.
    answered = [t.has_lyrics or t.instrumental for t in tracks]
    assert {v.value for v in browse_facets(lib).lyrics} == {
        "Complete" if all(answered) else "Partial" if any(answered) else "Missing",
    }
    coverage = lyrics_coverage(lib)
    assert (coverage.with_lyrics, coverage.instrumental) == (sum(page), sum(marked))
    return page


def _marked(lib: Library) -> list[bool]:
    """Which tracks the album page calls instrumental."""
    (album,) = lib.albums()
    detail = get_album_detail(lib, _require_id(album.id))
    assert detail is not None
    return [t.instrumental for t in sorted(detail.tracks, key=lambda t: t.track)]


def _file_only(lib: Library) -> list[bool]:
    """Which tracks the album page says have lyrics only because of a file."""
    (album,) = lib.albums()
    detail = get_album_detail(lib, _require_id(album.id))
    assert detail is not None
    return [t.lyrics_file_only for t in sorted(detail.tracks, key=lambda t: t.track)]


def _mark(lib: Library, instrumental: bool, *tracks: Item) -> InstrumentalMarkResult:
    """Mark ``tracks`` by name, or the whole album when none is named."""
    (album,) = lib.albums()
    ids = [_require_id(track.id) for track in tracks] or None
    return mark_instrumental(
        lib,
        album_id=_require_id(album.id),
        request=InstrumentalMarkRequest(instrumental=instrumental, track_ids=ids),
    )


def _recorded(lib: Library) -> list[bool]:
    """Whether each track's ROW holds the record."""
    with lib.transaction() as tx:
        ids = {
            row[0]
            for row in tx.query(
                "SELECT entity_id FROM item_attributes WHERE key = ?", (LYRICS_FILE_FIELD,)
            )
        }
    return [it.id in ids for it in _items(lib)]


@pytest.fixture(autouse=True)
def _strong_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_lookup(monkeypatch, BeetsRec.strong)


def _sync(lib: Library) -> None:
    run_disk_sync(
        lib, on_total=lambda _n: None, on_item=lambda _outcome: None, should_stop=lambda: False
    )


def _choose(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """``matched`` applies the canned release; ``as-is`` parks and is answered so."""
    _install_lookup(monkeypatch, BeetsRec.strong if how == "matched" else BeetsRec.none)


# --- the import ----------------------------------------------------------------


@pytest.mark.parametrize("write", [True, False], ids=["write", "no-write"])
@pytest.mark.parametrize("how", ["matched", "as-is"])
@pytest.mark.parametrize("operation", ["move", "copy", "link", "hardlink", "reflink"])
def test_a_track_whose_lyrics_file_was_carried_has_lyrics_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, how: str, write: bool
) -> None:
    _choose(monkeypatch, how)
    lib = _library(tmp_path, operation)
    if operation == "reflink":
        config["import"]["reflink"] = "auto"  # the test filesystem may not reflink
    config["import"]["write"] = write
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    audio = source / "01 Track 1.flac"
    os.utime(audio, (1_500_000_000, 1_500_000_000))
    before = audio.read_bytes()

    _run(lib, source.parent)

    assert _says(lib) == [True, False]
    track = _items(lib)[0]
    assert track.mb_trackid == ("t1" if how == "matched" else "")
    landed = tmp_path / "music" / _FILED / "01 Airbag 1.flac"
    assert not MediaFile(str(landed)).lyrics
    if how == "as-is":
        assert landed.read_bytes() == before
        assert track.mtime == 1_500_000_000


@pytest.mark.parametrize("how", ["matched", "as-is"])
@pytest.mark.parametrize("operation", ["move", "hardlink", "copy"])
def test_disk_sync_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, how: str
) -> None:
    _choose(monkeypatch, how)
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    _run(lib, source.parent)

    _sync(lib)
    assert _says(lib) == [True, False]

    # And once more with every file newer than its row, so each is read again.
    for audio in (tmp_path / "music" / _FILED).glob("*.flac"):
        os.utime(audio, (4_000_000_000, 4_000_000_000))
    _sync(lib)
    assert [it.mtime for it in _items(lib)] == [4_000_000_000] * 2, "they were read again"
    assert _says(lib) == [True, False]


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_after_a_replace_the_old_lyrics_that_stayed_count(tmp_path: Path, operation: str) -> None:
    """The new download has a file for neither track; the old track 1 had one."""
    lib = _library(tmp_path, operation)
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)

    _run(
        lib,
        _source_folder(tmp_path, "new"),
        duplicates=(DuplicateAction.replace,),
        trash_dir=tmp_path / "trash",
    )

    assert _says(lib) == [True, False]


@pytest.mark.parametrize(
    ("at_the_name", "counts"),
    [("lyrics", True), ("no bytes", False), ("a folder", False), ("a link", False)],
)
@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_what_is_already_at_the_name_is_judged_for_what_it_is(
    tmp_path: Path, operation: str, at_the_name: str, counts: bool
) -> None:
    """The download's own file cannot land, so only what is there can count."""
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    name = tmp_path / "music" / _FILED / "01 Airbag 1.lrc"
    name.parent.mkdir(parents=True)
    if at_the_name == "a folder":
        name.mkdir()
    elif at_the_name == "a link":
        (tmp_path / "elsewhere").write_text("whole")
        name.symlink_to(tmp_path / "elsewhere")
    else:
        name.write_text("mine" if counts else "")

    _run(lib, source)

    assert _says(lib) == [counts, False]


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_an_empty_file_in_the_download_does_not_count_but_a_second_real_one_does(
    tmp_path: Path, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    (source / "01 Track 1.lrc").write_bytes(b"")
    _lyrics(source, "new", "01 Track 1.txt")
    (source / "02 Track 2.lrc").write_bytes(b"")

    _run(lib, source)

    assert _says(lib) == [True, False]


def test_a_carry_that_fails_records_nothing(tmp_path: Path) -> None:
    """The disk refuses the big file part-way; the small one lands."""
    lib = _library(tmp_path, "hardlink")
    source = _source_folder(tmp_path)
    (source / "01 Track 1.lrc").write_bytes(b"x" * (2 << 20))
    _lyrics(source, "new", "02 Track 2.lrc")

    with _no_file_over(1 << 20):
        _run(lib, source)

    assert _says(lib) == [False, True]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_the_import_does_not_open_the_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    (source / "01 Track 1.lrc").chmod(0)

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, source)

    assert _says(lib) == [True, False]
    assert caplog.records == []


def test_a_track_named_like_lyrics_is_not_its_own_lyrics(tmp_path: Path) -> None:
    """beets reads audio by content: here track 2 is a FLAC named ``.lrc``."""
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    (source / "02 Track 2.flac").rename(source / "other.lrc")

    _run(lib, source)

    assert (tmp_path / "music" / _FILED / "02 Airbag 2.lrc").is_file()
    assert _says(lib) == [False, False]


def test_adding_a_library_folder_again_forgets_a_file_that_is_gone(tmp_path: Path) -> None:
    """beets copies the old row's flex fields onto the new one, this record too."""
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc", "02 Track 2.lrc")
    _run(lib, source)
    filed = tmp_path / "music" / _FILED
    (filed / "01 Airbag 1.lrc").rename(tmp_path / "taken-away.lrc")

    _run(lib, filed)

    assert _says(lib) == [False, True]


def test_a_file_an_import_finds_beside_a_marked_track_leaves_the_mark(tmp_path: Path) -> None:
    """The mark first, then the file: adding the folder again keeps the one and
    records the other."""
    lib = _library(tmp_path, "move")
    _run(lib, _source_folder(tmp_path))
    _mark(lib, True, _items(lib)[0])
    filed = tmp_path / "music" / _FILED
    (filed / "01 Airbag 1.lrc").write_text("Instrumental\n")

    _run(lib, filed)

    assert _recorded(lib) == [True, False]
    assert _says(lib) == [False, False]
    assert _marked(lib) == [True, False]
    _mark(lib, False, _items(lib)[0])
    assert _says(lib) == [True, False]


def test_a_download_with_lyrics_in_its_tag_and_in_a_file_gets_its_record(tmp_path: Path) -> None:
    """The tag answers for now; the record is what is left if the tag is emptied."""
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    tags = MediaFile(str(source / "01 Track 1.flac"))
    tags.lyrics = "in the tag"
    tags.save()
    _lyrics(source, "new", "01 Track 1.lrc")

    _run(lib, source)

    assert _items(lib)[0].lyrics == "in the tag"
    assert _recorded(lib) == [True, False]


def test_an_album_imported_as_tracks_counts_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_lookup(monkeypatch, BeetsRec.none)
    lib = _library(tmp_path, "move")
    config["paths"]["singleton"] = "Singles/$title"
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")

    _run(lib, source.parent, choice=ImportAction.astracks)

    assert _recorded(lib) == [True, False]
    assert lyrics_coverage(lib).with_lyrics == 1


@pytest.fixture
def _names_up_to_255() -> Iterator[None]:
    """beets reads ``max_filename_length`` once per process."""
    config["max_filename_length"] = 255
    get_max_filename_length.cache_clear()
    yield
    get_max_filename_length.cache_clear()


@pytest.mark.usefixtures("_names_up_to_255")
def test_a_disk_that_will_not_say_does_not_stop_the_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Track 1's audio name is as long as a name can be and its extension is short,
    so the ``.lrc`` name is one too long to ask about."""
    _choose(monkeypatch, "as-is")
    lib = _library(tmp_path, "move")
    config["paths"]["default"] = "$albumartist/$album/$title"
    source = _source_folder(tmp_path)
    tags = MediaFile(str(source / "01 Track 1.flac"))
    tags.title = "A" * 300
    tags.save()
    (source / "01 Track 1.flac").rename(source / "01 Track 1.fl")
    _lyrics(source, "new", "02 Track 2.lrc")

    with caplog.at_level(logging.WARNING, logger="app.beets.import_sidecars"):
        _run(lib, source)

    names = [os.path.basename(os.fsdecode(it.path)) for it in _items(lib)]
    assert [len(names[0]), names[1]] == [255, "Airbag 2.flac"]
    assert _says(lib) == [False, True]
    failed = os.fsencode(source / "01 Track 1.fl")
    assert [record.getMessage() for record in caplog.records] == [
        f"carrying or recording lyric sidecars failed: {failed!r}"
    ]


# --- one definition ------------------------------------------------------------


def test_the_stored_name_of_the_record_does_not_change() -> None:
    """Libraries hold it: under another name every record in them is forgotten."""
    assert LYRICS_FILE_FIELD == "musicdrop_lyrics_file"


@pytest.mark.parametrize(
    ("text", "counts"),
    [("la", True), ("", False), ("\n\t ", False), ("\xa0\u3000", False), (None, False), (0, True)],
)
def test_every_surface_reads_the_field_the_same_way(
    edit_lib: Library, text: object, counts: bool
) -> None:
    """Set behind beets' back: a legacy row can hold NULL or a number."""
    first = _items(edit_lib)[0]
    with edit_lib.transaction() as tx:
        tx.mutate("UPDATE items SET lyrics = ? WHERE id = ?", (text, first.id))  # type: ignore[arg-type]  # any SQLite value

    assert _says(edit_lib) == [counts, False, False]


def test_the_instrumental_flag_wins_over_a_recorded_file(edit_lib: Library) -> None:
    first = _items(edit_lib)[0]
    first["lyrics_instrumental"] = 1
    first["lyrics_checked"] = 1
    _record(first)

    assert _says(edit_lib) == [False, False, False]
    assert _marked(edit_lib) == [True, False, False]
    assert lyrics_coverage(edit_lib).checked_no_lyrics == 0


@pytest.mark.parametrize("recorded", [True, False])
def test_text_wins_over_the_instrumental_flag(edit_lib: Library, recorded: bool) -> None:
    first = _items(edit_lib)[0]
    first.lyrics = "la"
    first["lyrics_instrumental"] = 1
    first.store()
    if recorded:
        _record(first)

    assert _says(edit_lib) == [True, False, False]
    assert _marked(edit_lib) == [False, False, False]


@pytest.mark.parametrize("marked", [None, 0, 1])
@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("text", ["la", "", "\n\t "])
def test_the_page_says_which_track_has_lyrics_only_because_of_a_file(
    edit_lib: Library, text: str, recorded: bool, marked: int | None
) -> None:
    first = _items(edit_lib)[0]
    first.lyrics = text
    if marked is not None:
        first["lyrics_instrumental"] = marked
    first.store()
    if recorded:
        _record(first)

    file_only = recorded and text != "la" and marked != 1
    assert _file_only(edit_lib) == [file_only, False, False]
    if file_only:
        assert _says(edit_lib) == [True, False, False]
        assert _marked(edit_lib) == [False, False, False]


@pytest.mark.parametrize(
    ("flag", "instrumental"),
    [("1", True), ("0", False), ("", False), ("False", False), ("FALSE", False), (" 0\n", False)],
)
def test_every_surface_reads_the_flag_the_same_way(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch, flag: str, instrumental: bool
) -> None:
    """``beet modify`` stores what was typed when beets' lyrics plugin is off."""
    monkeypatch.delitem(BeetsItem._types, "lyrics_instrumental", raising=False)
    first = _items(edit_lib)[0]
    first["lyrics_instrumental"] = flag
    _record(first)

    assert _says(edit_lib) == [not instrumental, False, False]
    assert _marked(edit_lib) == [instrumental, False, False]


def test_a_recorded_file_is_not_a_checked_miss(edit_lib: Library) -> None:
    first = _items(edit_lib)[0]
    first["lyrics_checked"] = 1
    first[LYRICS_FILE_FIELD] = 1
    first.store()

    coverage = lyrics_coverage(edit_lib)
    assert (coverage.with_lyrics, coverage.checked_no_lyrics) == (1, 0)


def test_an_emptied_checked_value_is_not_a_recorded_miss(edit_lib: Library) -> None:
    """The fetch gate reads it the same way, and searches."""
    first = _items(edit_lib)[0]
    first["lyrics_checked"] = ""
    first.store()

    assert lyrics_coverage(edit_lib).checked_no_lyrics == 0


def test_coverage_of_an_empty_library_is_all_zeros(tmp_path: Path) -> None:
    coverage = lyrics_coverage(_library(tmp_path, "move"))

    assert set(coverage.model_dump().values()) == {0}


def test_a_value_on_the_album_says_nothing_about_its_tracks(edit_lib: Library) -> None:
    """beets answers an item's missing field with the album's."""
    (album,) = edit_lib.albums()
    album[LYRICS_FILE_FIELD] = 1
    album.store(inherit=False)
    assert _items(edit_lib)[0].get(LYRICS_FILE_FIELD) is not None, "the fallback is live"

    assert _says(edit_lib) == [False, False, False]


def test_a_track_with_only_a_lyrics_file_can_be_marked_and_the_mark_taken_back(
    edit_lib: Library,
) -> None:
    _record(_items(edit_lib)[0])

    marked = _mark(edit_lib, True, _items(edit_lib)[0])

    assert (marked.changed, marked.skipped_with_lyrics) == (1, 0)
    assert _says(edit_lib) == [False, False, False]
    assert _marked(edit_lib) == [True, False, False]
    assert _file_only(edit_lib) == [False, False, False]

    assert _mark(edit_lib, False, _items(edit_lib)[0]).changed == 1
    assert _says(edit_lib) == [True, False, False]
    assert _marked(edit_lib) == [False, False, False]
    assert _file_only(edit_lib) == [True, False, False]


def test_a_track_with_text_and_a_lyrics_file_is_not_marked(edit_lib: Library) -> None:
    first = _items(edit_lib)[0]
    first.lyrics = "la"
    _record(first)

    named = _mark(edit_lib, True, first)

    assert (named.changed, named.skipped_with_lyrics) == (0, 1)


def test_a_stale_mark_comes_off_a_named_track_that_has_text(edit_lib: Library) -> None:
    first = _items(edit_lib)[0]
    first.lyrics = "la"
    first["lyrics_instrumental"] = 1
    first.store()

    taken = _mark(edit_lib, False, first)

    assert (taken.changed, taken.skipped_with_lyrics) == (1, 0)
    assert _marked(edit_lib) == [False, False, False]


def test_marking_the_whole_album_passes_over_a_track_the_page_shows_with_lyrics(
    edit_lib: Library,
) -> None:
    """The page offers "Mark all 2" here, so two are marked."""
    _record(_items(edit_lib)[0])

    assert _mark(edit_lib, True).changed == 2

    assert _says(edit_lib) == [True, False, False]
    assert _marked(edit_lib) == [False, True, True]


def test_coverage_looks_at_each_text_once(edit_lib: Library) -> None:
    """A tag can hold megabytes of blank text, and every look trims all of it."""
    for item, text in zip(_items(edit_lib), ("la", " ", "\n"), strict=True):
        item.lyrics = text
        item.store()
    trimmed: list[str] = []

    def trim(text: str, characters: str) -> str:
        trimmed.append(text)
        return text.strip(characters)

    with edit_lib.transaction():
        edit_lib._connection().create_function("trim", 2, trim, deterministic=True)

    assert lyrics_coverage(edit_lib).with_lyrics == 1
    assert sorted(trimmed) == ["\n", " ", "la"]


# --- the fetch gate ------------------------------------------------------------


class _Web:
    """A lyrics backend that counts the questions; ``answer`` is what it finds."""

    def __init__(self, answer: str | None = None) -> None:
        self.asked = 0
        self._answer = answer

    def fetch(self, *_a: object) -> Lyrics | None:
        self.asked += 1
        return None if self._answer is None else Lyrics(self._answer, "lrclib", "u")

    @property
    def backends(self) -> list[_Web]:
        return [self]


def _beside(item: Item, ext: str = ".lrc") -> Path:
    return Path(os.fsdecode(item.path)).with_suffix(ext)


def _record(item: Item) -> None:
    item[LYRICS_FILE_FIELD] = 1
    item.store()


def _fresh(lib: Library) -> Item:
    """Track 1 as a sweep loads it."""
    return _items(lib)[0]


@pytest.mark.parametrize("recheck", [True, False])
@pytest.mark.parametrize("missed_before", [True, False])
def test_a_file_placed_by_hand_is_recorded_and_not_searched_for(
    edit_lib: Library, missed_before: bool, recheck: bool
) -> None:
    item = _fresh(edit_lib)
    if missed_before:
        item["lyrics_checked"] = 1
        item.store()
    lyrics = _beside(item)
    lyrics.write_text("[00:01.00] mine\n")
    audio = Path(os.fsdecode(item.path))
    before = (audio.read_bytes(), audio.stat().st_mtime_ns, item.mtime)
    web = _Web("theirs")
    assert _says(edit_lib) == [False, False, False]

    outcome = fetch_item_lyrics(
        web, _fresh(edit_lib), force=False, write=True, recheck_misses=recheck
    )

    assert (outcome.status, web.asked) == ("skipped_existing", 0)
    assert _says(edit_lib) == [True, False, False]
    after = _fresh(edit_lib)
    assert not after.lyrics
    now = (audio.read_bytes(), audio.stat().st_mtime_ns, after.mtime)
    assert now == before
    assert lyrics.read_text() == "[00:01.00] mine\n"


@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize("text", ["", "in the tag"])
def test_a_file_that_is_gone_is_forgotten_and_the_track_searched_for(
    edit_lib: Library, text: str, force: bool
) -> None:
    item = _fresh(edit_lib)
    item.lyrics = text
    _record(item)
    web = _Web()

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=force, write=False)

    assert outcome.status == "not_found"
    assert web.asked > 0
    assert _recorded(edit_lib) == [False, False, False]
    assert _says(edit_lib) == [bool(text), False, False]


def test_blank_text_is_a_recorded_miss_like_no_text(edit_lib: Library) -> None:
    item = _fresh(edit_lib)
    item.lyrics = "\n"
    item["lyrics_checked"] = 1
    item.store()
    web = _Web("theirs")

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)

    assert (outcome.status, web.asked) == ("skipped_checked", 0)


def test_blank_text_with_a_file_beside_it_is_not_searched_for(edit_lib: Library) -> None:
    item = _fresh(edit_lib)
    item.lyrics = "\n"
    item.store()
    _beside(item).write_text("mine")
    web = _Web("theirs")

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)

    assert (outcome.status, web.asked) == ("skipped_existing", 0)
    assert _says(edit_lib) == [True, False, False]


def test_force_searches_all_the_same(edit_lib: Library) -> None:
    item = _fresh(edit_lib)
    _beside(item).write_text("mine")

    outcome = fetch_item_lyrics(_Web("theirs"), item, force=True, write=False)

    assert outcome.status == "found"
    assert _beside(item).read_text() == "mine"


@pytest.mark.parametrize("kind", ["no bytes", "a link", "a folder", "a marker", "a timed marker"])
def test_what_is_not_lyrics_is_forgotten_and_the_track_searched_for(
    edit_lib: Library, kind: str
) -> None:
    """The marker is the one an import records: it opens nothing, so it cannot tell."""
    item = _fresh(edit_lib)
    name = _beside(item)
    if kind == "a folder":
        name.mkdir()
    elif kind == "a link":
        name.with_suffix(".real").write_text("whole")
        name.symlink_to(name.with_suffix(".real"))
    else:
        name.write_text(
            {
                "no bytes": "",
                "a marker": "[Instrumental]\n",
                "a timed marker": "[00:01.00] [Instrumental]\n",
            }[kind]
        )
    _record(item)
    web = _Web()

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)

    assert outcome.status == "not_found"
    assert web.asked > 0
    assert _says(edit_lib) == [False, False, False]


def test_a_marker_beside_real_lyrics_does_not_hide_them(edit_lib: Library) -> None:
    item = _fresh(edit_lib)
    _beside(item, ".lrc").write_text("[Instrumental]\n")
    _beside(item, ".txt").write_text("mine\n")
    web = _Web("theirs")

    outcome = fetch_item_lyrics(web, item, force=False, write=False)

    assert (outcome.status, web.asked) == ("skipped_existing", 0)
    assert _says(edit_lib) == [True, False, False]


@pytest.mark.parametrize("gone", [True, False])
def test_a_flagged_instrumental_is_still_skipped_as_one_and_its_record_put_right(
    edit_lib: Library, gone: bool
) -> None:
    item = _fresh(edit_lib)
    item["lyrics_instrumental"] = 1
    if gone:
        _record(item)
    else:
        item.store()
        _beside(item).write_text("mine")
    web = _Web("theirs")

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)

    assert (outcome.status, web.asked) == ("skipped_instrumental", 0)
    assert _recorded(edit_lib) == [not gone, False, False]
    assert _says(edit_lib) == [False, False, False]
    assert _marked(edit_lib) == [True, False, False]

    # Why the record is kept up behind the mark: this has to be right at once.
    _mark(edit_lib, False, _fresh(edit_lib))
    assert _says(edit_lib) == [not gone, False, False]


@pytest.mark.skipif(os.geteuid() == 0, reason="root looks into any folder")
@pytest.mark.parametrize("mode", [0o000, 0o600], ids=["cannot open", "cannot search"])
@pytest.mark.parametrize("recorded", [True, False])
def test_a_folder_that_cannot_be_looked_into_changes_no_record(
    edit_lib: Library, recorded: bool, mode: int
) -> None:
    item = _fresh(edit_lib)
    if recorded:
        _record(item)
    else:
        _beside(item).write_text("mine")
    folder = _beside(item).parent
    web = _Web()

    folder.chmod(mode)
    try:
        outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)
    finally:
        folder.chmod(0o755)

    assert outcome.status == ("skipped_existing" if recorded else "not_found")
    assert _recorded(edit_lib) == [recorded, False, False]


@pytest.mark.skipif(os.geteuid() == 0, reason="root looks into any folder")
def test_text_in_a_folder_that_cannot_be_looked_into_is_searched_for(edit_lib: Library) -> None:
    """The record answers only for a track without text."""
    item = _fresh(edit_lib)
    item.lyrics = "in the tag"
    _record(item)
    folder = _beside(item).parent

    folder.chmod(0)
    try:
        outcome = fetch_item_lyrics(_Web(), _fresh(edit_lib), force=False, write=False)
    finally:
        folder.chmod(0o755)

    assert outcome.status == "not_found"


def test_a_fetch_does_not_look_through_a_linked_album_folder(edit_lib: Library) -> None:
    """No file is in it, so looking through the link would drop the record."""
    item = _fresh(edit_lib)
    _record(item)
    folder = _beside(item).parent
    elsewhere = folder.with_name("elsewhere")
    folder.rename(elsewhere)
    folder.symlink_to(elsewhere)
    web = _Web("theirs")

    outcome = fetch_item_lyrics(web, _fresh(edit_lib), force=False, write=False)

    assert (outcome.status, web.asked) == ("skipped_existing", 0)
    assert _recorded(edit_lib) == [True, False, False]


#: Neither can name a file. beets writes no such row; a damaged library can hold one.
_ODD_PATHS = {"no path": None, "a NUL in the name": b"Radiohead/In Rainbows/01\x00.flac"}


def _damage(lib: Library, path: bytes | None, text: str) -> None:
    """Make track 1's row an odd one, behind beets' back."""
    with lib.transaction() as tx:
        tx.mutate(
            "UPDATE items SET path = ?, lyrics = ? WHERE id = ?",
            (path, text, _require_id(_items(lib)[0].id)),
        )


@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize("answer", [None, "theirs", "[Instrumental]"])
@pytest.mark.parametrize("text", ["", "in the tag"])
@pytest.mark.parametrize("path", _ODD_PATHS.values(), ids=_ODD_PATHS)
def test_an_odd_path_is_a_track_without_files(
    edit_lib: Library, path: bytes | None, text: str, answer: str | None, force: bool
) -> None:
    """Its field is still filled, and nothing is written or recorded beside it."""
    _record(_items(edit_lib)[0])
    _damage(edit_lib, path, text)

    outcome = fetch_item_lyrics(_Web(answer), _fresh(edit_lib), force=force, write=True)

    expected = {None: "not_found", "theirs": "found", "[Instrumental]": "instrumental"}[answer]
    if not force and not text:
        expected = "skipped_existing"  # nothing could be looked up, so the record stands
    assert (outcome.status, outcome.written) == (expected, False)
    assert _recorded(edit_lib) == [True, False, False]


@pytest.mark.parametrize("text", ["", "in the tag"])
@pytest.mark.parametrize("path", _ODD_PATHS.values(), ids=_ODD_PATHS)
def test_an_odd_path_does_not_end_a_library_wide_run(
    edit_lib: Library, tmp_path: Path, path: bytes | None, text: str
) -> None:
    _damage(edit_lib, path, text)
    registry = LyricsBackfillRegistry()
    registry.start(writes_enabled=True)

    sweep(
        registry,
        make_test_handle(edit_lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=True,
        make_plugin=_plugin_of(_Web("theirs")),
    )

    state = registry.state()
    assert (state.phase, state.error, state.found) == ("done", None, 3)
    assert [item.lyrics for item in _items(edit_lib)] == ["theirs"] * 3


def test_a_nul_inside_the_name_in_a_real_folder_leaves_the_record_alone(
    edit_lib: Library,
) -> None:
    """The folder opens, so only the name's own check stands before the lookup."""
    item = _fresh(edit_lib)
    _record(item)
    _damage(edit_lib, os.fsencode(Path(os.fsdecode(item.path)).with_name("0\x001.flac")), "")

    outcome = fetch_item_lyrics(_Web("theirs"), _fresh(edit_lib), force=False, write=True)

    assert outcome.status == "skipped_existing"
    assert _recorded(edit_lib) == [True, False, False]


def test_a_name_too_long_for_its_lyrics_file_leaves_the_record_alone(edit_lib: Library) -> None:
    """A healthy library can hold it: 255 bytes with a short extension."""
    item = _fresh(edit_lib)
    old = Path(os.fsdecode(item.path))
    longest = old.with_name("a" * 252 + ".wv")
    old.rename(longest)
    item.path = os.fsencode(longest)
    _record(item)

    outcome = fetch_item_lyrics(_Web("theirs"), _fresh(edit_lib), force=False, write=True)

    assert outcome.status == "skipped_existing"
    assert _recorded(edit_lib) == [True, False, False]


def test_an_empty_path_is_still_reported_by_beets(
    edit_lib: Library, caplog: pytest.LogCaptureFixture
) -> None:
    """beets stores ``b""`` for a track without a file, and names the failed tag write."""
    _damage(edit_lib, b"", "")

    with caplog.at_level(logging.ERROR, logger="beets"):
        outcome = fetch_item_lyrics(_Web("theirs"), _fresh(edit_lib), force=False, write=True)

    assert (outcome.status, outcome.written) == ("found", False)
    assert [record.getMessage() for record in caplog.records] == [
        "error reading : [Errno 2] No such file or directory: ''"
    ]


def test_a_record_that_is_right_costs_no_store_and_leaves_no_folder_open(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _fresh(edit_lib)
    _beside(item).write_text("mine")
    _record(item)
    again = _fresh(edit_lib)
    stored: list[object] = []
    monkeypatch.setattr(type(again), "store", lambda self, fields=None: stored.append(self))
    open_before = len(os.listdir("/proc/self/fd"))

    outcome = fetch_item_lyrics(_Web(), again, force=False, write=False)

    assert outcome.status == "skipped_existing"
    assert stored == []
    assert len(os.listdir("/proc/self/fd")) == open_before


def test_names_asked_in_an_open_folder_are_bare(edit_lib: Library) -> None:
    """A full path would ignore the open folder and walk the tree a second time."""
    item = _fresh(edit_lib)
    lyrics = _beside(item)
    lyrics.write_text("mine")
    folder = os.open(lyrics.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert lyrics_files_beside(item.path, dir_fd=folder) == [lyrics.name]
    finally:
        os.close(folder)
    assert lyrics_files_beside(item.path) == [str(lyrics)]


def test_a_track_with_text_is_not_stored_again_for_its_file(edit_lib: Library) -> None:
    """Every fetched track is one, so recording them would write the whole library."""
    item = _fresh(edit_lib)
    item.lyrics = "in the tag"
    item.store()
    _beside(item).write_text("mine")

    outcome = fetch_item_lyrics(_Web(), _fresh(edit_lib), force=False, write=False)

    assert outcome.status == "skipped_existing"
    assert _recorded(edit_lib) == [False, False, False]


@pytest.mark.parametrize("whole_library", [True, False])
def test_an_album_imported_before_the_record_existed_catches_up_on_a_sweep(
    tmp_path: Path, whole_library: bool
) -> None:
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc", "02 Track 2.txt")
    _run(lib, source)
    with lib.transaction() as tx:
        tx.mutate("DELETE FROM item_attributes WHERE key = ?", (LYRICS_FILE_FIELD,))
    assert _says(lib) == [False, False]
    (album,) = lib.albums()
    web = _Web("theirs")
    registry = LyricsBackfillRegistry()
    registry.start(writes_enabled=True)

    sweep(
        registry,
        make_test_handle(lib, beets_dir_for(tmp_path)),
        delay=0.0,
        write=True,
        album_id=None if whole_library else _require_id(album.id),
        make_plugin=_plugin_of(web),
    )

    state = registry.state()
    assert (state.phase, state.skipped, state.found, web.asked) == ("done", 2, 0, 0)
    assert _says(lib) == [True, True]


def _plugin_of(web: _Web) -> Any:
    def make(*, lrclib_only: bool) -> _Web:
        return web

    return make
