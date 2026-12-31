"""An import carries each track's ``.lrc``/``.txt`` beside it into the library.

Real beets, real FLACs, a real ``Library`` and a real Trash, driven through the
app's own ``WebImportSession`` + ``run_import_worker``. Only the MusicBrainz
lookup is canned. Every run is INLINE, on the test's own thread: a switch that
stayed on after a run would be invisible from a worker thread that has ended.
"""

from __future__ import annotations

import errno
import logging
import os
import resource
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from beets import config
from beets.autotag.match import Recommendation as BeetsRec
from beets.library import Item
from beets.plugins import BeetsPlugin
from beets.util import FilesystemError

from app.beets import sidecars
from app.beets.import_session import ImportBridge, WebImportSession, run_import_worker
from app.beets.import_sidecars import ImportSidecars
from app.beets.library import close_library
from app.beets.setup import reset_beets_globals, setup_beets
from app.beets.trash import trash_album
from app.models.import_models import (
    DuplicateAction,
    DuplicateDecision,
    DuplicatePrompt,
    ImportAction,
    ImportChoice,
    ParkedAlbum,
)
from tests.conftest import origins_for
from tests.test_import_incremental_e2e import (
    _install_lookup,
    _library,
    _source_folder,
    _stop_during_placement,
)

if TYPE_CHECKING:
    from beets.library import Library

#: Where ``_source_folder``'s two tracks land under the test path format.
_FILED = Path("Radiohead") / "OK Computer"


class _Answers(ImportBridge):
    """A bridge that answers at once, so a run needs no second thread."""

    def __init__(self, *duplicates: DuplicateAction, choice: ImportAction) -> None:
        super().__init__()
        self._duplicates = list(duplicates)
        self._choice = choice

    def park(self, parked: ParkedAlbum, art_source: str | None = None) -> ImportChoice:
        return ImportChoice(action=self._choice)

    def park_duplicate(
        self, prompt: DuplicatePrompt, art_source: str | None = None
    ) -> DuplicateDecision:
        return DuplicateDecision(action=self._duplicates.pop(0))


def _run(
    lib: Library,
    *sources: Path,
    duplicates: tuple[DuplicateAction, ...] = (),
    trash_dir: Path | None = None,
    choice: ImportAction = ImportAction.asis,
) -> None:
    session = WebImportSession(
        lib,
        None,
        [os.fsencode(source) for source in sources],
        None,
        _Answers(*duplicates, choice=choice),
        trash_dir,
        trash_origins_dir=None if trash_dir is None else origins_for(trash_dir),
    )
    run_import_worker(session, incremental=False)


def _lyrics(source: Path, tag: str, *names: str) -> None:
    for name in names:
        (source / name).write_text(f"[00:01.00] {tag} {name}\n", encoding="utf-8")


def _files(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if not p.is_dir())


def _sidecar_log(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [m for r in caplog.records if "lyric sidecar" in (m := r.getMessage())]


def _two_filesystems(monkeypatch: pytest.MonkeyPatch, one: Path) -> None:
    """A rename into or out of ``one`` answers what the kernel says between two mounts."""
    real_rename = os.rename

    def rename(src: str, dst: str, **kwargs: int | None) -> None:
        if Path(src).is_relative_to(one) != Path(dst).is_relative_to(one):
            raise OSError(errno.EXDEV, "Invalid cross-device link", src, None, dst)
        real_rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", rename)


@contextmanager
def _no_file_over(size: int) -> Iterator[None]:
    """The kernel stops every write at ``size``, whichever way a file is copied."""
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (size, hard))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))


@pytest.fixture(autouse=True)
def _strong_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_lookup(monkeypatch, BeetsRec.strong)


# --- the file operations -------------------------------------------------------


def test_a_move_import_carries_the_lyrics_and_beets_removes_the_folder(tmp_path: Path) -> None:
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc", "01 Track 1.txt", "02 Track 2.lrc")

    _run(lib, source.parent)

    filed = tmp_path / "music" / _FILED
    assert _files(filed) == [
        "01 Airbag 1.flac",
        "01 Airbag 1.lrc",
        "01 Airbag 1.txt",
        "02 Airbag 2.flac",
        "02 Airbag 2.lrc",
    ]
    assert (filed / "01 Airbag 1.txt").read_text() == "[00:01.00] new 01 Track 1.txt\n"
    assert (filed / "02 Airbag 2.lrc").read_text() == "[00:01.00] new 02 Track 2.lrc\n"
    assert not source.exists(), "beets removes the emptied album folder by its own rule"


