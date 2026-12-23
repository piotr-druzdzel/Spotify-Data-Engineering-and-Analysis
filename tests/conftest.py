from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import duckdb
import pytest

from playlog import config, export, warehouse
from playlog.config import Settings


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No test may read the developer's own configuration, token or data.

    Every test runs in an empty directory (so there is no .env and no pyproject.toml to pick
    up), without any PLAYLOG_* variable from the shell, and with the per-user configuration
    folder, where a real login would be stored, pointed at a temporary directory.
    """
    for name in (
        "PLAYLOG_CLIENT_ID",
        "PLAYLOG_REDIRECT_URI",
        "PLAYLOG_DATA_DIR",
        "PLAYLOG_INCLUDE_SEED",
        "PLAYLOG_REPORT_DIR",
        "PLAYLOG_TOKEN_FILE",
        "PLAYLOG_TIMEZONE",
        "PLAYLOG_SESSION_GAP_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "user_config_path", lambda name: tmp_path / "user-config" / name)
    workdir = tmp_path / "cwd"
    workdir.mkdir()
    monkeypatch.chdir(workdir)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        client_id="test-client-id",
        data_dir=tmp_path / "data",
        token_file=tmp_path / "config" / "token.json",
        timezone="Europe/Warsaw",
    )


@pytest.fixture
def built(settings: Settings) -> Iterator[Callable[..., duckdb.DuckDBPyConnection]]:
    """Build the warehouse from whatever the test has landed and return a connection to it.

    Calling it again rebuilds. The previous connection is closed first: within one process
    DuckDB hands out the database it already has open for a path, so a connection left open
    across a rebuild would keep showing the old build.
    """
    connections: list[duckdb.DuckDBPyConnection] = []

    def build(using: Settings | None = None) -> duckdb.DuckDBPyConnection:
        while connections:
            connections.pop().close()
        warehouse.build(using or settings)
        connection = warehouse.connect(settings.warehouse_path, read_only=True)
        connections.append(connection)
        return connection

    yield build
    for connection in connections:
        connection.close()


@pytest.fixture
def import_streams(settings: Settings, tmp_path: Path) -> Callable[[list[dict[str, Any]]], None]:
    """Import a list of export records as if they came from Spotify's zip file."""

    def run(records: list[dict[str, Any]]) -> None:
        source = tmp_path / "export-source"
        source.mkdir(exist_ok=True)
        (source / "Streaming_History_Audio_2025-2026_0.json").write_text(json.dumps(records))
        export.import_streaming_history(source, settings)

    return run


def rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    cursor = connection.execute(sql)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def one(connection: duckdb.DuckDBPyConnection, sql: str) -> Any:
    row = connection.execute(sql).fetchone()
    assert row is not None
    return row[0]
