from __future__ import annotations

import calendar
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from playlog import ingest, landing, warehouse
from playlog.config import Settings
from playlog.errors import PlaylogError, SpotifyApiError
from tests.factories import land_plays, play, track

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)


def track_id(number: int) -> str:
    """A string of the shape Spotify ids have: 22 letters and digits."""
    return f"{number:022d}"


class FakeApi:
    """Answers every GET from a function and remembers what it was asked."""

    def __init__(self, answer: Callable[[str, dict[str, Any]], dict[str, Any]]) -> None:
        self._answer = answer
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, path: str, params: dict[str, str | int] | None = None) -> dict[str, Any]:
        self.calls.append((path, dict(params or {})))
        return self._answer(path, dict(params or {}))


def recently_played(*plays: dict[str, Any]) -> FakeApi:
    return FakeApi(lambda path, params: {"items": list(plays), "limit": params["limit"]})


@pytest.mark.parametrize("millisecond", range(0, 1000, 37))
def test_a_timestamp_becomes_the_exact_millisecond(millisecond: int) -> None:
    timestamp = f"2023-03-23T17:04:56.{millisecond:03d}Z"

    assert ingest.epoch_milliseconds(timestamp) == 1679591096000 + millisecond


@pytest.mark.parametrize(
    ("timestamp", "seconds", "millisecond"),
    [
        # Two of the many timestamps of 2038-39 for which `int(dt.timestamp() * 1000)` comes
        # out one millisecond low: about one in five in those two years.
        ("2038-01-20T22:26:31.174Z", calendar.timegm((2038, 1, 20, 22, 26, 31)), 174),
        ("2039-06-16T19:46:45.732Z", calendar.timegm((2039, 6, 16, 19, 46, 45)), 732),
    ],
)
def test_the_millisecond_stays_exact_where_a_float_loses_it(
    timestamp: str, seconds: int, millisecond: int
) -> None:
    through_a_float = int(datetime.fromisoformat(timestamp).timestamp() * 1000)

    assert ingest.epoch_milliseconds(timestamp) == seconds * 1000 + millisecond
    assert through_a_float == seconds * 1000 + millisecond - 1  # the bug this function avoids


def test_a_damaged_file_in_the_landing_zone_stops_the_ingest_with_an_explanation(
    settings: Settings,
) -> None:
    file = land_plays(settings, "2026-12-23 08:00", [play("2026-12-23 07:30", track("t1"))])
    file.write_bytes(b"")  # what a power cut used to leave behind

    with pytest.raises(PlaylogError, match="cannot be read") as raised:
        ingest.ingest_recently_played(recently_played(), settings, now=NOW)
    assert str(file) in str(raised.value)


def test_the_first_run_asks_for_the_latest_plays_without_a_cursor(settings: Settings) -> None:
    api = recently_played(
        play("2026-12-23 08:00", track("t1")), play("2026-12-23 08:04", track("t2"))
    )

    result = ingest.ingest_recently_played(api, settings, now=NOW)

    assert api.calls == [("/me/player/recently-played", {"limit": 50})]
    assert result.items == 2
    assert not result.saturated
    record = landing.read_response(result.files[0])
    assert record["dataset"] == "recently_played"
    assert record["fetched_at"] == "2026-12-23T09:00:00Z"
    assert record["request"] == {"path": "/me/player/recently-played", "params": {"limit": 50}}
    assert len(record["payload"]["items"]) == 2


def test_the_next_run_asks_only_for_plays_after_the_newest_one_on_disk(settings: Settings) -> None:
    land_plays(settings, "2026-12-22 20:00", [play("2026-12-22 19:00", track("t1"))])
    land_plays(
        settings,
        "2026-12-23 08:00",
        [play("2026-12-23 07:30:15.629", track("t2")), play("2026-12-23 07:00", track("t3"))],
    )
    api = recently_played()

    ingest.ingest_recently_played(api, settings, now=NOW)

    assert api.calls[0][1] == {
        "limit": 50,
        "after": ingest.epoch_milliseconds("2026-12-23T07:30:15.629Z"),
    }


def names(settings: Settings) -> list[str]:
    return [f.name for f in landing.list_responses(settings.raw_dir / "api", "recently_played")]


