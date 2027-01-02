"""MusicDrop's own log file: what reaches it, its size, and a folder that cannot be used.

Read as bytes, not through the API. Every secret here is an obvious fake.
"""

from __future__ import annotations

import io
import logging
import os
import re
import socket
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.activity import log_file as subject
from app.activity import masking, store
from app.activity.log_file import (
    KEPT_HEAD,
    KEPT_TAIL,
    LINE_ID,
    LOG_DIR_NAME,
    LOG_FILE_NAME,
    LogFile,
    close_log_file,
    log_file,
    open_log_file,
)
from app.activity.log_safety import INDENT
from app.beets.log_output import beets_logger
from app.config import settings
from app.main import app
from tests.test_host_guard import _real_uvicorn

_HEAD = re.compile(rf"^(?P<id>{LINE_ID}) (?P<level>[A-Z]+) (?P<logger>\S+): ", re.MULTILINE)


@pytest.fixture
def activity_dir(tmp_path: Path) -> Path:
    """Not created yet, like the folder of a first start."""
    return tmp_path / "activity"


@pytest.fixture
def umask_022() -> Iterator[None]:
    """A tighter umask would give any folder an owner-only mode."""
    before = os.umask(0o022)
    yield
    os.umask(before)


def _path(activity_dir: Path) -> Path:
    return activity_dir / LOG_DIR_NAME / LOG_FILE_NAME


def _read(activity_dir: Path) -> str:
    return _path(activity_dir).read_bytes().decode("utf-8")


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _the_three() -> tuple[logging.Logger, ...]:
    return logging.getLogger("uvicorn"), logging.getLogger("app"), beets_logger()


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_record_is_one_head_line_and_indented_rest(activity_dir: Path) -> None:
    open_log_file(activity_dir)
    try:
        try:
            raise OSError("no answer")
        except OSError as cause:
            raise RuntimeError("two\nlines") from cause
    except RuntimeError:
        logging.getLogger("app.x").exception("it failed")

    content = _read(activity_dir)
    first, *rest = content.removesuffix("\n").split("\n")
    assert re.fullmatch(rf"{LINE_ID} ERROR app\.x: it failed", first)
    assert all(line.startswith(INDENT) for line in rest), content
    assert f"{INDENT}OSError: no answer" in rest
    assert content.endswith("lines\n")


def test_each_record_is_stamped_when_it_is_written(activity_dir: Path) -> None:
    """The stamp is how a page finds its place, so no two may be the same."""
    open_log_file(activity_dir)
    made_long_ago = logging.makeLogRecord(
        {"name": "app.x", "levelno": logging.ERROR, "levelname": "ERROR", "msg": "x", "created": 0}
    )
    for _ in range(2_000):
        logging.getLogger("app.x").handle(made_long_ago)

    stamps = [head["id"] for head in _HEAD.finditer(_read(activity_dir))]
    assert len(set(stamps)) == 2_000
    assert not stamps[0].startswith("1970")


@pytest.mark.usefixtures("umask_022")
def test_the_log_folder_is_the_owners_only(activity_dir: Path, tmp_path: Path) -> None:
    open_log_file(activity_dir)
    assert _mode(activity_dir / LOG_DIR_NAME) == 0o700
    assert _mode(activity_dir) == 0o700

    existing = tmp_path / "existing"
    existing.mkdir(mode=0o755)
    open_log_file(existing)
    assert _mode(existing / LOG_DIR_NAME) == 0o700
    assert _mode(existing) == 0o755


