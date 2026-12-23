from __future__ import annotations

from collections.abc import Iterator, Sequence

import httpx
import pytest

from playlog.errors import QuotaExceededError, RateLimitedError, SpotifyApiError
from playlog.spotify.client import API_BASE_URL, SpotifyClient


class FakeAuth:
    """Hands out 'token-1', then 'token-2' after a refresh, and counts the refreshes."""

    def __init__(self) -> None:
        self.refreshes = 0

    def access_token(self) -> str:
        return f"token-{self.refreshes + 1}"

    def refresh(self) -> object:
        self.refreshes += 1
        return None


Answer = httpx.Response | Exception


class Harness:
    def __init__(self, answers: Sequence[Answer], **options: object) -> None:
        self.auth = FakeAuth()
        self.requests: list[httpx.Request] = []
        self.pauses: list[float] = []
        queue: Iterator[Answer] = iter(answers)

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            answer = next(queue)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.client = SpotifyClient(
            self.auth,
            http=httpx.Client(transport=httpx.MockTransport(handler)),
            sleep=self.pauses.append,
            **options,  # type: ignore[arg-type]
        )


def ok(body: dict[str, object] | None = None) -> httpx.Response:
    return httpx.Response(200, json=body or {"items": []})


def error(status: int, message: str = "nope", **extra: object) -> httpx.Response:
    return httpx.Response(status, json={"error": {"status": status, "message": message, **extra}})


def rate_limited(retry_after: str | None = "2", **extra: object) -> httpx.Response:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return httpx.Response(
        429,
        headers=headers,
        json={"error": {"status": 429, "message": "Too many requests", **extra}},
    )


def test_a_successful_request_returns_the_decoded_body() -> None:
    harness = Harness([ok({"items": [1, 2]})])

    body = harness.client.get("/me/player/recently-played", {"limit": 50, "after": 1700000000000})

    assert body == {"items": [1, 2]}
    request = harness.requests[0]
    assert (
        str(request.url) == f"{API_BASE_URL}/me/player/recently-played?limit=50&after=1700000000000"
    )
    assert request.headers["Authorization"] == "Bearer token-1"
    assert harness.pauses == []


def test_a_rejected_token_is_renewed_once_and_the_request_repeated() -> None:
    harness = Harness([error(401, "The access token expired"), ok({"ok": True})])

    assert harness.client.get("/me") == {"ok": True}
    assert harness.auth.refreshes == 1
    assert [r.headers["Authorization"] for r in harness.requests] == [
        "Bearer token-1",
        "Bearer token-2",
    ]


def test_a_second_rejection_is_not_answered_with_another_renewal() -> None:
    harness = Harness([error(401), error(401, "Invalid access token")])

    with pytest.raises(SpotifyApiError, match="401: Invalid access token"):
        harness.client.get("/me")
    assert harness.auth.refreshes == 1
    assert len(harness.requests) == 2


def test_a_rate_limit_waits_exactly_as_long_as_spotify_asks() -> None:
    harness = Harness([rate_limited("7"), ok()])

    harness.client.get("/me")

    assert harness.pauses == [7.0]


def test_a_missing_or_odd_retry_after_falls_back_to_one_second() -> None:
    harness = Harness([rate_limited(None), rate_limited("soon"), ok()])

    harness.client.get("/me")

    assert harness.pauses == [1.0, 1.0]


def test_an_exhausted_quota_stops_at_once_instead_of_hammering_the_api() -> None:
    harness = Harness([rate_limited("86400", reason="QUOTA_EXCEEDED")])

    with pytest.raises(QuotaExceededError) as raised:
        harness.client.get("/tracks")

    assert raised.value.retry_after_seconds == 86400
    assert harness.pauses == []
    assert len(harness.requests) == 1


def test_a_rate_limit_longer_than_we_are_willing_to_wait_is_an_error() -> None:
    harness = Harness([rate_limited("3600")], max_wait_seconds=60.0)

    with pytest.raises(RateLimitedError, match="retry after 3600"):
        harness.client.get("/me")
    assert harness.pauses == []


