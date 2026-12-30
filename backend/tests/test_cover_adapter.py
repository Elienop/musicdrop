"""Tests for the cover-art adapter (app/beets/cover.py)."""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import beets
import pytest
from beets.library import Library
from mediafile import MediaFile

from app.beets.library import _require_id

PNG = Path(__file__).parent / "fixtures" / "cover.png"


def _album_id(lib: Library) -> int:
    return _require_id(next(iter(lib.albums())).id)


def test_make_fetchart_plugin_restores_auto(edit_lib: Library) -> None:
    """Building the throwaway plugin must not leave ``fetchart.auto`` mutated."""
    import beets

    from app.beets import cover as cover_mod

    for user_value in (True, False):
        beets.config["fetchart"]["auto"].set(user_value)
        cover_mod._make_fetchart_plugin()
        assert beets.config["fetchart"]["auto"].get(bool) is user_value


def test_install_cover_sets_artpath(edit_lib: Library) -> None:
    from app.beets.cover import install_cover
    from app.beets.library import get_album_cover

    aid = _album_id(edit_lib)
    result = install_cover(edit_lib, album_id=aid, image_bytes=PNG.read_bytes())
    assert result.ok is True
    # artpath written to a cover file in the album dir, and GET /cover serves it.
    album = edit_lib.get_album(aid)
    assert album is not None
    assert album.artpath is not None
    assert os.path.isfile(os.fsdecode(album.artpath))
    served = get_album_cover(edit_lib, aid)
    assert served is not None
    assert served[1] == "image/png"
    assert served[0] == PNG.read_bytes()


def test_install_cover_rejects_non_image(edit_lib: Library) -> None:
    from app.beets.cover import UnsupportedImageError, install_cover

    aid = _album_id(edit_lib)
    with pytest.raises(UnsupportedImageError):
        install_cover(edit_lib, album_id=aid, image_bytes=b"not an image")


def test_install_cover_unknown_album(edit_lib: Library) -> None:
    from app.beets.cover import AlbumNotFoundError, install_cover

    png = PNG.read_bytes()
    with pytest.raises(AlbumNotFoundError):
        install_cover(edit_lib, album_id=999999, image_bytes=png)


def test_embed_album_gets_embedarts_own_logger(caplog: pytest.LogCaptureFixture) -> None:
    """beets' embedart hands ``embed_album`` its plugin logger, a BeetsLogger that
    formats beets' ``{}``-style messages. A stdlib logger would print
    "--- Logging error ---" in place of the message."""
    from beets import logging as beets_logging

    from app.beets import cover as cover_mod

    assert cover_mod._log is beets_logging.getLogger("beets").getChild("embedart")
    with caplog.at_level(logging.WARNING, logger=cover_mod._log.name):
        cover_mod._log.warning("could not read image file: {}", "x.png")
    assert caplog.records[-1].getMessage() == "could not read image file: x.png"


def test_install_cover_embed_gated_off_by_default(edit_lib: Library) -> None:
    """Our test config has no embedart plugin, so files stay untouched."""
    from app.beets.cover import install_cover

    aid = _album_id(edit_lib)
    result = install_cover(edit_lib, album_id=aid, image_bytes=PNG.read_bytes())
    assert result.embedded is False
    album = edit_lib.get_album(aid)
    assert album is not None
    for item in album.items():
        assert not MediaFile(os.fsdecode(item.path)).images  # no embedded art