def test_an_empty_answer_is_recorded_as_proof_of_silence_once_per_cursor(
    settings: Settings,
) -> None:
    """ "Nothing was played since the cursor" is a fact worth keeping, but not a file per run."""
    land_plays(settings, "2026-12-23 08:00", [play("2026-12-23 07:30", track("t1"))])
    plays_file = names(settings)

    first = ingest.ingest_recently_played(recently_played(), settings, now=NOW)
    ingest.ingest_recently_played(recently_played(), settings, now=NOW.replace(hour=10))

    assert (first.items, first.files) == (0, [])
    # One marker, named after the cursor it belongs to, updated in place.
    assert names(settings) == ["2026-12-23T073000Z_idle.json.gz", *plays_file]
    marker = landing.read_response(
        settings.raw_dir / "api" / "recently_played" / "2026-12-23T073000Z_idle.json.gz"
    )
    assert marker["fetched_at"] == "2026-12-23T10:00:00Z"
    assert marker["payload"]["items"] == []
    assert marker["request"]["params"]["after"] == ingest.epoch_milliseconds("2026-12-23T07:30:00Z")


def test_an_empty_answer_before_anything_was_ever_fetched_proves_nothing(
    settings: Settings,
) -> None:
    result = ingest.ingest_recently_played(recently_played(), settings, now=NOW)

    assert result.items == 0
    assert names(settings) == []


def test_running_twice_asks_the_same_question_and_adds_no_plays(settings: Settings) -> None:
    first = play("2026-12-23 08:00", track("t1"))
    answers = iter([[first], []])
    api = FakeApi(lambda path, params: {"items": next(answers), "limit": 50})

    ingest.ingest_recently_played(api, settings, now=NOW)
    ingest.ingest_recently_played(api, settings, now=NOW.replace(minute=5))

    assert api.calls[1][1]["after"] == ingest.epoch_milliseconds(first["played_at"])
    assert ingest.latest_play_cursor(settings) == ingest.epoch_milliseconds(first["played_at"])
    with_plays = [name for name in names(settings) if not name.endswith("_idle.json.gz")]
    assert len(with_plays) == 1


def test_one_file_written_with_the_clock_set_wrong_does_not_pin_the_cursor(
    settings: Settings,
) -> None:
    """The cursor is the newest play in the latest files, not whatever the last file name is."""
    land_plays(
        settings, "2027-06-01 00:00", [play("2026-12-20 10:00", track("old"))]
    )  # clock ahead
    land_plays(settings, "2026-12-22 20:00", [play("2026-12-22 19:00", track("t1"))])
    land_plays(settings, "2026-12-23 08:00", [play("2026-12-23 07:30", track("t2"))])

    assert ingest.latest_play_cursor(settings) == ingest.epoch_milliseconds("2026-12-23T07:30:00Z")


@pytest.mark.parametrize(
    "answer",
    [
        {"tracks": []},  # the list is gone, perhaps renamed
        {"items": None},
        {"items": "not a list"},
        {"items": [{"track": {"id": "t1"}}]},  # a play without a time
        {"items": ["just a string"]},
    ],
)
def test_an_answer_that_does_not_look_like_plays_is_refused_and_not_landed(
    settings: Settings, answer: dict[str, Any]
) -> None:
    """Stored as it is, such a response would break the cursor of every later run."""
    api = FakeApi(lambda path, params: answer)

    with pytest.raises(SpotifyApiError):
        ingest.ingest_recently_played(api, settings, now=NOW)

    assert names(settings) == []


def test_the_cursor_only_looks_at_our_own_ingests_not_at_the_seed(settings: Settings) -> None:
    landing.write_response(
        settings.seed_dir / "api",
        dataset="recently_played",
        fetched_at=NOW,
        path="/me/player/recently-played",
        params={},
        payload={"items": [play("2023-03-23 17:00", track("old"))]},
    )

    assert ingest.latest_play_cursor(settings) is None