def test_an_album_folder_picked_directly_is_left_empty(tmp_path: Path) -> None:
    """beets never removes the folder it was pointed at, only folders below it."""
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")

    _run(lib, source)

    assert (tmp_path / "music" / _FILED / "01 Airbag 1.lrc").is_file()
    assert list(source.iterdir()) == []


@pytest.mark.parametrize("operation", ["copy", "hardlink", "link", "reflink"])
def test_an_import_that_keeps_the_download_copies_the_lyrics(
    tmp_path: Path, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    if operation == "reflink":
        config["import"]["reflink"] = "auto"  # the test filesystem may not reflink
    source = _source_folder(tmp_path)
    _lyrics(source, "seed", "01 Track 1.lrc")
    seed = source / "01 Track 1.lrc"
    before = seed.stat()

    _run(lib, source.parent)

    landed = tmp_path / "music" / _FILED / "01 Airbag 1.lrc"
    assert landed.read_bytes() == seed.read_bytes() == b"[00:01.00] seed 01 Track 1.lrc\n"
    assert landed.is_file()
    assert not landed.is_symlink()
    after = seed.stat()
    assert (after.st_ino, after.st_nlink, after.st_mtime_ns) == (
        before.st_ino,
        1,
        before.st_mtime_ns,
    )
    assert landed.stat().st_ino != after.st_ino
    assert landed.stat().st_nlink == 1


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_tracks_without_lyrics_are_imported_without_a_word(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, _source_folder(tmp_path))

    assert len(_files(tmp_path / "music" / _FILED)) == 2
    assert _sidecar_log(caplog) == []


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_an_empty_lyrics_file_stays_in_the_download(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    """No bytes is no lyrics. In the library it would stop a fetch from writing one."""
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    (source / "01 Track 1.lrc").write_bytes(b"")
    _lyrics(source, "new", "01 Track 1.txt")
    (source / "02 Track 2.txt").write_bytes(b"")

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, source)

    assert _files(tmp_path / "music" / _FILED) == [
        "01 Airbag 1.flac",
        "01 Airbag 1.txt",
        "02 Airbag 2.flac",
    ]
    assert (source / "01 Track 1.lrc").read_bytes() == b""
    assert (source / "02 Track 2.txt").read_bytes() == b""
    assert _sidecar_log(caplog) == [
        f"lyric sidecar left, empty: {str(source / '01 Track 1.lrc')!r}",
        f"lyric sidecar left, empty: {str(source / '02 Track 2.txt')!r}",
    ]


@pytest.mark.parametrize("kind", ["pipe", "link to an empty file"])
def test_what_is_not_a_file_is_refused_for_what_it_is(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, kind: str
) -> None:
    """Neither has bytes of its own. "Empty" is said of a file only."""
    odd = tmp_path / "01 Track 1.lrc"
    if kind == "pipe":
        os.mkfifo(odd)
    else:
        (tmp_path / "empty").write_bytes(b"")
        odd.symlink_to(tmp_path / "empty")

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        ImportSidecars().carry(
            os.fsencode(tmp_path / "01 Track 1.flac"),
            os.fsencode(tmp_path / "01 Airbag 1.flac"),
            sidecars.move_sidecar,
        )

    assert _sidecar_log(caplog) == [f"lyric sidecar kept, not a regular file: {str(odd)!r}"]
    assert not os.path.lexists(tmp_path / "01 Airbag 1.lrc")


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_a_track_named_like_lyrics_is_filed_as_a_track(tmp_path: Path, operation: str) -> None:
    """beets reads audio by content: a FLAC named ``01 Track 1.lrc`` is track 2."""
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    (source / "02 Track 2.flac").rename(source / "01 Track 1.lrc")

    _run(lib, source)

    filed = tmp_path / "music" / _FILED
    with lib.music_dir_context():
        rows = {i.track: Path(os.fsdecode(i.filepath)).name for i in lib.items()}
    assert rows == {1: "01 Airbag 1.flac", 2: "02 Airbag 2.lrc"}
    assert _files(filed) == ["01 Airbag 1.flac", "02 Airbag 2.lrc"]


# --- only during an import -----------------------------------------------------


def test_nothing_is_carried_for_a_move_made_after_the_import(tmp_path: Path) -> None:
    """Reorganize, tag edit and Trash own their sidecars; the import must not act on them."""
    lib = _library(tmp_path, "move")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    _run(lib, source.parent)
    (album,) = lib.albums()
    trash = tmp_path / "trash"

    trash_album(lib, album, trash_dir=trash, origins_dir=origins_for(trash))

    assert (tmp_path / "music" / _FILED / "01 Airbag 1.lrc").is_file()
    assert [name for name in _files(trash) if name.endswith(".lrc")] == []


def test_a_run_that_raises_half_way_stops_carrying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib = _library(tmp_path, "hardlink")
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc", "02 Track 2.lrc")
    armed = _stop_during_placement(monkeypatch, "hardlink", 2)
    with pytest.raises(FilesystemError):
        _run(lib, source.parent)
    armed["on"] = False
    filed = tmp_path / "music" / _FILED
    assert _files(filed) == ["01 Airbag 1.flac", "01 Airbag 1.lrc"], "track 1 kept its lyrics"

    with lib.music_dir_context():
        item = next(i for i in lib.items() if i.track == 1)
        item.title = "Renamed"
        item.move()

    assert _files(filed) == ["01 Airbag 1.lrc", "01 Renamed.flac"]


# --- Replace -------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_after_a_replace_the_new_downloads_lyrics_win_track_by_track(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc", "01 Track 1.txt", "02 Track 2.lrc")
    _run(lib, old)
    filed = tmp_path / "music" / _FILED
    kept = (filed / "02 Airbag 2.lrc").stat()
    new = _source_folder(tmp_path, "new")
    _lyrics(new, "new", "01 Track 1.lrc")
    trash = tmp_path / "trash"

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=trash)

    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] new 01 Track 1.lrc\n"
    assert (filed / "01 Airbag 1.txt").read_text() == "[00:01.00] old 01 Track 1.txt\n"
    assert (filed / "02 Airbag 2.lrc").read_text() == "[00:01.00] old 02 Track 2.lrc\n"
    # A rename would keep the inode and change the ctime: it never left, not even
    # to Trash and back.
    assert (filed / "02 Airbag 2.lrc").stat().st_ctime_ns == kept.st_ctime_ns
    # The one that lost its place is beside its own track, in the old album's entry.
    (entry,) = trash.iterdir()
    assert _files(entry) == [
        str(_FILED / "01 Airbag 1.flac"),
        str(_FILED / "01 Airbag 1.lrc"),
        str(_FILED / "02 Airbag 2.flac"),
    ]
    in_trash = entry / _FILED / "01 Airbag 1.lrc"
    assert in_trash.read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    assert _sidecar_log(caplog) == [
        f"lyric sidecar replaced, moved to Trash: {str(filed / '01 Airbag 1.lrc')!r}"
        f" -> {str(in_trash)!r}"
    ]


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_after_a_replace_an_empty_new_lyrics_file_leaves_the_old_one(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)
    filed = tmp_path / "music" / _FILED
    kept = (filed / "01 Airbag 1.lrc").stat()
    new = _source_folder(tmp_path, "new")
    (new / "01 Track 1.lrc").write_bytes(b"")
    trash = tmp_path / "trash"

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=trash)

    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    # It never left, not even to Trash and back.
    assert (filed / "01 Airbag 1.lrc").stat().st_ctime_ns == kept.st_ctime_ns
    (entry,) = trash.iterdir()
    assert _files(entry) == [
        str(_FILED / "01 Airbag 1.flac"),
        str(_FILED / "02 Airbag 2.flac"),
    ]
    assert _sidecar_log(caplog) == [f"lyric sidecar left, empty: {str(new / '01 Track 1.lrc')!r}"]


