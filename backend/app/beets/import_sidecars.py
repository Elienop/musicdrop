"""An import brings each track's lyric sidecars into the library with it.

beets imports audio only, so the ``.lrc``/``.txt`` beside a download stayed
behind, and under a move that one file kept the emptied folder alive. beets sends
an event right after each file operation, with both paths
(``beets/library/models.py:1059-1096``); the listeners here carry the sidecars on
it. Before beets prunes, so beets then removes the emptied album folder itself
(never the folder it was pointed at: one picked directly stays, empty).

Then they record on the track whether a lyrics file is beside it. beets stores
the item right after the event (``beets/library/models.py:1099``, ``:1214-1215``),
so the record lands with the track's new path and needs no store of ours.

The listeners act only inside :func:`carrying`. Reorganize, tag edit and the
Trash moves send the same events and have their own answer
(:mod:`app.beets.sidecars`, :mod:`app.beets.delete`).
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from beets.plugins import BeetsPlugin

from app.beets.lyrics_presence import lyrics_files_beside, record_lyrics_file
from app.beets.sidecars import copy_sidecar, is_sidecar, move_sidecar, sidecar_moves

if TYPE_CHECKING:
    from beets.library import Item

_log = logging.getLogger(__name__)


def _is_empty(path: str) -> bool:
    """Whether ``path`` is a regular file of no bytes: that is not lyrics.

    Size alone, from ``lstat``: nothing here opens a download's file to judge it,
    so one holding only blank lines still counts.
    """
    try:
        entry = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(entry.st_mode) and entry.st_size == 0


class ImportSidecars:
    """One import run's sidecar carry, and the names a Replace gave up.

    ``tracks`` is the run's own live record of the files beets reads as audio.
    beets goes by content, so a track can be named ``.lrc``.
    """

    def __init__(self, tracks: Collection[bytes] = frozenset()) -> None:
        self._tracks = tracks
        # The replaced album's sidecar names, each with the name beside the same
        # track in Trash. Only ever about the album chosen last.
        self._given_up: dict[str, str] = {}

    def next_album(self) -> None:
        """Forget the last album's Replace: its names are not the next one's to take.

        Called as an album is CHOSEN, which is after the previous one was placed,
        except under ``import.group_albums``: beets then chooses every album of a
        folder before it places any (``beets/util/pipeline.py:560-570``), so all
        but the last lose their names here and keep the replaced album's lyrics.
        """
        self._given_up.clear()

    def album_replaced(self, moved_audio: list[tuple[str, str]]) -> None:
        """Note where a replaced album's tracks went, as ``trash_album`` reports it."""
        for old_audio, trashed_audio in moved_audio:
            self._given_up.update(sidecar_moves(old_audio, trashed_audio))

    def carry(self, source: bytes, destination: bytes, place: Callable[[str, str], bool]) -> None:
        """Bring one track's sidecars along with ``place``.

        A file already at the name wins, except the replaced album's own: the new
        download's lyrics take its place and it joins its track in Trash. It
        comes back if the new one then cannot be written: a failed ``place``
        leaves the name free. A new file whose source would not go is in place,
        so then the old one stays in Trash.

        An empty file is left where it is and displaces nothing. In the library
        it would also pass for lyrics the track already has, and a fetch writes
        only where there are none (:func:`app.beets.lyrics.write_lyric_sidecar`).
        """
        for src, dst in sidecar_moves(source, destination):
            # Popped whatever happens: after this track the name holds what THIS
            # import put there, or was kept.
            in_trash = self._given_up.pop(dst, None)
            if os.fsencode(src) in self._tracks:
                continue
            if _is_empty(src):
                _log.warning("lyric sidecar left, empty: %r", src)
                continue
            if in_trash is None or not is_sidecar(src) or not move_sidecar(dst, in_trash):
                place(src, dst)
            elif place(src, dst) or not move_sidecar(in_trash, dst):
                _log.warning("lyric sidecar replaced, moved to Trash: %r -> %r", dst, in_trash)


_running: ContextVar[ImportSidecars | None] = ContextVar("import_sidecars", default=None)


def _carry(
    item: Item, source: bytes, destination: bytes, place: Callable[[str, str], bool]
) -> None:
    run = _running.get()
    if run is None:
        return
    try:
        run.carry(source, destination, place)
        # Asked of the disk, not of the carry: a file that was already at the name
        # and was kept counts too.
        record_lyrics_file(item, bool(lyrics_files_beside(destination)))
    except Exception:
        # beets does not catch a listener's exception (``beets/plugins.py:833-847``):
        # it would end the import between two tracks.
        _log.warning("carrying or recording lyric sidecars failed: %r", source, exc_info=True)


def _on_moved(item: Item, source: bytes, destination: bytes) -> None:
    _carry(item, source, destination, move_sidecar)


def _on_kept(item: Item, source: bytes, destination: bytes) -> None:
    """The download stays, so its sidecar is copied, whatever beets did to the audio."""
    _carry(item, source, destination, copy_sidecar)


#: What ``register_listener`` hangs on. Never in beets' own plugin list, so it is
#: not a plugin the user can see, configure or turn off.
_plugin = BeetsPlugin("musicdrop_sidecars")


@contextmanager
def carrying(run: ImportSidecars | None) -> Iterator[None]:
    """Carry sidecars for every file beets places in this block; ``None`` for none.

    Registers on every entry: Settings Apply clears all listeners
    (``reset_beets_globals``), and beets drops a repeat of one it still has
    (``beets/plugins.py:440-449``).
    """
    _plugin.register_listener("item_moved", _on_moved)
    _plugin.register_listener("item_copied", _on_kept)
    _plugin.register_listener("item_linked", _on_kept)
    _plugin.register_listener("item_hardlinked", _on_kept)
    _plugin.register_listener("item_reflinked", _on_kept)
    token = _running.set(run)
    try:
        yield
    finally:
        _running.reset(token)