def test_install_cover_embeds_when_embedart_enabled(
    edit_lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.beets import cover as cover_mod
    from app.beets.cover import install_cover

    # Force the embed gate on (config gate = embedart in plugins AND should_write).
    monkeypatch.setattr(cover_mod, "_embed_enabled", lambda: True)
    aid = _album_id(edit_lib)
    install_cover(edit_lib, album_id=aid, image_bytes=PNG.read_bytes())
    album = edit_lib.get_album(aid)
    assert album is not None
    for item in album.items():
        images = MediaFile(os.fsdecode(item.path)).images
        assert images
        assert bytes(images[0].data) == PNG.read_bytes()


def test_install_cover_runs_from_a_worker_thread(edit_lib: Library) -> None:
    from app.beets.cover import install_cover

    aid = _album_id(edit_lib)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(
            install_cover,
            edit_lib,
            album_id=aid,
            image_bytes=PNG.read_bytes(),
        ).result()
    assert result.ok is True
    album = edit_lib.get_album(aid)
    assert album is not None
    assert album.artpath is not None


def test_fetch_via_filesystem_source(edit_lib: Library) -> None:
    """Drop a cover.png in the album dir -> the FileSystem source finds it (no network)."""
    from app.beets.cover import fetch_cover_candidate

    aid = _album_id(edit_lib)
    album = edit_lib.get_album(aid)
    assert album is not None
    album_dir = os.path.dirname(os.fsdecode(next(iter(album.items())).path))
    Path(album_dir, "cover.png").write_bytes(PNG.read_bytes())

    fetched = fetch_cover_candidate(edit_lib, album_id=aid)
    assert fetched is not None
    assert fetched.content_type == "image/png"
    assert fetched.image_bytes == PNG.read_bytes()
    assert fetched.source  # some non-empty source label


def test_fetch_none_when_no_art(edit_lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.beets import cover as cover_mod

    # No filesystem art + force art_for_album to find nothing (no network).
    class _StubPlugin:
        def art_for_album(self, album: object, paths: object, local_only: bool = False) -> None:
            return None

    monkeypatch.setattr(cover_mod, "_make_fetchart_plugin", lambda: _StubPlugin())
    assert cover_mod.fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib)) is None


def test_fetch_unknown_album(edit_lib: Library) -> None:
    from app.beets.cover import AlbumNotFoundError, fetch_cover_candidate

    with pytest.raises(AlbumNotFoundError):
        fetch_cover_candidate(edit_lib, album_id=999999)


@pytest.fixture
def beets_tmp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temp folder of this test's own, so what a fetch leaves behind can be listed."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp))
    return tmp


def _files_under(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


def _move_album(lib: Library, folder: Path) -> int:
    """Put the album's files in ``folder`` and point its rows there. Returns its id."""
    aid = _album_id(lib)
    album = lib.get_album(aid)
    assert album is not None
    folder.mkdir(parents=True)
    for item in album.items():
        moved = folder / os.path.basename(os.fsdecode(item.path))
        shutil.move(os.fsdecode(item.path), moved)
        item.path = os.fsencode(moved)
        item.store()
    return aid


def _serve_download(monkeypatch: pytest.MonkeyPatch, lib: Library, body: bytes) -> None:
    """Make fetchart's own ``cover_art_url`` source download ``body``, with no network."""
    from beetsplug import fetchart

    class _Response:
        def __init__(self) -> None:
            self.headers = {"Content-Type": "image/png"}

        def iter_content(self, chunk_size: int) -> Iterator[bytes]:
            return iter(lambda: stream.read(chunk_size), b"")

        def close(self) -> None:
            pass

    stream = BytesIO(body)
    monkeypatch.setattr(fetchart, "_logged_get", lambda *_args, **_kwargs: _Response())
    beets.config["fetchart"]["sources"].set(["cover_art_url"])
    album = lib.get_album(_album_id(lib))
    assert album is not None
    album["cover_art_url"] = "https://covers.example/cover.png"
    album.store()


def test_fetch_keeps_the_art_of_an_album_outside_the_library(
    edit_lib: Library, tmp_path: Path
) -> None:
    from app.beets.cover import fetch_cover_candidate

    folder = tmp_path / "downloads" / "In Rainbows"
    aid = _move_album(edit_lib, folder)
    cover = folder / "cover.png"
    cover.write_bytes(PNG.read_bytes())

    fetched = fetch_cover_candidate(edit_lib, album_id=aid)

    assert fetched is not None
    assert fetched.source == "filesystem"
    assert cover.read_bytes() == PNG.read_bytes()


def test_fetch_keeps_an_oversize_local_image(edit_lib: Library, tmp_path: Path) -> None:
    """Over the cap reads as "no cover found"; the user's file stays."""
    from app.beets import cover as cover_mod

    folder = tmp_path / "downloads" / "In Rainbows"
    aid = _move_album(edit_lib, folder)
    cover = folder / "cover.png"
    size = cover_mod.MAX_COVER_BYTES + 1
    cover.write_bytes(PNG.read_bytes().ljust(size, b"\x00"))
    beets.config["fetchart"]["sources"].set(["filesystem"])

    assert cover_mod.fetch_cover_candidate(edit_lib, album_id=aid) is None
    assert cover.stat().st_size == size


def test_fetch_keeps_the_fallback_image(edit_lib: Library, tmp_path: Path) -> None:
    """``fetchart.fallback`` is one file shared by every album without art."""
    from app.beets.cover import fetch_cover_candidate

    fallback = tmp_path / "no-cover.png"
    fallback.write_bytes(PNG.read_bytes())
    beets.config["fetchart"]["fallback"].set(str(fallback))

    fetched = fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib))

    assert fetched is not None
    assert fetched.image_bytes == PNG.read_bytes()
    assert fallback.read_bytes() == PNG.read_bytes()


