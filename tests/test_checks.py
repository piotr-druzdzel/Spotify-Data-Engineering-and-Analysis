"""A data-quality check is only worth having if it can fail. Each one is proven to."""

from __future__ import annotations

import pytest

from playlog import warehouse
from playlog.config import Settings
from tests.factories import land_plays, play, track

# check name -> SQL that breaks exactly the rule the check guards
VIOLATIONS = {
    "plays_have_a_unique_key": "insert into fct_plays select * from fct_plays limit 1",
    "plays_have_required_fields": "update fct_plays set session_id = null",
    "plays_are_not_reported_twice": (
        "insert into fct_plays by name "
        "select * replace (ended_at + interval 2 second as ended_at) from fct_plays limit 1"
    ),
    "raw_responses_are_distinct": (
        "insert into raw.api_responses by name "
        "select * replace (fetched_at + interval 1 day as fetched_at) from raw.api_responses limit 1"
    ),
    "observed_intervals_do_not_overlap": (
        "insert into observed_intervals select observed_from, observed_until from observed_intervals limit 1"
    ),
    "plays_are_not_in_the_future": "update fct_plays set ended_at = now() + interval 2 day",
    "plays_reference_a_known_track": "delete from dim_tracks where track_id = 't1'",
    "tracks_have_a_unique_id": "insert into dim_tracks select * from dim_tracks limit 1",
    "tracks_have_a_name_and_an_artist": "update dim_tracks set artist_name = null",
    "track_metadata_is_plausible": "update dim_tracks set release_year = 1492",
    "listened_time_is_within_bounds": "update fct_plays set listened_ms = 86400000",
    "sessions_account_for_every_play": "delete from fct_sessions",
    "legacy_rows_are_all_recovered": (
        "insert into raw.legacy_played_tracks values "
        "('A lost song', 'Someone', timestamptz '2022-12-10 10:00:00+00', date '2022-12-10')"
    ),
}


@pytest.fixture
def healthy(settings: Settings) -> Settings:
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 10:00", track("t1")), play("2026-01-05 10:03", track("t2"))],
    )
    warehouse.build(settings)
    return settings


def failed_checks(settings: Settings, corruption: str | None = None) -> set[str]:
    connection = warehouse.connect(settings.warehouse_path)
    try:
        if corruption:
            connection.execute(corruption)
        return {result.name for result in warehouse.run_checks(connection) if not result.passed}
    finally:
        connection.close()


def test_healthy_data_passes_every_check(healthy: Settings) -> None:
    assert failed_checks(healthy) == set()


def test_an_empty_warehouse_passes_every_check(settings: Settings) -> None:
    warehouse.build(settings)

    assert failed_checks(settings) == set()


@pytest.mark.parametrize(("check", "corruption"), VIOLATIONS.items(), ids=VIOLATIONS.keys())
def test_a_check_fails_when_its_rule_is_broken(
    healthy: Settings, check: str, corruption: str
) -> None:
    assert check in failed_checks(healthy, corruption)


def test_every_check_has_a_test_that_makes_it_fail() -> None:
    assert {name for name, _ in warehouse.sql_files("checks")} == set(VIOLATIONS)


def test_a_failed_check_reports_how_many_rows_and_shows_a_few(healthy: Settings) -> None:
    connection = warehouse.connect(healthy.warehouse_path)
    connection.execute("update dim_tracks set duration_ms = -5")

    results = {result.name: result for result in warehouse.run_checks(connection)}
    connection.close()

    broken = results["track_metadata_is_plausible"]
    assert not broken.passed
    assert broken.violations == 2
    assert len(broken.sample) == 2


@pytest.mark.parametrize(
    "corruption",
    [
        "update fct_plays set counts_as_play = null",
        # a stream too short to be a play must not belong to a session
        "update fct_plays set counts_as_play = false",
    ],
)
def test_the_required_fields_check_covers_the_play_flag_and_its_session(
    healthy: Settings, corruption: str
) -> None:
    assert "plays_have_required_fields" in failed_checks(healthy, corruption)


def test_two_responses_with_the_same_plays_but_another_cursor_are_not_duplicates(
    settings: Settings,
) -> None:
    """The same question asked twice with nothing played in between: legitimate, and common."""
    plays = [play("2026-01-05 10:00", track("t1"))]
    land_plays(settings, "2026-01-05 12:00", plays, after="2026-01-04 12:00")
    land_plays(settings, "2026-01-05 12:10", plays, after="2026-01-04 12:10")
    warehouse.build(settings)

    assert failed_checks(settings) == set()
