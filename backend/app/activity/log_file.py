"""MusicDrop's own log lines, kept in five small files under the activity folder.

Plain text. A record is ``<stamp> <LEVEL> <logger>: <text>``, and each of its later
lines starts with :data:`INDENT`, so a line that does not is the start of a record.

The writing, the size check, the renaming and the locking are the standard library's
``RotatingFileHandler``.
"""

from __future__ import annotations

import contextlib
import logging
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final

from app.activity.log_safety import INDENT, safe_record
from app.beets.log_output import beets_logger

operator_logger = logging.getLogger("uvicorn.error")

LOG_DIR_NAME: Final = "log"
LOG_FILE_NAME: Final = "musicdrop.log"
#: One file's size. A file can end about 60 KB over it: the handler counts the
#: record it is about to write in characters, not bytes.
MAX_BYTES: Final = 2_000_000
#: The older files beside the one being written.
BACKUP_COUNT: Final = 4
#: What is kept of a longer text, from its start and from its end. The handler
#: writes a record of any size whole, and three of several megabytes would push
#: every other line out of the five files.
KEPT_HEAD: Final = 5_000
KEPT_TAIL: Final = 15_000
HANDLER_NAME: Final = "musicdrop-log-file"
#: The stamp that starts a record. UTC.
LINE_ID: Final = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{9}Z"


class _LineFormatter(logging.Formatter):
    """Writes a record that :func:`safe_record` has already finished."""

    def format(self, record: logging.LogRecord) -> str:
        # The time of writing, not ``record.created``: this runs under the handler's
        # lock, so no two lines share a stamp, as two records made at once could.
        seconds, nanoseconds = divmod(time.time_ns(), 1_000_000_000)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds))
        return (
            f"{stamp}.{nanoseconds:09d}Z {record.levelname} {record.name}: "
            f"{_shortened(record.getMessage())}"
        )


def _shortened(text: str) -> str:
    """``text``, or its two ends with a line between that says how much is missing."""
    if len(text) <= KEPT_HEAD + KEPT_TAIL:
        return text
    # Stripped, because a cut inside a line break and its indent would leave a line
    # that is not indented.
    head = text[:KEPT_HEAD].rstrip()
    left_out = len(text) - len(head) - KEPT_TAIL
    return f"\n{INDENT}".join(
        (head, f"[... {left_out} characters left out ...]", text[-KEPT_TAIL:])
    )


def _keeps(record: logging.LogRecord) -> bool:
    """Everything but beets' lines below WARNING.

    Its Spotify plugin logs an access token at DEBUG (``beetsplug/spotify.py:221``),
    which the masker never learns.
    """
    of_beets = record.name == "beets" or record.name.startswith("beets.")
    return not of_beets or record.levelno >= logging.WARNING


class LogFile(RotatingFileHandler):
    """The handler that writes the file."""

    #: Whether a write has failed since this start, so lines are missing.
    write_failed: bool

    def __init__(self, path: Path) -> None:
        super().__init__(path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
        self.write_failed = False
        self.name = HANDLER_NAME
        self.setLevel(logging.INFO)
        self.setFormatter(_LineFormatter())
        self.addFilter(_keeps)
        self.addFilter(safe_record)  # type: ignore[arg-type]  # as in log_safety

    def handleError(self, record: logging.LogRecord) -> None:
        """One warning for the first write that fails, and nothing for the rest.

        Never logging's own report: it prints the failure with everything it
        happened during, which can hold a credential.
        """
        if self.write_failed:
            return
        # Before the warning, which comes back to this handler.
        self.write_failed = True
        operator_logger.warning(
            "the activity log in %r could not be written (%r), so it is missing lines.",
            str(Path(self.baseFilename).parent),
            sys.exc_info()[1],
        )


def open_log_file(activity_dir: Path) -> None:
    """Start keeping the log under ``activity_dir``. Never raises.

    Call it after ``wire_beets_log_output``, which gives beets' logger the container
    output only while it has no handler.

    The same holds for the other two: a logger with any handler no longer falls back
    to ``logging.lastResort``. uvicorn gives both its own, but under another server
    the warnings of ``app`` and ``uvicorn`` reach this file and not the output.
    """
    close_log_file()
    folder = activity_dir / LOG_DIR_NAME
    try:
        # Owner only, as the history beside it. An existing folder keeps its mode.
        activity_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        handler = LogFile(folder / LOG_FILE_NAME)
    except (OSError, ValueError) as exc:  # ValueError: a NUL in the setting
        operator_logger.warning(
            "the activity log at %r could not be opened (%r), so none is kept."
            " Set MUSICDROP_ACTIVITY_DIR to a folder MusicDrop can read and write.",
            str(folder),
            exc,
        )
        return
    for logger in _loggers():
        logger.addHandler(handler)


def close_log_file() -> None:
    """Stop keeping the log. Never raises, and does nothing when none is open."""
    handler = log_file()
    if handler is None:
        return
    # First: a closed handler opens its file again for the next record.
    for logger in _loggers():
        logger.removeHandler(handler)
    # ValueError: a rollover whose ``close()`` raised left the closed file on it.
    with contextlib.suppress(OSError, ValueError):
        handler.close()


def log_file() -> LogFile | None:
    """The open log file's handler, or None when no log is kept."""
    handler = logging.getHandlerByName(HANDLER_NAME)  # type: ignore[attr-defined]  # new in 3.12; mypy targets 3.11
    return handler if isinstance(handler, LogFile) else None


def _loggers() -> tuple[logging.Logger, ...]:
    """Where the handler goes. Not on root, whose handlers also get httpx's lines."""
    return logging.getLogger("uvicorn"), logging.getLogger("app"), beets_logger()