def test_fetch_keeps_the_cover_when_directory_is_a_symlink(
    edit_lib: Library, tmp_path: Path
) -> None:
    """``directory:`` names a symlink and the rows hold the real path."""
    from app.beets.cover import fetch_cover_candidate
    from tests.conftest import build_library

    link = tmp_path / "linked-music"
    link.symlink_to(tmp_path / "music", target_is_directory=True)
    cover = tmp_path / "music" / "Radiohead" / "In Rainbows" / "cover.png"
    cover.write_bytes(PNG.read_bytes())
    lib = build_library(str(tmp_path / "linked.db"), str(link))
    album = edit_lib.get_album(_album_id(edit_lib))
    assert album is not None
    items = list(album.items())
    for item in items:
        item.path = os.fsencode(cover.parent / os.path.basename(os.fsdecode(item.path)))
        item.id = None
    added = lib.add_album(items)
    assert added.filepath == cover.parent  # the real spelling, not the link's

    fetched = fetch_cover_candidate(lib, album_id=_require_id(added.id))

    assert fetched is not None
    assert cover.read_bytes() == PNG.read_bytes()


def test_fetch_keeps_the_cover_of_an_album_under_tmp_beets(
    edit_lib: Library, beets_tmp: Path
) -> None:
    """``/tmp/beets`` is a likely trial library; only the module folders in it are beets'."""
    from app.beets.cover import fetch_cover_candidate

    folder = beets_tmp / "beets" / "Radiohead" / "In Rainbows"
    aid = _move_album(edit_lib, folder)
    cover = folder / "cover.png"
    cover.write_bytes(PNG.read_bytes())

    assert fetch_cover_candidate(edit_lib, album_id=aid) is not None
    assert cover.read_bytes() == PNG.read_bytes()


def _image(encoding: str, color: str = "red") -> bytes:
    """A decodable image. The ``cover.png`` fixture is not one: a converter fails on it."""
    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (64, 64), color).save(out, encoding)
    return out.getvalue()