def _beside(lib: Library, track: Path, *, album: str) -> None:
    """A library album holding ``track`` alone, whether or not the file is there."""
    item = Item(album=album, albumartist="Radiohead", artist="Radiohead", title="Airbag 1", track=1)
    item.path = os.fsencode(track)
    with lib.music_dir_context():
        lib.add_album([item])


def test_a_replace_leaves_a_sidecar_another_albums_track_claims(tmp_path: Path) -> None:
    """One ``.lrc``, two albums' tracks: it is both albums' lyrics.

    Delete's half is
    ``test_delete.py::test_a_delete_leaves_a_sidecar_another_albums_track_claims``.
    """
    lib = _library(tmp_path, "move")
    config["paths"]["default"] = "$albumartist/$track $title"
    _run(lib, _source_folder(tmp_path, "old"))
    folder = tmp_path / "music" / "Radiohead"
    shutil.copyfile(folder / "01 Airbag 1.flac", folder / "01 Airbag 1.mp3")
    _beside(lib, folder / "01 Airbag 1.mp3", album="B-Sides")
    for name in ("01 Airbag 1.lrc", "02 Airbag 2.lrc"):
        (folder / name).write_text("curated")
    new = _source_folder(tmp_path, "new")
    _lyrics(new, "new", "01 Track 1.lrc", "02 Track 2.lrc")
    trash = tmp_path / "trash"

    _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=trash)

    assert (folder / "01 Airbag 1.lrc").read_text() == "curated"
    assert (new / "01 Track 1.lrc").is_file(), "the download's own stays, not lost"
    # The control: the replaced album's other track shares its stem with nobody.
    assert (folder / "02 Airbag 2.lrc").read_text() == "[00:01.00] new 02 Track 2.lrc\n"
    assert [p.name for p in trash.rglob("*.lrc")] == ["02 Airbag 2.lrc"]


