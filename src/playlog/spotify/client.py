"""A thin client for the Spotify Web API: one method, with the failure handling built in.

Every request has a timeout. The 2022 version called ``requests.get`` without one, which waits
forever if the server never answers, and then carried on after any error status as if the
response were data. Here each kind of failure has one explicit answer:

===================  ==========================================================================
401                  the access token was rejected: renew it once and try again
429 (rate limit)     wait for as long as ``Retry-After`` says, then try again
429 (quota)          the account's quota is used up: stop, waiting a few seconds cannot help
5xx, timeout,        try again with an exponentially growing pause
network error
anything else        a bug in the request: raise immediately, retrying would not change it
===================  ==========================================================================

An exception from the HTTP library is never logged or re-raised with its own text. Some of them
quote the request headers, and the request headers contain the access token.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

import httpx

from playlog.errors import QuotaExceededError, RateLimitedError, SpotifyApiError

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.spotify.com/v1"


class TokenProvider(Protocol):
    """All the client needs to know about authentication."""

    def access_token(self) -> str: ...

    def refresh(self) -> object: ...


def _error_body(response: httpx.Response) -> dict[str, Any]:
    try:
        body = response.json()
    except ValueError:
        return {}
    error = body.get("error") if isinstance(body, dict) else None
    return error if isinstance(error, dict) else {}


def _retry_after_seconds(response: httpx.Response) -> float:
    """Spotify sends whole seconds. Fall back to one second if the header is missing or odd."""
    try:
        return max(0.0, float(response.headers.get("Retry-After", "1")))
    except ValueError:
        return 1.0


class SpotifyClient:
    def __init__(
        self,
        auth: TokenProvider,
        *,
        http: httpx.Client | None = None,
        max_attempts: int = 4,
        max_wait_seconds: float = 60.0,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._auth = auth
        self._http = http or httpx.Client(timeout=httpx.Timeout(15.0, connect=5.0))
        self._max_attempts = max_attempts
        self._max_wait_seconds = max_wait_seconds
        self._sleep = sleep

    def get(self, path: str, params: Mapping[str, str | int] | None = None) -> dict[str, Any]:
        """GET ``path`` and return the decoded JSON body, or raise a ``SpotifyApiError``."""
        url = f"{API_BASE_URL}{path}"
        token_was_renewed = False
        attempt = 0
        while True:
            attempt += 1
            headers = {"Authorization": f"Bearer {self._auth.access_token()}"}
            try:
                response = self._http.get(url, params=params, headers=headers)
            except (httpx.TimeoutException, httpx.NetworkError) as error:
                kind = type(error).__name__
                if attempt >= self._max_attempts:
                    raise SpotifyApiError(0, f"network error ({kind})") from None
                self._pause(self._backoff(attempt), f"network error ({kind})")
                continue
            except httpx.HTTPError as error:
                # Anything else is a malformed request or response, not bad luck. `from None`
                # on purpose: the original message may contain the Authorization header.
                raise SpotifyApiError(0, f"request failed ({type(error).__name__})") from None

            status = response.status_code
            if status == httpx.codes.OK:
                try:
                    body = response.json()
                except ValueError:
                    body = None
                if not isinstance(body, dict):
                    raise SpotifyApiError(status, "the answer is not a JSON object")
                return body

            problem = _error_body(response)
            message = str(problem.get("message", response.reason_phrase))

            if status == httpx.codes.UNAUTHORIZED and not token_was_renewed:
                # The token can be revoked before its expiry time. Renew it once: if the new
                # one is rejected as well, the problem is not the token's age.
                self._auth.refresh()
                token_was_renewed = True
                attempt -= 1
                continue

            if status == httpx.codes.TOO_MANY_REQUESTS:
                retry_after = _retry_after_seconds(response)
                if problem.get("reason") == "QUOTA_EXCEEDED":
                    raise QuotaExceededError(retry_after)
                if attempt >= self._max_attempts or retry_after > self._max_wait_seconds:
                    raise RateLimitedError(status, f"rate limited, retry after {retry_after:.0f} s")
                self._pause(retry_after, "rate limited")
                continue

            if status >= httpx.codes.INTERNAL_SERVER_ERROR and attempt < self._max_attempts:
                self._pause(self._backoff(attempt), f"server error {status}")
                continue

            raise SpotifyApiError(status, message)

    def _backoff(self, attempt: int) -> float:
        """1 s, 2 s, 4 s ... No jitter: there is one client, not a herd to spread out."""
        return float(min(self._max_wait_seconds, 2 ** (attempt - 1)))

    def _pause(self, seconds: float, reason: str) -> None:
        logger.warning("%s: waiting %.1f s before the next attempt", reason, seconds)
        self._sleep(seconds)
