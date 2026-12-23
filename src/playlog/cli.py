"""The command line. Each step of the pipeline is one command, and ``run`` chains them.

The commands are deliberately thin: they read the settings, call one function from the library
and print what happened. Anything worth testing lives in the library, not here.
"""

from __future__ import annotations

import functools
import logging
import sys
from collections.abc import Callable
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from pydantic import ValidationError

from playlog import config, export, ingest, landing, spotify, warehouse
from playlog.config import Settings
from playlog.errors import AuthError, PlaylogError, SpotifyApiError
from playlog.report import build as report_build
from playlog.spotify.auth import TokenStore, utc_now

logger = logging.getLogger("playlog")

app = typer.Typer(
    help="Turn a personal listening history into a local warehouse and a report.",
    no_args_is_help=True,
    add_completion=False,
    # A traceback that prints local variables would print access tokens with them.
    pretty_exceptions_show_locals=False,
)

# From this many days before the login runs out, every ingest says so.
LOGIN_EXPIRY_WARNING_DAYS = 14


class Dataset(StrEnum):
    recent = "recent"
    top = "top"
    saved = "saved"


def friendly_errors[**P, R](command: Callable[P, R]) -> Callable[P, R]:
    """Print an expected error as one line and exit with status 1, without a traceback."""

    @functools.wraps(command)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return command(*args, **kwargs)
        except PlaylogError as error:
            typer.secho(f"Error: {error}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from None

    return wrapper


def load_settings() -> Settings:
    unknown = config.unknown_project_keys()
    if unknown:
        raise PlaylogError(
            f"Unknown setting in [tool.playlog] of pyproject.toml: {', '.join(unknown)}"
        )
    try:
        return Settings()
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(map(str, issue['loc']))}: {issue['msg']}" for issue in error.errors()
        )
        raise PlaylogError(f"Invalid configuration: {problems}") from error


def _login_state(settings: Settings) -> str:
    try:
        days = spotify.login_days_left(settings)
    except AuthError as error:
        return f"unusable ({error})"
    if days is None:
        return "not logged in"
    if days <= 0:
        return "expired: run `playlog login`"
    return f"valid for {days} more {'day' if days == 1 else 'days'}"


def _warn_if_login_expires_soon(settings: Settings) -> None:
    days = spotify.login_days_left(settings)
    if days is not None and days <= LOGIN_EXPIRY_WARNING_DAYS:
        logger.warning("the login expires in %d days: run `playlog login` again before then", days)


def _run_ingest(settings: Settings, datasets: list[Dataset]) -> None:
    client = spotify.connect(settings)
    now = utc_now()
    steps = {
        Dataset.recent: ingest.ingest_recently_played,
        Dataset.top: ingest.ingest_top_items,
        Dataset.saved: ingest.ingest_saved_tracks,
    }
    for dataset in datasets:
        result = steps[dataset](client, settings, now=now)
        typer.echo(f"{result.dataset}: {result.items} items in {len(result.files)} new files")
    _warn_if_login_expires_soon(settings)


def _run_build(settings: Settings) -> None:
    counts = warehouse.build(settings)
    typer.echo(
        f"warehouse rebuilt: {counts.get('fct_plays', 0):,} plays, "
        f"{counts.get('dim_tracks', 0):,} tracks -> {settings.warehouse_path}"
    )


def _run_checks(settings: Settings) -> bool:
    if not settings.warehouse_path.exists():
        raise PlaylogError("There is no warehouse yet. Run `playlog build` first.")
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    try:
        results = warehouse.run_checks(connection)
    finally:
        connection.close()
    for result in results:
        if result.passed:
            typer.echo(f"  pass  {result.name}")
        else:
            typer.secho(f"  FAIL  {result.name}: {result.violations} rows", fg=typer.colors.RED)
            for row in result.sample:
                typer.echo(f"          {row}")
    return all(result.passed for result in results)


