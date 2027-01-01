"""Tells an import that a metadata source did not answer.

beets catches what a metadata source raises, logs it at ERROR on its ``beets``
logger and carries on without it (2.15.0 ``beets/metadata_plugins.py:63-77``,
``maybe_handle_plugin_error``). It sends no plugin event for it, so the line is
what there is to read.

Not every failure reaches that line. A source built on beets'
``SearchApiMetadataSourcePlugin`` (MusicBrainz, Deezer, Spotify and Discogs are)
catches a failed SEARCH itself and logs ``Error searching <source>: ...`` from a
pool thread (``:427-440``), which is not reported here.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from logging import ERROR, LogRecord
from typing import Final

# beets' own ``getLogger``: a plain ``logging.getLogger("beets")`` that ran first
# would leave beets a logger that cannot format its ``{}`` messages.
from beets import logging as beets_logging

_SOURCE_FAILED: Final = re.compile(r"Error in '(.+)\.\w+': (.*)", re.DOTALL)


class _SourceFailures(beets_logging.Handler):
    """Hands each source failure logged by the thread that made it to ``on_failure``."""

    def __init__(self, on_failure: Callable[[str, str], None]) -> None:
        super().__init__(ERROR)
        self._on_failure = on_failure
        # A review page searches through the same logger on a thread of its own.
        self._thread = threading.get_ident()

    def emit(self, record: LogRecord) -> None:
        if record.thread != self._thread:
            return
        try:
            failure = _SOURCE_FAILED.fullmatch(record.getMessage())
            if failure is not None:
                self._on_failure(failure[1], failure[2])
        except Exception:
            # What ``logging`` asks of a handler: report it, and never raise into
            # the code that logged, which here is beets' lookup.
            self.handleError(record)


@contextmanager
def watching(on_failure: Callable[[str, str], None]) -> Iterator[None]:
    """Call ``on_failure(source, error)`` for each failure the current thread meets.

    ``source`` is the name beets gives the source, such as "MusicBrainz".
    """
    logger = beets_logging.getLogger("beets")
    handler = _SourceFailures(on_failure)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
