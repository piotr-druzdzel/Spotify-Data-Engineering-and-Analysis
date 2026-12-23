"""Errors that mean "something you can fix", as opposed to a bug.

The command line catches ``PlaylogError`` and prints its message without a traceback. Anything
else is unexpected and is allowed to crash loudly, with the full traceback.
"""

from __future__ import annotations


class PlaylogError(Exception):
    """Base class of every error this project raises on purpose."""


class NoDataError(PlaylogError):
    """There is nothing to work on yet."""


class AuthError(PlaylogError):
    """Logging in or refreshing the token failed."""


class NotLoggedInError(AuthError):
    """There is no stored token."""


class LoginExpiredError(AuthError):
    """The stored refresh token no longer works. Only a new interactive login helps."""


class AuthUnavailableError(AuthError):
    """Spotify's login service could not be reached or is overloaded. Trying again later helps."""


class SpotifyApiError(PlaylogError):
    """The API answered with an error we do not retry."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"Spotify API error {status_code}: {message}")
        self.status_code = status_code


class RateLimitedError(SpotifyApiError):
    """Still rate limited after waiting as long as we are willing to."""


class QuotaExceededError(SpotifyApiError):
    """The account's quota is used up. Retrying right away cannot help."""

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__(429, f"quota exceeded, try again in about {retry_after_seconds:.0f} s")
        self.retry_after_seconds = retry_after_seconds


class ExportError(PlaylogError):
    """The privacy export could not be read."""