def test_a_row_the_same_replace_drops_claims_no_sidecar(tmp_path: Path) -> None:
    """Two copies of the album replaced at once, one of them a row whose file is gone."""
    lib = _library(tmp_path, "move")
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)
    filed = tmp_path / "music" / _FILED
    _beside(lib, filed / "01 Airbag 1.mp3", album="OK Computer")
    new = _source_folder(tmp_path, "new")
    _lyrics(new, "new", "01 Track 1.lrc")

    _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=tmp_path / "trash")

    assert len(list(lib.albums())) == 1, "both old copies were replaced"
    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] new 01 Track 1.lrc\n"


def test_a_replace_gives_up_no_name_to_the_next_album_of_the_run(tmp_path: Path) -> None:
    """Two folders, one run: the first is a Replace, the second is a keep-both."""
    lib = _library(tmp_path, "move")
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "02 Track 2.lrc")
    _run(lib, old)
    replacement = _source_folder(tmp_path, "new-a")
    (replacement / "02 Track 2.flac").rename(tmp_path / "set-aside.flac")
    beside = _source_folder(tmp_path, "new-b")
    _lyrics(beside, "beside", "02 Track 2.lrc")

    _run(
        lib,
        replacement,
        beside,
        duplicates=(DuplicateAction.replace, DuplicateAction.keep_both),
        trash_dir=tmp_path / "trash",
    )

    filed = tmp_path / "music" / _FILED
    assert (filed / "02 Airbag 2.flac").is_file(), "the second album landed on the freed name"
    assert (filed / "02 Airbag 2.lrc").read_text() == "[00:01.00] old 02 Track 2.lrc\n"
    assert (beside / "02 Track 2.lrc").is_file()


@pytest.mark.parametrize("had_lyrics", [True, False])
def test_a_replaced_name_is_given_up_once(tmp_path: Path, had_lyrics: bool) -> None:
    """Two new tracks on one stem (``.flac`` and ``.mp3``): the second is no Replace.

    The old album having no lyrics is the sharp half: its place in Trash is free,
    so nothing but the pop keeps the first track's new lyrics out of it.

    Again with ``x.lrc`` itself a track: not carried, and it uses the name up too.
    """
    for folder in ("lib", "trash", "dl"):
        (tmp_path / folder).mkdir()
    if had_lyrics:
        (tmp_path / "lib" / "01 A.lrc").write_text("old")
    (tmp_path / "dl" / "x.lrc").write_text("first")
    (tmp_path / "dl" / "y.lrc").write_text("second")
    pair = (str(tmp_path / "lib/01 A.flac"), str(tmp_path / "trash/01 A.flac"))
    for tracks in (set[bytes](), {os.fsencode(tmp_path / "dl/x.lrc")}):
        carrier = ImportSidecars(tracks)
        carrier.album_replaced([pair])

        for source, landed in (("dl/x.flac", "lib/01 A.flac"), ("dl/y.mp3", "lib/01 A.mp3")):
            carrier.carry(
                os.fsencode(tmp_path / source),
                os.fsencode(tmp_path / landed),
                sidecars.copy_sidecar,
            )

        assert (tmp_path / "lib/01 A.lrc").read_text() == "first"
        assert _files(tmp_path / "trash") == (["01 A.lrc"] if had_lyrics else [])


def test_a_replace_whose_new_lyrics_cannot_be_written_puts_the_old_ones_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    lib = _library(tmp_path, "hardlink")
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)
    new = _source_folder(tmp_path, "new")
    _lyrics(new, "new", "01 Track 1.lrc")

    def full(reader: Any, writer: Any, *args: Any) -> None:
        writer.write(reader.read(4))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("app.beets.sidecars.shutil.copyfileobj", full)
    with caplog.at_level(logging.WARNING, logger="app.beets.sidecars"):
        _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=tmp_path / "trash")

    assert len(list(lib.items())) == 2, "the import itself landed"
    filed = tmp_path / "music" / _FILED
    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    assert "lyric sidecar copy failed" in caplog.text


