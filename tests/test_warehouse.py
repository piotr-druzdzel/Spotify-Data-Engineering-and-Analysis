"""The SQL models, tested through their behaviour: land raw data, build, look at the tables."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import duckdb
import pytest

from playlog import landing, warehouse
from playlog.config import Settings
from tests.conftest import one, rows
from tests.factories import at, land_plays, play, stream, track

Build = Callable[..., duckdb.DuckDBPyConnection]
ImportStreams = Callable[[list[dict[str, Any]]], None]


def land(
    settings: Settings, dataset: str, path: str, payload: dict[str, Any], **extra: Any
) -> None:
    landing.write_response(
        settings.raw_dir / "api",
        dataset=dataset,
        fetched_at=at(extra.pop("fetched_at", "2026-12-23 09:00")),
        path=path,
        params=extra.pop("params", {}),
        payload=payload,
        **extra,
    )


# --- building -----------------------------------------------------------------------------------


def test_a_project_without_any_data_builds_an_empty_warehouse(settings: Settings) -> None:
    counts = warehouse.build(settings)

    assert counts["fct_plays"] == 0
    assert counts["dim_tracks"] == 0
    assert set(counts) >= {
        "raw.api_responses",
        "raw.export_streams",
        "fct_sessions",
        "observed_intervals",
    }


def test_every_connection_works_in_utc_whatever_the_machine_is_set_to() -> None:
    connection = warehouse.connect()

    assert one(connection, "select current_setting('TimeZone')") == "UTC"


def test_a_failed_build_keeps_the_previous_warehouse(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("t1"))])
    warehouse.build(settings)
    good_models = warehouse.sql_files("models")
    monkeypatch.setattr(
        warehouse,
        "sql_files",
        lambda kind: [*good_models, ("99_broken", "select * from a_table_that_does_not_exist")],
    )

    with pytest.raises(duckdb.Error):
        warehouse.build(settings)

    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    assert one(connection, "select count(*) from fct_plays") == 1
    connection.close()
    assert not list(settings.warehouse_path.parent.glob("*.building"))


# --- plays from the API -------------------------------------------------------------------------


def test_overlapping_responses_lose_nothing_and_duplicate_nothing(
    settings: Settings, built: Build
) -> None:
    """The bug of the 2022 loader: one known play in a batch made it drop the whole batch."""
    first, second, third = (
        play("2026-01-05 10:00", track("t1")),
        play("2026-01-05 10:03", track("t2")),
        play("2026-01-05 10:06", track("t3")),
    )
    land_plays(settings, "2026-01-05 10:05", [first, second])
    land_plays(settings, "2026-01-05 10:10", [second, third])  # overlaps with the first response

    plays = rows(built(), "select track_id from fct_plays order by ended_at")

    assert [row["track_id"] for row in plays] == ["t1", "t2", "t3"]


def test_the_first_sighting_of_a_play_is_the_one_that_is_kept(
    settings: Settings, built: Build
) -> None:
    same_play = play("2026-01-05 10:00", track("t1"))
    land_plays(settings, "2026-01-06 08:00", [same_play])
    land_plays(settings, "2026-01-05 12:00", [same_play])

    assert one(built(), "select first_fetched_at from stg_recently_played") == at(
        "2026-01-05 12:00"
    )


def test_the_same_track_played_twice_is_two_plays(settings: Settings, built: Build) -> None:
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 10:00", track("t1")), play("2026-01-05 10:03", track("t1"))],
    )

    connection = built()

    assert one(connection, "select count(*) from fct_plays") == 2
    assert one(connection, "select count(*) from dim_tracks") == 1


def test_the_context_a_play_was_started_from_is_kept(settings: Settings, built: Build) -> None:
    land_plays(
        settings,
        "2026-01-05 12:00",
        [
            play("2026-01-05 10:00", track("t1"), context="album"),
            play("2026-01-05 10:03", track("t2"), context=None),
        ],
    )

    contexts = rows(built(), "select context_type from fct_plays order by ended_at")

    assert [row["context_type"] for row in contexts] == ["album", None]


# --- the track dimension ------------------------------------------------------------------------


def test_the_artist_is_the_artist_of_the_track_not_of_the_album(
    settings: Settings, built: Build
) -> None:
    """In 2022 a compilation made 'Various Artists' the most played artist."""
    compilation = track(
        "t1", artists=("Maanam",), album_artist="Various Artists", album_type="compilation"
    )
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", compilation)])

    (row,) = rows(
        built(), "select artist_name, artist_id, album_artist_name, album_type from dim_tracks"
    )

    assert row == {
        "artist_name": "Maanam",
        "artist_id": "artist-maanam",
        "album_artist_name": "Various Artists",
        "album_type": "compilation",
    }


def test_every_credited_artist_is_kept_in_order(settings: Settings, built: Build) -> None:
    duet = track("t1", artists=("Felix Jaehn", "Jasmine Thompson"))
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", duet)])

    (row,) = rows(built(), "select artist_name, artist_names from dim_tracks")

    assert row == {
        "artist_name": "Felix Jaehn",
        "artist_names": ["Felix Jaehn", "Jasmine Thompson"],
    }


@pytest.mark.parametrize(
    ("release_date", "precision", "expected_date", "expected_year"),
    [
        ("1977-02-04", "day", date(1977, 2, 4), 1977),
        ("1977-02", "month", date(1977, 2, 1), 1977),
        ("1977", "year", date(1977, 1, 1), 1977),
        ("0000", "year", None, None),  # how Spotify writes "unknown"
        ("not-a-date", "day", None, None),
    ],
)
def test_a_release_date_is_read_according_to_its_precision(
    settings: Settings,
    built: Build,
    release_date: str,
    precision: str,
    expected_date: date | None,
    expected_year: int | None,
) -> None:
    item = track("t1", release_date=release_date, precision=precision)
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", item)])

    (row,) = rows(built(), "select release_date, release_year from dim_tracks")

    assert row == {"release_date": expected_date, "release_year": expected_year}


def test_the_most_recent_metadata_of_a_track_wins(settings: Settings, built: Build) -> None:
    land_plays(
        settings, "2025-01-05 12:00", [play("2025-01-05 10:00", track("t1", name="Old title"))]
    )
    land_plays(
        settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("t1", name="New title"))]
    )

    assert one(built(), "select track_name from dim_tracks") == "New title"


def test_a_popularity_score_survives_the_api_dropping_the_field(
    settings: Settings, built: Build
) -> None:
    """Spotify has announced the removal of `popularity`: a response without it must not erase
    the scores collected before."""
    land_plays(settings, "2023-01-05 12:00", [play("2023-01-05 10:00", track("t1", popularity=61))])
    land_plays(
        settings, "2026-12-05 12:00", [play("2026-12-05 10:00", track("t1", popularity=None))]
    )

    (row,) = rows(built(), "select popularity, popularity_observed_at from dim_tracks")

    assert row == {"popularity": 61, "popularity_observed_at": at("2023-01-05 12:00")}


def test_track_objects_from_every_endpoint_feed_the_dimension(
    settings: Settings, built: Build
) -> None:
    land(
        settings,
        "top_items",
        "/me/top/tracks",
        {"items": [track("from-top")]},
        suffix="tracks_short_term",
    )
    land(
        settings,
        "top_items",
        "/me/top/artists",
        {"items": [{"id": "a1", "name": "An artist"}]},
        suffix="artists",
    )
    land(
        settings,
        "saved_tracks",
        "/me/tracks",
        {"items": [{"added_at": "2024-05-01T08:00:00Z", "track": track("from-library")}]},
    )
    land(settings, "tracks", "/tracks", {"tracks": [track("from-lookup"), None]})

    ids = rows(built(), "select track_id from dim_tracks order by track_id")

    assert [row["track_id"] for row in ids] == ["from-library", "from-lookup", "from-top"]


# --- local time ---------------------------------------------------------------------------------


def test_hours_and_weekdays_are_those_of_the_listener(settings: Settings, built: Build) -> None:
    land_plays(
        settings,
        "2026-04-01 12:00",
        [
            play("2026-01-15 23:30", track("winter")),  # already Friday the 16th in Warsaw (UTC+1)
            play(
                "2026-03-29 01:30", track("summer")
            ),  # 03:30, an hour after the clocks went forward
        ],
    )

    local = rows(
        built(),
        "select track_id, local_date, local_hour, local_isodow from fct_plays order by ended_at",
    )

    assert local == [
        {"track_id": "winter", "local_date": date(2026, 1, 16), "local_hour": 0, "local_isodow": 5},
        {"track_id": "summer", "local_date": date(2026, 3, 29), "local_hour": 3, "local_isodow": 7},
    ]


def test_the_result_does_not_depend_on_the_timezone_of_the_computer(
    settings: Settings, built: Build, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    land_plays(settings, "2026-01-16 12:00", [play("2026-01-15 23:30", track("t1"))])

    try:
        (row,) = rows(built(), "select ended_at, local_ended_at from fct_plays")
    finally:
        monkeypatch.undo()
        time.tzset()

    assert row["ended_at"] == at("2026-01-15 23:30")
    assert row["local_ended_at"] == datetime(2026, 1, 16, 0, 30)  # noqa: DTZ001 - local wall clock


# --- time listened --------------------------------------------------------------------------------


def test_time_listened_is_the_track_length_capped_by_the_time_that_passed(
    settings: Settings, built: Build
) -> None:
    three_minutes = 180_000
    land_plays(
        settings,
        "2026-01-05 13:00",
        [
            play("2026-01-05 10:00:00", track("first", duration_ms=three_minutes)),
            play("2026-01-05 10:03:00", track("back-to-back", duration_ms=three_minutes)),
            play("2026-01-05 10:04:00", track("cut-short", duration_ms=three_minutes)),
            play("2026-01-05 12:00:00", track("after-a-pause", duration_ms=three_minutes)),
        ],
    )

    listened = rows(
        built(),
        "select track_id, listened_ms, listened_ms_is_estimate, started_at from fct_plays order by ended_at",
    )

    assert [(row["track_id"], row["listened_ms"]) for row in listened] == [
        ("first", 180_000),
        ("back-to-back", 180_000),
        ("cut-short", 60_000),  # only a minute passed since the previous play ended
        ("after-a-pause", 180_000),
    ]
    assert all(row["listened_ms_is_estimate"] for row in listened)
    assert listened[2]["started_at"] == at("2026-01-05 10:03:00")


# --- sessions -------------------------------------------------------------------------------------


def session_plays(connection: duckdb.DuckDBPyConnection) -> list[list[str]]:
    grouped = rows(
        connection,
        "select list(track_id order by ended_at) as tracks from fct_plays group by session_id order by min(ended_at)",
    )
    return [row["tracks"] for row in grouped]


def test_a_pause_longer_than_the_gap_starts_a_new_session(settings: Settings, built: Build) -> None:
    land_plays(
        settings,
        "2026-01-05 13:00",
        [
            play("2026-01-05 10:00:00", track("a")),
            play("2026-01-05 10:03:00", track("b")),
            # starts at 10:33:00, exactly 30 minutes after "b" ended: still the same session
            play("2026-01-05 10:36:00", track("c")),
            # starts at 11:06:01, 30 minutes and one second after "c" ended: a new one
            play("2026-01-05 11:09:01", track("d")),
        ],
    )

    assert session_plays(built()) == [["a", "b", "c"], ["d"]]


def test_the_session_gap_is_configurable(settings: Settings, built: Build) -> None:
    impatient = settings.model_copy(update={"session_gap_minutes": 5})
    land_plays(
        settings,
        "2026-01-05 13:00",
        [play("2026-01-05 10:00", track("a")), play("2026-01-05 10:10", track("b"))],
    )

    assert session_plays(built()) == [["a", "b"]]
    assert session_plays(built(impatient)) == [["a"], ["b"]]


def test_a_session_sums_up_its_plays(settings: Settings, built: Build) -> None:
    land_plays(
        settings,
        "2026-01-05 13:00",
        [
            play("2026-01-05 10:00", track("a", artists=("One",), duration_ms=120_000)),
            play("2026-01-05 10:03", track("b", artists=("Two",), duration_ms=180_000)),
            play("2026-01-05 10:06", track("a", artists=("One",), duration_ms=120_000)),
        ],
    )

    (session,) = rows(built(), "select * from fct_sessions")

    assert session["plays"] == 3
    assert session["tracks"] == 2
    assert session["artists"] == 2
    assert session["listened_ms"] == 120_000 + 180_000 + 120_000
    assert session["started_at"] == at("2026-01-05 09:58")
    assert session["ended_at"] == at("2026-01-05 10:06")
    assert session["local_started_at"] == datetime(2026, 1, 5, 10, 58)  # noqa: DTZ001


# --- the privacy export ---------------------------------------------------------------------------


def test_the_export_wins_where_it_overlaps_with_the_api(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [stream("2026-01-05 10:00", "t1", ms_played=45_000), stream("2026-01-05 10:05", "t2")]
    )
    land_plays(
        settings,
        "2026-01-06 12:00",
        [
            play("2026-01-05 10:00", track("t1")),  # inside the export's period: already counted
            play("2026-01-05 10:02", track("api-only")),  # inside it too: the export is complete
            play("2026-01-06 09:00", track("t3")),  # after the export ends: only the API knows
        ],
    )

    plays = rows(
        built(),
        "select track_id, source, listened_ms, listened_ms_is_estimate from fct_plays order by ended_at",
    )

    assert plays == [
        {
            "track_id": "t1",
            "source": "export",
            "listened_ms": 45_000,
            "listened_ms_is_estimate": False,
        },
        {
            "track_id": "t2",
            "source": "export",
            "listened_ms": 180_000,
            "listened_ms_is_estimate": False,
        },
        {
            "track_id": "t3",
            "source": "api",
            "listened_ms": 180_000,
            "listened_ms_is_estimate": True,
        },
    ]


def test_a_stream_counts_as_a_play_from_thirty_seconds(
    built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream("2026-01-05 10:00", "skipped", ms_played=29_999),
            stream("2026-01-05 10:01", "counted", ms_played=30_000),
        ]
    )

    plays = rows(built(), "select track_id, counts_as_play from fct_plays order by ended_at")

    assert plays == [
        {"track_id": "skipped", "counts_as_play": False},
        {"track_id": "counted", "counts_as_play": True},
    ]


def test_podcasts_and_exact_repeats_are_left_out_of_the_export_streams(
    built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream("2026-01-05 10:00", "t1", ms_played=1_000),
            stream("2026-01-05 10:00", "t1", ms_played=200_000),  # same track, same second
            stream("2026-01-05 10:00", "t2", ms_played=5_000),  # another track in that second
            stream("2026-01-05 11:00", None, spotify_episode_uri="spotify:episode:e1"),
        ]
    )

    streams = rows(built(), "select track_id, ms_played from stg_export_streams order by track_id")

    assert streams == [
        {"track_id": "t1", "ms_played": 200_000},
        {"track_id": "t2", "ms_played": 5_000},
    ]


def test_a_track_known_only_from_the_export_has_a_name_but_no_metadata_yet(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream(
                "2026-01-05 10:00",
                "t1",
                name="Sen o Warszawie",
                artist="Czesław Niemen",
                album="Niemen Enigmatic",
            )
        ]
    )

    (before,) = rows(
        built(),
        "select track_name, artist_name, artist_names, duration_ms, has_catalog_metadata from dim_tracks",
    )
    assert before == {
        "track_name": "Sen o Warszawie",
        "artist_name": "Czesław Niemen",
        "artist_names": ["Czesław Niemen"],
        "duration_ms": None,
        "has_catalog_metadata": False,
    }

    land(
        settings,
        "tracks",
        "/tracks",
        {"tracks": [track("t1", name="Sen o Warszawie", duration_ms=213_000)]},
    )
    (after,) = rows(built(), "select duration_ms, has_catalog_metadata from dim_tracks")
    assert after == {"duration_ms": 213_000, "has_catalog_metadata": True}


def test_how_a_stream_started_and_ended_is_carried_into_the_fact_table(
    built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream(
                "2026-01-05 10:00",
                "t1",
                shuffle=True,
                offline=True,
                reason_end="fwdbtn",
                incognito_mode=True,
            )
        ]
    )

    (row,) = rows(
        built(), "select is_shuffle, is_offline, is_incognito, reason_end, platform from fct_plays"
    )

    assert row == {
        "is_shuffle": True,
        "is_offline": True,
        "is_incognito": True,
        "reason_end": "fwdbtn",
        "platform": "iOS 17.1 (iPhone14,2)",
    }


# --- what the pipeline could and could not see -----------------------------------------------------


def fifty_plays(first_end: str) -> list[dict[str, Any]]:
    start = at(first_end)
    return [
        play(start.replace(minute=minute), track(f"t{minute}", duration_ms=60_000))
        for minute in range(50)
    ]


def test_a_full_response_only_vouches_for_the_time_since_its_oldest_play(
    settings: Settings, built: Build
) -> None:
    land_plays(
        settings, "2026-01-05 12:00", fifty_plays("2026-01-05 10:00"), after="2026-01-04 12:00"
    )

    (window,) = rows(
        built(), "select items, is_saturated, observed_from, observed_until from fetch_windows"
    )

    assert window == {
        "items": 50,
        "is_saturated": True,
        "observed_from": at("2026-01-05 09:59"),  # when the oldest of the 50 plays started
        "observed_until": at("2026-01-05 12:00"),
    }


def test_a_response_with_room_to_spare_vouches_for_everything_since_the_cursor(
    settings: Settings, built: Build
) -> None:
    land_plays(
        settings, "2026-01-05 12:00", fifty_plays("2026-01-05 10:00")[:49], after="2026-01-04 12:00"
    )

    (window,) = rows(built(), "select is_saturated, observed_from from fetch_windows")

    assert window == {"is_saturated": False, "observed_from": at("2026-01-04 12:00")}


def test_fullness_is_judged_by_the_limit_the_response_itself_reports(
    settings: Settings, built: Build
) -> None:
    """Twenty items are a full response when the request used the API's default limit of 20."""
    land_plays(
        settings,
        "2026-01-05 12:00",
        fifty_plays("2026-01-05 10:00")[:20],
        limit=20,
        after="2026-01-04 12:00",
    )

    (window,) = rows(
        built(), "select is_saturated, observed_from, observed_until from fetch_windows"
    )

    # With a limit below 50 the API returns the OLDEST plays after the cursor, so a full page
    # vouches for nothing after its newest item either. Seen in the 2022 data.
    assert window == {
        "is_saturated": True,
        "observed_from": at("2026-01-05 09:59"),
        "observed_until": at("2026-01-05 10:19"),
    }


