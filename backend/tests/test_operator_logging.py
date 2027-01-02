"""Guard: an operator-facing INFO record must reach ``docker logs``.

The shipped container runs bare ``uvicorn app.main:app`` (``Dockerfile:69``), so
uvicorn's own ``LOGGING_CONFIG`` configures logging — and it leaves the root
logger at WARNING with no handlers. An app-namespace INFO record was therefore
dropped entirely: not mis-tagged, not unformatted, absent. A WARNING from the
same logger did get out, through logging's ``lastResort`` handler, which is
what made the gap easy to miss — ``logger.exception`` beside a
``logger.info`` worked, so the failure path was visible and the success path
was not.

``app/main.py``'s ``_boot_log`` documented this for startup refusals; the rule
was still broken in five places, one of which a commit had just described as
"the only record of what beets did to the user's files".

``main.wire_app_log_namespace`` now closes the gap for the whole namespace, and
``test_the_app_namespace_reaches_a_real_uvicorns_output`` below measures that.
It runs in the LIFESPAN, so two windows stay open and the convention below is
what covers them: a record emitted while a module is still being imported (the
wiring has not run yet), and any run that is not under uvicorn — where there is
no handler to borrow and ``lastResort`` behaves exactly as it did.

The AST test is AST and not grep, so ``logger .info(...)`` and a commented-out
line are judged correctly. Checked by attribute name rather than by resolving
the logger object: the convention it pins is the NAME — ``logger`` for warnings
and exceptions, ``operator_logger`` for anything an operator must be able to
read.
"""

from __future__ import annotations

import ast
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.activity.log_file import LOG_DIR_NAME, LOG_FILE_NAME
from app.activity.log_safety import protect_container_output, safe_record
from app.config import settings

APP = Path(__file__).resolve().parent.parent / "app"

#: ``info`` ONLY. uvicorn's config drops ``debug`` too, but that is what DEBUG
#: means — a developer-only record, correctly invisible in production (7 such
#: calls in ``app/plex/playlists_pull.py`` are fine and this must not flag
#: them). ``warning`` and above reach stderr through ``lastResort``, so they may
#: stay on ``logger``. INFO is the only level whose name promises an operator
#: will read it while the container silently drops it.
_DROPPED_LEVELS = frozenset({"info"})


def _calls(tree: ast.AST) -> list[tuple[str, str, int]]:
    """Every ``<name>.<attr>(...)`` call, as (name, attr, lineno)."""
    out: list[tuple[str, str, int]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
        ):
            out.append((node.func.value.id, node.func.attr, node.lineno))
    return out


def _sources() -> list[tuple[Path, ast.AST]]:
    return [(p, ast.parse(p.read_text())) for p in sorted(APP.rglob("*.py"))]


def test_no_operator_record_is_logged_at_a_level_the_container_drops() -> None:
    offenders = [
        f"{path.relative_to(APP.parent)}:{lineno} logger.{attr}(...)"
        for path, tree in _sources()
        for name, attr, lineno in _calls(tree)
        if name == "logger" and attr in _DROPPED_LEVELS
    ]
    assert offenders == [], (
        "these records are dropped in the shipped container; use "
        "``operator_logger`` (uvicorn.error) if an operator must read them:\n  "
        + "\n  ".join(offenders)
    )


def test_the_walk_can_actually_see_the_calls_it_is_judging() -> None:
    """The control. Without it the test above passes when ``_calls`` silently
    returns nothing — an empty offender list is indistinguishable from a broken
    walk, which is the failure mode this whole file exists to catch elsewhere.
    """
    found = [
        (path.name, lineno)
        for path, tree in _sources()
        for name, attr, lineno in _calls(tree)
        if name == "operator_logger" and attr == "info"
    ]
    assert len(found) >= 3, f"expected the operator_logger.info sites, saw {found}"

    # ...and that it would flag the banned shape if one existed
    planted = ast.parse("logger.info('x')\noperator_logger.info('y')\n")
    assert ("logger", "info", 1) in _calls(planted)


#: The loggers outside ``app.*`` that app code may name, each with its reason.
_ALLOWED_LOGGERS = {
    "app": "the family's own root, which ``main.wire_app_log_namespace`` wires",
    "uvicorn": "its server lines belong in the log file, and a handler there gets them",
    "uvicorn.error": "the operator's boot logger: it prints before that wiring has run",
}


