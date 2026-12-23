"""Typed configuration, read once at start-up and validated before anything runs.

Sources, highest priority first:

1. environment variables (``PLAYLOG_*``)
2. a local ``.env`` file (never committed: it holds the client id)
3. the ``[tool.playlog]`` table in ``pyproject.toml`` (committed: settings that define the analysis)
4. the defaults below

Sources 2 and 3 are looked up in the directory the command is started from. A scheduled job
that starts elsewhere therefore has to say everything through environment variables.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from platformdirs import user_config_path
from pydantic import Field, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    PyprojectTomlConfigSettingsSource,
    SettingsConfigDict,
)

LOOPBACK_HOST = "127.0.0.1"
PROJECT_FILE = Path("pyproject.toml")


def _default_token_file() -> Path:
    # Outside the repository on purpose: a token that is not in the working tree cannot be
    # committed by accident.
    return user_config_path("playlog") / "token.json"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PLAYLOG_",
        env_file=".env",
        env_file_encoding="utf-8",
        pyproject_toml_table_header=("tool", "playlog"),
        extra="ignore",
    )

    client_id: str | None = Field(
        default=None,
        description="Client ID of your own app from the Spotify developer dashboard.",
    )
    redirect_uri: str = Field(
        default="http://127.0.0.1:8888/callback",
        description="Must be registered, character for character, in the app's settings.",
    )
    data_dir: Path = Field(default=Path("data"), description="Root of seed, raw and warehouse.")
    report_dir: Path = Field(
        default=Path("reports/local"),
        description="Where the report goes. Ignored by git, so a report of your own data stays "
        "on your machine. The committed reports/latest comes from `make showcase`.",
    )
    token_file: Path = Field(default_factory=_default_token_file)
    timezone: str = Field(default="UTC", description="IANA name of the listener's timezone.")
    session_gap_minutes: int = Field(default=30, gt=0)
    include_seed: bool = Field(
        default=True,
        description="Build the committed 2022-23 seed into the warehouse. Turn it off to "
        "analyse only what you ingested yourself.",
    )

    @field_validator("data_dir", "report_dir", "token_file")
    @classmethod
    def _expand_home(cls, value: Path) -> Path:
        # A shell expands "~" before a program sees it; a .env file is not read by a shell.
        return value.expanduser()

    @field_validator("timezone")
    @classmethod
    def _timezone_exists(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"unknown IANA timezone: {value!r}") from error
        return value

    @field_validator("redirect_uri")
    @classmethod
    def _redirect_uri_is_loopback(cls, value: str) -> str:
        # The login flow listens on this address, and Spotify only accepts plain http for an
        # explicit loopback IP with a port. Failing here beats a cryptic "INVALID_CLIENT" page.
        try:
            parts = urlsplit(value)
            port = parts.port
        except ValueError:
            parts, port = None, None
        if (
            parts is None
            or parts.scheme != "http"
            or parts.hostname != LOOPBACK_HOST
            or not port
            or not parts.path.startswith("/")
            or parts.username is not None
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                "redirect_uri must look like http://127.0.0.1:<port>/<path> "
                "('localhost' is rejected by Spotify)"
            )
        return value

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            PyprojectTomlConfigSettingsSource(settings_cls),
        )

    @property
    def seed_dir(self) -> Path:
        """Small, static datasets that are committed so the project runs straight after cloning."""
        return self.data_dir / "seed"

    @property
    def raw_dir(self) -> Path:
        """Everything you ingest yourself. Never committed."""
        return self.data_dir / "raw"

    @property
    def warehouse_path(self) -> Path:
        """A build artifact: delete it and `playlog build` recreates it from seed and raw."""
        return self.data_dir / "warehouse" / "playlog.duckdb"


def unknown_project_keys() -> list[str]:
    """Keys in ``[tool.playlog]`` that are not settings: almost certainly a typo.

    Unknown names are ignored when the settings are read (a ``.env`` file may well hold
    variables of other programs), so a misspelt ``timezone`` would silently mean UTC.
    """
    if not PROJECT_FILE.exists():
        return []
    try:
        table = tomllib.loads(PROJECT_FILE.read_text(encoding="utf-8"))["tool"]["playlog"]
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        return []
    return sorted(set(table) - set(Settings.model_fields))