def test_a_replace_whose_new_lyrics_stop_half_way_across_filesystems_keeps_the_old(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Under a move, with the download on its own mount and the write failing part-way."""
    lib = _library(tmp_path, "move")
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)
    new = _source_folder(tmp_path, "new")
    size = 2 << 20
    (new / "01 Track 1.lrc").write_bytes(b"x" * size)
    trash = tmp_path / "trash"

    _two_filesystems(monkeypatch, tmp_path / "downloads")
    with caplog.at_level(logging.WARNING, logger="app.beets"), _no_file_over(size // 2):
        _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=trash)

    filed = tmp_path / "music" / _FILED
    assert _files(filed) == ["01 Airbag 1.flac", "01 Airbag 1.lrc", "02 Airbag 2.flac"]
    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    assert (new / "01 Track 1.lrc").stat().st_size == size
    assert list(trash.rglob("*.lrc")) == []
    # It went to Trash and came back, so nothing says it is there.
    (line,) = _sidecar_log(caplog)
    assert line.startswith("lyric sidecar copy failed")


def test_a_replaced_sidecar_that_cannot_come_back_is_said_to_be_in_trash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    for folder in ("lib", "trash", "dl"):
        (tmp_path / folder).mkdir()
    old, new = tmp_path / "lib/01 A.lrc", tmp_path / "dl/x.lrc"
    old.write_text("old")
    new.write_text("new")
    carrier = ImportSidecars()
    carrier.album_replaced([(str(tmp_path / "lib/01 A.flac"), str(tmp_path / "trash/01 A.flac"))])

    def taken(_src: str, dst: str) -> bool:
        Path(dst).write_text("someone else's")
        return False

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        carrier.carry(os.fsencode(new.with_suffix(".flac")), os.fsencode(old), taken)

    assert (tmp_path / "trash/01 A.lrc").read_text() == "old"
    assert _sidecar_log(caplog)[-1].startswith("lyric sidecar replaced, moved to Trash: ")


def test_replacing_an_album_whose_audio_is_gone_keeps_its_lyrics(tmp_path: Path) -> None:
    """Nothing of that album goes to Trash, so its lyrics have no entry to go to."""
    lib = _library(tmp_path, "move")
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc")
    _run(lib, old)
    filed = tmp_path / "music" / _FILED
    for audio in filed.glob("*.flac"):
        audio.rename(tmp_path / f"gone-{audio.name}")
    new = _source_folder(tmp_path, "new")
    _lyrics(new, "new", "01 Track 1.lrc")

    _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=tmp_path / "trash")

    assert (filed / "01 Airbag 1.flac").is_file()
    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    assert (new / "01 Track 1.lrc").is_file()


# --- what is never overwritten, and what is never carried ----------------------


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_a_file_already_at_the_name_wins(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, operation: str
) -> None:
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")
    filed = tmp_path / "music" / _FILED
    filed.mkdir(parents=True)
    (filed / "01 Airbag 1.lrc").write_text("mine")

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(lib, source)

    assert (filed / "01 Airbag 1.flac").is_file()
    assert (filed / "01 Airbag 1.lrc").read_text() == "mine"
    assert (source / "01 Track 1.lrc").read_text() == "[00:01.00] new 01 Track 1.lrc\n"
    (line,) = _sidecar_log(caplog)
    assert line.startswith("lyric sidecar kept, destination exists: ")


@pytest.mark.parametrize("place", [sidecars.move_sidecar, sidecars.copy_sidecar])
def test_a_dangling_link_at_the_name_wins_too(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, place: Callable[[str, str], bool]
) -> None:
    src, dst = tmp_path / "01 A.lrc", tmp_path / "02 B.lrc"
    src.write_text("whole")
    dst.symlink_to(tmp_path / "gone")

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        assert place(str(src), str(dst)) is False

    assert os.readlink(dst) == str(tmp_path / "gone")
    assert not (tmp_path / "gone").exists()
    assert src.read_text() == "whole"
    (line,) = _sidecar_log(caplog)
    assert line.startswith("lyric sidecar kept, destination exists: ")


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_a_link_or_folder_at_the_lyrics_name_is_left_alone(tmp_path: Path, operation: str) -> None:
    """Under a Replace too: what is not carried displaces nothing."""
    lib = _library(tmp_path, operation)
    old = _source_folder(tmp_path, "old")
    _lyrics(old, "old", "01 Track 1.lrc", "02 Track 2.lrc")
    _run(lib, old)
    secret = tmp_path / "secret"
    secret.write_text("private")
    new = _source_folder(tmp_path, "new")
    (new / "01 Track 1.lrc").symlink_to(secret)
    (new / "02 Track 2.lrc").mkdir()

    _run(lib, new, duplicates=(DuplicateAction.replace,), trash_dir=tmp_path / "trash")

    filed = tmp_path / "music" / _FILED
    assert (filed / "01 Airbag 1.lrc").read_text() == "[00:01.00] old 01 Track 1.lrc\n"
    assert (filed / "02 Airbag 2.lrc").read_text() == "[00:01.00] old 02 Track 2.lrc\n"
    assert (new / "01 Track 1.lrc").is_symlink()
    assert (new / "02 Track 2.lrc").is_dir()


@pytest.mark.parametrize(
    ("place", "swapped_in"),
    [
        (sidecars.move_sidecar, False),
        (sidecars.copy_sidecar, False),
        (sidecars.copy_sidecar, True),
    ],
)
def test_a_pipe_at_the_lyrics_name_neither_blocks_nor_travels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: Any, swapped_in: bool
) -> None:
    """Asked of the helpers: beets itself blocks on a pipe in the folder, before any event.

    ``swapped_in`` answers the check as if the pipe arrived after it. Copy only: a
    move renames the entry unopened, and between filesystems it IS this copy.
    """
    if swapped_in:
        monkeypatch.setattr(sidecars, "is_sidecar", lambda _path: True)
    pipe, dst = tmp_path / "01 A.lrc", tmp_path / "02 B.lrc"
    os.mkfifo(pipe)
    answers: list[bool] = []
    worker = threading.Thread(target=lambda: answers.append(place(pipe, dst)), daemon=True)
    worker.start()
    worker.join(timeout=5.0)

    assert answers == [False], "blocked on the pipe, or carried it"
    assert pipe.is_fifo()
    assert not os.path.lexists(dst)


def test_a_link_swapped_in_after_the_check_is_not_read_through(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sidecars, "is_sidecar", lambda _path: True)
    secret = tmp_path / "secret"
    secret.write_text("private")
    (tmp_path / "01 A.lrc").symlink_to(secret)

    assert sidecars.copy_sidecar(str(tmp_path / "01 A.lrc"), str(tmp_path / "02 B.lrc")) is False

    assert not (tmp_path / "02 B.lrc").exists()


def test_a_copy_that_fails_leaves_no_part_of_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "01 A.lrc", tmp_path / "02 B.lrc"
    src.write_text("whole")

    def full(reader: Any, writer: Any, *args: Any) -> None:
        writer.write(b"wh")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("app.beets.sidecars.shutil.copyfileobj", full)

    assert sidecars.copy_sidecar(str(src), str(dst)) is False
    assert not dst.exists()


# --- a move between filesystems -------------------------------------------------


def test_a_move_between_filesystems_brings_the_date_and_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "dl/01 A.lrc", tmp_path / "02 B.lrc"
    src.parent.mkdir()
    src.write_text("whole")
    src.chmod(0o640)
    os.utime(src, ns=(1_500_000_000_000_000_000, 1_400_000_000_000_000_000))
    _two_filesystems(monkeypatch, src.parent)

    assert sidecars.move_sidecar(str(src), str(dst)) is True

    assert dst.read_text() == "whole"
    assert dst.stat().st_mtime_ns == 1_400_000_000_000_000_000
    assert dst.stat().st_mode & 0o777 == 0o640
    assert not src.exists()


def test_a_share_that_takes_no_date_or_mode_still_gets_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    src, dst = tmp_path / "dl/01 A.lrc", tmp_path / "02 B.lrc"
    src.parent.mkdir()
    src.write_text("whole")
    _two_filesystems(monkeypatch, src.parent)

    def refused(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr("app.beets.sidecars.shutil.copystat", refused)
    with caplog.at_level(logging.WARNING, logger="app.beets"):
        assert sidecars.move_sidecar(str(src), str(dst)) is True

    assert dst.read_text() == "whole"
    assert not src.exists()
    assert _sidecar_log(caplog) == []


def _unlink_answers(
    monkeypatch: pytest.MonkeyPatch, path: Path, code: int, *, removes: bool
) -> None:
    """Deleting ``path`` answers ``code``; with ``removes`` the file goes all the same."""
    real_unlink = os.unlink

    def unlink(name: str) -> None:
        if name != str(path):
            real_unlink(name)
            return
        if removes:
            real_unlink(name)
        raise OSError(code, os.strerror(code), name)

    monkeypatch.setattr("app.beets.sidecars.os.unlink", unlink)


@pytest.mark.parametrize(
    ("code", "removes", "moved"),
    [(errno.EACCES, False, False), (errno.EIO, True, False), (errno.ENOENT, True, True)],
    ids=["refused", "removed-but-answers-an-error", "already-gone"],
)
def test_a_finished_copy_is_never_taken_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: int,
    removes: bool,
    moved: bool,
) -> None:
    """A failed delete does not say the source is still there: a share can lose its answer."""
    src, dst = tmp_path / "dl/01 A.lrc", tmp_path / "02 B.lrc"
    src.parent.mkdir()
    src.write_text("whole")
    _two_filesystems(monkeypatch, src.parent)
    _unlink_answers(monkeypatch, src, code, removes=removes)
    with caplog.at_level(logging.WARNING, logger="app.beets"):
        assert sidecars.move_sidecar(str(src), str(dst)) is moved

    assert dst.read_text() == "whole"
    assert src.exists() is not removes
    assert [line.split(":")[0] for line in _sidecar_log(caplog)] == (
        [] if moved else ["lyric sidecar move failed"]
    )


@pytest.mark.parametrize("removes", [False, True])
def test_a_replace_keeps_the_new_lyrics_whose_source_will_not_go(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    removes: bool,
) -> None:
    """The new file is in place, so the old one stays in Trash and the log says so."""
    for folder in ("lib", "trash", "dl"):
        (tmp_path / folder).mkdir()
    lyrics, in_trash = tmp_path / "lib/01 A.lrc", tmp_path / "trash/01 A.lrc"
    new = tmp_path / "dl/x.lrc"
    lyrics.write_text("old")
    new.write_text("new")
    carrier = ImportSidecars()
    carrier.album_replaced([(str(tmp_path / "lib/01 A.flac"), str(tmp_path / "trash/01 A.flac"))])
    _two_filesystems(monkeypatch, tmp_path / "dl")
    _unlink_answers(monkeypatch, new, errno.EIO, removes=removes)

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        carrier.carry(
            os.fsencode(tmp_path / "dl/x.flac"),
            os.fsencode(tmp_path / "lib/01 A.flac"),
            sidecars.move_sidecar,
        )

    assert (lyrics.read_text(), in_trash.read_text()) == ("new", "old")
    assert new.exists() is not removes
    assert _sidecar_log(caplog) == [
        f"lyric sidecar move failed: {str(new)!r} -> {str(lyrics)!r}",
        f"lyric sidecar kept, destination exists: {str(in_trash)!r} -> {str(lyrics)!r}",
        f"lyric sidecar replaced, moved to Trash: {str(lyrics)!r} -> {str(in_trash)!r}",
    ]


# --- what the log is told ------------------------------------------------------


def test_a_downloads_file_name_cannot_forge_a_log_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Every line that prints a path, each asked with a newline and an escape in it."""
    forged = "01 A\nERROR:    not from here\x1b[2K"
    lrc, free = str(tmp_path / f"{forged}.lrc"), str(tmp_path / f"{forged} free.lrc")
    folder = str(tmp_path / f"{forged} folder.lrc")
    Path(lrc).write_text("whole")
    os.mkdir(folder)
    in_trash = str(tmp_path / f"{forged} trash.lrc")

    def refused(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EACCES, "Permission denied")

    with caplog.at_level(logging.WARNING, logger="app.beets"):
        sidecars.is_sidecar(folder)
        sidecars.move_sidecar(lrc, folder)
        sidecars.copy_sidecar(lrc, folder)
        with monkeypatch.context() as broken:
            broken.setattr("app.beets.sidecars.os.rename", refused)
            broken.setattr("app.beets.sidecars.shutil.copyfileobj", refused)
            sidecars.move_sidecar(lrc, free)
            sidecars.copy_sidecar(lrc, free)
        shutil.copyfile(lrc, free)
        carrier = ImportSidecars()
        carrier.album_replaced([(free, in_trash)])
        carrier.carry(os.fsencode(lrc), os.fsencode(free), sidecars.move_sidecar)

    lines = _sidecar_log(caplog)
    assert [line.split(": ")[0] for line in lines] == [
        "lyric sidecar kept, not a regular file",
        "lyric sidecar kept, destination exists",
        "lyric sidecar kept, destination exists",
        "lyric sidecar move failed",
        "lyric sidecar copy failed",
        "lyric sidecar replaced, moved to Trash",
    ]
    assert [line for line in lines if not line.isprintable()] == []


# --- a sidecar problem is never the import's ----------------------------------


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_a_carry_that_raises_does_not_stop_the_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    operation: str,
) -> None:
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc")

    def boom(*_args: object) -> None:
        raise RuntimeError("not an OSError")

    monkeypatch.setattr(ImportSidecars, "carry", boom)
    with caplog.at_level(logging.WARNING, logger="app.beets.import_sidecars"):
        _run(lib, source)

    assert _files(tmp_path / "music" / _FILED) == ["01 Airbag 1.flac", "02 Airbag 2.flac"]
    assert [record.getMessage() for record in caplog.records] == [
        f"carrying or recording lyric sidecars failed: {os.fsencode(source / name)!r}"
        for name in ("01 Track 1.flac", "02 Track 2.flac")
    ]