def _logger_names(tree: ast.AST) -> list[tuple[str, int]]:
    """Every string literal passed to ``logging.getLogger``, as (name, lineno).

    beets' own ``getLogger`` (imported as ``beets_logging``) is not stdlib's and
    is not judged here.
    """
    return [
        (node.args[0].value, node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "logging.getLogger"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
    ]


def _outside_the_namespace(tree: ast.AST) -> list[tuple[str, int]]:
    return [
        (name, lineno)
        for name, lineno in _logger_names(tree)
        if not name.startswith("app.") and name not in _ALLOWED_LOGGERS
    ]


def test_every_app_logger_is_in_the_app_namespace() -> None:
    """Handlers go on the ``app`` logger, so a name outside it misses them."""
    offenders = [
        f"{path.relative_to(APP.parent)}:{lineno} {name}"
        for path, tree in _sources()
        for name, lineno in _outside_the_namespace(tree)
    ]
    assert offenders == [], (
        "name these loggers ``app.*`` (``__name__`` is), or add the name and its "
        "reason to ``_ALLOWED_LOGGERS``:\n  " + "\n  ".join(offenders)
    )

    # The controls: the walk sees the real calls, and flags a name outside.
    seen = {name for _, tree in _sources() for name, _ in _logger_names(tree)}
    assert "app.artwork" in seen, seen
    planted = ast.parse('log = logging.getLogger("musicdrop.x")\n')
    assert _outside_the_namespace(planted) == [("musicdrop.x", 1)]


#: The child that measures the namespace. In a SUBPROCESS because
#: ``dictConfig`` is destructive — non-incremental it closes every existing
#: handler, which under pytest are the capture handlers the rest of the run
#: needs. uvicorn's REAL ``LOGGING_CONFIG``, imported not transcribed, so a
#: change upstream is measured rather than mirrored.
#:
#: It runs the real LIFESPAN rather than calling the wiring by hand: the call
#: site is half the fix, and a test that reaches past it passes on an app that
#: never wires anything.
_PROBE = """
import logging, logging.config
from uvicorn.config import LOGGING_CONFIG

logging.config.dictConfig(LOGGING_CONFIG)
log = logging.getLogger("app.probe")
log.info("BEFORE-INFO")

from fastapi.testclient import TestClient

from app.main import app

with TestClient(app):
    print("LIFESPAN-RAN", flush=True)
    log.info("AFTER-INFO")
    log.warning("AFTER-WARNING")
"""


def _container_output(probe: str, tmp_path: Path) -> str:
    """What ``probe`` writes, run in a process that is not pytest's."""
    backend = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        # The child is not under the conftest BEETSDIR floor: aim every path it
        # may touch at a throwaway dir, and pin the auth clause's input so a
        # real local hash cannot change its output.
        "MUSICDROP_BEETS_DIR": str(tmp_path / "beets"),
        "MUSICDROP_STATIC_DIR": "",
        "MUSICDROP_PASSWORD_HASH": "",
        "PYTHONPATH": str(backend),
    }
    done = subprocess.run(
        [sys.executable, "-c", probe],
        # Not ``backend``: ``Settings()`` reads ``.env`` from the cwd.
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = done.stdout + done.stderr
    assert done.returncode == 0, out
    return out


def test_the_app_namespace_reaches_a_real_uvicorns_output(tmp_path: Path) -> None:
    """An ``app.*`` INFO record must arrive, level-tagged, under uvicorn's config.

    The BEFORE half is the control, and it is the whole point: without the
    wiring the INFO record is not merely unformatted, it produces no output at
    all, so an assertion on the AFTER half alone would pass on a formatter that
    was already there.

    Level, not logger name: uvicorn's own formatter is ``%(levelprefix)s
    %(message)s``, so app records read exactly like uvicorn's — which is the
    same trade ``operator_logger`` already makes.
    """
    out = _container_output(_PROBE, tmp_path)

    assert "LIFESPAN-RAN" in out, out
    assert "BEFORE-INFO" not in out, out
    assert "INFO:     AFTER-INFO" in out, out
    assert "WARNING:  AFTER-WARNING" in out, out


#: The same for beets' own lines. ``verbose: 2`` is what the operator can set, and
#: a plugin's import stage then logs at DEBUG (``beets/plugins.py``), so the level
#: is opened here as beets opens it.
_BEETS_PROBE = """
import logging.config
from uvicorn.config import LOGGING_CONFIG

logging.config.dictConfig(LOGGING_CONFIG)

from beets import logging as beets_logging
from fastapi.testclient import TestClient

from app.beets import metadata_failures
from app.main import app

def log_lines(where):
    for name in ("beets", "beets.fetchart"):
        log = beets_logging.getLogger(name)
        log.setLevel(beets_logging.DEBUG)
        log.debug("{} debug from {}.", where, name)
        log.info("{} info from {}.", where, name)
        log.warning("{} warning from {}.", where, name)
        log.error("{} error from {}.", where, name)

for start in ("first", "second"):
    with TestClient(app):
        log_lines(start + " start, idle:")
        with metadata_failures.watching(lambda source, reason: None):
            log_lines(start + " start, importing:")
"""


def test_beets_warnings_reach_the_output_once_also_while_an_import_runs(tmp_path: Path) -> None:
    """Nothing gives beets' logger a handler, so its lines got out through logging's
    ``lastResort``, which steps back for ANY handler: also the one an import listens
    with. A tag write that failed then left no trace anywhere.

    Once and not twice, at WARNING and above only, as before there was a listener.
    Started twice in one process, because a handler added again prints again.
    """
    out = _container_output(_BEETS_PROBE, tmp_path)

    ours = [line for line in out.splitlines() if " start, " in line]
    assert ours == [
        f"{start} start, {where}: {level} from {name}."
        for start in ("first", "second")
        for where in ("idle", "importing")
        for name in ("beets", "beets.fetchart")
        for level in ("warning", "error")
    ]


def test_beets_output_is_left_alone_when_something_already_takes_it() -> None:
    """A ``--log-config`` with a root handler prints beets' lines already."""
    from beets import logging as beets_logging

    from app.beets.log_output import wire_beets_log_output

    logger = beets_logging.getLogger("beets")
    before = list(logger.handlers)
    taker = logging.NullHandler()
    logging.getLogger().addHandler(taker)
    try:
        wire_beets_log_output()
        assert logger.handlers == before
    finally:
        logging.getLogger().removeHandler(taker)


#: Starts the real app under uvicorn's own config and then runs ``{body}``. The
#: controls start the same app with the protection taken out, so a probe that
#: stopped printing could not pass for one that prints nothing secret.
_SECRET_PROBE = """
import logging.config
from uvicorn.config import LOGGING_CONFIG

logging.config.dictConfig(LOGGING_CONFIG)

from beets import logging as beets_logging
from fastapi.testclient import TestClient

from app import main
from app.activity import masking

if not {protected}:
    main.protect_container_output = lambda: None

def chained(text):
    try:
        raise OSError(text)
    except OSError as cause:
        raise RuntimeError("the request failed") from cause

with TestClient(main.app):
    {body}
"""

_SECRET = "fake-container-secret"

#: One line from each way out: uvicorn's two handlers, and ``lastResort`` both as
#: the handler beets was given and as what a library with none falls back to.
_LOG_THE_SECRET = f"""
    url = "http://host/x?key={_SECRET}"
    masking.note("{_SECRET}")
    logging.getLogger("app.x").warning("LINE-app %s", url)
    try:
        chained(url)
    except RuntimeError:
        logging.getLogger("uvicorn.error").exception("LINE-uvicorn")
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "1.2.3.4:5", "GET", "/LINE-access?key={_SECRET}", "1.1", 200
    )
    beets_logging.getLogger("beets").error("LINE-beets {{}}", OSError(url))
    logging.getLogger("httpx").warning("LINE-httpx %s", url)
"""

_LINES = ("LINE-app", "LINE-uvicorn", "LINE-access", "LINE-beets", "LINE-httpx")


def _secret_probe(body: str, *, protected: bool) -> str:
    return _SECRET_PROBE.format(body=body.strip(), protected=protected)


def test_a_known_credential_reaches_no_container_stream(tmp_path: Path) -> None:
    out = _container_output(_secret_probe(_LOG_THE_SECRET, protected=True), tmp_path)

    assert _SECRET not in out, out
    for line in _LINES:
        assert out.count(line) == 1, out
    # The traceback's cause is where uvicorn's line quotes the address.
    assert "    OSError: http://host/x?key=***" in out.splitlines(), out
    printed = [line for line in out.splitlines() if line.partition("LINE-")[1]]
    assert all("key=***" in line for line in printed if "LINE-uvicorn" not in line), out


def test_without_the_protection_every_line_prints_the_credential(tmp_path: Path) -> None:
    """The control for the test above: the same probe, the protection taken out."""
    out = _container_output(_secret_probe(_LOG_THE_SECRET, protected=False), tmp_path)

    assert out.count(_SECRET) == len(_LINES), out
    assert "***" not in out


def _log_file_bytes() -> bytes:
    """What the probe's app kept. It reads the activity folder from this test's environment."""
    return (Path(settings.activity_dir) / LOG_DIR_NAME / LOG_FILE_NAME).read_bytes()


def test_a_known_credential_is_not_in_the_log_file(tmp_path: Path) -> None:
    """And giving beets' logger a second handler took none of its lines from the output."""
    out = _container_output(_secret_probe(_LOG_THE_SECRET, protected=True), tmp_path)

    kept = _log_file_bytes()
    assert _SECRET.encode() not in kept, kept
    for line in ("LINE-app", "LINE-uvicorn", "LINE-beets"):
        assert kept.count(line.encode()) == 1, kept
        assert out.count(line) == 1, out


def test_page_requests_and_httpx_stay_out_of_the_file(tmp_path: Path) -> None:
    """In a subprocess: uvicorn's own config is what keeps its access lines apart."""
    out = _container_output(_secret_probe(_LOG_THE_SECRET, protected=True), tmp_path)

    kept = _log_file_bytes()
    assert b"LINE-app" in kept, kept
    for line in ("LINE-access", "LINE-httpx"):
        assert line in out, out
        assert line.encode() not in kept, kept


_LOG_A_FORGED_LINE = r"""
    try:
        raise ValueError("x\r\nERROR:    forged\x1b[31m")
    except ValueError as exc:
        logging.getLogger("uvicorn.error").exception("LINE-uvicorn")
        beets_logging.getLogger("beets").error("LINE-beets {}", exc)
"""


@pytest.mark.parametrize("protected", [True, False], ids=["protected", "control"])
def test_a_forged_line_is_indented_in_the_container_output(tmp_path: Path, protected: bool) -> None:
    out = _container_output(_secret_probe(_LOG_A_FORGED_LINE, protected=protected), tmp_path)

    forged = [line for line in out.splitlines() if "ERROR:    forged" in line]
    if protected:
        assert forged == [r"    ERROR:    forged\x1b[31m"] * 2, out
        assert "\x1b" not in out
    else:
        assert forged == ["ERROR:    forged\x1b[31m"] * 2, out


#: A plugin that reads its own key and quotes it in the error that stops it loading.
_BROKEN_PLUGIN = """
from beets import config
from beets.plugins import BeetsPlugin

class BrokenProbe(BeetsPlugin):
    def __init__(self):
        super().__init__()
        raise OSError("no answer from http://host/?key=" + config["lyrics"]["google_API_key"].get())
"""


@pytest.mark.parametrize("protected", [True, False], ids=["protected", "control"])
def test_a_plugin_that_fails_at_boot_does_not_print_its_key(
    tmp_path: Path, protected: bool
) -> None:
    """beets logs the traceback while the app is starting, before any other line here."""
    beets_dir = tmp_path / "beets"
    (tmp_path / "plugins").mkdir()
    (tmp_path / "plugins" / "brokenprobe.py").write_text(_BROKEN_PLUGIN, encoding="utf-8")
    beets_dir.mkdir()
    (beets_dir / "config.yaml").write_text(
        f"directory: {tmp_path / 'music'}\nlibrary: library.db\n"
        f"pluginpath: {tmp_path / 'plugins'}\nplugins: [brokenprobe]\n"
        f"lyrics:\n  google_API_key: {_SECRET}\n",
        encoding="utf-8",
    )

    out = _container_output(_secret_probe("pass", protected=protected), tmp_path)

    assert out.count("** error loading plugin brokenprobe") == 1, out
    shown = "***" if protected else _SECRET
    assert f"OSError: no answer from http://host/?key={shown}" in out, out
    assert (_SECRET in out) is not protected, out


def test_the_protection_goes_once_on_each_printing_handler_and_not_on_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Root's handlers are not MusicDrop's: under pytest they are caplog's."""
    assert logging.lastResort is not None
    assert logging.lastResort.filters == []  # an earlier test's was taken off again
    names = ("uvicorn", "uvicorn.error", "uvicorn.access", "app", None)
    handlers = {name: logging.NullHandler() for name in names}
    for name, handler in handlers.items():
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", [*logger.handlers, handler])

    protect_container_output()
    protect_container_output()

    last_resort: list[object] = [*logging.lastResort.filters]
    assert last_resort == [safe_record]
    filters: dict[str | None, list[object]] = {n: [*h.filters] for n, h in handlers.items()}
    assert filters == {
        "uvicorn": [safe_record],
        "uvicorn.error": [safe_record],
        "uvicorn.access": [safe_record],
        "app": [safe_record],
        None: [],
    }


def test_the_protection_survives_a_logging_setup_without_a_last_resort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(logging, "lastResort", None)
    protect_container_output()
