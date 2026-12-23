"""Turn the warehouse into a Markdown report with SVG charts.

The split of work is strict: SQL (``sql/report``) decides the numbers, ``charts`` decides the
pixels, the Jinja template decides the words. This module only wires the three together.

The output is deterministic. It contains no "generated at" timestamp, so the same data always
produces byte-identical files and a change in git means that the data or the code changed.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import duckdb
from jinja2 import Environment, PackageLoader, StrictUndefined

from playlog import warehouse
from playlog.config import Settings
from playlog.errors import NoDataError, PlaylogError
from playlog.report import charts

logger = logging.getLogger(__name__)

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CONTEXT_NAMES = {
    "playlist": "Playlist",
    "artist": "Artist page",
    "album": "Album",
    "other": "No context reported",
}
TIME_RANGES = {
    "short_term": "Last 4 weeks",
    "medium_term": "Last 6 months",
    "long_term": "Last year",
}

# Queries that return exactly one row are handed on as that row, not as a list of one.
SINGLE_ROW_QUERIES = frozenset(
    {
        "behaviour",
        "concentration",
        "coverage",
        "era",
        "legacy_audit",
        "overview",
        "popularity_stats",
        "records",
        "session_stats",
    }
)

# A breakdown by calendar year only says something once the period is longer than one.
MULTI_YEAR_MIN_DAYS = 400

# The widest period each grain can show before the columns get thinner than a hairline.
DAY_GRAIN_MAX_DAYS = 125
WEEK_GRAIN_MAX_DAYS = 900

# From here on the period counts as observed without gaps.
COMPLETE_COVERAGE = 0.995

# A weekday-hour slot is only given a value if the pipeline watched it for at least this share
# of its hours, and for at least this many hours. Below that it is shown as "not observed".
CLOCK_MIN_OBSERVED_SHARE = 0.25
CLOCK_MIN_OBSERVED_HOURS = 1.0

# The split by context is only drawn when the API reported enough plays to split.
CONTEXT_MIN_PLAYS = 20

_MARKDOWN_SPECIALS = re.compile(r"([\\`*_\[\]<>|~])")


@dataclass(frozen=True)
class Chart:
    name: str
    svg: str
    alt: str


def format_day(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


def format_hours(hours: float) -> str:
    return f"{hours:,.0f} h" if hours >= 10 else f"{hours:.1f} h"


def format_minutes(minutes: float) -> str:
    whole = math.floor(minutes + 0.5)
    if whole < 60:
        return f"{whole} min"
    return f"{whole // 60} h {whole % 60:02d} min"


def count(number: float, noun: str, plural: str | None = None) -> str:
    """'1 play', '2,194 plays': the number with a noun that agrees with it."""
    return f"{charts.format_int(number)} {noun if round(number) == 1 else plural or noun + 's'}"


def escape_markdown(text: object) -> str:
    """Make a name safe to print in Markdown. Track titles contain *, _, [ and worse."""
    return _MARKDOWN_SPECIALS.sub(r"\\\1", str(text or "").strip()) or "(no name)"


def _rows(connection: duckdb.DuckDBPyConnection, sql: str) -> list[dict[str, Any]]:
    cursor = connection.execute(sql)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]


def _grain(span_days: int) -> str:
    if span_days <= DAY_GRAIN_MAX_DAYS:
        return "day"
    return "week" if span_days <= WEEK_GRAIN_MAX_DAYS else "month"


def _bucket_labels(buckets: list[date], grain: str) -> list[str]:
    """Label only where a new month (or, for monthly buckets, a new year) starts."""
    labels: list[str] = []
    previous: tuple[int, ...] | None = None
    for bucket in buckets:
        key = (bucket.year,) if grain == "month" else (bucket.year, bucket.month)
        if key == previous:
            labels.append("")
        elif grain == "month":
            labels.append(str(bucket.year))
        else:
            labels.append(f"{bucket:%b}" + (f" {bucket.year}" if previous is None else ""))
        previous = key
    return labels


def _clock(slots: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn the weekday-hour slots into a grid of "minutes of music per observed hour".

    Dividing by the hours observed, not by the hours that passed, keeps a slot that was rarely
    watched from looking quiet. A slot that was hardly watched at all gets no value: ``None``.
    """
    grid: list[list[float | None]] = [[None] * 24 for _ in WEEKDAYS]
    observed = {"week": 0.0, "weekend": 0.0}
    total = {"week": 0.0, "weekend": 0.0}
    for slot in slots:
        part = "week" if slot["isodow"] <= 5 else "weekend"
        observed[part] += slot["observed_hours"]
        total[part] += slot["total_hours"]
        enough = max(CLOCK_MIN_OBSERVED_HOURS, CLOCK_MIN_OBSERVED_SHARE * slot["total_hours"])
        if slot["total_hours"] > 0 and slot["observed_hours"] >= enough:
            grid[slot["isodow"] - 1][slot["hour"]] = min(
                60.0, slot["minutes"] / slot["observed_hours"]
            )
    peak = max(
        (
            (value, -day, -hour)
            for day, row in enumerate(grid)
            for hour, value in enumerate(row)
            if value
        ),
        default=None,
    )
    return {
        "grid": grid,
        "peak": None if peak is None else {"minutes": peak[0], "day": -peak[1], "hour": -peak[2]},
        "has_unobserved_slots": any(value is None for row in grid for value in row),
        "week_observed_share": observed["week"] / total["week"] if total["week"] else None,
        "weekend_observed_share": (
            observed["weekend"] / total["weekend"] if total["weekend"] else None
        ),
    }


def collect(
    connection: duckdb.DuckDBPyConnection,
    settings: Settings,
    date_from: date | None,
    date_to: date | None,
) -> dict[str, Any]:
    """Run every report query and return the results keyed by query name."""
    built = warehouse.build_info(connection)
    if (built.timezone, built.session_gap_minutes) != (
        settings.timezone,
        settings.session_gap_minutes,
    ):
        # Hours, weekdays and sessions were computed when the warehouse was built. Printing
        # today's settings next to them would label the numbers with something they are not.
        raise PlaylogError(
            f"The warehouse was built with timezone {built.timezone} and a session gap of "
            f"{built.session_gap_minutes} minutes; the settings now say {settings.timezone} and "
            f"{settings.session_gap_minutes}. Run `playlog build` first."
        )

    bounds = connection.execute(
        "select min(local_date), max(local_date) from fct_plays where counts_as_play"
    ).fetchone()
    if bounds is None or bounds[0] is None:
        raise NoDataError("The warehouse has no plays. Run `playlog build` first.")
    date_from = max(date_from or bounds[0], bounds[0])
    date_to = min(date_to or bounds[1], bounds[1])
    if date_from > date_to:
        raise NoDataError(f"No plays between {date_from} and {date_to}.")
    span_days = (date_to - date_from).days + 1
    grain = _grain(span_days)

    connection.execute("set variable timezone = ?", [built.timezone])
    connection.execute("set variable date_from = ?", [date_from])
    connection.execute("set variable date_to = ?", [date_to])
    connection.execute("set variable grain = ?", [grain])

    queries = dict(warehouse.sql_files("report"))
    connection.execute(queries.pop("00_scope"))
    data: dict[str, Any] = {}
    for name, sql in queries.items():
        rows = _rows(connection, sql)
        data[name] = rows[0] if name in SINGLE_ROW_QUERIES else rows
    if data["overview"]["plays"] == 0:
        raise NoDataError(f"No plays between {date_from} and {date_to}.")

    data["clock"] = _clock(data["clock"])
    has_api = data["overview"]["api_plays"] > 0
    data["period"] = {
        "date_from": date_from,
        "date_to": date_to,
        "span_days": span_days,
        "grain": grain,
        "timezone": built.timezone,
        "session_gap_minutes": built.session_gap_minutes,
        # The words of the report depend on this: with holes in the history, what was counted
        # is what was *seen*, and every count is a lower bound.
        "has_gaps": has_api and data["coverage"]["observed_share"] < COMPLETE_COVERAGE,
    }
    return data


def build_charts(data: dict[str, Any]) -> list[Chart]:
    """Draw every chart the data supports. A chart without data is simply not drawn."""
    period = data["period"]
    overview = data["overview"]
    built: list[Chart] = []

    def add(name: str, alt: str, svg: str) -> None:
        built.append(Chart(name=name, svg=svg, alt=alt))

    clock = data["clock"]
    subtitle = f"Minutes of music per observed hour, by weekday and hour ({period['timezone']})."
    # With gaps in the history the busiest slot is as likely to be the best-observed one: a
    # full response covers exactly the stretch in which fifty tracks were played back to back.
    if clock["peak"] and not period["has_gaps"]:
        peak = clock["peak"]
        subtitle += (
            f" Most: {WEEKDAYS[peak['day']]}s at {peak['hour']:02d}:00, "
            f"{format_minutes(peak['minutes'])}."
        )
    add(
        "listening-clock",
        f"Heatmap. {subtitle}",
        charts.heatmap(
            title="When the music plays",
            subtitle=subtitle,
            description=subtitle,
            row_labels=[day[:3] for day in WEEKDAYS],
            column_labels=[f"{hour:02d}" if hour % 3 == 0 else "" for hour in range(24)],
            values=clock["grid"],
            legend_label="minutes of music per observed hour",
            unobserved_label="hardly ever observed",
            value_format=format_minutes,
        ),
    )

    buckets = data["timeline"]
    busiest = max(buckets, key=lambda bucket: (bucket["plays"], -bucket["bucket"].toordinal()))
    grain = period["grain"]
    busiest_label = {
        "day": format_day(busiest["bucket"]),
        "week": f"the week of {format_day(busiest['bucket'])}",
        "month": f"{busiest['bucket']:%B %Y}",
    }[grain]
    subtitle = (
        f"{count(overview['plays'], 'play')} on {count(overview['active_days'], 'day')}. "
        f"Busiest: {busiest_label}, {count(busiest['plays'], 'play')}."
    )
    add(
        "timeline",
        f"Column chart of plays per {grain}. {subtitle}",
        charts.timeline(
            title=f"Plays per {grain}",
            subtitle=subtitle,
            description=subtitle,
            values=[bucket["plays"] for bucket in buckets],
            labels=_bucket_labels([bucket["bucket"] for bucket in buckets], grain),
            observed=[bucket["observed_share"] for bucket in buckets],
            key=(
                f"{grain} observed in full",
                "in part",
                "no mark: not observed, plays may be missing",
            ),
        ),
    )

    concentration = data["concentration"]
    if data["top_artists"]:
        subtitle = "Hours listened per artist."
        if concentration["top10_artist_share"] is not None:
            subtitle += (
                f" The top 10 of {count(concentration['artists'], 'artist')} account for "
                f"{charts.format_share(concentration['top10_artist_share'])} of the listening time."
            )
        add(
            "top-artists",
            f"Bar chart of the artists listened to longest. {subtitle}",
            charts.ranked_bars(
                title="Most played artists",
                subtitle=subtitle,
                description=subtitle,
                rows=[(row["artist_name"], row["hours"]) for row in data["top_artists"]],
                value_format=format_hours,
            ),
        )

    era = data["era"]
    known = sum(row["plays"] for row in data["decades"])
    if known:
        subtitle = (
            "Share of plays by the decade the album was released. "
            f"Half of the plays are from {era['median_release_year']} or later."
        )
        add(
            "release-decades",
            f"Column chart. {subtitle}",
            charts.columns(
                title="Which decade the music comes from",
                subtitle=subtitle,
                description=subtitle,
                bars=[(f"{row['decade']}s", row["plays"] / known) for row in data["decades"]],
                value_format=charts.format_share,
            ),
        )

    popularity = data["popularity_stats"]
    known = sum(row["plays"] for row in data["popularity"])
    if known:
        subtitle = (
            "Share of plays by the popularity score of the track "
            f"(0 = obscure, 100 = global hit). Median: {popularity['median_popularity']:.0f}."
        )
        add(
            "popularity",
            f"Column chart. {subtitle}",
            charts.columns(
                title="Mainstream or deep cuts",
                subtitle=subtitle,
                description=subtitle,
                bars=[
                    (f"{row['band']}–{row['band'] + 9 + (row['band'] == 90)}", row["plays"] / known)
                    for row in data["popularity"]
                ],
                value_format=charts.format_share,
            ),
        )

    api_plays = sum(row["plays"] for row in data["context"])
    if api_plays >= CONTEXT_MIN_PLAYS:
        # At most four parts fit the palette: the smallest ones fold into the last block.
        parts = [
            (CONTEXT_NAMES.get(r["context"], r["context"]), r["plays"]) for r in data["context"]
        ]
        if len(parts) > 4:
            parts = [*parts[:3], ("Everything else", sum(plays for _, plays in parts[3:]))]
        leader, leader_plays = parts[0]
        subtitle = (
            f"What a track was started from, for the {count(api_plays, 'play')} the API reported. "
            f"{leader}: {charts.format_share(leader_plays / api_plays)}."
        )
        add(
            "context",
            f"Segmented bar. {subtitle}",
            charts.segmented_bar(
                title="Where a play starts",
                subtitle=subtitle,
                description=subtitle,
                parts=parts,
            ),
        )

    sessions = data["session_stats"]
    if sessions["complete_sessions"]:
        subtitle = (
            f"{count(sessions['complete_sessions'], 'complete session')} by time listened; "
            f"a pause of more than {period['session_gap_minutes']} minutes starts a new one. "
            f"Median: {format_minutes(sessions['median_minutes'])}."
        )
        add(
            "sessions",
            f"Column chart of listening sessions by time listened. {subtitle}",
            charts.columns(
                title="How long a listening session lasts",
                subtitle=subtitle,
                description=subtitle,
                bars=[(row["bucket"], row["sessions"]) for row in data["sessions"]],
            ),
        )

    if period["span_days"] > MULTI_YEAR_MIN_DAYS and len(data["years"]) > 1:
        top_year = max(data["years"], key=lambda row: (row["hours"], -row["year"]))
        subtitle = (
            f"Hours listened per calendar year. "
            f"Most: {top_year['year']}, {format_hours(top_year['hours'])}."
        )
        add(
            "years",
            f"Column chart. {subtitle}",
            charts.columns(
                title="Listening by year",
                subtitle=subtitle,
                description=subtitle,
                bars=[(str(row["year"]), row["hours"]) for row in data["years"]],
            ),
        )

    if data["library"]:
        total = sum(row["tracks"] for row in data["library"])
        subtitle = f"{count(total, 'saved track')} by the year they were added to the library."
        add(
            "library",
            f"Column chart. {subtitle}",
            charts.columns(
                title="How the library grew",
                subtitle=subtitle,
                description=subtitle,
                bars=[(str(row["year"]), row["tracks"]) for row in data["library"]],
            ),
        )
    return built


def _top_items_tables(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Pivot the ranking into one table per item type: a row per rank, a column per time range."""
    tables: dict[str, list[dict[str, Any]]] = {}
    for item_type in ("tracks", "artists"):
        by_range = {
            time_range: {
                row["rank"]: row
                for row in rows
                if row["item_type"] == item_type and row["time_range"] == time_range
            }
            for time_range in TIME_RANGES
        }
        ranks = sorted({rank for ranked in by_range.values() for rank in ranked})
        if ranks:
            tables[item_type] = [
                {time_range: by_range[time_range].get(rank) for time_range in TIME_RANGES}
                for rank in ranks
            ]
    return tables


def render(data: dict[str, Any], built: list[Chart], checks: list[warehouse.CheckResult]) -> str:
    environment = Environment(
        loader=PackageLoader("playlog.report", "templates"),
        autoescape=False,  # noqa: S701 - the output is Markdown, not HTML served to a browser
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )
    environment.filters.update(
        count=count,
        day=format_day,
        hours=format_hours,
        minutes=format_minutes,
        share=charts.format_share,
        thousands=charts.format_int,
        md=escape_markdown,
    )
    return environment.get_template("report.md.j2").render(
        **data,
        charts={chart.name: chart for chart in built},
        checks=checks,
        time_ranges=TIME_RANGES,
        top_items_tables=_top_items_tables(data["top_items"]),
    )


def generate(
    settings: Settings,
    out_dir: Path,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
) -> Path:
    """Write ``README.md`` and its charts to ``out_dir`` and return the path of the report."""
    if not settings.warehouse_path.exists():
        raise NoDataError("There is no warehouse yet. Run `playlog build` first.")
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    try:
        data = collect(connection, settings, date_from, date_to)
        checks = warehouse.run_checks(connection)
    finally:
        connection.close()

    built = build_charts(data)
    images = out_dir / "img"
    images.mkdir(parents=True, exist_ok=True)
    for stale in images.glob("*.svg"):
        stale.unlink()
    for chart in built:
        (images / f"{chart.name}.svg").write_text(chart.svg, encoding="utf-8")

    report = out_dir / "README.md"
    report.write_text(render(data, built, checks), encoding="utf-8")
    logger.debug("report written to %s (%d charts)", report, len(built))
    return report