# --- Settings Apply ------------------------------------------------------------


def test_an_import_after_apply_carries_each_sidecar_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    beets_dir = tmp_path / "beets"
    beets_dir.mkdir()
    (tmp_path / "music").mkdir()
    (beets_dir / "config.yaml").write_text(
        f"directory: {tmp_path / 'music'}\nlibrary: {beets_dir / 'library.db'}\n"
        f"statefile: {beets_dir / 'state.pickle'}\nplugins: []\n"
        "import:\n  move: yes\npaths:\n  default: $albumartist/$album/$track $title\n",
        encoding="utf-8",
    )
    handle = setup_beets(str(beets_dir))
    before = _source_folder(tmp_path, "before", album="First")
    _lyrics(before, "before", "01 Track 1.lrc")
    with caplog.at_level(logging.WARNING, logger="app.beets"):
        _run(handle.lib, before)
        reset_beets_globals(handle, keep_config=True)
        assert BeetsPlugin.listeners["item_moved"] == []
        handle = setup_beets(str(beets_dir))
        try:
            for album in list(handle.lib.albums()):
                album.remove(delete=False)
            for name in ("after", "again"):
                source = _source_folder(tmp_path, name)
                _lyrics(source, name, "01 Track 1.lrc")
                _run(
                    handle.lib,
                    source,
                    duplicates=(DuplicateAction.keep_both,),
                )
        finally:
            close_library(handle.lib)

    assert len(BeetsPlugin.listeners["item_moved"]) == 1
    filed = tmp_path / "music" / _FILED
    lyrics = sorted(p.read_text() for p in filed.glob("*.lrc"))
    assert lyrics == [
        "[00:01.00] after 01 Track 1.lrc\n",
        "[00:01.00] again 01 Track 1.lrc\n",
        "[00:01.00] before 01 Track 1.lrc\n",
    ]
    assert [r.getMessage() for r in caplog.records if "sidecar" in r.getMessage()] == []


