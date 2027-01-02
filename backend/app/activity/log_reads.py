"""Reads the log back for the Log page, newest first and a page at a time.

The place in the list is a record's own id, looked for by equality. Older records
have lower ids only while nobody sets the clock back.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Iterator
from itertools import islice
from typing import BinaryIO, Final, NamedTuple

from app.activity.log_file import LINE_ID, LogFile
from app.activity.log_safety import INDENT, clean

_HEAD: Final = re.compile(
    rf"(?P<id>{LINE_ID}) (?P<level>INFO|WARNING|ERROR|CRITICAL) (?P<logger>\S+): "
)


class LogRow(NamedTuple):
    """One record. ``text`` holds its later lines too, without the log's indent."""

    id: str
    level: str
    logger: str
    text: str


class LogPage(NamedTuple):
    """``older`` is the ``before`` of the next page, None when this is the last."""

    rows: list[LogRow]
    older: str | None


def read_log(handler: LogFile, *, before: str | None, limit: int, problems_only: bool) -> LogPage:
    """Up to ``limit`` records older than the one with the id ``before``, newest first.

    Nothing when no file holds ``before`` any more: whatever was older went first.
    Raises :class:`OSError` when a file cannot be read.
    """
    with contextlib.ExitStack() as opened:
        records = (row for file in _open_files(handler, opened) for row in _newest_first(file))
        # Moves ``records`` past that record, or to its end.
        if before is not None and not any(row.id == before for row in records):
            return LogPage(rows=[], older=None)
        wanted = (row for row in records if not problems_only or row.level != "INFO")
        found = list(islice(wanted, limit + 1))
    rows = found[:limit]
    return LogPage(
        # Again, for a credential that was not known when the line was written.
        # A text can end in line breaks, as a traceback logged as an argument does.
        rows=[row._replace(text=clean(row.text).rstrip("\n")) for row in rows],
        older=rows[-1].id if len(found) > limit else None,
    )


def _open_files(handler: LogFile, opened: contextlib.ExitStack[bool | None]) -> list[BinaryIO]:
    """The live file, then the older ones, all open until ``opened`` closes them.

    The handler renames them under its lock, so none is missed or opened twice, and
    an open file is still the same file after a rename. Read after the lock is
    released: everything that logs waits for it.
    """
    handler.acquire()
    try:
        files: list[BinaryIO] = [opened.enter_context(open(handler.baseFilename, "rb"))]
        for number in range(1, handler.backupCount + 1):
            with contextlib.suppress(FileNotFoundError):
                files.append(opened.enter_context(open(f"{handler.baseFilename}.{number}", "rb")))
        return files
    finally:
        handler.release()


def _newest_first(file: BinaryIO) -> Iterator[LogRow]:
    """The records of one file, from its last to its first.

    What follows the last line break is a line still being written, or one that a
    crash cut short. Lines above the first head belong to no record.
    """
    written, _, _ = file.read().decode("utf-8", errors="replace").rpartition("\n")
    later: list[str] = []
    # Not ``splitlines``, which also splits at a carriage return and at U+0085.
    for line in reversed(written.split("\n")):
        head = _HEAD.match(line)
        if head is None:
            later.append(line.removeprefix(INDENT))
            continue
        text = "\n".join([line[head.end() :], *reversed(later)])
        later.clear()
        yield LogRow(id=head["id"], level=head["level"], logger=head["logger"], text=text)
