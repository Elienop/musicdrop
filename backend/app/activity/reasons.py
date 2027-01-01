"""What the history says about a failed request to another service."""

from __future__ import annotations


def failure_reason(exc: BaseException) -> str:
    """``HTTP <status>`` when the service answered, otherwise the error's class name.

    Never the error's own text: httpx, requests and plexapi all quote the address
    they called in it, with any password or token that address carries.

    For network failures only. ``requests.RequestException`` is an ``OSError``, so
    a caller that also handles file errors has to test for the network one first.
    """
    # httpx raises the error with its response, requests may leave it None. Not a
    # truth test: a ``requests`` response of 400 and up is falsy.
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return type(exc).__name__ if status is None else f"HTTP {status}"