# --- the other shapes an import takes -------------------------------------------


def test_an_album_imported_as_tracks_carries_its_lyrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_lookup(monkeypatch, BeetsRec.none)
    lib = _library(tmp_path, "move")
    config["paths"]["singleton"] = "Singles/$title"
    source = _source_folder(tmp_path)
    _lyrics(source, "new", "01 Track 1.lrc", "02 Track 2.lrc")

    _run(lib, source.parent, choice=ImportAction.astracks)

    assert _files(tmp_path / "music" / "Singles") == [
        "Airbag 1.flac",
        "Airbag 1.lrc",
        "Airbag 2.flac",
        "Airbag 2.lrc",
    ]
    assert not source.exists()


def test_a_two_disc_album_carries_its_lyrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both discs hold ``01.flac`` + ``01.lrc``; each lands beside its own track."""
    from mediafile import MediaFile

    _install_lookup(monkeypatch, BeetsRec.none)
    lib = _library(tmp_path, "move")
    config["paths"]["default"] = "$albumartist/$album/$disc-$track $title"
    release = tmp_path / "downloads" / "release"
    for disc in (1, 2):
        folder = _source_folder(tmp_path, f"release/CD{disc}")
        (folder / "02 Track 2.flac").rename(tmp_path / f"unused-{disc}.flac")
        tags = MediaFile(str(folder / "01 Track 1.flac"))
        tags.disc = disc
        tags.save()
        _lyrics(folder, f"disc{disc}", "01 Track 1.lrc")

    _run(lib, release.parent)

    filed = tmp_path / "music" / _FILED
    assert len(list(lib.albums())) == 1, "one album, not one per disc"
    assert (filed / "01-01 Airbag 1.lrc").read_text() == "[00:01.00] disc1 01 Track 1.lrc\n"
    assert (filed / "02-01 Airbag 1.lrc").read_text() == "[00:01.00] disc2 01 Track 1.lrc\n"
    assert not release.exists()


@pytest.mark.parametrize("operation", ["move", "hardlink"])
def test_a_name_that_is_not_utf8_is_carried(tmp_path: Path, operation: str) -> None:
    lib = _library(tmp_path, operation)
    source = _source_folder(tmp_path)
    stem = os.fsdecode(b"01 caf\xe9")
    (source / "01 Track 1.flac").rename(source / f"{stem}.flac")
    (source / f"{stem}.lrc").write_bytes(b"[00:01.00] caf\xe9\n")

    _run(lib, source)

    landed = tmp_path / "music" / _FILED / "01 Airbag 1.lrc"
    assert landed.read_bytes() == b"[00:01.00] caf\xe9\n"