@app.callback()
def configure(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Log every step.")] = False,
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    # httpx logs every request URL at INFO; a token never appears in a URL here, but the noise
    # is not worth it.
    logging.getLogger("httpx").setLevel(logging.WARNING)


@app.command()
@friendly_errors
def login() -> None:
    """Log in to Spotify in the browser (once, then again every 180 days)."""
    settings = load_settings()

    def open_browser(url: str) -> None:
        typer.echo(f"Opening the browser. If nothing happens, open this address yourself:\n{url}")
        typer.launch(url)

    token = spotify.authenticator(settings).login(open_browser=open_browser)
    typer.echo(f"Logged in. The login is valid until {token.refresh_expires_at:%Y-%m-%d}.")


@app.command()
@friendly_errors
def logout() -> None:
    """Delete the stored token."""
    removed = TokenStore(load_settings().token_file).clear()
    typer.echo("Logged out." if removed else "There was no stored login.")


@app.command()
@friendly_errors
def status() -> None:
    """Show the configuration, the login and what data there is."""
    settings = load_settings()
    seed = len(landing.data_files(settings.seed_dir, "api/*/*.json.gz"))
    raw = {
        dataset: len(landing.list_responses(settings.raw_dir / "api", dataset))
        for dataset in ("recently_played", "top_items", "saved_tracks", "tracks")
    }
    exported = len(landing.data_files(settings.raw_dir, "export/streaming_history/*.jsonl.gz"))
    typer.echo(f"data directory  {settings.data_dir.resolve()}")
    typer.echo(f"timezone        {settings.timezone}")
    typer.echo(f"client id       {'set' if settings.client_id else 'not set (see .env.example)'}")
    typer.echo(f"login           {_login_state(settings)}")
    typer.echo(f"seed files      {seed}{'' if settings.include_seed else ' (not included)'}")
    typer.echo("raw files       " + ", ".join(f"{name} {count}" for name, count in raw.items()))
    typer.echo(f"export files    {exported}")
    typer.echo(f"warehouse       {'built' if settings.warehouse_path.exists() else 'not built'}")


@app.command(name="ingest")
@friendly_errors
def ingest_command(
    datasets: Annotated[
        list[Dataset] | None,
        typer.Argument(help="What to fetch. Default: recent."),
    ] = None,
) -> None:
    """Fetch from the API into the landing zone: recent plays, top items, saved tracks."""
    _run_ingest(load_settings(), datasets or [Dataset.recent])


@app.command(name="import-export")
@friendly_errors
def import_export(
    source: Annotated[
        Path,
        typer.Argument(help="The zip from Spotify, the unpacked folder, or one JSON file."),
    ],
) -> None:
    """Import the 'Extended streaming history' from a Spotify privacy export."""
    result = export.import_streaming_history(source, load_settings())
    typer.echo(
        f"imported {result.streams:,} streams from {result.files} files "
        f"({result.music_streams:,} of them music). IP addresses were not copied."
    )


@app.command()
@friendly_errors
def enrich() -> None:
    """Look up catalog metadata for tracks that only the export knows by name."""
    settings = load_settings()
    # Build first: what is missing is decided by what is on disk now, not by whatever the
    # warehouse looked like when it was last built.
    warehouse.build(settings)
    missing = len(ingest.tracks_without_metadata(settings))
    if not missing:
        typer.echo("Nothing to enrich: there is no track left to ask Spotify about.")
        return
    try:
        result = ingest.enrich_tracks(spotify.connect(settings), settings, now=utc_now())
    finally:
        # Whatever arrived before a failure is on disk: make the warehouse show it.
        warehouse.build(settings)
    typer.echo(f"found metadata for {result.items:,} of {missing:,} tracks")


@app.command()
@friendly_errors
def build() -> None:
    """Rebuild the warehouse from the seed and raw files."""
    _run_build(load_settings())


@app.command()
@friendly_errors
def check() -> None:
    """Run the data-quality checks. Exits with status 1 if one fails."""
    if not _run_checks(load_settings()):
        raise typer.Exit(1)


@app.command()
@friendly_errors
def report(
    out: Annotated[
        Path | None, typer.Option(help="Folder to write to. Default: the configured report_dir.")
    ] = None,
    date_from: Annotated[
        datetime | None, typer.Option("--from", formats=["%Y-%m-%d"], help="First day.")
    ] = None,
    date_to: Annotated[
        datetime | None, typer.Option("--to", formats=["%Y-%m-%d"], help="Last day.")
    ] = None,
    year: Annotated[
        int | None, typer.Option(min=1900, max=2999, help="Shorthand for one calendar year.")
    ] = None,
) -> None:
    """Write the report (Markdown and SVG charts) for the whole history or one period."""
    if year is not None and (date_from or date_to):
        raise PlaylogError("Use either --year or --from/--to, not both.")
    first = date(year, 1, 1) if year else (date_from.date() if date_from else None)
    last = date(year, 12, 31) if year else (date_to.date() if date_to else None)
    settings = load_settings()
    path = report_build.generate(
        settings, out or settings.report_dir, date_from=first, date_to=last
    )
    typer.echo(f"report written to {path}")


@app.command()
@friendly_errors
def run(
    out: Annotated[
        Path | None, typer.Option(help="Folder for the report. Default: the configured report_dir.")
    ] = None,
) -> None:
    """The whole pipeline: ingest (if logged in), build, check, report."""
    settings = load_settings()
    ingest_failed = False
    if TokenStore(settings.token_file).load() is None:
        typer.echo("not logged in: skipping the ingest and working with the data on disk")
    else:
        try:
            _run_ingest(settings, [Dataset.recent])
        except (AuthError, SpotifyApiError) as error:
            # Building and reporting need no network. Carry on with what is on disk, and
            # still end with an error so that a scheduler notices the ingest did not happen.
            typer.secho(f"Ingest failed: {error}", fg=typer.colors.RED, err=True)
            ingest_failed = True
    _run_build(settings)
    if not _run_checks(settings):
        # A report built on data that fails its checks would look just as convincing.
        raise PlaylogError("Data-quality checks failed. The report was not written.")
    typer.echo(f"report written to {report_build.generate(settings, out or settings.report_dir)}")
    if ingest_failed:
        raise typer.Exit(1)
