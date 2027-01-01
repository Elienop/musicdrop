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


def wrapped_reason(exc: BaseException, cause: BaseException) -> str:
    """``exc``'s own words, with the text of the failed request it wraps swapped for its reason.

    A source raises "fanart.tv error: <the client's text>" from the client's error.
    The words in front are ours and say which service it was.
    """
    text, quoted = str(exc), str(cause)
    if quoted and not text.endswith(quoted):
        return failure_reason(cause)
    return text.removesuffix(quoted) + failure_reason(cause)
