# backend/app/beets/sidecars.py
"""The lyric-sidecar naming contract, and carrying sidecars when audio moves.

MusicDrop writes Plex-readable lyric sidecars NEXT TO the audio file, named after
the audio file's stem (``01 Song.flac`` -> ``01 Song.lrc``). Several features
depend on that rule — :mod:`app.beets.lyrics` writes and removes them,
:mod:`app.beets.reorganize`, :mod:`app.beets.edit` and :mod:`app.beets.delete`
carry them when beets moves the audio, :mod:`app.beets.import_sidecars` brings
them in with an import — so the extension pair, the stem derivation and the
carry live HERE. The failure mode of a second copy is silent data loss: beets
moves audio + album art only, so a sidecar left behind sits in a now audio-empty
folder that the post-reorganize orphan sweep moves to Trash.

:func:`carry_sidecars` lives here rather than in ``reorganize`` so that
``delete`` does not import it: this module stays a leaf in the APP graph (it
imports no ``app.beets`` module), which is what its callers depend on.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import shutil
import stat
from typing import Any

import beets
from beets.util import prune_dirs

_log = logging.getLogger(__name__)

#: Timestamped lyrics (LRCLib synced). Which of the two Plex shows when both are
#: beside a track: could not confirm.
SYNCED_EXT = ".lrc"
#: Plain lyrics, timestamps stripped.
PLAIN_EXT = ".txt"
#: Every extension MusicDrop may have written beside a track. The ONE definition.
SIDECAR_EXTS: tuple[str, ...] = (SYNCED_EXT, PLAIN_EXT)


def sidecar_base(audio_path: str | bytes | None) -> str | None:
    """An audio path minus its extension — the stem sidecars are named after.

    Accepts beets' bytes paths. An absent/empty path yields None so callers
    no-op instead of building a garbage path out of ``""``.
    """
    if not audio_path:
        return None
    base, _ext = os.path.splitext(os.fsdecode(audio_path))
    return base or None


def sidecar_moves(
    old_audio: str | bytes | None, new_audio: str | bytes | None
) -> list[tuple[str, str]]:
    """Every ``(name beside old_audio, name beside new_audio)`` a sidecar can have.

    Names only, nothing is looked up on disk. Empty when the stem did not change:
    the sidecar is then already at its own destination, and would be reported as
    a collision with itself.
    """
    old_base = sidecar_base(old_audio)
    new_base = sidecar_base(new_audio)
    if old_base is None or new_base is None or old_base == new_base:
        return []
    return [(old_base + ext, new_base + ext) for ext in SIDECAR_EXTS]


def is_sidecar(path: str) -> bool:
    """Whether a REGULAR file is at ``path``; anything else there is logged.

    ``lstat``, not ``exists``: a symlink still occupies the name, and the mode is
    what says whether this is a sidecar at all.
    """
    try:
        entry = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISREG(entry.st_mode):
        _log.warning("lyric sidecar kept, not a regular file: %r", path)
        return False
    return True


def move_sidecar(src: str, dst: str) -> bool:
    """Move one sidecar unless something is at ``dst``. Logs, never raises."""
    if not is_sidecar(src):
        return False
    if os.path.lexists(dst):
        _log.warning("lyric sidecar kept, destination exists: %r -> %r", src, dst)
        return False
    try:
        try:
            os.rename(src, dst)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            return _move_across(src, dst)
    except OSError:
        _log.warning("lyric sidecar move failed: %r -> %r", src, dst, exc_info=True)
        return False
    return True


def _move_across(src: str, dst: str) -> bool:
    """:func:`move_sidecar` onto another filesystem: whole at ``dst``, or not there.

    Two exceptions leave a part at ``dst``: a process killed inside the copy, and
    a failed copy whose part cannot be removed. ``src`` is whole in both.

    Neither library move does this. ``shutil.move`` writes straight onto ``dst``
    and leaves the part it wrote when the disk fills up; beets' ``util.move``
    leaves that part under a temporary name instead
    (``beets/util/__init__.py:513-532``).
    """
    if not copy_sidecar(src, dst):
        return False
    # The date and mode, as far as the filesystem takes them: a share that
    # refuses is no failed move (beets ignores it too, ``:534-538``).
    with contextlib.suppress(OSError):
        shutil.copystat(src, dst)
    # A source that will not go leaves two copies. ``dst`` is never taken back: a
    # share can carry out a delete and lose its answer, and then it is the only one
    # (beets and ``shutil.move`` keep it too, ``:542-549``).
    with contextlib.suppress(FileNotFoundError):
        os.unlink(src)
    return True


def _open_unfollowed(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def copy_sidecar(src: str, dst: str) -> bool:
    """Copy one sidecar unless something is at ``dst``. Logs, never raises.

    Not ``shutil.copyfile`` (what beets' own ``util.copy`` calls): it overwrites
    ``dst``, and it opens ``src`` by name after its own check, so a link swapped
    in between is read through and a pipe blocks the import. Here the ``fstat``
    is of the file already open, ``O_NOFOLLOW`` refuses a link and ``O_NONBLOCK``
    keeps a pipe from blocking the open. Mode ``x`` creates or refuses.
    """
    if not is_sidecar(src):
        return False
    try:
        with open(src, "rb", opener=_open_unfollowed) as reader:
            if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                raise OSError(errno.EINVAL, "no longer a regular file", src)
            writer = open(dst, "xb")  # outside the try: only a file made HERE is unlinked
            try:
                with writer:
                    shutil.copyfileobj(reader, writer)
            except OSError:
                # Part of a lyrics file would win over the whole one from now on.
                os.unlink(dst)
                raise
    except FileExistsError:
        _log.warning("lyric sidecar kept, destination exists: %r -> %r", src, dst)
        return False
    except OSError:
        _log.warning("lyric sidecar copy failed: %r -> %r", src, dst, exc_info=True)
        return False
    return True


def move_sidecars(old_audio: str | bytes | None, new_audio: str | bytes | None) -> list[str]:
    """Carry a track's lyric sidecars from beside ``old_audio`` to beside
    ``new_audio``; return the destinations of the moves that finished.

    Best-effort and never raises. The audio file has ALREADY moved by the time
    this runs, so no sidecar problem may rewrite that outcome — every skip and
    every error is logged instead, at WARNING with the traceback.

    Never clobbers: a file already at the destination wins and the source stays
    where it is — in a vacated folder that makes it the orphan sweep's, so the
    kept sidecar ends up in Trash.

    A source that is not a REGULAR file is skipped: measured, a DIRECTORY named
    ``01 Song.lrc`` was otherwise moved wholesale with its contents
    (``test_only_a_regular_file_at_the_sidecar_name_is_carried``).
    """
    return [dst for src, dst in sidecar_moves(old_audio, new_audio) if move_sidecar(src, dst)]


def carry_sidecars(lib: Any, old_path: bytes | str, new_path: bytes | str) -> None:
    """Move ONE relocated item's lyric sidecars to its new location, then re-prune.

    beets moves audio + album art and nothing else, so MusicDrop's own
    ``.lrc``/``.txt`` sidecars (the files Plex reads) stay in the vacated folder —
    which the post-run orphan sweep classifies as an audio-empty husk and moves
    to Trash, losing the lyrics while the job reports success. An in-place rename
    strands them the same way, with no husk at all.

    Keyed off the ACTUAL landing path rather than the computed destination, so a
    collision-diverted ``.1`` file keeps its lyrics.

    The re-prune is not cosmetic: beets prunes the vacated dir DURING the move,
    while the sidecars are still in it, so that prune is a no-op and the now-empty
    dir would outlive every future sweep (``find_orphan_folders`` ignores empty
    dirs). Pruned again with beets' own arguments, including the user's
    ``clutter:`` list, which the function default does not match (``Thumbs.db``
    against the config default's ``Thumbs.DB``, case-sensitive on Linux).

    Never raises: ``prune_dirs`` wraps only its ``rmtree`` (beets
    ``util/__init__.py:358``), so its ``os.listdir`` of an unreadable ancestor
    propagates, and the audio has already moved by the time this runs — pinned by
    ``tests/test_delete.py::test_a_prune_that_raises_does_not_fail_the_delete``.
    """
    if not move_sidecars(old_path, new_path):
        return
    directory = os.path.dirname(os.fsencode(old_path))
    try:
        prune_dirs(directory, lib.directory, clutter=beets.config["clutter"].as_str_seq())
    except OSError:
        _log.warning("pruning vacated dir failed: %r", directory, exc_info=True)
