"""Find music: is each search result already in the beets library?

A song is looked up by artist + title, an album by album artist + album name.
Both sides go through the same keys:

* the artist: :func:`app.beets.duplicates._fuzzy_part` (the import gate's own
  album key), on the result's first artist and on every artist it lists joined
  by spaces, against the library's ``artist`` and each entry of its ``artists``
  (``albumartist`` / ``albumartists`` for an album);
* the title, twice: :func:`~app.beets.duplicates.normalize_keeping_brackets` for
  ``in_library``, and ``_fuzzy_part`` (bracketed text and ``feat.`` dropped) for
  ``other_version``.

The candidates come from ONE beets query per section, not a full read of the
library into models: a ``SubstringQuery`` (SQL ``LIKE``) on each word of the
artist AND each word of the title (see :func:`_words`), OR'd over the section's
results. SQLite still reads every row to answer it, but in C; only the rows that
pass are built into beets models and keyed here. So the cost still grows with
the library, at about a hundredth of the cost of a full read: measured 2026-12-08
on a synthetic 50,000-item library, a median 39 ms per search against 3.5 s to
build every row. Short, common words pass many rows: a search whose every result
is a one-letter artist and title took 1.8 s there.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final, NamedTuple

from beets.dbcore.query import AndQuery, OrQuery, Query, SubstringQuery

from app.beets.duplicates import _fuzzy_part, normalize_keeping_brackets
from app.beets.library import LibraryHandle, _coerce_str
from app.models.find import LibraryPresence, YoutubeMusicResults


class _Fields(NamedTuple):
    artist: str
    artists: str
    title: str


_SONG_FIELDS: Final = _Fields("artist", "artists", "title")
_ALBUM_FIELDS: Final = _Fields("albumartist", "albumartists", "album")


@dataclass(frozen=True)
class _Wanted:
    """One result's keys, and the words a library row must hold to match it.

    ``artist_keys`` holds the first artist and all of them joined.
    """

    artist_keys: frozenset[str]
    loose_title: str
    full_title: str
    artist_words: tuple[str, ...]
    title_words: tuple[str, ...]


@dataclass(frozen=True)
class _Owned:
    """One library row's keys."""

    artist_keys: frozenset[str]
    loose_title: str
    full_title: str


def _full_key(text: str) -> str:
    # Same last rung as ``_fuzzy_part``: a title that is all punctuation ("=")
    # still compares on its own text rather than equal to every other such title.
    return normalize_keeping_brackets(text) or text.casefold().strip()


def _words(text: str) -> tuple[str, ...]:
    """The words of ``text``'s bracket-free key that SQL ``LIKE`` can find.

    Every row matching on either key holds each word of that key, so requiring
    all of them loses no match. Only words found as-is in ``text.lower()`` are
    kept (casefold turns "Straße" into "strasse", which ``LIKE`` would not find
    in "Straße"). All-ASCII words when there are any, since SQLite folds case
    for ASCII letters only ("RÓS" does not find "rós"). Otherwise the longest
    word with no case at all ("ヨルシカ", where ``w.upper() == w.lower()``),
    which ``LIKE`` compares exactly; a cased non-ASCII word is never used,
    because SQLite would not fold it and the lowercased form cannot find a
    capital the library stores ("ísjaki" does not find "Ísjaki"). When every
    word is such a cased non-ASCII word, no usable word exists and this
    returns nothing; the caller then widens the query with the other side's
    words or reports the result as unchecked.
    """
    lowered = text.lower()
    words = [w for w in _fuzzy_part(text).split() if w in lowered]
    ascii_words = tuple(w for w in words if w.isascii())
    if ascii_words or not words:
        return ascii_words
    # The longest caseless word, or none: a slice of at most one. The sort is
    # stable, so of two words the same length the first is kept, as max does.
    caseless = sorted((w for w in words if w.upper() == w.lower()), key=len, reverse=True)
    return tuple(caseless[:1])


