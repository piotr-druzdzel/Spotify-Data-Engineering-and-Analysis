from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from playlog import landing, warehouse
from playlog.config import Settings
from playlog.errors import NoDataError, PlaylogError
from playlog.report import build
from tests.factories import at, land_plays, play, stream, track

ImportStreams = Callable[[list[dict[str, Any]]], None]


def week_of_api_plays(settings: Settings) -> None:
    """Two days of listening through the API, with three days in between nobody observed.

    Deliberately full of ties (two artists with as many tracks, two sessions, two contexts
    with one play each): an `order by` without a tie-breaker would show up as a report that
    differs from one run to the next.
    """
    maanam = track(
        "m1",
        name="Kocham Cię, Kochanie Moje",
        artists=("Maanam",),
        release_date="1983",
        precision="year",
        popularity=44,
    )
    enya = track(
        "e1",
        name="Orinoco Flow [1988]",
        artists=("Enya",),
        release_date="1988-10-15",
        popularity=71,
    )
    land_plays(
        settings,
        "2026-01-05 12:00",
        [
            play("2026-01-05 09:00", maanam),
            play("2026-01-05 09:04", enya, context="album"),
            play("2026-01-05 09:08", maanam),
        ],
        after="2026-01-04 12:00",
    )
    land_plays(
        settings,
        "2026-01-09 12:00",
        [play("2026-01-09 10:00", enya, context=None)],
        after="2026-01-08 12:00",
    )


def generate(settings: Settings, tmp_path: Path, **period: date) -> str:
    warehouse.build(settings)
    return build.generate(settings, tmp_path / "report", **period).read_text(encoding="utf-8")


def charts_written(tmp_path: Path) -> set[str]:
    return {file.name for file in (tmp_path / "report" / "img").glob("*.svg")}


# --- the basics ----------------------------------------------------------------------------------