def test_a_full_response_is_flagged_because_plays_may_have_been_lost(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    plays = [play(f"2026-12-23 08:{minute:02d}", track(f"t{minute}")) for minute in range(50)]

    result = ingest.ingest_recently_played(recently_played(*plays), settings, now=NOW)

    assert result.saturated
    assert "older plays may have been missed" in caplog.text


def test_top_items_are_fetched_for_both_types_and_all_three_ranges(settings: Settings) -> None:
    api = FakeApi(lambda path, params: {"items": [{"id": "x", "name": "X"}], "offset": 0})

    result = ingest.ingest_top_items(api, settings, now=NOW)

    assert api.calls == [
        (f"/me/top/{item_type}", {"time_range": time_range, "limit": 50})
        for item_type in ("tracks", "artists")
        for time_range in ("short_term", "medium_term", "long_term")
    ]
    assert result.items == 6
    assert [
        file.name for file in landing.list_responses(settings.raw_dir / "api", "top_items")
    ] == [
        "2026-12-23T090000Z_artists_long_term.json.gz",
        "2026-12-23T090000Z_artists_medium_term.json.gz",
        "2026-12-23T090000Z_artists_short_term.json.gz",
        "2026-12-23T090000Z_tracks_long_term.json.gz",
        "2026-12-23T090000Z_tracks_medium_term.json.gz",
        "2026-12-23T090000Z_tracks_short_term.json.gz",
    ]


def test_saved_tracks_are_paged_until_spotify_says_there_is_no_more(settings: Settings) -> None:
    library = [{"added_at": "2024-01-01T00:00:00Z", "track": track(f"t{n}")} for n in range(120)]

    def page(path: str, params: dict[str, Any]) -> dict[str, Any]:
        offset, limit = params["offset"], params["limit"]
        more = offset + limit < len(library)
        return {
            "items": library[offset : offset + limit],
            # A URL on a host we would never want to send a token to: it must not be followed.
            "next": "https://evil.example/next" if more else None,
        }

    api = FakeApi(page)

    result = ingest.ingest_saved_tracks(api, settings, now=NOW)

    assert [params["offset"] for _, params in api.calls] == [0, 50, 100]
    assert all(path == "/me/tracks" for path, _ in api.calls)
    assert result.items == 120
    snapshots = {landing.read_response(file)["fetched_at"] for file in result.files}
    assert snapshots == {"2026-12-23T09:00:00Z"}  # one snapshot, however many pages


def test_an_interrupted_snapshot_leaves_nothing_behind(settings: Settings) -> None:
    """Half a snapshot with today's date would pass for the newest state of the library."""

    def fail_later(path: str, params: dict[str, Any]) -> dict[str, Any]:
        if params.get("offset") == 100 or params.get("time_range") == "long_term":
            raise SpotifyApiError(503, "Service unavailable")
        return {
            "items": [{"added_at": "2024-01-01T00:00:00Z", "track": track("t")}],
            "next": "more",
        }

    with pytest.raises(SpotifyApiError):
        ingest.ingest_saved_tracks(FakeApi(fail_later), settings, now=NOW)
    with pytest.raises(SpotifyApiError):
        ingest.ingest_top_items(FakeApi(fail_later), settings, now=NOW)

    assert landing.list_responses(settings.raw_dir / "api", "saved_tracks") == []
    assert landing.list_responses(settings.raw_dir / "api", "top_items") == []


def test_an_empty_library_is_one_empty_page(settings: Settings) -> None:
    api = FakeApi(lambda path, params: {"items": [], "next": None})

    result = ingest.ingest_saved_tracks(api, settings, now=NOW)

    assert result.items == 0
    assert len(result.files) == 1


def test_enrichment_asks_for_exactly_the_tracks_the_warehouse_is_missing(
    settings: Settings, import_streams: Callable[[list[dict[str, Any]]], None]
) -> None:
    from tests.factories import stream

    import_streams(
        [stream(f"2026-01-01 10:{n % 60:02d}:{n // 60:02d}", track_id(n)) for n in range(120)]
    )
    land_plays(settings, "2026-12-23 08:00", [play("2026-12-23 07:00", track(track_id(999)))])
    warehouse.build(settings)

    def several(path: str, params: dict[str, Any]) -> dict[str, Any]:
        ids = params["ids"].split(",")
        # Spotify answers null for an id it does not know.
        return {"tracks": [None if i == track_id(7) else track(i) for i in ids]}

    api = FakeApi(several)

    result = ingest.enrich_tracks(api, settings, now=NOW)

    assert [len(params["ids"].split(",")) for _, params in api.calls] == [50, 50, 20]
    assert all(path == "/tracks" for path, _ in api.calls)
    asked = [i for _, params in api.calls for i in params["ids"].split(",")]
    assert asked == sorted(track_id(n) for n in range(120))
    assert track_id(999) not in asked  # the API already told us about that one
    assert result.items == 119

    warehouse.build(settings)
    # The one Spotify does not know stays without metadata, but it is not asked for again.
    assert ingest.tracks_without_metadata(settings) == []
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    unknown = connection.execute(
        "select track_id from dim_tracks where not has_catalog_metadata"
    ).fetchall()
    connection.close()
    assert unknown == [(track_id(7),)]


def test_enrichment_ignores_ids_that_cannot_be_spotify_ids(
    settings: Settings, import_streams: Callable[[list[dict[str, Any]]], None]
) -> None:
    from tests.factories import stream

    import_streams([stream("2026-01-01 10:00", ""), stream("2026-01-01 10:05", "too-short")])
    warehouse.build(settings)

    assert ingest.tracks_without_metadata(settings) == []


def test_there_is_nothing_to_enrich_before_the_first_build(settings: Settings) -> None:
    assert ingest.tracks_without_metadata(settings) == []
