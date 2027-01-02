"""A log record is masked and escaped before a handler prints it.

Every secret here is an obvious fake.
"""

from __future__ import annotations

import logging
import sys

from requests.exceptions import RetryError
from urllib3.connectionpool import HTTPConnectionPool
from urllib3.exceptions import MaxRetryError, ResponseError
from uvicorn.logging import AccessFormatter

from app.activity import masking
from app.activity.log_safety import INDENT, clean, safe_record

SECRET = "tok-SECRET-123"


def a_record(msg: str, *args: object, name: str = "app.test") -> logging.LogRecord:
    return logging.LogRecord(name, logging.WARNING, "/src/some_module.py", 42, msg, args, None)


def attach_failure(record: logging.LogRecord) -> None:
    """Give ``record`` a real traceback holding the secret in its cause and in a note."""
    try:
        try:
            raise ValueError(f"cause {SECRET}")
        except ValueError as cause:
            failure = RuntimeError("outer")
            failure.add_note(f"note {SECRET}")
            raise failure from cause
    except RuntimeError:
        record.exc_info = sys.exc_info()


def printed(record: logging.LogRecord) -> str:
    """What a handler writes: the message and any traceback still on the record."""
    return logging.Formatter().format(record)


def test_a_credential_is_blanked_wherever_a_record_carries_text() -> None:
    masking.note(SECRET)
    record = a_record("%s then %r", f"argument {SECRET}", OSError(f"repr {SECRET}"))
    attach_failure(record)
    record.stack_info = f"stack {SECRET}"
    args, exc_info = record.args, record.exc_info

    safe = safe_record(record)

    text = safe.getMessage()
    for carrier in ("argument", "repr", "cause", "note", "stack"):
        assert f"{carrier} {masking.MASK}" in text
    assert SECRET not in text
    assert printed(safe) == text
    assert record.args is args
    assert record.exc_info is exc_info
    assert record.stack_info == f"stack {SECRET}"


def test_a_key_in_a_retry_errors_message_is_blanked() -> None:
    """What beets' retrying session raises: the URL is in the message, not in a traceback."""
    masking.note("AIzaFAKEKEY123")
    url = "/customsearch/v1?key=AIzaFAKEKEY123&cx=1"
    pool = HTTPConnectionPool("www.example.com")
    error = RetryError(MaxRetryError(pool, url, ResponseError("too many 500 error responses")))

    text = safe_record(a_record("Google lyrics failed: %s", error)).getMessage()

    assert "Max retries exceeded with url: /customsearch/v1?key=***&cx=1" in text
    assert "AIzaFAKEKEY123" not in text


def test_control_characters_are_shown_not_obeyed() -> None:
    assert clean("a\x1b[31m\rb\x85c\u202ed\udcffe") == r"a\x1b[31m\rb\x85c\u202ed\udcffe"
    assert clean("Caf\u00a0\u00e9\u3000x\ty") == "Caf\u00a0\u00e9\u3000x\ty"


def test_the_escaped_class_ends_where_it_should() -> None:
    """Both ends of every range, then the nearest neighbours that names and emoji use."""
    escaped = (
        "\x00\x08\x0b\x1f\x7f\x80\x9f\u061c\u200e\u200f\u2028\u2029\u202a\u202e"
        "\u2066\u2069\ud800\udfff"
    )
    kept = "\t\n ~\u00a0\u061b\u200d\u2010\u2027\u202f\u2065\u206a\ud7ff\ue000"

    for character in escaped:
        assert clean(character) == character.encode("unicode_escape").decode("ascii")
    assert clean(kept) == kept


def test_masking_runs_before_escaping() -> None:
    masking.note("key\x7fvalue1")

    assert clean("x key\x7fvalue1 y") == "x *** y"


def test_clean_twice_is_clean_once() -> None:
    masking.note(SECRET)
    once = clean(f"{SECRET}\x1b\\x1b\nhttp://user:pass-word@host/\u202e")

    assert once == "***\\x1b\\x1b\nhttp://user:***@host/\\u202e"
    assert clean(once) == once


def test_every_later_line_is_indented() -> None:
    forged = safe_record(a_record("ok\nERROR:    forged"))
    assert forged.getMessage() == "ok\n    ERROR:    forged"

    record = a_record("failed")
    attach_failure(record)
    first, *later = printed(safe_record(record)).split("\n")
    assert first == "failed"
    assert later
    assert all(line.startswith(INDENT) for line in later)


def test_a_malformed_call_becomes_one_sentence() -> None:
    record = a_record("%s %s", "only-one")
    attach_failure(record)
    record.stack_info = f"stack {SECRET}"

    text = printed(safe_record(record))

    assert text == "a log line from some_module.py:42 could not be written (TypeError)"


def test_an_access_record_keeps_its_five_arguments() -> None:
    masking.note(SECRET)
    status = 200
    record = a_record(
        '%s - "%s %s HTTP/%s" %d',
        "1.2.3.4\x9b2K:5",  # as a forwarded-for header can put there
        "GET",
        f"/a?k={SECRET}",
        "1.1",
        status,
        name="uvicorn.access",
    )

    safe = safe_record(record)

    assert safe.args == ("1.2.3.4\\x9b2K:5", "GET", "/a?k=***", "1.1", 200)
    assert isinstance(safe.args, tuple)
    assert safe.args[4] is status
    line = AccessFormatter(
        '%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False
    ).format(safe)
    assert line == '1.2.3.4\\x9b2K:5 - "GET /a?k=*** HTTP/1.1" 200 OK'


def test_the_colour_copy_is_dropped() -> None:
    record = a_record("plain")
    record.__dict__["color_message"] = "coloured"

    safe = safe_record(record)

    assert "color_message" not in safe.__dict__
    assert record.__dict__["color_message"] == "coloured"


def test_the_copy_keeps_no_raw_text_in_any_field() -> None:
    """Of the fields ``logging`` fills itself. One a caller adds with ``extra=`` is copied."""
    masking.note(SECRET)
    record = a_record("token %s", SECRET)
    attach_failure(record)
    record.stack_info = f"Stack (most recent call last):\n  {SECRET}"

    safe = safe_record(record)

    assert [key for key, value in vars(safe).items() if SECRET in str(value)] == []
    assert SECRET in str(vars(record))
