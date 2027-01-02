"""Reading the log back: newest first, a page at a time, over all five files.

Written through the real handler with a small file size, so the files are what the
app makes. Only what the handler never writes is put there by hand. Every secret
here is an obvious fake.
"""

from __future__ import annotations

import io
import logging
import re
import threading
import time
import traceback
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import IO

import pytest

from app.activity import log_file as log_file_module
from app.activity import log_reads, masking
from app.activity.log_file import LINE_ID, LogFile, log_file, open_log_file
from app.activity.log_reads import LogPage, LogRow, read_log

_LEVELS = (logging.INFO, logging.WARNING, logging.INFO, logging.ERROR, logging.CRITICAL)
_HEAD_ID = re.compile(rf"^{LINE_ID}", re.MULTILINE)
_STAMP = "2027-01-02T03:04:05.000000001Z"


@pytest.fixture
def handler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LogFile:
    """An open log whose files hold about a hundred short records each."""
    monkeypatch.setattr(log_file_module, "MAX_BYTES", 6_000)
    open_log_file(tmp_path / "activity")
    opened = log_file()
    assert opened is not None
    return opened


def _write(handler: LogFile, text: str, level: int = logging.WARNING) -> None:
    handler.handle(logging.LogRecord("app.x", level, __file__, 1, text, None, None))


def _page(
    handler: LogFile, before: str | None = None, *, limit: int = 50, problems_only: bool = False
) -> LogPage:
    return read_log(handler, before=before, limit=limit, problems_only=problems_only)


def _pages(handler: LogFile, *, limit: int, problems_only: bool = False) -> Iterator[LogPage]:
    """Every page to the end. More pages than there can be records is a loop."""
    before = None
    for _ in range(1_000):
        page = _page(handler, before, limit=limit, problems_only=problems_only)
        yield page
        before = page.older
        if before is None:
            return
    pytest.fail("the pages never end")


def _texts(rows: list[LogRow]) -> list[str]:
    return [row.text for row in rows]


def _files(handler: LogFile) -> list[Path]:
    """Newest first."""
    live = Path(handler.baseFilename)
    older = (live.with_name(f"{live.name}.{n}") for n in range(1, 5))
    return [live, *(path for path in older if path.exists())]


def _ids_on_disk(handler: LogFile) -> list[str]:
    """Newest first."""
    return [
        line_id
        for path in _files(handler)
        for line_id in reversed(_HEAD_ID.findall(path.read_bytes().decode()))
    ]


@pytest.mark.parametrize("problems_only", [False, True])
def test_every_page_walked_equals_what_was_written(handler: LogFile, problems_only: bool) -> None:
    written = [(f"record {n}", _LEVELS[n % len(_LEVELS)]) for n in range(600)]
    for text, level in written:
        _write(handler, text, level)
    ids = _ids_on_disk(handler)
    assert len(_files(handler)) == 5
    assert 400 < len(ids) < 600  # the control: rotation removed some

    pages = list(_pages(handler, limit=7, problems_only=problems_only))

    rows = [row for page in pages for row in page.rows]
    kept = list(zip(reversed(written), ids, strict=False))
    assert [(row.id, row.text, row.level, row.logger) for row in rows] == [
        (line_id, text, logging.getLevelName(level), "app.x")
        for (text, level), line_id in kept
        if not problems_only or level >= logging.WARNING
    ]
    assert {len(page.rows) for page in pages[:-1]} == {7}


def test_the_last_page_says_so(handler: LogFile) -> None:
    """Also when it is full: the page must not offer an older one that is empty."""
    assert _page(handler) == LogPage(rows=[], older=None)
    for n in range(4):
        _write(handler, f"record {n}", logging.WARNING if n else logging.INFO)

    assert _page(handler, limit=4).older is None
    assert _page(handler, limit=3, problems_only=True).older is None
    page = _page(handler, limit=3)
    assert page.older == page.rows[-1].id


def test_new_lines_do_not_shift_the_next_page(handler: LogFile) -> None:
    for n in range(30):
        _write(handler, f"record {n}")
    first = _page(handler, limit=10)
    for n in range(20):
        _write(handler, f"meanwhile {n}")

    second = _page(handler, first.older, limit=10)

    assert _texts(first.rows) == [f"record {n}" for n in range(29, 19, -1)]
    assert _texts(second.rows) == [f"record {n}" for n in range(19, 9, -1)]