def test_the_report_is_a_markdown_file_next_to_its_charts(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    assert report.startswith("# Listening report\n")
    assert "**5 Jan 2026 – 9 Jan 2026** · 5 days · times in Europe/Warsaw" in report
    assert charts_written(tmp_path) == {
        "listening-clock.svg",
        "timeline.svg",
        "top-artists.svg",
        "release-decades.svg",
        "popularity.svg",
        "sessions.svg",
    }
    for name in charts_written(tmp_path):
        assert f"](img/{name})" in report


def test_headline_numbers_are_the_numbers_in_the_data(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    assert (
        "| 4 | 0.2 h ¹ | 2 | 2 | 2 | 2 |" in report
    )  # plays, time, tracks, artists, days, sessions
    assert "The busiest day seen was 5 Jan 2026: 3 plays" in report
    # Two artists with six minutes each: the tie resolves by plays, then by name.
    assert re.search(
        r"\| 1 \| \[Enya\]\(https://open.spotify.com/artist/artist-enya\) \| 0\.1 h \| 2 \| 1 \|",
        report,
    )
    assert re.search(
        r"\| 2 \| \[Maanam\]\(https://open.spotify.com/artist/artist-maanam\) \| 0\.1 h \| 2 \| 1 \|",
        report,
    )


def test_the_same_data_always_gives_the_same_report(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)

    def snapshot() -> dict[str, bytes]:
        generate(settings, tmp_path)
        return {
            str(f.relative_to(tmp_path)): f.read_bytes()
            for f in (tmp_path / "report").rglob("*")
            if f.is_file()
        }

    first = snapshot()

    for _ in range(5):
        assert snapshot() == first


def test_every_table_row_has_as_many_cells_as_its_header(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)
    library_and_top_items(settings)

    report = generate(settings, tmp_path)

    tables = re.findall(r"(?:^\|.*\n)+", report, flags=re.MULTILINE)
    assert len(tables) >= 6
    for table in tables:
        widths = {len(re.findall(r"(?<!\\)\|", line)) for line in table.splitlines()}
        assert len(widths) == 1, table


def test_a_period_restricts_the_report(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path, date_from=date(2026, 1, 9), date_to=date(2026, 1, 31))

    assert "**9 Jan 2026 – 9 Jan 2026** · 1 day · times in Europe/Warsaw" in report
    assert "| 1 | 0.1 h ¹ | 1 | 1 | 1 | 1 |" in report
    assert "Kocham Cię" not in report


def test_one_of_everything_is_written_in_the_singular(settings: Settings, tmp_path: Path) -> None:
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 09:00", track("t1"))],
        after="2026-01-04 12:00",
    )

    report = generate(settings, tmp_path)
    timeline = (tmp_path / "report" / "img" / "timeline.svg").read_text()

    assert "· 1 day ·" in report
    assert "1 play on 1 day. Busiest: 5 Jan 2026, 1 play." in timeline
    assert "100% of the 1 track were seen exactly once, and none more than 1 time." in report
    for wrong in ("1 days", "1 plays", "1 times", "1 tracks ", "1 artists"):
        assert wrong not in report + timeline


def test_there_is_no_report_without_data(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(NoDataError, match="playlog build"):
        build.generate(settings, tmp_path / "report")

    warehouse.build(settings)
    with pytest.raises(NoDataError, match="no plays"):
        build.generate(settings, tmp_path / "report")

    week_of_api_plays(settings)
    warehouse.build(settings)
    with pytest.raises(NoDataError, match="No plays between"):
        build.generate(
            settings, tmp_path / "report", date_from=date(2030, 1, 1), date_to=date(2030, 12, 31)
        )


def test_a_stale_chart_of_an_earlier_report_is_removed(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)
    images = tmp_path / "report" / "img"
    images.mkdir(parents=True)
    (images / "a-chart-that-no-longer-exists.svg").write_text("<svg/>")

    generate(settings, tmp_path)

    assert not (images / "a-chart-that-no-longer-exists.svg").exists()


def test_the_report_refuses_to_label_numbers_with_settings_they_were_not_built_with(
    settings: Settings, tmp_path: Path
) -> None:
    """Hours and sessions are computed at build time. Changing a setting needs a rebuild."""
    week_of_api_plays(settings)
    warehouse.build(settings)

    for changed in ({"timezone": "Asia/Tokyo"}, {"session_gap_minutes": 5}):
        with pytest.raises(
            PlaylogError, match="built with timezone Europe/Warsaw and a session gap of 30"
        ):
            build.generate(settings.model_copy(update=changed), tmp_path / "report")
    assert not (tmp_path / "report").exists()


# --- names from the data ---------------------------------------------------------------------------


def test_every_title_links_back_to_spotify(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    assert "[Kocham Cię, Kochanie Moje](https://open.spotify.com/track/m1)" in report
    assert "[Orinoco Flow \\[1988\\]](https://open.spotify.com/track/e1)" in report
    assert "come from Spotify" in report


def test_names_cannot_break_or_restyle_the_report(settings: Settings, tmp_path: Path) -> None:
    hostile = [
        track("a", name="Intro \\", artists=("F**k Buttons",)),
        track("b", name="<b>bold</b> `code` ~~gone~~ _x_", artists=("A|B",)),
        track("c", artists=("",)),
    ]
    hostile[2]["name"] = ""  # a track that was taken down can come back without its name
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play(f"2026-01-05 09:0{n}", item) for n, item in enumerate(hostile)],
        after="2026-01-04 12:00",
    )

    report = generate(settings, tmp_path)

    assert "[Intro \\\\](https://open.spotify.com/track/a)" in report  # the link survives
    assert "F\\*\\*k Buttons" in report
    assert "\\<b\\>bold\\</b\\> \\`code\\` \\~\\~gone\\~\\~ \\_x\\_" in report
    assert "A\\|B" in report
    assert "[(no name)](https://open.spotify.com/track/c)" in report
    assert "<b>" not in report


# --- being honest about what was seen ----------------------------------------------------------------


def test_the_report_admits_what_the_pipeline_could_not_see(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    # Two fetches looked back 24 hours each; clipped to the five local days of the report
    # that is 13 + 24 of 120 hours.
    assert (
        "It could vouch for 31% of the period, so every count in this report is a lower bound."
        in report
    )
    assert "**Mind the gaps.**" in report
    assert "The pipeline can vouch for 31% of the period." in report
    assert "came back full" not in report  # neither response was full
    assert "**Listening time is an estimate.**" in report
    assert 'Every play comes from the API\'s "recently played" endpoint' in report


def test_with_gaps_the_report_speaks_of_what_was_seen_and_draws_no_weekend_conclusion(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    assert "were seen exactly once" in report
    assert "The true share of one-off tracks is lower" in report
    assert "A day with music has" not in report  # an average over days we only saw parts of
    assert "fall on a weekend" not in report
    # Monday to Friday: there is no weekend in this period to compare anything with.
    assert "The gaps are not spread evenly" not in report


def test_uneven_gaps_are_spelled_out_instead_of_read_as_habits(
    settings: Settings, tmp_path: Path
) -> None:
    """Weekdays were watched all day, the weekend only on Sunday evening."""
    for day in range(5, 10):  # Monday 5 to Friday 9 January
        land_plays(
            settings,
            f"2026-01-{day:02d} 23:00",
            [play(f"2026-01-{day:02d} 09:00", track(f"t{day}"))],
            after=f"2026-01-{day - 1:02d} 23:00",
        )
    land_plays(
        settings,
        "2026-01-11 22:00",
        [play("2026-01-11 21:00", track("sunday"))],
        after="2026-01-11 18:00",
    )

    report = generate(settings, tmp_path)
    heatmap = (tmp_path / "report" / "img" / "listening-clock.svg").read_text()

    assert "the pipeline observed 100% of the working week and 8% of the weekends" in report
    assert (
        "A hollow cell in the heatmap is an hour that was hardly ever observed, not a quiet one."
        in report
    )
    assert "This data cannot say whether weekends are quieter than weekdays" in report
    assert "hardly ever observed" in heatmap


def test_full_responses_are_named_as_the_reason_for_possible_losses(
    settings: Settings, tmp_path: Path
) -> None:
    start = at("2026-01-05 10:00")
    full = [
        play(start.replace(minute=minute), track(f"t{minute}", duration_ms=60_000))
        for minute in range(50)
    ]
    land_plays(settings, "2026-01-05 12:00", full, after="2026-01-04 12:00")

    report = generate(settings, tmp_path)

    assert "and 1 of its 1 fetch came back full, so earlier plays may have been lost." in report


def test_a_session_that_runs_into_a_blind_spot_is_counted_but_not_measured(
    settings: Settings, tmp_path: Path
) -> None:
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 10:00", track("watched")), play("2026-01-05 11:59", track("cut-off"))],
        after="2026-01-05 09:00",
    )

    report = generate(settings, tmp_path)
    sessions = (tmp_path / "report" / "img" / "sessions.svg").read_text()

    assert "1 complete session by time listened" in sessions
    assert "1 session out of 2 runs into a stretch the pipeline did not observe" in report


def test_the_heatmap_measures_music_per_hour_that_was_watched(
    settings: Settings, tmp_path: Path
) -> None:
    """Fifty one-minute tracks in an hour are fifty minutes of music, not fifty units of anything."""
    week_of_api_plays(settings)

    generate(settings, tmp_path)
    heatmap = (tmp_path / "report" / "img" / "listening-clock.svg").read_text()

    assert "Minutes of music per observed hour" in heatmap
    assert "hardly ever observed" in heatmap
    # No "busiest slot" is named while the history has gaps: it would name the slot that
    # happened to be observed through a full response.
    assert "Most:" not in heatmap


def test_a_complete_history_names_its_busiest_hour(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    # Four Mondays at 19:00 Warsaw time: twice ten minutes, twice nothing. And one other play.
    import_streams(
        [
            stream("2026-01-05 18:30", "a", ms_played=600_000),
            stream("2026-01-12 18:30", "b", ms_played=600_000),
            stream("2026-01-26 07:00", "c", ms_played=60_000),
        ]
    )

    generate(settings, tmp_path)
    heatmap = (tmp_path / "report" / "img" / "listening-clock.svg").read_text()

    # 20 minutes of music in the four Monday-19:00 hours of the period: 5 minutes per hour.
    assert "Most: Mondays at 19:00, 5 min." in heatmap


# --- the privacy export --------------------------------------------------------------------------------


def export_history(import_streams: ImportStreams) -> None:
    streams = []
    for year, plays in ((2024, 3), (2025, 5), (2026, 2)):
        for n in range(plays):
            streams.append(
                stream(
                    f"{year}-03-{n + 1:02d} 18:00",
                    f"t{n}",
                    name=f"Song {n}",
                    artist="Czesław Niemen",
                    shuffle=n % 2 == 0,
                )
            )
    streams.append(stream("2025-06-01 18:00", "skip", ms_played=4_000, reason_end="fwdbtn"))
    import_streams(streams)


def test_a_history_of_several_years_gets_a_yearly_breakdown_and_coarser_columns(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    export_history(import_streams)

    report = generate(settings, tmp_path)

    assert "## Over the years" in report
    assert "| 2025 | 5 | 0.2 h | 5 | 1 | Czesław Niemen (5) |" in report
    assert "Plays per week" in (tmp_path / "report" / "img" / "timeline.svg").read_text()
    assert "Every play comes from the privacy export" in report


def test_a_complete_history_is_reported_without_caveats_about_gaps(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    export_history(import_streams)

    report = generate(settings, tmp_path)
    timeline = (tmp_path / "report" / "img" / "timeline.svg").read_text()
    heatmap = (tmp_path / "report" / "img" / "listening-clock.svg").read_text()

    for caveat in (
        "Mind the gaps",
        "lower bound",
        "Listening time is",
        "were seen",
        "The history has holes",
    ):
        assert caveat not in report
    assert "were played exactly once" in report
    # The first and the last week of an export are not "partly observed".
    assert "observed in full" not in timeline
    assert "hardly ever observed" not in heatmap


def test_the_weekend_share_is_compared_with_the_weekends_of_the_period_itself(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    """Friday to Sunday is two weekend days out of three, not "two days out of seven"."""
    import_streams(
        [
            stream("2026-01-09 18:00", "fri"),
            stream("2026-01-10 18:00", "sat"),
            stream("2026-01-11 18:00", "sun"),
        ]
    )

    report = generate(settings, tmp_path)

    assert (
        "67% of plays fall on a weekend, which makes up 67% of the days in this period." in report
    )


def test_the_export_adds_how_streams_ended(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    export_history(import_streams)

    report = generate(settings, tmp_path)

    assert "9% of the 11 streams were abandoned within 30 seconds" in report
    assert "were played on shuffle" in report
    # A stream of four seconds is not a play, not part of a session, and not listening time.
    assert "| 10 | 0.5 h | 5 | 1 | 10 | 10 |" in report


def test_tracks_without_metadata_get_no_era_chart_but_a_hint(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    export_history(import_streams)

    report = generate(settings, tmp_path)

    assert "release-decades.svg" not in charts_written(tmp_path)
    assert "popularity.svg" not in charts_written(tmp_path)
    assert (
        "The release date is known for 0% of plays. `playlog enrich` asks Spotify for the rest"
        in report
    )
    assert "## How" in report


def test_a_report_from_both_sources_says_which_plays_came_from_where(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    """The export covers January; the API adds February, and one full fetch from inside January."""
    import_streams([stream(f"2026-01-{day:02d} 18:00", f"e{day}") for day in range(1, 31)])
    inside = at("2026-01-15 10:00")
    land_plays(
        settings,
        "2026-01-15 12:00",
        [play(inside.replace(minute=m), track(f"x{m}", duration_ms=60_000)) for m in range(50)],
        after="2026-01-14 12:00",
    )
    later = at("2026-02-10 10:00")
    land_plays(
        settings,
        "2026-02-10 12:00",
        [
            play(later.replace(minute=m), track(f"f{m}", duration_ms=60_000), context="album")
            for m in range(25)
        ],
        after="2026-02-09 12:00",
    )

    report = generate(settings, tmp_path)
    context = (tmp_path / "report" / "img" / "context.svg").read_text()

    assert "**Sources.** 30 plays come from the privacy export and 25 from the API." in report
    assert "Partly estimated" in report
    # The full fetch of 15 January lies inside the export: nothing can have been lost there.
    assert "came back full" not in report
    # The split by context describes the API's plays only, and says so.
    assert "for the 25 plays the API reported. Album: 100%." in context


def test_a_handful_of_api_plays_is_not_split_by_context(settings: Settings, tmp_path: Path) -> None:
    week_of_api_plays(settings)

    generate(settings, tmp_path)

    assert "context.svg" not in charts_written(tmp_path)


def test_more_than_four_contexts_fold_into_everything_else(
    settings: Settings, tmp_path: Path
) -> None:
    start = at("2026-01-05 09:00")
    contexts = (
        ["playlist"] * 10
        + ["album"] * 6
        + ["artist"] * 4
        + ["show"] * 2
        + ["collection"] * 1
        + [None] * 1
    )
    land_plays(
        settings,
        "2026-01-05 12:00",
        [
            play(start.replace(minute=n), track(f"t{n}", duration_ms=60_000), context=c)
            for n, c in enumerate(contexts)
        ],
        after="2026-01-04 12:00",
    )

    generate(settings, tmp_path)
    context = (tmp_path / "report" / "img" / "context.svg").read_text()

    assert "Playlist" in context
    assert "Everything else" in context
    assert "show" not in context


def test_a_session_across_midnight_belongs_to_both_days(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    # Warsaw is an hour ahead of UTC in winter: 22:40 UTC is 23:40 on New Year's Eve.
    import_streams(
        [stream(f"2025-12-31 22:{m}:00", f"a{m}", ms_played=600_000) for m in (40, 50)]
        + [stream(f"2025-12-31 23:{m}:00", f"b{m}", ms_played=600_000) for m in ("00", "10", "20")]
        + [stream("2026-01-03 12:00", "later")]
    )

    report = generate(settings, tmp_path, date_from=date(2026, 1, 1), date_to=date(2026, 1, 1))

    assert "| 3 | 0.5 h | 3 | 1 | 1 | 1 |" in report  # three plays, and the one session they are in


def test_a_track_of_unknown_length_does_not_break_the_report(
    settings: Settings, tmp_path: Path
) -> None:
    no_length = track("t1", artists=("Nobody",))
    del no_length["duration_ms"]
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 09:00", no_length)],
        after="2026-01-04 12:00",
    )

    report = generate(settings, tmp_path)

    assert "| 1 | 0.0 h | 1 | 1 | 1 | 1 |" in report
    assert "[Nobody](https://open.spotify.com/artist/artist-nobody) | 0.0 h | 1 | 1 |" in report


def test_export_tracks_without_an_artist_do_not_break_the_report(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    import_streams(
        [stream("2026-01-05 18:00", "t1", artist=None), stream("2026-01-06 18:00", "t2", artist="")]
    )

    report = generate(settings, tmp_path)

    assert "## Who" in report
    assert "top-artists.svg" not in charts_written(tmp_path)


# --- snapshots ----------------------------------------------------------------------------------------


def library_and_top_items(settings: Settings) -> None:
    def land(
        dataset: str,
        path: str,
        payload: dict[str, Any],
        fetched_at: str = "2026-12-20 08:00",
        **extra: Any,
    ) -> None:
        landing.write_response(
            settings.raw_dir / "api",
            dataset=dataset,
            fetched_at=at(fetched_at),
            path=path,
            payload=payload,
            **extra,
        )

    for time_range, names in (("short_term", ["Now", "Also now"]), ("long_term", ["All year"])):
        land(
            "top_items",
            "/me/top/tracks",
            {
                "items": [
                    track(name.lower().replace(" ", "-"), name=name, artists=("Hania Rani",))
                    for name in names
                ]
            },
            params={"time_range": time_range, "limit": 50},
            suffix=f"tracks_{time_range}",
        )
    land(
        "top_items",
        "/me/top/artists",
        {"items": [{"id": "hr", "name": "Hania Rani"}]},
        params={"time_range": "medium_term", "limit": 50},
        suffix="artists_medium_term",
    )
    # A later run that was interrupted after its first list: the other lists stay as they were.
    land(
        "top_items",
        "/me/top/tracks",
        {"items": [track("newer", name="Newer", artists=("Hania Rani",))]},
        fetched_at="2026-12-22 08:00",
        params={"time_range": "short_term", "limit": 50},
        suffix="tracks_short_term",
    )
    land(
        "saved_tracks",
        "/me/tracks",
        {
            "total": 3,
            "items": [
                {
                    "added_at": "2019-05-01T08:00:00Z",
                    "track": track("s1", release_date="1975", precision="year"),
                },
                {
                    "added_at": "2019-07-01T08:00:00Z",
                    "track": track("s2", release_date="1985", precision="year"),
                },
                {
                    "added_at": "2026-02-01T08:00:00Z",
                    "track": track("s3", release_date="2025-01-01"),
                },
            ],
        },
        params={"limit": 50, "offset": 0},
    )


def test_spotifys_own_ranking_is_shown_side_by_side_per_time_range(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)
    library_and_top_items(settings)

    report = generate(settings, tmp_path)

    assert "## Spotify's own ranking" in report
    assert "Latest snapshot: 22 Dec 2026." in report
    assert "| # | Last 4 weeks | Last 6 months | Last year |" in report
    # Each list comes from its own latest snapshot: the newer short-term list does not blank
    # out the long-term one that the interrupted run never fetched.
    assert (
        "| 1 | [Newer](https://open.spotify.com/track/newer) · Hania Rani |  | [All year](https://open.spotify.com/track/all-year) · Hania Rani |"
        in report
    )
    assert "Also now" not in report
    assert "| 1 |  | [Hania Rani](https://open.spotify.com/artist/hr) |  |" in report


def test_the_library_is_summarised_by_the_year_tracks_were_saved(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)
    library_and_top_items(settings)

    report = generate(settings, tmp_path)

    assert "## The library" in report
    assert "| 2019 | 2 | 1980 |" in report
    assert "| 2026 | 1 | 2025 |" in report
    assert "library.svg" in charts_written(tmp_path)


def test_optional_sections_stay_away_when_there_is_nothing_to_show(
    settings: Settings, tmp_path: Path
) -> None:
    week_of_api_plays(settings)

    report = generate(settings, tmp_path)

    for heading in (
        "## Over the years",
        "## Spotify's own ranking",
        "## The library",
        "## Then and now",
    ):
        assert heading not in report
    assert "Reconciliation with the 2022 database" not in report


# --- small things ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("span_days", "grain"), [(1, "day"), (125, "day"), (126, "week"), (900, "week"), (901, "month")]
)
def test_the_timeline_gets_coarser_as_the_period_gets_longer(span_days: int, grain: str) -> None:
    assert build._grain(span_days) == grain


def test_a_period_of_many_years_is_drawn_by_month(
    settings: Settings, tmp_path: Path, import_streams: ImportStreams
) -> None:
    import_streams([stream(f"{year}-06-15 18:00", f"t{year}") for year in range(2020, 2027)])

    generate(settings, tmp_path)
    timeline = (tmp_path / "report" / "img" / "timeline.svg").read_text()

    assert "Plays per month" in timeline
    assert "Busiest: June 2020, 1 play." in timeline
    assert ">2021<" in timeline  # years on the axis


def test_time_buckets_are_labelled_where_a_new_month_or_year_begins() -> None:
    days = [
        date(2022, 12, 30),
        date(2022, 12, 31),
        date(2023, 1, 1),
        date(2023, 1, 2),
        date(2023, 2, 1),
    ]
    months = [date(2024, 11, 1), date(2024, 12, 1), date(2025, 1, 1), date(2025, 2, 1)]

    assert build._bucket_labels(days, "day") == ["Dec 2022", "", "Jan", "", "Feb"]
    assert build._bucket_labels(months, "month") == ["2024", "", "2025", ""]


@pytest.mark.parametrize(
    ("minutes", "expected"),
    [
        (0.4, "0 min"),
        (36.1, "36 min"),
        (59.6, "1 h 00 min"),
        (60, "1 h 00 min"),
        (359.3, "5 h 59 min"),
    ],
)
def test_durations_read_naturally(minutes: float, expected: str) -> None:
    assert build.format_minutes(minutes) == expected


@pytest.mark.parametrize(
    ("number", "expected"),
    [(0, "0 plays"), (1, "1 play"), (2, "2 plays"), (2194, "2,194 plays")],
)
def test_a_count_agrees_with_its_noun(number: int, expected: str) -> None:
    assert build.count(number, "play") == expected
    assert build.count(1, "fetch", "fetches") == "1 fetch"
    assert build.count(3, "fetch", "fetches") == "3 fetches"