def test_there_are_never_more_than_five_files(
    activity_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_log_file(activity_dir)
    handler = log_file()
    assert handler is not None
    assert handler.maxBytes == 2_000_000

    monkeypatch.setattr(subject, "MAX_BYTES", 2_000)
    open_log_file(activity_dir)
    for number in range(300):
        logging.getLogger("app.x").warning("line %d %s", number, "x" * 50)

    files = {p.name: p.stat().st_size for p in (activity_dir / LOG_DIR_NAME).iterdir()}
    assert sorted(files) == [LOG_FILE_NAME, *(f"{LOG_FILE_NAME}.{n}" for n in range(1, 5))]
    assert max(files.values()) <= 2_000
    assert " line 299 " in _read(activity_dir)


def test_beets_below_warning_stays_out(
    activity_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A beets plugin logs an access token at DEBUG, which nothing here can know."""
    open_log_file(activity_dir)
    caplog.set_level(logging.DEBUG, "beets")
    caplog.set_level(logging.DEBUG, "app")
    for name in ("beets", "beets.spotify", "app.beets.x"):
        log = logging.getLogger(name)
        log.debug("debug")
        log.info("info")
        log.warning("warning")

    content = _read(activity_dir)
    assert [(head["level"], head["logger"]) for head in _HEAD.finditer(content)] == [
        ("WARNING", "beets"),
        ("WARNING", "beets.spotify"),
        ("INFO", "app.beets.x"),
        ("WARNING", "app.beets.x"),
    ], content


#: Made of letters that are nowhere else in the file, so one left over is a find.
_SECRET = "QKXJQKXJQKXJ"


def _huge(secret_at: int) -> str:
    """3,000,000 characters over many lines, with the secret at ``secret_at``.

    The first and last lines are longer than what is kept, so a place counted from
    an end is the same before and after the lines between are indented.
    """
    ends = "first " + "a" * 7_000, "c" * 17_000 + " last"
    line = "\n" + "b" * 79
    between = 3_000_000 - sum(map(len, ends)) - 1
    middle = (line * (between // len(line) + 1))[:between]
    text = f"{ends[0]}{middle}\n{ends[1]}"
    at = secret_at % len(text)
    return text[:at] + _SECRET + text[at + len(_SECRET) :]


@pytest.mark.parametrize("cut", [KEPT_HEAD, -KEPT_TAIL], ids=["head", "tail"])
def test_a_huge_record_is_cut_in_the_middle_and_stays_one_record(
    activity_dir: Path, monkeypatch: pytest.MonkeyPatch, cut: int
) -> None:
    masking.note(_SECRET)
    monkeypatch.setattr(logging.getLogger("app"), "propagate", False)  # not 60 MB into caplog
    open_log_file(activity_dir)
    for across in range(1, len(_SECRET)):
        text = _huge(cut - across)
        assert len(text) == 3_000_000
        logging.getLogger("app.x").warning(text)

        content = _read(activity_dir)
        *_, head = _HEAD.finditer(content)
        record = content[head.end() :].removesuffix("\n")
        finished = text.replace(_SECRET, masking.MASK).replace("\n", "\n" + INDENT)
        left_out = len(finished) - KEPT_HEAD - KEPT_TAIL
        assert record.split("\n") == [
            finished[:KEPT_HEAD],
            f"{INDENT}[... {left_out} characters left out ...]",
            INDENT + finished[-KEPT_TAIL:],
        ]
        assert record.startswith("first ")
        assert record.endswith(" last")

    assert len(_HEAD.findall(content)) == len(_SECRET) - 1
    assert not set(_path(activity_dir).read_bytes()) & set(_SECRET.encode())


def test_a_cut_beside_a_line_break_leaves_every_later_line_indented(activity_dir: Path) -> None:
    open_log_file(activity_dir)
    for before in range(1, len(INDENT) + 2):
        for text in (
            "a" * (KEPT_HEAD - before) + "\n" + "b" * 30_000,
            "a" * 30_000 + "\n" + "b" * (KEPT_TAIL - before),
        ):
            logging.getLogger("app.x").warning(text)

            content = _read(activity_dir)
            *_, head = _HEAD.finditer(content)
            first, *rest = content[head.end() :].removesuffix("\n").split("\n")
            assert all(line.startswith(INDENT) for line in rest), (before, rest)
            # The number is true: nothing else was dropped.
            (left_out,) = re.findall(
                r"\[\.\.\. (\d+) characters left out \.\.\.\]", content[-20_000:]
            )
            note = next(i for i, line in enumerate(rest) if "left out" in line)
            kept = "\n".join([first, *rest[:note]]), "\n".join(rest[note + 1 :])[len(INDENT) :]
            assert int(left_out) == len(text) + len(INDENT) - sum(map(len, kept))


def test_a_text_at_the_limit_is_written_whole(activity_dir: Path) -> None:
    open_log_file(activity_dir)
    whole = "d" * (KEPT_HEAD + KEPT_TAIL)
    logging.getLogger("app.x").warning(whole)
    assert _read(activity_dir).endswith(f" WARNING app.x: {whole}\n")

    logging.getLogger("app.x").warning(whole + "d")
    assert "[... 1 characters left out ...]" in _read(activity_dir)


@pytest.mark.parametrize("fault", ["a file in its place", "a NUL in the setting"])
def test_an_unusable_folder_costs_one_warning(
    activity_dir: Path, caplog: pytest.LogCaptureFixture, fault: str
) -> None:
    open_log_file(activity_dir.with_name("used before"))
    if fault == "a file in its place":
        activity_dir.mkdir()
        (activity_dir / LOG_DIR_NAME).write_bytes(b"")
    else:
        activity_dir = Path(f"{activity_dir}\0")

    open_log_file(activity_dir)

    assert log_file() is None
    (warning,) = _warnings(caplog)
    assert "MUSICDROP_ACTIVITY_DIR" in warning
    assert repr(str(activity_dir / LOG_DIR_NAME)) in warning
    assert [h for logger in _the_three() for h in logger.handlers if isinstance(h, LogFile)] == []


class _FullDisk(io.StringIO):
    def write(self, text: str, /) -> int:
        raise OSError(28, "No space left on device")

    def flush(self) -> None:
        raise OSError(28, "No space left on device")


def test_a_failed_write_inside_an_except_block_prints_nothing_raw(
    activity_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """logging's own report prints the whole chain of the failure, and the record raw."""
    open_log_file(activity_dir)
    handler = log_file()
    assert handler is not None
    assert not handler.write_failed
    with monkeypatch.context() as full:
        full.setattr(handler, "stream", _FullDisk())
        try:
            raise ValueError("token tok-SECRET-123")
        except ValueError:
            for number in range(3):
                logging.getLogger("app.x").exception("lost %d", number)

    assert handler.write_failed
    stderr = capsys.readouterr().err
    assert "tok-SECRET-123" not in stderr
    assert "--- Logging error ---" not in stderr
    (warning,) = [r for r in caplog.records if r.name == "uvicorn.error"]
    assert warning.levelno == logging.WARNING
    assert warning.exc_info is None
    assert repr(str(activity_dir / LOG_DIR_NAME)) in warning.getMessage()
    assert "No space left on device" in warning.getMessage()

    logging.getLogger("app.x").warning("room again")
    assert _read(activity_dir).endswith(" WARNING app.x: room again\n")


def test_opening_twice_leaves_one_handler(activity_dir: Path) -> None:
    open_log_file(activity_dir)
    first = log_file()
    open_log_file(activity_dir)

    assert log_file() is not first
    for logger in _the_three():
        assert [h for h in logger.handlers if isinstance(h, LogFile)] == [log_file()]
    for name in ("uvicorn.error", "app.x", "beets.fetchart"):
        logging.getLogger(name).warning("once")
    assert _read(activity_dir).count("once") == 3


def test_closing_twice_or_unopened_is_quiet(activity_dir: Path) -> None:
    close_log_file()
    open_log_file(activity_dir)
    close_log_file()
    close_log_file()
    logging.getLogger("app.x").warning("after")
    assert _read(activity_dir) == ""


def test_closing_a_log_whose_file_is_already_closed_is_quiet(activity_dir: Path) -> None:
    """A rollover whose ``close()`` raised leaves the closed file on the handler."""
    open_log_file(activity_dir)
    handler = log_file()
    assert handler is not None
    assert handler.stream is not None
    handler.stream.close()

    close_log_file()

    assert log_file() is None


def test_closing_on_a_full_disk_is_quiet(
    activity_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing writes what is still held back, and it runs while the app stops."""
    open_log_file(activity_dir)
    handler = log_file()
    assert handler is not None
    assert handler.stream is not None
    handler.stream.close()
    monkeypatch.setattr(handler, "stream", _FullDisk())

    close_log_file()

    assert log_file() is None


@pytest.fixture
def bootable(tmp_path: Path, beets_dir_in_tmp: Path) -> Path:
    """What a start needs. Returns its activity folder."""
    (tmp_path / "music").mkdir()
    beets_dir_in_tmp.mkdir()
    (beets_dir_in_tmp / "config.yaml").write_text(
        f"directory: {tmp_path / 'music'}\nlibrary: library.db\nplugins: []\n", encoding="utf-8"
    )
    return Path(settings.activity_dir)


def test_a_lifespan_leaves_no_handler_behind(bootable: Path) -> None:
    before = [list(logger.handlers) for logger in _the_three()]
    for start in ("first", "second"):
        with TestClient(app):
            assert [h for h in beets_logger().handlers if isinstance(h, LogFile)] == [log_file()]
            logging.getLogger("app.x").warning("in the %s start", start)
        assert [list(logger.handlers) for logger in _the_three()] == before
        assert log_file() is None

    content = _read(bootable)
    assert content.count("in the first start") == 1
    assert content.count("in the second start") == 1


def test_the_file_holds_what_the_start_and_the_stop_log(
    bootable: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The log opens before the history and closes after it."""
    (bootable / store.DB_NAME).mkdir(parents=True)
    monkeypatch.setattr(
        "app.main.close_connections", lambda: logging.getLogger("app.x").warning("stopping")
    )

    with TestClient(app):
        pass

    content = _read(bootable)
    assert content.count("the activity history at ") == 1
    assert content.count("stopping") == 1


def test_a_refused_websocket_handshake_costs_little_and_keeps_its_text_out(
    tmp_path: Path, activity_dir: Path
) -> None:
    """Nobody signs in for a handshake, so a long address must not push the log out.

    Under the image's own start command: what uvicorn logs depends on its arguments.
    """
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html>")
    environment = {"MUSICDROP_ACTIVITY_DIR": str(activity_dir)}

    with _real_uvicorn(tmp_path / "beets", static_dir=dist, extra_env=environment) as child:
        port = child.port()
        before = len(_read(activity_dir))
        with socket.socket() as caller:
            caller.settimeout(30)
            caller.connect(("127.0.0.1", port))
            caller.sendall(
                b"GET /" + b"stranger" * 1_000 + b" HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                b"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
                b"X-Header: stranger\r\n\r\n"
            )
            answer = caller.recv(1_000)
        # uvicorn logs a handshake before it answers, so its lines are in the file by now.
        added = _read(activity_dir)[before:]

    assert answer.split()[1] != b"101", answer
    # uvicorn's own sentence: what was read does hold the handshake's lines.
    assert "Unsupported upgrade request." in added
    assert "stranger" not in added
    assert len(added) < 1_000, added