def test_a_rollover_between_two_pages_loses_and_repeats_nothing(handler: LogFile) -> None:
    for n in range(30):
        _write(handler, f"record {n}")
    first = _page(handler, limit=10)
    assert len(_files(handler)) == 1
    handler.doRollover()
    _write(handler, "meanwhile")
    assert len(_files(handler)) == 2

    second = _page(handler, first.older, limit=10)

    assert _texts(second.rows) == [f"record {n}" for n in range(19, 9, -1)]


def test_a_rollover_while_the_files_are_opened_repeats_nothing(
    handler: LogFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between opening the live file and ``.1``, which would then be the same file."""
    for n in range(30):
        _write(handler, f"record {n}")
    rollover = threading.Thread(target=_roll_over, args=(handler,))

    def slow_open(path: str, mode: str) -> IO[bytes]:
        opened: IO[bytes] = Path(path).open(mode)
        if path == handler.baseFilename:
            rollover.start()
            # Passes in any time: the rollover waits for the lock. Without the lock
            # it has long finished by then.
            rollover.join(timeout=0.5)
        return opened

    monkeypatch.setattr(log_reads, "open", slow_open, raising=False)
    page = _page(handler)
    rollover.join()

    assert _texts(page.rows) == [f"record {n}" for n in range(29, -1, -1)]
    assert len(_files(handler)) == 2  # the control: it did roll over


def _roll_over(handler: LogFile) -> None:
    handler.acquire()
    try:
        handler.doRollover()
    finally:
        handler.release()


def test_a_line_can_be_written_while_the_files_are_read(
    handler: LogFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every job waits on the same lock for each line it logs."""
    _write(handler, "before")
    finished: list[bool] = []

    class SlowFile(io.BufferedReader):
        def read(self, size: int | None = -1, /) -> bytes:
            content = super().read(size)
            writer = threading.Thread(target=_write, args=(handler, "meanwhile"), daemon=True)
            writer.start()
            writer.join(timeout=10)
            finished.append(not writer.is_alive())
            return content

    monkeypatch.setattr(log_reads, "open", lambda p, _: SlowFile(io.FileIO(p)), raising=False)

    assert _texts(_page(handler).rows) == ["before"]
    assert finished == [True]


def test_every_file_is_closed_again(handler: LogFile, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also when a later one cannot be opened."""
    _write(handler, "one")
    handler.doRollover()
    opened: list[IO[bytes]] = []

    def counted(path: str, mode: str) -> IO[bytes]:
        opened.append(Path(path).open(mode))
        return opened[-1]

    monkeypatch.setattr(log_reads, "open", counted, raising=False)
    _page(handler)
    assert [file.closed for file in opened] == [True, True]

    live = Path(handler.baseFilename)
    live.with_name(f"{live.name}.2").mkdir()
    with pytest.raises(IsADirectoryError):
        _page(handler)
    assert [file.closed for file in opened] == [True] * 4


def test_a_cursor_that_rotated_away_ends_the_list(handler: LogFile) -> None:
    for n in range(20):
        _write(handler, f"record {n}")
    first = _page(handler, limit=10)
    for n in range(600):
        _write(handler, f"meanwhile {n}")
    assert first.older not in _ids_on_disk(handler)

    assert _page(handler, first.older) == LogPage(rows=[], older=None)


def test_a_clock_set_back_loses_nothing(handler: LogFile, monkeypatch: pytest.MonkeyPatch) -> None:
    """The newest lines then carry the lowest stamps."""
    clock = SimpleNamespace(time_ns=None, strftime=time.strftime, gmtime=time.gmtime)
    monkeypatch.setattr(log_file_module, "time", clock)
    for n in range(20):
        seconds = 1_800_000_000 + n - (3_600 if n >= 10 else 0)
        clock.time_ns = lambda now=seconds: now * 1_000_000_000
        _write(handler, f"record {n}")

    pages = list(_pages(handler, limit=3))

    assert [text for page in pages for text in _texts(page.rows)] == [
        f"record {n}" for n in range(19, -1, -1)
    ]


def test_a_traceback_is_one_record(handler: LogFile) -> None:
    """With the indents of its own: only the log's is removed."""
    _write(handler, "before")
    try:
        raise RuntimeError("two\nlines\n\n    and indented")
    except RuntimeError as exc:
        info = (type(exc), exc, exc.__traceback__)
        handler.handle(
            logging.LogRecord("app.x", logging.ERROR, __file__, 1, "it failed", None, info)
        )
        expected = f"it failed\n{traceback.format_exc()}".removesuffix("\n")
    _write(handler, "after")

    assert _texts(_page(handler).rows) == ["after", expected, "before"]


def test_a_text_that_ends_in_line_breaks_ends_at_its_last_word(handler: LogFile) -> None:
    """A traceback logged as an argument ends in one, and the page shows a long
    record as its first and its last line."""
    _write(handler, "  Traceback\n  File x\n\nValueError: bad \n\n")

    # Only the line breaks go: the spaces are the text's own.
    assert _texts(_page(handler).rows) == ["  Traceback\n  File x\n\nValueError: bad "]


def test_a_forged_head_inside_a_message_stays_inside_it(handler: LogFile) -> None:
    text = f"no such album: x\n{_STAMP} ERROR app.x: everything is lost"
    _write(handler, text)

    page = _page(handler)

    assert _texts(page.rows) == [text]
    assert page.rows[0].id != _STAMP


def test_a_logger_name_with_a_space_starts_its_own_record(handler: LogFile) -> None:
    """A beets plugin can name itself so. The name ends at the first colon and space."""
    _write(handler, "before", logging.INFO)
    handler.handle(
        logging.LogRecord(
            "beets.my plugin", logging.ERROR, __file__, 1, "it failed: badly", None, None
        )
    )

    problem = ("ERROR", "beets.my plugin", "it failed: badly")
    assert [row[1:] for row in _page(handler).rows] == [problem, ("INFO", "app.x", "before")]
    assert [row[1:] for row in _page(handler, problems_only=True).rows] == [problem]


def _by_hand(handler: LogFile, content: bytes) -> None:
    Path(handler.baseFilename).write_bytes(content)


def test_a_half_written_last_line_is_ignored(handler: LogFile) -> None:
    """It is still being written, or the power went."""
    whole = f"{_STAMP} ERROR app.x: whole\n    second line\n".encode()
    for half in (b"2027-01-02T03:04:06.000000001Z ERROR app.x: ha", b"    ha", b"2027-"):
        _by_hand(handler, whole + half)
        assert _texts(_page(handler).rows) == ["whole\nsecond line"]

    _by_hand(handler, b"2027-01-02T03:04:06.000000001Z ERROR app.x: ha")
    assert _page(handler) == LogPage(rows=[], older=None)


def test_cr_and_nel_do_not_split_a_line(handler: LogFile) -> None:
    """The handler writes both as escapes, so a raw one came from somewhere else."""
    line = f"{_STAMP} ERROR app.x: one\rtwo\x85three\x0bfour\u2028five\n"
    _by_hand(handler, line.encode())

    (row,) = _page(handler).rows

    assert row.text == r"one\rtwo\x85three\x0bfour\u2028five"


def test_lines_before_the_first_head_and_broken_utf8_cost_no_record(handler: LogFile) -> None:
    _by_hand(
        handler, b"    of a lost record\nnoise\n" + f"{_STAMP} INFO app.x: ".encode() + b"\xff\n"
    )

    assert _page(handler).rows == [LogRow(_STAMP, "INFO", "app.x", "\ufffd")]


def test_a_credential_learned_after_the_write_is_blanked(handler: LogFile) -> None:
    _write(handler, "GET /x?key=made-up-key-1 failed")
    masking.note("made-up-key-1")

    assert _texts(_page(handler).rows) == ["GET /x?key=*** failed"]
    assert b"made-up-key-1" in Path(handler.baseFilename).read_bytes()


def test_a_credential_over_two_lines_is_blanked(handler: LogFile) -> None:
    """Only the text without the log's own indent holds it as it is known."""
    _write(handler, "key made-up\nkey-2 failed")
    masking.note("made-up\nkey-2")

    assert _texts(_page(handler).rows) == ["key *** failed"]
