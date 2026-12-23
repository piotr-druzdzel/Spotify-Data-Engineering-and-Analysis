from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from playlog.config import Settings


def test_defaults_need_no_configuration_at_all() -> None:
    settings = Settings()

    assert settings.client_id is None
    assert settings.timezone == "UTC"
    assert settings.session_gap_minutes == 30
    assert settings.redirect_uri == "http://127.0.0.1:8888/callback"
    assert settings.warehouse_path == Path("data/warehouse/playlog.duckdb")


def test_the_token_is_stored_outside_the_working_directory() -> None:
    token_file = Settings().token_file

    assert token_file.is_absolute()
    assert Path.cwd() not in token_file.parents


def test_environment_variables_override_the_project_file(monkeypatch: pytest.MonkeyPatch) -> None:
    Path("pyproject.toml").write_text('[tool.playlog]\ntimezone = "Europe/Warsaw"\n')
    assert Settings().timezone == "Europe/Warsaw"

    monkeypatch.setenv("PLAYLOG_TIMEZONE", "Europe/Vilnius")
    assert Settings().timezone == "Europe/Vilnius"


def test_a_dotenv_file_supplies_the_client_id() -> None:
    Path(".env").write_text("PLAYLOG_CLIENT_ID=abc123\nSOMETHING_ELSE=ignored\n")

    assert Settings().client_id == "abc123"


def test_an_unknown_timezone_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown IANA timezone"):
        Settings(timezone="Mars/Olympus")


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://localhost:8888/callback",  # Spotify rejects the name, it wants the IP
        "https://127.0.0.1:8888/callback",  # we serve plain http on the loopback
        "http://127.0.0.1/callback",  # the dashboard requires a port
        "http://example.com:8888/callback",
    ],
)
def test_a_redirect_uri_that_cannot_work_is_rejected(redirect_uri: str) -> None:
    with pytest.raises(ValidationError, match="redirect_uri"):
        Settings(redirect_uri=redirect_uri)


def test_the_session_gap_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        Settings(session_gap_minutes=0)


def test_a_home_directory_in_a_dotenv_path_is_expanded() -> None:
    """A shell expands "~"; a .env file is not read by a shell."""
    Path(".env").write_text("PLAYLOG_TOKEN_FILE=~/somewhere/token.json\nPLAYLOG_DATA_DIR=~/data\n")

    settings = Settings()

    assert settings.token_file == Path.home() / "somewhere" / "token.json"
    assert settings.data_dir == Path.home() / "data"


@pytest.mark.parametrize(
    "redirect_uri",
    [
        "http://127.0.0.1:0/callback",  # port 0 is "any port", which cannot be registered
        "http://user@127.0.0.1:8888/callback",
        "http://127.0.0.1:8888",  # no path
        "http://127.0.0.1:8888/callback#fragment",
        "http://127.0.0.1:8888/callback?x=1",
        "http://127.0.0.1:99999/callback",
    ],
)
def test_a_redirect_uri_with_parts_that_do_not_belong_is_rejected(redirect_uri: str) -> None:
    with pytest.raises(ValidationError, match="redirect_uri"):
        Settings(redirect_uri=redirect_uri)


def test_the_seed_can_be_left_out() -> None:
    assert Settings().include_seed is True
    assert Settings(include_seed=False).include_seed is False


def test_a_misspelt_setting_in_the_project_file_is_found() -> None:
    from playlog import config

    assert config.unknown_project_keys() == []  # no project file at all

    Path("pyproject.toml").write_text(
        '[tool.playlog]\ntimezone = "Europe/Warsaw"\ntimezon = "x"\nsesion_gap = 5\n'
    )

    assert config.unknown_project_keys() == ["sesion_gap", "timezon"]


def test_the_environment_wins_over_the_dotenv_file(monkeypatch: pytest.MonkeyPatch) -> None:
    """A scheduler sets real environment variables. A stray .env must not override them."""
    Path(".env").write_text("PLAYLOG_CLIENT_ID=from-the-file\n")
    monkeypatch.setenv("PLAYLOG_CLIENT_ID", "from-the-environment")

    assert Settings().client_id == "from-the-environment"