def _wanted(artists: Sequence[str], title: str) -> _Wanted | None:
    """The keys for one result, or ``None`` when it cannot be checked.

    A result without an artist or a title has nothing to check by, and one whose
    words ``LIKE`` cannot find on either side cannot be looked up without
    reading every row.
    """
    named = [a for a in artists if a.strip()]
    if not named or not title.strip():
        return None
    artist_words, title_words = _words(named[0]), _words(title)
    if not artist_words and not title_words:
        return None
    return _Wanted(
        artist_keys=frozenset({_fuzzy_part(named[0]), _fuzzy_part(" ".join(named))}),
        loose_title=_fuzzy_part(title),
        full_title=_full_key(title),
        artist_words=artist_words,
        title_words=title_words,
    )


def _candidate_query(fields: _Fields, wanted: Iterable[_Wanted]) -> Query | None:
    per_result: list[Query] = [
        AndQuery(
            [SubstringQuery(fields.artist, w) for w in want.artist_words]
            + [SubstringQuery(fields.title, w) for w in want.title_words]
        )
        for want in wanted
    ]
    # Never an empty OrQuery: its clause is empty, and beets reads an empty
    # WHERE as "every row" (dbcore ``_get_results``: ``WHERE {where or 1}``).
    return OrQuery(per_result) if per_result else None


def _list_field(model: Any, field: str) -> list[str]:
    value = model.get(field)
    if isinstance(value, list | tuple):
        return [_coerce_str(v) for v in value]
    return []


def _owned(model: Any, fields: _Fields) -> _Owned:
    names = [_coerce_str(model.get(fields.artist)), *_list_field(model, fields.artists)]
    title = _coerce_str(model.get(fields.title))
    return _Owned(
        artist_keys=frozenset(_fuzzy_part(n) for n in names if n.strip()),
        loose_title=_fuzzy_part(title),
        full_title=_full_key(title),
    )


def _presence(wanted: _Wanted | None, owned: Sequence[_Owned]) -> LibraryPresence | None:
    if wanted is None:
        return None
    same_artist = [o for o in owned if o.artist_keys & wanted.artist_keys]
    if any(o.full_title == wanted.full_title for o in same_artist):
        return "in_library"
    if any(o.loose_title == wanted.loose_title for o in same_artist):
        return "other_version"
    return "not_in_library"


def _section(
    rows: Iterable[Any], fields: _Fields, wanted: Sequence[_Wanted | None]
) -> list[LibraryPresence | None]:
    owned = [_owned(model, fields) for model in rows]
    return [_presence(w, owned) for w in wanted]


def mark_library_presence(
    handle: LibraryHandle, results: YoutubeMusicResults
) -> YoutubeMusicResults:
    """``results`` with each row's library state and ``library_checked`` set.

    Blocking (SQLite): call it from a worker thread. Raises whatever the
    database raises when the library cannot be read; the route degrades.
    """
    lib = handle.lib
    songs = [_wanted(s.artists, s.title) for s in results.songs]
    albums = [_wanted(a.artists, a.title) for a in results.albums]

    song_query = _candidate_query(_SONG_FIELDS, (w for w in songs if w is not None))
    album_query = _candidate_query(_ALBUM_FIELDS, (w for w in albums if w is not None))
    song_rows = lib.items(song_query) if song_query is not None else []
    album_rows = lib.albums(album_query) if album_query is not None else []

    song_states = _section(song_rows, _SONG_FIELDS, songs)
    album_states = _section(album_rows, _ALBUM_FIELDS, albums)
    return results.model_copy(
        update={
            "songs": [
                s.model_copy(update={"library": state})
                for s, state in zip(results.songs, song_states, strict=True)
            ],
            "albums": [
                a.model_copy(update={"library": state})
                for a, state in zip(results.albums, album_states, strict=True)
            ],
            "library_checked": True,
        }
    )
