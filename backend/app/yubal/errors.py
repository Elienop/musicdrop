"""Errors raised by the yubal service. Each one's message is the ONE line shown."""

from __future__ import annotations


class YubalError(Exception):
    """yubal failed or refused; ``str(exc)`` is a short line the owner can act on."""


class YubalNotConfigured(YubalError):
    """yubal's base URL has not been set."""
