"""The activity store: one SQLite file, and a boot that survives it being unusable."""

import logging
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app.activity import store


def _open(activity_dir: Path) -> sqlite3.Connection:
    conn = store.open_store(activity_dir)
    assert conn is not None
    return conn


def _add_run_with_item(conn: sqlite3.Connection, *, run_id: int, key: str = "album:1") -> None:
    conn.execute(
        "INSERT INTO run (id, kind, trigger, subject, started_at)"
        " VALUES (?, 'import', 'manual', 'A folder', 1)",
        (run_id,),
    )
    conn.execute(
        "INSERT INTO item (run_id, key, at, kind, label, result, status)"
        " VALUES (?, ?, 1, 'album', 'Artist · Album', 'ok', 'imported')",
        (run_id, key),
    )


def _operator_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "uvicorn.error" and r.levelno == logging.WARNING
    ]


def test_open_creates_the_file_and_schema(tmp_path: Path) -> None:
    activity_dir = tmp_path / "not" / "there" / "yet"

    conn = _open(activity_dir)

    assert (activity_dir / store.DB_NAME).is_file()
    assert conn.execute("PRAGMA user_version").fetchone() == (1,)
    tables = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    assert {name for (name,) in tables} == {"run", "item"}


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_only_the_folder_it_creates_is_private(tmp_path: Path) -> None:
    parent = tmp_path / "data"
    before = os.umask(0o022)
    try:
        _open(parent / "activity")
    finally:
        os.umask(before)

    assert (_mode(parent), _mode(parent / "activity")) == (0o755, 0o700)


def test_an_existing_folder_keeps_its_mode(tmp_path: Path) -> None:
    tmp_path.chmod(0o750)
    _open(tmp_path)
    assert _mode(tmp_path) == 0o750


def test_a_reopened_store_keeps_its_rows(tmp_path: Path) -> None:
    _add_run_with_item(_open(tmp_path), run_id=7)
    store.close_connections()

    assert _open(tmp_path).execute("SELECT id FROM run").fetchall() == [(7,)]


def test_opening_the_same_folder_again_shares_the_connection(tmp_path: Path) -> None:
    """The store holds its file exclusively: a second connection would be locked out."""
    first = _open(tmp_path)
    _add_run_with_item(first, run_id=1)

    again = _open(tmp_path / "x" / "..")

    assert again is first
    _add_run_with_item(again, run_id=2)
    assert again.execute("SELECT id FROM run ORDER BY id").fetchall() == [(1,), (2,)]


def test_the_store_runs_on_a_wal_with_no_shared_memory_file(tmp_path: Path) -> None:
    """``-shm`` is the part of WAL that some network and desktop mounts cannot map.

    Opened twice: the first open switches the file to WAL, the second finds it
    there already, where setting the exclusive lock too late creates ``-shm``.
    """
    for run_id in (1, 2):
        conn = _open(tmp_path)
        _add_run_with_item(conn, run_id=run_id)

        assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert conn.execute("PRAGMA synchronous").fetchone() == (1,)  # NORMAL
        assert {f.name for f in tmp_path.iterdir()} == {store.DB_NAME, f"{store.DB_NAME}-wal"}
        store.close_connections()


def test_a_database_that_cannot_use_wal_still_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """SQLite answers the switch with the mode it kept; an in-memory one keeps ``memory``."""
    in_memory = sqlite3.connect(":memory:", isolation_level=None)
    monkeypatch.setattr(sqlite3, "connect", lambda *_args, **_kwargs: in_memory)

    with caplog.at_level(logging.WARNING):
        conn = _open(tmp_path)

    assert conn.execute("PRAGMA journal_mode").fetchone() == ("memory",)
    _add_run_with_item(conn, run_id=1)
    assert conn.execute("SELECT run_id FROM item").fetchall() == [(1,)]
    assert _operator_warnings(caplog) == []


def test_an_unwritable_dir_returns_none_and_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    not_a_dir = tmp_path / "activity"
    not_a_dir.write_bytes(b"")

    with caplog.at_level(logging.WARNING):
        assert store.open_store(not_a_dir) is None

    (warning,) = _operator_warnings(caplog)
    assert "MUSICDROP_ACTIVITY_DIR" in warning
    assert str(not_a_dir) in warning


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the permission bits this test sets")
def test_a_store_whose_folder_became_read_only_returns_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Found at the open, not at a job's first write."""
    _open(tmp_path)
    store.close_connections()
    tmp_path.chmod(0o555)
    try:
        with caplog.at_level(logging.WARNING):
            assert store.open_store(tmp_path) is None
    finally:
        tmp_path.chmod(0o755)

    assert len(_operator_warnings(caplog)) == 1


def test_a_file_that_is_no_database_returns_none_and_is_left_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    damaged = tmp_path / store.DB_NAME
    damaged.write_bytes(b"not a database" * 100)

    with caplog.at_level(logging.WARNING):
        assert store.open_store(tmp_path) is None

    assert len(_operator_warnings(caplog)) == 1
    assert damaged.read_bytes() == b"not a database" * 100


def test_a_symlink_loop_returns_none(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """``Path.resolve`` raises ``RuntimeError`` here, which is no ``OSError``."""
    loop = tmp_path / "loop"
    loop.symlink_to(loop)

    with caplog.at_level(logging.WARNING):
        assert store.open_store(loop) is None

    assert len(_operator_warnings(caplog)) == 1


def test_a_folder_name_no_path_can_hold_returns_none(caplog: pytest.LogCaptureFixture) -> None:
    """``Path.resolve`` raises a plain ``ValueError`` on a NUL."""
    with caplog.at_level(logging.WARNING):
        assert store.open_store(Path("/activity\0")) is None

    assert len(_operator_warnings(caplog)) == 1


def test_a_schema_that_fails_part_way_leaves_no_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing the connection is what undoes the half-made schema."""
    with monkeypatch.context() as patched:
        patched.setattr(store, "_SCHEMA", (*store._SCHEMA, "CREATE nonsense"))
        assert store.open_store(tmp_path) is None

    conn = _open(tmp_path)

    _add_run_with_item(conn, run_id=1)
    assert conn.execute("SELECT run_id FROM item").fetchall() == [(1,)]


def test_deleting_a_run_deletes_its_items(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _add_run_with_item(conn, run_id=1)
    _add_run_with_item(conn, run_id=2)

    conn.execute("DELETE FROM run WHERE id = 1")

    assert conn.execute("SELECT run_id FROM item").fetchall() == [(2,)]


def test_a_run_holds_one_item_per_key(tmp_path: Path) -> None:
    conn = _open(tmp_path)
    _add_run_with_item(conn, run_id=1)
    _add_run_with_item(conn, run_id=2)  # the same key in another run is its own item

    with pytest.raises(sqlite3.IntegrityError, match=r"item\.run_id, item\.key"):
        conn.execute(
            "INSERT INTO item (run_id, key, at, kind, label, result, status)"
            " VALUES (1, 'album:1', 2, 'album', 'Artist · Album', 'ok', 'imported')"
        )
