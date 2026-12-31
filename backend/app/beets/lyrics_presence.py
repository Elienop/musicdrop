"""Has lyrics, or instrumental: the one definition, for a beets item and in SQL.

Three things are asked of a track, and the first that answers wins:

1. Text in beets' ``lyrics`` field: it has lyrics.
2. beets' ``lyrics_instrumental`` flag: it is instrumental.
3. A lyrics file recorded beside it: it has lyrics.

The flag comes before the file because the flag can be the operator's own word,
and the record does not say what is in the file.

beets knows nothing of a lyrics file, so the record is a flex field of our own on
the item. It says only that a file is there, never what is in it, and it is not a
media field: setting it writes no tag and leaves ``mtime`` alone
(``beets/library/models.py:842-843``).

Two places keep it: an import, right after it placed a track
(:mod:`app.beets.import_sidecars`), and a lyrics fetch
(:func:`app.beets.lyrics.fetch_item_lyrics`). Between those a file added or
removed by hand is not noticed.
"""

from __future__ import annotations

import os
import stat
from typing import Any, Final

from app.beets.sidecars import SIDECAR_EXTS, sidecar_base

#: Present when a lyrics file is beside the track, gone otherwise. Not named
#: ``lyrics_*``: beets and its lyrics plugin own that prefix.
LYRICS_FILE_FIELD: Final = "musicdrop_lyrics_file"

# Every character Python's ``str.strip()`` removes — the argument for SQLite's
# two-argument ``TRIM(X, Y)``, which strips any character appearing in ``Y`` and
# is UTF-8 aware, so the whole set travels as one bound parameter. Hardcoded
# rather than derived: recomputing it means testing ~1.1M codepoints at import.
# ``test_stored_whitespace_constant_matches_python`` re-derives it and asserts
# equality, so a future Python that adds a whitespace character fails loudly
# instead of silently mis-bucketing one album.
PYTHON_WHITESPACE: Final[str] = (
    "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)

#: :func:`is_instrumental` as an expression over ``items``: 0 or 1. Bind
#: :data:`PYTHON_WHITESPACE` as the query's FIRST parameter. The value is tested,
#: not only the row: beets writes the flag as FALSE on every track it found lyrics
#: for. Not joined to ``lyrics_checked``: beets' 2.13 migration sets the flag alone.
#:
#: It reads the track's own row, while :func:`is_instrumental` falls back to the
#: album's flag for a track with no value of its own. That is rare: beets copies an
#: album's flag to its tracks unless told not to (``beets/library/models.py:611-643``).
#: And with beets' own ``lyrics`` plugin loaded, :func:`is_instrumental` gets the flag
#: through beets' boolean type, which takes only ``yes``, ``1``, ``true``, ``t`` and ``y``
#: as set (``beets/util/__init__.py:820-822``): a hand-stored ``on`` or ``2`` is set
#: here and not there. beets itself writes 0 or 1.
IS_INSTRUMENTAL_SQL: Final = """EXISTS (
                SELECT 1 FROM item_attributes i
                WHERE i.entity_id = items.id AND i.key = 'lyrics_instrumental'
                    AND LOWER(TRIM(i.value, ?1)) NOT IN ('', '0', 'false')
            )"""

#: :func:`has_lyrics` as an expression over ``items``: 0 or 1, never NULL. Bind
#: :data:`PYTHON_WHITESPACE` as the query's FIRST parameter.
#:
#: Do NOT "simplify" this to ``TRIM(lyrics) != ''``. One-argument TRIM strips
#: SPACES ONLY, while ``str.strip()`` strips all 29 characters Python calls
#: whitespace: a lyrics value of "\n" would count as lyrics here and not on the
#: album page. The ``typeof`` arm is load-bearing in the other direction: a
#: non-TEXT value stringifies to something truthy (an INTEGER 0 reads as "0").
HAS_LYRICS_SQL: Final = f"""CASE
            WHEN lyrics IS NOT NULL
                AND NOT (typeof(lyrics) = 'text' AND TRIM(lyrics, ?1) = '') THEN 1
            ELSE EXISTS (
                SELECT 1 FROM item_attributes f
                WHERE f.entity_id = items.id AND f.key = '{LYRICS_FILE_FIELD}'
            ) AND NOT {IS_INSTRUMENTAL_SQL}
        END"""


def instrumental_value(value: object) -> bool:
    """The truth of a ``lyrics_instrumental`` value, however it arrives.

    beets' LyricsPlugin registers the field as BOOLEAN, so a loaded plugin hands
    back a real ``bool``; without it the flex value is the raw string ``"1"`` /
    ``"0"`` — and ``"0"`` is a TRUTHY Python string, so a plain truth test would
    read a track beets explicitly marked NOT instrumental as instrumental. The
    same two shapes come out of a raw ``item_attributes`` SELECT, which is why
    this takes a value rather than an item: ``browse.py``'s aggregate cache
    build reads the flag straight from SQL and must bucket it identically.
    """
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false"}
    return bool(value)


def is_instrumental(item: Any) -> bool:
    """Whether beets' ``lyrics_instrumental`` flag is set on this track.

    Every reader of the flag on an item asks here. A second copy is how the
    "0"-is-truthy bug comes back on one path only.
    """
    return instrumental_value(item.get("lyrics_instrumental"))


def has_lyrics_text(item: Any) -> bool:
    """Whether beets' ``lyrics`` field holds more than blank space."""
    return bool(str(item.lyrics or "").strip())


def lyrics_file_recorded(item: Any) -> bool:
    """Whether a lyrics file is recorded beside this track.

    The item's own value only: beets would otherwise answer with the album's.
    """
    return item.get(LYRICS_FILE_FIELD, with_album=False) is not None


def has_lyrics(item: Any) -> bool:
    """The one answer every surface gives. :data:`HAS_LYRICS_SQL` is its SQL twin."""
    return has_lyrics_text(item) or (lyrics_file_recorded(item) and not is_instrumental(item))


def record_lyrics_file(item: Any, present: bool) -> bool:
    """Set or drop the record on ``item``; whether that changed it. Stores nothing."""
    if lyrics_file_recorded(item) == present:
        return False
    if present:
        item[LYRICS_FILE_FIELD] = 1
    else:
        del item[LYRICS_FILE_FIELD]
    return True


def lyrics_files_beside(audio_path: bytes, *, dir_fd: int | None = None) -> list[str]:
    """The lyrics files beside a track: regular files that hold at least one byte.

    Judged by ``lstat``, so nothing is opened. With ``dir_fd`` the names are bare
    and looked up in that folder; without, they are full paths. The track's own
    file is never one: beets reads audio by content, so a track can be named
    ``.lrc``. Raises ``OSError`` when the disk will not say.
    """
    audio = os.fsdecode(audio_path)
    if dir_fd is not None:
        audio = os.path.basename(audio)
    base = sidecar_base(audio)
    if base is None:
        return []
    names = [base + ext for ext in SIDECAR_EXTS]
    return [name for name in names if name != audio and _has_bytes(name, dir_fd=dir_fd)]


def _has_bytes(path: str, *, dir_fd: int | None) -> bool:
    try:
        entry = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return stat.S_ISREG(entry.st_mode) and entry.st_size > 0
