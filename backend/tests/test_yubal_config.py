import stat
from pathlib import Path

from app.yubal.config import YubalConfig, YubalConfigStore


def test_env_default_when_file_absent(tmp_path: Path) -> None:
    env = YubalConfig(base_url="http://seed:3010")
    store = YubalConfigStore(tmp_path / "yubal.json", env_defaults=env)
    assert store.get().base_url == "http://seed:3010"
    assert store.is_configured() is True


def test_unconfigured_by_default(tmp_path: Path) -> None:
    store = YubalConfigStore(tmp_path / "yubal.json", env_defaults=YubalConfig())
    assert store.is_configured() is False


def test_update_persists_and_wins_over_env(tmp_path: Path) -> None:
    path = tmp_path / "yubal.json"
    env = YubalConfig(base_url="http://seed:3010")
    YubalConfigStore(path, env_defaults=env).update(base_url="http://saved:3010")
    # A fresh store loads the saved file, not the env seed.
    assert YubalConfigStore(path, env_defaults=env).get().base_url == "http://saved:3010"


def test_saving_an_empty_url_unconfigures_it(tmp_path: Path) -> None:
    path = tmp_path / "yubal.json"
    env = YubalConfig(base_url="http://seed:3010")
    store = YubalConfigStore(path, env_defaults=env)
    store.update(base_url="")
    assert store.is_configured() is False
    # The saved empty value wins over the env seed on the next boot too.
    assert YubalConfigStore(path, env_defaults=env).is_configured() is False


def test_unreadable_file_falls_back_to_env(tmp_path: Path) -> None:
    path = tmp_path / "yubal.json"
    path.write_text("{not json", encoding="utf-8")
    env = YubalConfig(base_url="http://seed:3010")
    assert YubalConfigStore(path, env_defaults=env).get().base_url == "http://seed:3010"


def test_the_saved_file_is_owner_only(tmp_path: Path) -> None:
    # A base URL can carry a password (a basic-auth proxy in front of yubal).
    path = tmp_path / "yubal.json"
    store = YubalConfigStore(path, env_defaults=YubalConfig())
    store.update(base_url="http://user:secret@yubal:3010")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
