"""The warehouse: a DuckDB file that is rebuilt from the raw files on every run.

The database is a build artifact, like a compiled binary. Nothing is ever updated in place, so
there is no incremental state to get out of sync: delete the file and ``build`` brings it back.
With a few thousand rows a full rebuild takes well under a second, which buys idempotency for
free. It would be time to think about incremental models at a few hundred million rows.

A build has three steps:

1. load the raw files into the ``raw`` schema as they are (typed, but not interpreted);
2. run the SQL models in ``sql/models`` in file-name order;
3. swap the freshly built file into place, so a failed build never replaces a good warehouse.

The settings a build used (the timezone, the session gap) are stored in the warehouse itself.
Whoever reads it later can then tell how the hours and sessions in it were computed, instead
of assuming that the settings have not changed since.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import duckdb

from playlog import __version__
from playlog.config import Settings
from playlog.errors import PlaylogError
from playlog.export import STREAM_FIELDS
from playlog.landing import data_files

logger = logging.getLogger(__name__)

API_RESPONSE_COLUMNS = {
    "dataset": "VARCHAR",
    "fetched_at": "TIMESTAMPTZ",
    "origin": "VARCHAR",
    "request": "JSON",
    "payload": "JSON",
}

LEGACY_PLAYED_TRACKS_COLUMNS = {
    "song_name": "VARCHAR",
    "artist_name": "VARCHAR",
    "played_at": "TIMESTAMPTZ",
    "timestamp": "DATE",
}

LEGACY_TOP_LIST_COLUMNS = {"rank": "INTEGER", "name": "VARCHAR", "plays": "INTEGER"}


# A leftover of a build that was killed. Older than this, nobody is still writing to it.
STALE_BUILD_SECONDS = 3600


@dataclass(frozen=True)
class BuildInfo:
    """The settings the warehouse was built with."""

    timezone: str
    session_gap_minutes: int


@dataclass(frozen=True)
class CheckResult:
    name: str
    violations: int
    sample: list[tuple[Any, ...]]

    @property
    def passed(self) -> bool:
        return self.violations == 0


def connect(database: Path | None = None, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open a connection whose results do not depend on the machine it runs on.

    DuckDB renders ``TIMESTAMPTZ`` in the session timezone, which defaults to the timezone of
    the computer. Pinning it to UTC keeps a laptop in Warsaw and a CI runner in UTC in agreement;
    every conversion to local time is explicit in the SQL.
    """
    target = ":memory:" if database is None else str(database)
    connection = duckdb.connect(target, read_only=read_only)
    connection.execute("SET TimeZone = 'UTC'")
    return connection


def sql_files(kind: str) -> list[tuple[str, str]]:
    """The (name, text) of every SQL file of one kind, in file-name order.

    The files ship inside the package and are read through ``importlib.resources``, so they are
    found no matter which directory the command is started from.
    """
    directory = resources.files("playlog.sql") / kind
    files = sorted(
        (entry for entry in directory.iterdir() if entry.name.endswith(".sql")),
        key=lambda entry: entry.name,
    )
    return [(entry.name.removesuffix(".sql"), entry.read_text(encoding="utf-8")) for entry in files]


def _columns_literal(columns: Mapping[str, str]) -> str:
    return "{" + ", ".join(f"'{name}': '{kind}'" for name, kind in columns.items()) + "}"


def _load_files(
    connection: duckdb.DuckDBPyConnection,
    *,
    table: str,
    reader: str,
    files: Sequence[Path],
    columns: Mapping[str, str],
    options: str = "",
) -> None:
    """Create ``table`` from ``files``, or as an empty table with the same columns.

    The empty case matters: a model must be able to select from the export table on a machine
    that has no export, instead of every model having to ask whether its input exists.
    The table name, reader and column types are constants from this module, never user input.
    """
    if not files:
        definition = ", ".join(f'"{name}" {kind}' for name, kind in columns.items())
        connection.execute(f"create or replace table {table} ({definition})")
        return
    connection.execute(
        f"create or replace table {table} as "  # noqa: S608
        f"select * from {reader}(?, columns = {_columns_literal(columns)}{options})",
        [[str(file) for file in files]],
    )


