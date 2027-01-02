"""Tells an import that a metadata source did not answer.

beets catches what a metadata source raises, logs it at ERROR and carries on
without that source. It sends no plugin event for it, so the log is what there is
to read. Two lines say it, both in 2.15.0 ``beets/metadata_plugins.py``:

- ``Error searching <source>: ...`` (``:427-440``), a failed search by name, for
  the sources built on ``SearchApiMetadataSourcePlugin``: MusicBrainz, Deezer,
  Spotify and Discogs. Logged from a pool thread.
- ``Error in '<source>.<method>': ...`` (``:63-77``), anything else a source let
  through, such as a lookup by id.

A pool thread does not say who it works for, so every thread is heard. A search
from the review page that fails while an import is running is therefore put on
that import's run.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from logging import ERROR, LogRecord

# beets' own ``getLogger``: a plain ``logging.getLogger("beets")`` that ran first
# would leave beets a logger that cannot format its ``{}`` messages.
from beets import logging as beets_logging
from beets.metadata_plugins import MetadataSourcePlugin

from app.activity.reasons import failure_reason

logger = logging.getLogger(__name__)


def _source_failure(record: LogRecord) -> tuple[str, str] | None:
    """The source and the reason, when ``record`` is one of the two lines.

    Read from what beets handed its logger, which keeps the template and the
    arguments (``beets/logging.py:136-163``), not from the finished text: the
    exception is there, and its text can quote an address with a key in it.
    """
    message = record.msg
    if not isinstance(message, beets_logging.StrFormatLogger._LogMessage):
        return None
    match (message.msg, message.args):
        case (
            "Error searching {.data_source}: {}",
            (MetadataSourcePlugin() as plugin, Exception() as exc),
        ):
            return plugin.data_source, failure_reason(exc)
        case ("Error in '{}.{}': {}", (str(source), _, Exception() as exc)):
            return source, failure_reason(exc)
    return None


class _SourceFailures(beets_logging.Handler):
    """Hands each source failure beets logs to ``on_failure``."""

    def __init__(self, on_failure: Callable[[str, str], None]) -> None:
        super().__init__(ERROR)
        self._on_failure = on_failure

    def emit(self, record: LogRecord) -> None:
        try:
            failure = _source_failure(record)
            if failure is not None:
                self._on_failure(*failure)
        except Exception:
            # Never raise into the code that logged, which here is beets' lookup.
            # Not ``handleError``: it writes the error and the record to stderr
            # itself, past the handlers that blank credentials.
            logger.exception("a metadata source failed, and the import could not be told")


@contextmanager
def watching(on_failure: Callable[[str, str], None]) -> Iterator[None]:
    """Call ``on_failure(source, reason)`` for each failure beets logs meanwhile.

    ``source`` is the name beets gives the source, such as "MusicBrainz", and
    ``reason`` the failure's status or class (:func:`failure_reason`). Called on
    the thread that logged it, one call at a time.
    """
    # The sources log on children of this logger, which hand their records up.
    logger = beets_logging.getLogger("beets")
    handler = _SourceFailures(on_failure)
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)
