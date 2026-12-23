"""Logging in: OAuth 2.0 Authorization Code with PKCE, and keeping the token fresh.

The 2022 version of this project read a one-hour access token from ``.env``, pasted there by
hand from Spotify's web console. Nothing could renew it, so the pipeline could never run
unattended, whatever the scheduler around it promised.

This module does what was missing:

* ``login`` sends the user to Spotify once, receives the answer on a local loopback address and
  exchanges it for an access token and a refresh token. PKCE proves that the process which
  started the login is the one finishing it, so no client secret exists that could leak.
* ``access_token`` hands out a valid token and renews it when it is about to expire.

Two limits are worth knowing. A refresh token is valid for 180 days counted from the login and
renewing it does not extend that, so a fresh ``playlog login`` is needed twice a year. And
Spotify may answer a refresh with a *new* refresh token that replaces the old one. That is why
a renewal happens under a file lock and the token is written back to disk before it is used:
two processes renewing at the same moment would otherwise invalidate each other's login.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import tempfile
import time
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import TracebackType
from typing import Any, Self
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from playlog.errors import AuthError, AuthUnavailableError, LoginExpiredError, NotLoggedInError

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no advisory file locks
    fcntl = None  # type: ignore[assignment]

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"  # noqa: S105 - an endpoint, not a secret

# Read-only scopes, and only the three this project uses.
SCOPES = ("user-read-recently-played", "user-top-read", "user-library-read")

REFRESH_TOKEN_LIFETIME = timedelta(days=180)
# Renew a little early, so a token cannot expire between the check and the request.
EXPIRY_MARGIN = timedelta(seconds=60)
DEFAULT_ACCESS_TOKEN_SECONDS = 3600

_CALLBACK_PAGE = (
    b"<!doctype html><meta charset=utf-8><title>playlog</title>"
    b"<p style='font:16px system-ui;margin:3em'>Received. You can close this tab and return to "
    b"the terminal.</p>"
)
_ERROR_CODE = re.compile(r"[a-z_]{1,40}")


def utc_now() -> datetime:
    return datetime.now(UTC)


def _same(left: str, right: str) -> bool:
    """Compare two strings in constant time. Encoded first: non-ASCII text must not crash it."""
    return hmac.compare_digest(left.encode(), right.encode())


class Token(BaseModel):
    """What we store between runs. Neither ``repr`` nor a validation error shows the secrets."""

    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    access_token: str = Field(repr=False)
    refresh_token: str = Field(repr=False)
    expires_at: AwareDatetime
    authorized_at: AwareDatetime
    scope: str = ""

    @property
    def refresh_expires_at(self) -> datetime:
        return self.authorized_at + REFRESH_TOKEN_LIFETIME


class TokenStore:
    """A JSON file that only its owner can read, kept outside the repository."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> Token | None:
        try:
            content = self.path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            return Token.model_validate_json(content)
        except (ValidationError, UnicodeDecodeError) as error:
            # `from None`: the cause would quote the damaged file, and with it part of a token.
            raise AuthError(
                f"The token file {self.path} is unreadable ({type(error).__name__}). "
                "Run `playlog login` again."
            ) from None

    def save(self, token: Token) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # mkstemp creates a new file that only the owner can read, under a name nobody can
        # have prepared in advance. Flushed, then renamed: the update is all or nothing.
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".token-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(token.model_dump_json())
                handle.flush()
                os.fsync(handle.fileno())
            Path(temporary).replace(self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def clear(self) -> bool:
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True

    @contextmanager
    def locked(self) -> Iterator[None]:
        """Let one process at a time renew the token (on systems with advisory file locks)."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.path.with_name(self.path.name + ".lock").open("w") as handle:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle, fcntl.LOCK_UN)


def new_code_verifier() -> str:
    """A random string of 86 characters from the unreserved set (RFC 7636 allows 43 to 128)."""
    return secrets.token_urlsafe(64)


def code_challenge(verifier: str) -> str:
    """The SHA-256 of the verifier, base64url-encoded without padding (RFC 7636, method S256)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(*, client_id: str, redirect_uri: str, state: str, challenge: str) -> str:
    query = urlencode(
        {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": " ".join(SCOPES),
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def parse_callback(query: dict[str, list[str]], *, expected_state: str) -> str:
    """Return the authorization code from the redirect, or explain why there is none.

    ``state`` is checked before anything else is even looked at. It ties the answer to the
    login we started: without it, any web page could send the browser to our callback address
    with a code, or an "error", of its own choosing.
    """
    if not _same(query.get("state", [""])[0], expected_state):
        raise AuthError("The login answer does not belong to this login attempt (state mismatch).")
    if "error" in query:
        # Only a well-formed error code is repeated: this text came through the browser.
        code = query["error"][0]
        reason = code if _ERROR_CODE.fullmatch(code) else "unknown_error"
        raise AuthError(f"Spotify did not grant access: {reason}")
    code = query.get("code", [""])[0]
    if not code:
        raise AuthError("The login answer carries no authorization code.")
    return code


class _CallbackServer(HTTPServer):
    expected_path: str = "/"
    expected_state: str = ""
    query: dict[str, list[str]] | None = None


class _CallbackHandler(BaseHTTPRequestHandler):
    server: _CallbackServer
    # A connection that sends nothing (a browser warming up, a port scan) is dropped after a
    # few seconds instead of blocking the one request we are waiting for.
    timeout = 5

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if url.path != self.server.expected_path:
            self.send_error(404)
            return
        query = parse_qs(url.query)
        if not _same(query.get("state", [""])[0], self.server.expected_state):
            # Not our login: refuse it and keep waiting for the real answer.
            self.send_error(400, "This request does not belong to the login in progress.")
            return
        self.server.query = query
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(_CALLBACK_PAGE)))
        self.end_headers()
        self.wfile.write(_CALLBACK_PAGE)

    def log_message(self, format: str, *args: Any) -> None:
        """Stay quiet: the request line contains the authorization code."""


class CallbackListener:
    """A one-shot web server on the loopback interface that receives the redirect from Spotify."""

    def __init__(self, redirect_uri: str, *, expected_state: str) -> None:
        parts = urlsplit(redirect_uri)
        try:
            self._server = _CallbackServer(
                (parts.hostname or "", parts.port or 0), _CallbackHandler
            )
        except OSError as error:
            raise AuthError(
                f"Cannot listen on {parts.netloc}: {error.strerror}. Choose another port in "
                "PLAYLOG_REDIRECT_URI and register the same address in the Spotify dashboard."
            ) from error
        self._server.expected_path = parts.path or "/"
        self._server.expected_state = expected_state
        self._server.timeout = 0.5

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    def wait(self, timeout: float) -> dict[str, list[str]]:
        """Serve requests until one carries our ``state``, and return its query parameters."""
        deadline = time.monotonic() + timeout
        while self._server.query is None:
            if time.monotonic() > deadline:
                raise AuthError("Nobody finished the login in the browser in time.")
            self._server.handle_request()
        return self._server.query

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._server.server_close()


class SpotifyAuth:
    """Performs the login and hands out access tokens that are always valid."""

    def __init__(
        self,
        *,
        client_id: str,
        redirect_uri: str,
        store: TokenStore,
        http: httpx.Client,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._client_id = client_id
        self._redirect_uri = redirect_uri
        self._store = store
        self._http = http
        self._now = now

    def login(
        self,
        *,
        open_browser: Callable[[str], object] = webbrowser.open,
        timeout: float = 300.0,
    ) -> Token:
        """Run the interactive login and store the resulting token."""
        verifier = new_code_verifier()
        state = secrets.token_urlsafe(16)
        # Listen first, open the browser second: the answer must not arrive before we are ready.
        with CallbackListener(self._redirect_uri, expected_state=state) as listener:
            open_browser(
                authorize_url(
                    client_id=self._client_id,
                    redirect_uri=self._redirect_uri,
                    state=state,
                    challenge=code_challenge(verifier),
                )
            )
            query = listener.wait(timeout)
        code = parse_callback(query, expected_state=state)
        token = self._request_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect_uri,
                "client_id": self._client_id,
                "code_verifier": verifier,
            },
            authorized_at=self._now(),
        )
        self._store.save(token)
        return token

    def access_token(self) -> str:
        token = self._stored()
        if self._is_fresh(token):
            return token.access_token
        with self._store.locked():
            # Another process may have renewed the token while we waited for the lock.
            token = self._stored()
            if self._is_fresh(token):
                return token.access_token
            return self._refresh(token).access_token

    def refresh(self) -> Token:
        """Renew the access token now, whatever its expiry time says."""
        with self._store.locked():
            return self._refresh(self._stored())

    def _stored(self) -> Token:
        token = self._store.load()
        if token is None:
            raise NotLoggedInError("Not logged in. Run `playlog login` first.")
        return token

    def _is_fresh(self, token: Token) -> bool:
        return token.expires_at - self._now() > EXPIRY_MARGIN

    def _refresh(self, token: Token) -> Token:
        renewed = self._request_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": token.refresh_token,
                "client_id": self._client_id,
            },
            authorized_at=token.authorized_at,
            previous_refresh_token=token.refresh_token,
        )
        # Save before anything else can fail: if Spotify rotated the refresh token, the old
        # one is already dead and the new one exists only in this process.
        self._store.save(renewed)
        return renewed

    def _request_token(
        self,
        form: dict[str, str],
        *,
        authorized_at: datetime,
        previous_refresh_token: str | None = None,
    ) -> Token:
        try:
            response = self._http.post(TOKEN_URL, data=form)
        except httpx.HTTPError as error:
            raise AuthUnavailableError(
                f"Could not reach Spotify's login service ({type(error).__name__})."
            ) from None

        try:
            body = response.json()
        except ValueError:
            body = None
        answer: dict[str, Any] = body if isinstance(body, dict) else {}

        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR or (
            response.status_code == httpx.codes.TOO_MANY_REQUESTS
        ):
            raise AuthUnavailableError(
                f"Spotify's login service is not available right now ({response.status_code})."
            )
        if not response.is_success:
            reason = str(answer.get("error", "unknown error"))
            if reason == "invalid_grant" and form["grant_type"] == "refresh_token":
                raise LoginExpiredError(
                    "The stored login is no longer valid (expired, revoked or replaced). "
                    "Run `playlog login` again."
                )
            if reason == "invalid_grant":
                raise AuthError(
                    "Spotify did not accept the login code (it expires within minutes). "
                    "Run `playlog login` again."
                )
            detail = str(answer.get("error_description", ""))
            raise AuthError(f"Spotify refused to issue a token: {reason} {detail}".strip())

        access_token = answer.get("access_token")
        refresh_token = answer.get("refresh_token") or previous_refresh_token
        if not isinstance(access_token, str) or not isinstance(refresh_token, str):
            raise AuthError("Spotify's answer did not contain the tokens it should.")
        try:
            lifetime = int(answer.get("expires_in") or DEFAULT_ACCESS_TOKEN_SECONDS)
        except (TypeError, ValueError):
            lifetime = DEFAULT_ACCESS_TOKEN_SECONDS
        return Token(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=self._now() + timedelta(seconds=lifetime),
            authorized_at=authorized_at,
            scope=str(answer.get("scope") or ""),
        )
