"""Errors raised by the Soulseek service. Each one's message is the ONE line shown."""

from __future__ import annotations


class SlskdError(Exception):
    """slskd failed or refused; ``str(exc)`` is a short line the owner can act on."""


class SlskdNotConfigured(SlskdError):
    """slskd's base URL or API key has not been set."""
