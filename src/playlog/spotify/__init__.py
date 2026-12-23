"""Everything that talks to Spotify: logging in, and calling the Web API."""

from __future__ import annotations

import math

import httpx

from playlog.config import Settings
from playlog.errors import PlaylogError
from playlog.spotify.auth import SpotifyAuth, TokenStore, utc_now
from playlog.spotify.client import SpotifyClient

__all__ = ["authenticator", "connect", "login_days_left"]

# No redirects: the access token goes to the two Spotify hosts we name, and nowhere else.
_TIMEOUT = httpx.Timeout(15.0, connect=5.0)


def _http() -> httpx.Client:
    return httpx.Client(timeout=_TIMEOUT, follow_redirects=False)


def authenticator(settings: Settings) -> SpotifyAuth:
    """The login handler for the configured app."""
    if not settings.client_id:
        raise PlaylogError(
            "No client id. Copy .env.example to .env and set PLAYLOG_CLIENT_ID "
            "(the README explains where to get one)."
        )
    return SpotifyAuth(
        client_id=settings.client_id,
        redirect_uri=settings.redirect_uri,
        store=TokenStore(settings.token_file),
        http=_http(),
    )


def connect(settings: Settings) -> SpotifyClient:
    """An API client that authenticates with the stored login and renews it when needed."""
    return SpotifyClient(authenticator(settings), http=_http())


def login_days_left(settings: Settings) -> int | None:
    """Whole days until the stored login expires (negative once it has), or None without one."""
    token = TokenStore(settings.token_file).load()
    if token is None:
        return None
    return math.ceil((token.refresh_expires_at - utc_now()).total_seconds() / 86400)
