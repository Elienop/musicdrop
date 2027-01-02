"""What the history says about a failed request, without the client's own text.

Every secret here is an obvious fake.
"""

from __future__ import annotations

import httpx
import pytest
import requests

from app.activity.reasons import failure_reason, wrapped_reason

_URL = "http://someuser:fakepass@host/x?key=fake-token"


def _httpx_status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", _URL)
    return httpx.HTTPStatusError(
        f"error for url '{_URL}'", request=request, response=httpx.Response(code, request=request)
    )


def _requests_status(code: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = code
    return requests.HTTPError(f"error for url: {_URL}", response=response)


@pytest.mark.parametrize(
    ("exc", "reason"),
    [
        (_httpx_status(503), "HTTP 503"),
        # A ``requests`` response of 400 and up is falsy.
        (_requests_status(401), "HTTP 401"),
        (requests.HTTPError(_URL), "HTTPError"),
        (requests.ConnectionError(f"Max retries exceeded with url: {_URL}"), "ConnectionError"),
        (httpx.ConnectTimeout(_URL), "ConnectTimeout"),
        (httpx.InvalidURL(_URL), "InvalidURL"),
        (KeyError("meta"), "KeyError"),
    ],
    ids=lambda value: value if isinstance(value, str) else "",
)
def test_a_reason_is_the_status_or_else_the_class(exc: Exception, reason: str) -> None:
    assert failure_reason(exc) == reason


@pytest.mark.parametrize(
    ("text", "cause", "reason"),
    [
        ("fanart.tv error: {}", _httpx_status(401), "fanart.tv error: HTTP 401"),
        (
            "fanart.tv request failed: {}",
            httpx.ReadTimeout(""),
            "fanart.tv request failed: ReadTimeout",
        ),
        # Not quoted at the end: nothing of it can be told apart from our own words.
        ("{} while asking fanart.tv", httpx.ConnectTimeout(_URL), "ConnectTimeout"),
    ],
    ids=["status", "empty-text", "quoted-elsewhere"],
)
def test_a_wrapped_failure_keeps_our_words_and_drops_the_clients(
    text: str, cause: Exception, reason: str
) -> None:
    wrapped = RuntimeError(text.format(cause))

    assert wrapped_reason(wrapped, cause) == reason
    assert "fakepass" not in wrapped_reason(wrapped, cause)
