import pytest

from app.plex import service
from app.plex.config import PlexConfig
from app.plex.errors import PlexConnectionError, PlexNotConfigured
from tests.plex_fakes import FakeSection, FakeServer


class _FakeUser:
    def __init__(self, uid: int, title: str, home: bool, filter_music: str | None = None) -> None:
        self.id = uid
        self.title = title
        self.username = title
        self.email = f"{title}@example.com"
        self.home = home
        # plexapi reads the attrib with .get(), so a share plex.tv sent without
        # one is None, not "" (myplex.py:1236).
        self.filterMusic = filter_music


class _FakeAccount:
    title = "Sam Example"
    username: str | None = "samx"
    email = "sam@example.com"
    home = False

    def __init__(self, users: list[_FakeUser]) -> None:
        self._users = users

    def users(self) -> list[_FakeUser]:
        return self._users


class _FakeServer:
    friendlyName = "Living Room"

    def __init__(self, users: list[_FakeUser]) -> None:
        self._users = users

    def myPlexAccount(self) -> _FakeAccount:
        return _FakeAccount(self._users)


CONFIG = PlexConfig(base_url="http://plex:32400", token="tok")


def _patch_connect(monkeypatch: pytest.MonkeyPatch, server: object) -> None:
    monkeypatch.setattr(service.client, "connect", lambda base_url, token: server)


def test_test_connection_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_connect(monkeypatch, _FakeServer([]))
    result = service.test_connection(CONFIG)
    assert result.ok is True
    assert result.server_name == "Living Room"


def test_test_connection_not_configured() -> None:
    result = service.test_connection(PlexConfig())
    assert result.ok is False
    assert result.error


def test_test_connection_reports_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from plexapi.exceptions import Unauthorized

    def boom(base_url: str, token: str) -> object:
        raise Unauthorized("bad token")

    monkeypatch.setattr(service.client, "connect", boom)
    result = service.test_connection(CONFIG)
    assert result.ok is False
    assert result.error


def test_discover_users(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeServer([_FakeUser(1, "alice", True), _FakeUser(2, "bob", False)])
    _patch_connect(monkeypatch, server)
    users = service.discover_users(CONFIG)
    assert [u.name for u in users] == ["Sam Example", "alice", "bob"]
    assert [u.owner for u in users] == [True, False, False]
    assert users[1].id == "1"
    assert users[1].home is True


def test_the_owner_is_listed_first_by_title_under_the_admin_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The owner's ruling: "use what Plex provides naturally", so the owner is
    # named by the same rule as every shared account (the title first, here a
    # full name beside the username). The id is the key the owner's copy has in
    # a playlist's `plex` map, so the picker and the sync state line up.
    _patch_connect(monkeypatch, _FakeServer([_FakeUser(1, "alice", True)]))
    owner = service.discover_users(CONFIG)[0]
    assert (owner.id, owner.name, owner.owner) == ("admin", "Sam Example", True)
    assert (owner.labels, owner.excluded_labels) == ([], [])


def test_the_owner_falls_back_to_the_username_without_a_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(_FakeAccount, "title", "")
    _patch_connect(monkeypatch, _FakeServer([]))
    assert service.discover_users(CONFIG)[0].name == "samx"


@pytest.mark.parametrize(
    ("filter_music", "labels", "excluded"),
    [
        # Measured on the live install, 2026-12-08: a share allowing one label,
        # and an unfiltered share.
        ("label=George", ["George"], []),
        ("", [], []),
        (None, [], []),
        # What the plexapi writer produces (myplex.py:756-763): values joined
        # by an encoded comma, segments by `|`, content ratings not surfaced.
        ("label=Rock%2CJazz|label!=Kids|contentRating=PG", ["Rock", "Jazz"], ["Kids"]),
        ("contentRating!=R|label!=A%2cB", [], ["A", "B"]),
        ("label=Hip%20Hop", ["Hip Hop"], []),
        ("label=", [], []),
    ],
)
def test_a_shared_accounts_music_labels_are_read_from_its_share_filter(
    monkeypatch: pytest.MonkeyPatch,
    filter_music: str | None,
    labels: list[str],
    excluded: list[str],
) -> None:
    _patch_connect(monkeypatch, _FakeServer([_FakeUser(1, "alice", False, filter_music)]))
    user = service.discover_users(CONFIG)[1]
    assert (user.labels, user.excluded_labels) == (labels, excluded)


def test_discover_users_not_configured() -> None:
    config = PlexConfig()
    with pytest.raises(PlexNotConfigured):
        service.discover_users(config)


def test_discover_users_connection_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from requests.exceptions import ConnectionError as ReqConnectionError

    def boom(base_url: str, token: str) -> object:
        raise ReqConnectionError("no route")

    monkeypatch.setattr(service.client, "connect", boom)
    with pytest.raises(PlexConnectionError):
        service.discover_users(CONFIG)


def test_list_music_sections_returns_artist_titles(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Section:
        def __init__(self, type_: str, title: str) -> None:
            self.TYPE = type_
            self.title = title
            self.locations = [f"/data/{title.lower()}"]

    class _Server:
        library = type(
            "L",
            (),
            {
                "sections": lambda _self: [
                    _Section("artist", "Music"),
                    _Section("movie", "Films"),
                    _Section("artist", "MusicDrop"),
                ]
            },
        )()

    monkeypatch.setattr(service.client, "connect", lambda url, token: _Server())
    sections = service.list_music_sections(PlexConfig(base_url="http://p", token="t"))
    assert [s.title for s in sections] == ["Music", "MusicDrop"]


def test_list_music_sections_reports_the_folders_plex_holds_for_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The folders are the whole point: a section's `locations` is the ONLY place
    # the true Plex-side library path can be read from, and dropping it is what
    # left the user typing `/music` for a library that lives at `/musicdrop`.
    # A Plex library may hold several folders, so the wire carries a list.
    server = FakeServer(
        [],
        sections=[
            FakeSection([], title="Music", locations=["/data/music"]),
            FakeSection([], title="MusicDrop", locations=["/musicdrop", "/mnt/spill"]),
        ],
    )
    monkeypatch.setattr(service.client, "connect", lambda url, token: server)
    sections = service.list_music_sections(PlexConfig(base_url="http://p", token="t"))
    assert [(s.title, s.locations) for s in sections] == [
        ("Music", ["/data/music"]),
        ("MusicDrop", ["/musicdrop", "/mnt/spill"]),
    ]


def test_list_music_sections_survives_a_section_that_reports_no_folders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every real library has at least one folder, but the attribute is read off
    # whatever the server sent; a section listed without one must degrade to "no
    # folders known" rather than break the whole dropdown.
    class _Bare:
        TYPE = "artist"
        title = "Music"

    class _Server:
        library = type("L", (), {"sections": lambda _self: [_Bare()]})()

    monkeypatch.setattr(service.client, "connect", lambda url, token: _Server())
    sections = service.list_music_sections(PlexConfig(base_url="http://p", token="t"))
    assert [(s.title, s.locations) for s in sections] == [("Music", [])]


def test_list_music_sections_requires_config() -> None:
    config = PlexConfig()
    with pytest.raises(PlexNotConfigured):
        service.list_music_sections(config)
