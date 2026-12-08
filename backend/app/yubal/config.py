"""Persisted yubal configuration: its base URL, and nothing else.

Mirrors ``app/slskd/config.py``: the env var seeds the INITIAL value; once saved
via the UI the JSON file wins. Written owner-only like slskd's: yubal has no auth
of its own, but a base URL can carry a password (``http://user:pass@host``, for a
basic-auth proxy in front of yubal).
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from app.playlists.atomic import write_atomic_text

_FILE_MODE = 0o600


class YubalConfig(BaseModel):
    # ``base_url`` is deliberately unrestricted, gated the same way slskd's is
    # (read the comment on ``SlskdConfig.base_url``): its runtime writer is
    # ``PUT /api/yubal/settings``, under ``/api/`` and not in ``EXEMPT_PATHS``, so
    # the session gate (app/auth/gate.py) requires a cookie, and
    # ``MUSICDROP_YUBAL_URL`` is the operator's own deployment input. Do NOT
    # restrict it with ``assert_public_url``: every self-hosted yubal is a
    # private address (the owner's is ``http://192.168.8.123:3010``).
    #
    # What reaches the browser from yubal's answers is only typed fields: the
    # test reports ok or one line (a status code at most), a send returns the
    # ``id`` field, and the list returns fields parsed into typed models. The
    # caller still chooses the request PATH, like slskd's: httpx appends the
    # route after a ``?`` in the base URL, so ``http://h/x?`` requests
    # ``/x?/api/jobs`` (a ``#`` does not do it here; httpx keeps the route in the
    # path). The same gap as slskd's: BACKLOG.md files the fix as a raw-string
    # check, because ``urlsplit`` misses a bare trailing ``?``.
    base_url: str = ""


class YubalConfigStore:
    def __init__(self, path: Path | str, *, env_defaults: YubalConfig) -> None:
        self._path = Path(path)
        self._config = self._load(env_defaults)

    def _load(self, env_defaults: YubalConfig) -> YubalConfig:
        try:
            raw = self._path.read_text(encoding="utf-8")
        except OSError:
            return env_defaults
        try:
            return YubalConfig.model_validate_json(raw)
        except ValueError:
            return env_defaults

    def get(self) -> YubalConfig:
        return self._config

    def is_configured(self) -> bool:
        return bool(self._config.base_url)

    def update(self, *, base_url: str) -> YubalConfig:
        self._config = YubalConfig(base_url=base_url)
        write_atomic_text(self._path, self._config.model_dump_json(indent=2), mode=_FILE_MODE)
        return self._config