def load_raw(connection: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    """Load every raw file into the ``raw`` schema."""
    connection.execute("create schema if not exists raw")

    api_files = data_files(settings.raw_dir, "api/*/*.json.gz")
    if settings.include_seed:
        api_files = sorted([*data_files(settings.seed_dir, "api/*/*.json.gz"), *api_files])
    _load_files(
        connection,
        table="raw.api_responses",
        reader="read_json",
        files=api_files,
        columns=API_RESPONSE_COLUMNS,
    )
    _load_files(
        connection,
        table="raw.export_streams",
        reader="read_json",
        files=data_files(settings.raw_dir, "export/streaming_history/*.jsonl.gz"),
        columns=STREAM_FIELDS,
        options=", format = 'newline_delimited'",
    )

    legacy = settings.seed_dir / "legacy"
    for table, file_name, columns in (
        ("raw.legacy_played_tracks", "my_played_tracks.csv", LEGACY_PLAYED_TRACKS_COLUMNS),
        ("raw.legacy_top_artists", "top_artists_2013_2022.csv", LEGACY_TOP_LIST_COLUMNS),
        ("raw.legacy_top_tracks", "top_tracks_2013_2022.csv", LEGACY_TOP_LIST_COLUMNS),
    ):
        file = legacy / file_name
        _load_files(
            connection,
            table=table,
            reader="read_csv",
            files=[file] if settings.include_seed and file.exists() else [],
            columns=columns,
            options=", header = true",
        )


def run_models(connection: duckdb.DuckDBPyConnection, settings: Settings) -> None:
    """Run every model, in order. Models read their two parameters with ``getvariable()``."""
    connection.execute("set variable timezone = ?", [settings.timezone])
    connection.execute("set variable session_gap_minutes = ?", [settings.session_gap_minutes])
    connection.execute(
        "create or replace table build_info as "
        "select ?::varchar as timezone, ?::integer as session_gap_minutes, ?::varchar as version",
        [settings.timezone, settings.session_gap_minutes, __version__],
    )
    for name, sql in sql_files("models"):
        logger.debug("running model %s", name)
        connection.execute(sql)


def build_info(connection: duckdb.DuckDBPyConnection) -> BuildInfo:
    row = connection.execute("select timezone, session_gap_minutes from build_info").fetchone()
    if row is None:
        raise PlaylogError("The warehouse does not say how it was built. Run `playlog build`.")
    return BuildInfo(timezone=row[0], session_gap_minutes=row[1])


def row_counts(connection: duckdb.DuckDBPyConnection) -> dict[str, int]:
    tables = connection.execute(
        "select schema_name || '.' || table_name from duckdb_tables() order by all"
    ).fetchall()
    counts: dict[str, int] = {}
    for (table,) in tables:
        row = connection.execute(f"select count(*) from {table}").fetchone()  # noqa: S608
        counts[table.removeprefix("main.")] = row[0] if row else 0
    return counts


def build(settings: Settings) -> dict[str, int]:
    """Rebuild the warehouse from seed and raw files and return the row count of every table.

    The new database is built next to the old one and renamed over it at the end. A reader that
    has the warehouse open keeps seeing the previous build until it reconnects, and a build
    that fails changes nothing.
    """
    target = settings.warehouse_path
    target.parent.mkdir(parents=True, exist_ok=True)
    for leftover in target.parent.glob(f"{target.name}.building-*"):
        if time.time() - leftover.stat().st_mtime > STALE_BUILD_SECONDS:
            leftover.unlink(missing_ok=True)
    # One staging file per process: two builds started at the same moment do not write into,
    # or rename, each other's half-finished database.
    staging = target.with_name(f"{target.name}.building-{os.getpid()}")
    staging.unlink(missing_ok=True)

    connection = connect(staging)
    try:
        load_raw(connection, settings)
        run_models(connection, settings)
        counts = row_counts(connection)
    except BaseException:
        connection.close()
        _remove_with_log(staging)
        raise
    connection.close()

    # Only a build that ran to the end replaces the warehouse readers are using. A write-ahead
    # log left behind by a session that was killed belongs to the old file: next to the new one
    # it would make every later attempt to open the warehouse fail.
    staging.replace(target)
    _wal(target).unlink(missing_ok=True)
    return counts


def _wal(database: Path) -> Path:
    return database.with_name(database.name + ".wal")


def _remove_with_log(database: Path) -> None:
    database.unlink(missing_ok=True)
    _wal(database).unlink(missing_ok=True)


def run_checks(connection: duckdb.DuckDBPyConnection) -> list[CheckResult]:
    """Run every data-quality check. A check is a query that returns the rows that are wrong."""
    results = []
    for name, sql in sql_files("checks"):
        rows = connection.execute(sql).fetchall()
        results.append(CheckResult(name=name, violations=len(rows), sample=rows[:5]))
    return results
