"""Keeps beets' warnings and errors in the container output."""

from __future__ import annotations

import logging

# beets' own ``getLogger``, for the reason ``app.beets.metadata_failures`` gives.
from beets import logging as beets_logging


def beets_logger() -> logging.Logger:
    """beets' own logger, the parent of every plugin's."""
    logger: logging.Logger = beets_logging.getLogger("beets")
    return logger


def wire_beets_log_output() -> None:
    """Give beets' logger, for good, the handler its lines already came out through.

    beets installs a handler only in its command-line start (2.15.0
    ``beets/ui/__init__.py:1034-1043``), which this app never calls. So its lines
    reached the output through ``logging.lastResort``, which Python uses only while
    it finds no handler at all (3.12 ``logging/__init__.py:1767-1770``). Anything
    that listens to beets ended that for every line, and each import listens
    (``app.beets.metadata_failures``).

    The same handler, so the same lines: WARNING and above, as plain text. Not
    uvicorn's, which has no level and would print plugins' debug lines under
    ``verbose: 2``. Nothing is added when a handler already takes them, such as a
    ``--log-config``'s on root, or this one from an earlier start: each line would
    print twice.
    """
    logger = beets_logger()
    if logging.lastResort is not None and not logger.hasHandlers():
        logger.addHandler(logging.lastResort)