def test_a_request_without_a_cursor_only_vouches_for_what_it_returned(
    settings: Settings, built: Build
) -> None:
    land_plays(
        settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("t1", duration_ms=60_000))]
    )

    assert one(built(), "select observed_from from fetch_windows") == at("2026-01-05 09:59")


def test_overlapping_and_touching_windows_merge_into_one_observed_stretch(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    one_play = [play("2026-01-05 10:00", track("t1"))]
    land_plays(settings, "2026-01-02 00:00", one_play, after="2026-01-01 00:00")
    land_plays(settings, "2026-01-02 12:00", one_play, after="2026-01-01 12:00")  # overlaps
    land_plays(settings, "2026-01-03 12:00", one_play, after="2026-01-02 12:00")  # touches
    land_plays(settings, "2026-01-10 00:00", one_play, after="2026-01-09 00:00")  # a week later
    land_plays(settings, "2026-01-09 18:00", one_play, after="2026-01-09 06:00")  # inside it
    import_streams([stream("2025-06-01 08:00", "x"), stream("2025-06-30 20:00", "y")])

    intervals = rows(
        built(), "select observed_from, observed_until from observed_intervals order by 1"
    )

    assert intervals == [
        # The export: its first and last day as whole days in Warsaw (UTC+2 in June).
        {"observed_from": at("2025-05-31 22:00"), "observed_until": at("2025-06-30 22:00")},
        {"observed_from": at("2026-01-01 00:00"), "observed_until": at("2026-01-03 12:00")},
        {"observed_from": at("2026-01-09 00:00"), "observed_until": at("2026-01-10 00:00")},
    ]


# --- snapshots --------------------------------------------------------------------------------------


def test_top_items_are_ranked_in_the_order_spotify_returned_them(
    settings: Settings, built: Build
) -> None:
    land(
        settings,
        "top_items",
        "/me/top/tracks",
        {"items": [track("gold", name="Gold"), track("silver", name="Silver")], "offset": 0},
        params={"time_range": "long_term", "limit": 50},
        suffix="tracks_long_term",
    )
    land(
        settings,
        "top_items",
        "/me/top/artists",
        {"items": [{"id": "a1", "name": "Maanam"}], "offset": 10},
        params={"time_range": "short_term", "limit": 50},
        suffix="artists_short_term",
    )

    items = rows(
        built(),
        "select item_type, time_range, rank, item_id, item_name, artist_name from stg_top_items order by item_type, rank",
    )

    assert items == [
        {
            "item_type": "artists",
            "time_range": "short_term",
            "rank": 11,
            "item_id": "a1",
            "item_name": "Maanam",
            "artist_name": None,
        },
        {
            "item_type": "tracks",
            "time_range": "long_term",
            "rank": 1,
            "item_id": "gold",
            "item_name": "Gold",
            "artist_name": "Artist",
        },
        {
            "item_type": "tracks",
            "time_range": "long_term",
            "rank": 2,
            "item_id": "silver",
            "item_name": "Silver",
            "artist_name": "Artist",
        },
    ]


def test_only_the_latest_snapshot_describes_the_library(settings: Settings, built: Build) -> None:
    def saved(track_id: str, added: str) -> dict[str, Any]:
        return {"added_at": added, "track": track(track_id)}

    land(
        settings,
        "saved_tracks",
        "/me/tracks",
        {"items": [saved("removed-since", "2020-01-01T00:00:00Z")]},
        fetched_at="2025-01-01 00:00",
    )
    for page, item in enumerate(
        [saved("kept", "2021-03-04T05:06:07Z"), saved("new", "2026-02-02T00:00:00Z")]
    ):
        land(
            settings,
            "saved_tracks",
            "/me/tracks",
            {"items": [item]},
            fetched_at="2026-12-01 00:00",
            suffix=f"page-{page:04d}",
        )

    library = rows(built(), "select track_id, added_at from stg_saved_tracks order by added_at")

    assert library == [
        {"track_id": "kept", "added_at": at("2021-03-04 05:06:07")},
        {"track_id": "new", "added_at": at("2026-02-02 00:00")},
    ]


# --- what the review of this pipeline found ----------------------------------------------------


def test_an_empty_response_vouches_for_the_silence_since_its_cursor(
    settings: Settings, built: Build
) -> None:
    land_plays(settings, "2026-01-05 12:00", [], after="2026-01-04 12:00")

    (window,) = rows(
        built(), "select items, is_saturated, observed_from, observed_until from fetch_windows"
    )

    assert window == {
        "items": 0,
        "is_saturated": False,
        "observed_from": at("2026-01-04 12:00"),
        "observed_until": at("2026-01-05 12:00"),
    }


def test_a_window_inside_another_does_not_end_the_merged_stretch_early(
    settings: Settings, built: Build
) -> None:
    """The merge has to remember the furthest end seen so far, not just the previous window's."""
    one_play = [play("2026-01-05 10:00", track("t1"))]
    land_plays(settings, "2026-01-03 00:00", one_play, after="2026-01-01 00:00")  # long
    land_plays(settings, "2026-01-01 12:00", one_play, after="2026-01-01 06:00")  # inside it
    land_plays(
        settings, "2026-01-03 06:00", one_play, after="2026-01-02 12:00"
    )  # overlaps the long

    intervals = rows(built(), "select observed_from, observed_until from observed_intervals")

    assert intervals == [
        {"observed_from": at("2026-01-01 00:00"), "observed_until": at("2026-01-03 06:00")}
    ]


def test_a_play_at_the_edge_of_the_export_is_not_counted_from_both_sources(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    """The export counts in seconds, the API in milliseconds: 10:05:00.432 is not "after" 10:05:00."""
    import_streams([stream("2026-01-05 10:00:00", "t1"), stream("2026-01-05 10:05:00", "t2")])
    land_plays(
        settings,
        "2026-01-06 12:00",
        [
            play("2026-01-05 10:05:00.432", track("t2")),  # the export's last stream, seen again
            play("2026-01-05 10:05:03.000", track("t2")),  # and once more, three seconds apart
            play("2026-01-06 09:00", track("t3")),
        ],
    )

    plays = rows(built(), "select track_id, source from fct_plays order by ended_at")

    assert plays == [
        {"track_id": "t1", "source": "export"},
        {"track_id": "t2", "source": "export"},
        {"track_id": "t3", "source": "api"},
    ]


def test_api_plays_from_before_the_export_begins_are_kept(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    """An export of one year must not swallow what the API saw the year before."""
    land_plays(settings, "2023-01-05 12:00", [play("2023-01-05 10:00", track("earlier"))])
    import_streams([stream("2026-01-05 10:00", "t1"), stream("2026-03-05 10:00", "t2")])
    land_plays(settings, "2026-02-01 12:00", [play("2026-02-01 10:00", track("inside"))])

    plays = rows(built(), "select track_id, source from fct_plays order by ended_at")

    assert plays == [
        {"track_id": "earlier", "source": "api"},
        {"track_id": "t1", "source": "export"},
        {"track_id": "t2", "source": "export"},
    ]


def test_a_stream_of_a_few_seconds_neither_starts_a_session_nor_keeps_one_alive(
    built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream("2026-01-05 10:00", "a", ms_played=180_000),
            stream("2026-01-05 10:25", "skip-1", ms_played=1_000),  # would bridge the pause
            stream("2026-01-05 10:53", "b", ms_played=180_000),
            stream("2026-01-05 15:00:00", "skip-2", ms_played=2_000),  # would be a session of skips
            stream("2026-01-05 15:00:05", "skip-3", ms_played=2_000),
        ]
    )
    connection = built()

    plays = rows(
        connection, "select track_id, counts_as_play, session_id from fct_plays order by ended_at"
    )
    sessions = rows(
        connection, "select plays, tracks, listened_ms from fct_sessions order by started_at"
    )

    assert [(p["track_id"], p["session_id"]) for p in plays] == [
        ("a", 1),
        ("skip-1", None),
        ("b", 2),
        ("skip-2", None),
        ("skip-3", None),
    ]
    assert sessions == [
        {"plays": 1, "tracks": 1, "listened_ms": 180_000},
        {"plays": 1, "tracks": 1, "listened_ms": 180_000},
    ]


def test_a_session_is_complete_only_if_we_watched_it_begin_and_end(
    settings: Settings, built: Build
) -> None:
    """A session at the edge of what was observed may be the visible part of a longer one."""
    land_plays(
        settings,
        "2026-01-05 12:00",
        [
            # starts 09:57, an hour after the window opens, and is followed by a watched pause
            play("2026-01-05 10:00", track("watched")),
            # ends one minute before the fetch: whether it went on afterwards, nobody knows
            play("2026-01-05 11:59", track("cut-off")),
        ],
        after="2026-01-05 09:00",
    )

    sessions = rows(built(), "select plays, is_complete from fct_sessions order by started_at")

    assert sessions == [{"plays": 1, "is_complete": True}, {"plays": 1, "is_complete": False}]


def test_the_export_makes_every_session_inside_it_complete(
    built: Build, import_streams: ImportStreams
) -> None:
    import_streams(
        [
            stream("2026-01-05 10:00", "a"),
            stream("2026-01-06 10:00", "b"),
            stream("2026-01-07 10:00", "c"),
        ]
    )

    assert rows(built(), "select distinct is_complete from fct_sessions") == [{"is_complete": True}]


def test_a_play_of_a_local_file_is_left_out(settings: Settings, built: Build) -> None:
    """It has no track id, so it could only be counted under a key that identifies nothing."""
    local_file = track("ignored")
    local_file["id"] = None
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 10:00", local_file), play("2026-01-05 10:05", track("t1"))],
    )
    connection = built()

    assert [row["track_id"] for row in rows(connection, "select track_id from fct_plays")] == ["t1"]
    assert all(result.passed for result in warehouse.run_checks(connection))


def test_a_track_of_unknown_length_gets_no_listening_time_instead_of_a_wrong_one(
    settings: Settings, built: Build
) -> None:
    no_length = track("t2")
    del no_length["duration_ms"]
    land_plays(
        settings,
        "2026-01-05 12:00",
        [play("2026-01-05 10:00", track("t1")), play("2026-01-05 11:00", no_length)],
    )
    connection = built()

    listened = rows(connection, "select track_id, listened_ms from fct_plays order by ended_at")

    assert listened == [
        {"track_id": "t1", "listened_ms": 180_000},
        {"track_id": "t2", "listened_ms": None},
    ]
    assert one(connection, "select count(*) from fetch_windows where observed_from is null") == 0


def test_which_of_two_identical_export_streams_survives_does_not_depend_on_their_order(
    settings: Settings, built: Build, import_streams: ImportStreams
) -> None:
    twins = [
        stream("2026-01-05 10:00", "t1", shuffle=True, offline=False),
        stream("2026-01-05 10:00", "t1", shuffle=False, offline=True),
    ]

    import_streams(twins)
    first = rows(built(), "select is_shuffle, is_offline from stg_export_streams")
    import_streams(twins[::-1])
    second = rows(built(), "select is_shuffle, is_offline from stg_export_streams")

    assert first == second
    assert len(first) == 1


def test_an_interrupted_snapshot_of_the_library_is_ignored(
    settings: Settings, built: Build
) -> None:
    """Three tracks out of a library of 120 are not "the library after 117 were removed"."""

    def page(total: int, ids: list[str], fetched_at: str, number: int) -> None:
        land(
            settings,
            "saved_tracks",
            "/me/tracks",
            {
                "total": total,
                "items": [{"added_at": "2024-01-01T00:00:00Z", "track": track(i)} for i in ids],
            },
            fetched_at=fetched_at,
            suffix=f"page-{number:04d}",
        )

    page(4, ["a", "b"], "2026-12-01 00:00", 0)
    page(4, ["c", "d"], "2026-12-01 00:00", 1)
    page(120, ["a", "b", "c"], "2026-12-20 00:00", 0)  # the rest never arrived

    library = rows(built(), "select track_id from stg_saved_tracks order by track_id")

    assert [row["track_id"] for row in library] == ["a", "b", "c", "d"]


def test_the_warehouse_records_the_settings_it_was_built_with(
    settings: Settings, built: Build
) -> None:
    info = warehouse.build_info(built())

    assert info == warehouse.BuildInfo(timezone="Europe/Warsaw", session_gap_minutes=30)


def test_the_seed_can_be_left_out_of_the_warehouse(settings: Settings, built: Build) -> None:
    landing.write_response(
        settings.seed_dir / "api",
        dataset="recently_played",
        fetched_at=at("2023-03-23 20:00"),
        path="/me/player/recently-played",
        params={},
        payload={"items": [play("2023-03-23 17:00", track("somebody-elses"))], "limit": 50},
    )
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("mine"))])

    with_seed = rows(built(), "select track_id from fct_plays order by ended_at")
    without = rows(
        built(settings.model_copy(update={"include_seed": False})),
        "select track_id from fct_plays order by ended_at",
    )

    assert [row["track_id"] for row in with_seed] == ["somebody-elses", "mine"]
    assert [row["track_id"] for row in without] == ["mine"]


def test_a_leftover_of_a_killed_database_session_does_not_break_the_next_build(
    settings: Settings, built: Build
) -> None:
    """A stale write-ahead log next to a freshly built file makes DuckDB refuse to open it."""
    land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("t1"))])
    built()
    stale = settings.warehouse_path.with_name(settings.warehouse_path.name + ".wal")
    stale.write_bytes(b"a log that belongs to an older file")

    connection = built()

    assert not stale.exists()
    assert one(connection, "select count(*) from fct_plays") == 1


def test_a_half_written_file_in_the_landing_zone_is_not_loaded(
    settings: Settings, built: Build
) -> None:
    file = land_plays(settings, "2026-01-05 12:00", [play("2026-01-05 10:00", track("t1"))])
    (file.parent / ".landing-killed.tmp").write_bytes(b"half a gzip stream")
    (file.parent / ".hidden.json.gz").write_bytes(b"")

    assert one(built(), "select count(*) from raw.api_responses") == 1