def test_a_persistent_rate_limit_gives_up_after_the_last_attempt() -> None:
    harness = Harness([rate_limited("1")] * 4, max_attempts=4)

    with pytest.raises(RateLimitedError):
        harness.client.get("/me")
    assert harness.pauses == [1.0, 1.0, 1.0]
    assert len(harness.requests) == 4


def test_server_errors_are_retried_with_a_growing_pause() -> None:
    harness = Harness([error(500), error(503), error(502), ok()])

    harness.client.get("/me")

    assert harness.pauses == [1.0, 2.0, 4.0]


def test_a_server_that_stays_broken_is_reported() -> None:
    harness = Harness([error(503, "Service unavailable")] * 3, max_attempts=3)

    with pytest.raises(SpotifyApiError, match="503: Service unavailable"):
        harness.client.get("/me")
    assert harness.pauses == [1.0, 2.0]


def test_the_pause_never_exceeds_the_maximum_wait() -> None:
    harness = Harness([error(500)] * 5 + [ok()], max_attempts=6, max_wait_seconds=3.0)

    harness.client.get("/me")

    assert harness.pauses == [1.0, 2.0, 3.0, 3.0, 3.0]


def test_network_errors_are_retried_too() -> None:
    harness = Harness([httpx.ConnectError("dns"), httpx.ReadTimeout("slow"), ok({"ok": True})])

    assert harness.client.get("/me") == {"ok": True}
    assert harness.pauses == [1.0, 2.0]


def test_a_network_that_stays_down_is_reported() -> None:
    harness = Harness([httpx.ConnectError("dns")] * 2, max_attempts=2)

    with pytest.raises(SpotifyApiError, match="network error"):
        harness.client.get("/me")


@pytest.mark.parametrize("status", [400, 403, 404])
def test_a_mistake_in_the_request_is_never_retried(status: int) -> None:
    harness = Harness([error(status, "bad request")])

    with pytest.raises(SpotifyApiError, match=f"{status}: bad request") as raised:
        harness.client.get("/me")

    assert raised.value.status_code == status
    assert len(harness.requests) == 1
    assert harness.pauses == []


def test_an_error_without_a_json_body_still_has_a_message() -> None:
    harness = Harness([httpx.Response(403, text="<html>Forbidden</html>")])

    with pytest.raises(SpotifyApiError, match="403: Forbidden"):
        harness.client.get("/me")


def test_the_default_http_client_has_a_timeout() -> None:
    client = SpotifyClient(FakeAuth())

    timeout = client._http.timeout
    assert all(value is not None for value in (timeout.connect, timeout.read, timeout.write))
    assert client._http.follow_redirects is False


def test_a_request_the_http_library_refuses_is_not_retried_and_its_text_never_surfaces(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Such an error quotes the offending header, and the header holds the access token."""
    leaky = httpx.LocalProtocolError("Illegal header value b'Bearer BQ-the-whole-token\\n'")
    harness = Harness([leaky])

    with pytest.raises(SpotifyApiError, match="request failed") as raised:
        harness.client.get("/me")

    assert len(harness.requests) == 1
    assert "BQ-the-whole-token" not in str(raised.value)
    assert raised.value.__cause__ is None  # nothing a traceback could print
    assert "BQ-the-whole-token" not in caplog.text


def test_network_errors_are_logged_by_kind_not_by_message(caplog: pytest.LogCaptureFixture) -> None:
    harness = Harness([httpx.ConnectError("could not reach secret-host.internal"), ok()])

    harness.client.get("/me")

    assert "ConnectError" in caplog.text
    assert "secret-host" not in caplog.text


@pytest.mark.parametrize("body", ["[]", "null", '"text"', "", "<html>maintenance</html>"])
def test_a_success_status_with_a_body_that_is_not_an_object_is_an_error(body: str) -> None:
    harness = Harness([httpx.Response(200, text=body)])

    with pytest.raises(SpotifyApiError, match="not a JSON object"):
        harness.client.get("/me")
