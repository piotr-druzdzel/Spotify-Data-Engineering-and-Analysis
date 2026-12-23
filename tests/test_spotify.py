"""How the pieces are wired together from the settings."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from playlog import spotify
from playlog.config import Settings
from playlog.errors import PlaylogError
from playlog.spotify.auth import Token, TokenStore


def log_in(settings: Settings, *, authorized: timedelta) -> None:
    now = datetime.now(UTC)
    TokenStore(settings.token_file).save(
        Token(
            access_token="access",
            refresh_token="refresh",
            expires_at=now + timedelta(hours=1),
            authorized_at=now - authorized,
        )
    )


def test_the_login_handler_uses_the_configured_app_and_token_file(tmp_path: Path) -> None:
    settings = Settings(
        client_id="my-client",
        redirect_uri="http://127.0.0.1:9999/done",
        token_file=tmp_path / "elsewhere" / "token.json",
    )

    handler = spotify.authenticator(settings)

    assert handler._client_id == "my-client"
    assert handler._redirect_uri == "http://127.0.0.1:9999/done"
    assert handler._store.path == tmp_path / "elsewhere" / "token.json"


def test_every_connection_to_spotify_has_a_timeout_and_follows_no_redirect(
    settings: Settings,
) -> None:
    """Without a timeout a silent server hangs the run. A redirect would carry the token away."""
    client = spotify.connect(settings)
    handler = spotify.authenticator(settings)

    for http in (client._http, handler._http):
        timeout = http.timeout
        assert all(value is not None for value in (timeout.connect, timeout.read, timeout.write))
        assert http.follow_redirects is False


def test_without_a_client_id_nothing_can_talk_to_spotify(tmp_path: Path) -> None:
    settings = Settings(token_file=tmp_path / "token.json")

    with pytest.raises(PlaylogError, match="PLAYLOG_CLIENT_ID"):
        spotify.connect(settings)


def test_days_left_are_counted_from_the_day_access_was_granted(settings: Settings) -> None:
    assert spotify.login_days_left(settings) is None

    log_in(settings, authorized=timedelta(seconds=5))
    assert spotify.login_days_left(settings) == 180

    log_in(settings, authorized=timedelta(days=170))
    assert spotify.login_days_left(settings) == 10

    log_in(settings, authorized=timedelta(days=200))
    assert spotify.login_days_left(settings) == -20