def _contents(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.parametrize("outside_library", [False, True])
@pytest.mark.parametrize(
    ("cover_format", "own_images"),
    [
        # beets would write cover.jpg and remove cover.png.
        ("JPEG", {"cover.png": _image("PNG")}),
        # beets compares with "JPEG", so any other spelling re-encodes on every fetch.
        ("jpeg", {"cover.jpg": _image("JPEG")}),
        # beets would convert cover.jpg onto the different cover.png beside it.
        ("PNG", {"cover.jpg": _image("JPEG"), "cover.png": _image("PNG", "blue")}),
    ],
)
def test_fetch_with_a_cover_format_leaves_the_album_folder_alone(
    edit_lib: Library,
    tmp_path: Path,
    cover_format: str,
    own_images: dict[str, bytes],
    outside_library: bool,
) -> None:
    from app.beets.cover import fetch_cover_candidate

    if outside_library:
        folder = tmp_path / "downloads" / "In Rainbows"
        aid = _move_album(edit_lib, folder)
    else:
        folder = tmp_path / "music" / "Radiohead" / "In Rainbows"
        aid = _album_id(edit_lib)
    for name, data in own_images.items():
        (folder / name).write_bytes(data)
    before = _contents(folder)
    beets.config["fetchart"]["cover_format"].set(cover_format)

    fetched = fetch_cover_candidate(edit_lib, album_id=aid)

    assert fetched is not None
    assert fetched.source == "filesystem"
    assert fetched.image_bytes == next(iter(own_images.values()))
    assert _contents(folder) == before
    # Import-time auto-fetch still reads the user's own setting.
    assert beets.config["fetchart"]["cover_format"].get() == cover_format


def test_fetch_with_a_cover_format_keeps_the_fallback_image(
    edit_lib: Library, tmp_path: Path
) -> None:
    from app.beets.cover import fetch_cover_candidate

    shared = tmp_path / "shared"
    shared.mkdir()
    fallback = shared / "no-cover.png"
    fallback.write_bytes(_image("PNG"))
    beets.config["fetchart"]["fallback"].set(str(fallback))
    beets.config["fetchart"]["cover_format"].set("JPEG")

    fetched = fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib))

    assert fetched is not None
    assert fetched.image_bytes == _image("PNG")
    assert _contents(shared) == {"no-cover.png": _image("PNG")}


def test_fetch_with_a_cover_format_keeps_a_downloads_own_format(
    edit_lib: Library, beets_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The accepted cost of leaving the user's files alone."""
    from app.beets.cover import fetch_cover_candidate

    _serve_download(monkeypatch, edit_lib, _image("PNG"))
    beets.config["fetchart"]["cover_format"].set("JPEG")

    fetched = fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib))

    assert fetched is not None
    assert (fetched.source, fetched.content_type) == ("cover_art_url", "image/png")
    assert _files_under(beets_tmp) == []


def test_fetch_removes_its_download(
    edit_lib: Library, beets_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.beets.cover import fetch_cover_candidate

    _serve_download(monkeypatch, edit_lib, PNG.read_bytes())

    fetched = fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib))

    assert fetched is not None
    assert fetched.source == "cover_art_url"
    assert fetched.image_bytes == PNG.read_bytes()
    assert _files_under(beets_tmp) == []


def test_fetch_removes_the_resized_copy_of_local_art(
    edit_lib: Library, tmp_path: Path, beets_tmp: Path
) -> None:
    """``fetchart.maxwidth`` makes a temporary copy, still labelled "filesystem"."""
    from PIL import Image

    from app.beets.cover import fetch_cover_candidate

    cover = tmp_path / "music" / "Radiohead" / "In Rainbows" / "cover.png"
    Image.new("RGB", (64, 64), "red").save(cover)
    original = cover.read_bytes()
    beets.config["fetchart"]["maxwidth"].set(16)

    fetched = fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib))

    assert fetched is not None
    assert fetched.source == "filesystem"
    assert Image.open(BytesIO(fetched.image_bytes)).width == 16
    assert cover.read_bytes() == original
    assert _files_under(beets_tmp) == []


def test_fetch_none_when_candidate_oversize(
    edit_lib: Library, beets_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An oversize remote download is treated as 'no usable art' (DoS cap), not read."""
    from app.beets import cover as cover_mod

    body = PNG.read_bytes().ljust(cover_mod.MAX_COVER_BYTES + 1, b"\x00")
    _serve_download(monkeypatch, edit_lib, body)
    monkeypatch.setattr(Path, "read_bytes", lambda _self: pytest.fail("read an oversize image"))

    assert cover_mod.fetch_cover_candidate(edit_lib, album_id=_album_id(edit_lib)) is None
    # The oversize download was still cleaned up.
    assert _files_under(beets_tmp) == []
