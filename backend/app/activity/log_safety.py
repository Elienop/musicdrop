"""Makes a log record safe to print: credentials blanked, control characters shown.

Meant as a handler's filter. One may return a replacement record that only its own
handler prints (``logging/__init__.py:1022`` in Python 3.12), so every other reader
of the log still gets the original.

beets' ``_logsafe`` and plexapi's ``SecretsFilter`` clean ``str`` arguments only. An
exception quotes the URL it failed on, so here the finished text is cleaned.

Nothing here may call ``masking.note`` or ``masking.refresh``: ``refresh`` logs while
it holds the masker's lock, and a handler waiting for that lock would hang.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Final

from app.activity import masking

#: Starts every line of a record after its first, so text from elsewhere cannot
#: pass for the start of a new record.
INDENT: Final = "    "

#: C0 except tab and newline, DEL, C1, the characters that reorder text, the two
#: Unicode line breaks and lone surrogates. Listed, not ``str.isprintable``, which
#: also refuses the no-break space and U+3000, both ordinary in names.
_UNSAFE: Final = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff]"
)


def clean(text: str) -> str:
    """``text`` with credentials blanked, then each unsafe character shown as its escape.

    In that order: a credential holding such a character is only known unescaped.
    """
    return _UNSAFE.sub(_escape, masking.mask(text))


def safe_record(record: logging.LogRecord) -> logging.LogRecord:
    """A finished copy of ``record`` that is safe to print. Never raises.

    The original is left alone. The traceback and the stack become part of the
    message, so no formatter can add them again uncleaned.
    """
    safe = copy.copy(record)
    try:
        if record.name == "uvicorn.access":
            # uvicorn's AccessFormatter unpacks the five arguments itself.
            safe.args = tuple(clean(a) if isinstance(a, str) else a for a in record.args or ())
        else:
            text = clean(logging.Formatter().format(safe))
            safe.msg = text.replace("\n", "\n" + INDENT)
            safe.args = None
    except Exception as exc:
        # A filter runs outside the handler's own error handling, so raising here
        # would reach the code that logged.
        safe.msg = (
            f"a log line from {record.filename}:{record.lineno} "
            f"could not be written ({type(exc).__name__})"
        )
        safe.args = None
    safe.exc_info = safe.exc_text = safe.stack_info = None
    # uvicorn prints this in place of the message when colours are on.
    safe.__dict__.pop("color_message", None)
    # The unmasked text ``Formatter.format`` left on the copy above.
    safe.__dict__.pop("message", None)
    return safe


def _escape(match: re.Match[str]) -> str:
    return match[0].encode("unicode_escape").decode("ascii")
