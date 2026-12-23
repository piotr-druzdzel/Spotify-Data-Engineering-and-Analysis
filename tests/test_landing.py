from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from playlog import landing

FETCHED_AT = datetime(2026, 12, 23, 9, 15, 0, tzinfo=UTC)


def write(root: Path, payload: object, **overrides: object) -> Path:
    arguments: dict[str, object] = {
        "dataset": "recently_played",
        "fetched_at": FETCHED_AT,
        "path": "/me/player/recently-played",
        "params": {"limit": 50},
        "payload": payload,
    }
    arguments.update(overrides)
    return landing.write_response(root, **arguments)  # type: ignore[arg-type]


def test_a_response_comes_back_exactly_as_it_was_written(tmp_path: Path) -> None:
    payload = {"items": [{"name": "Miłość Jest Cudowna", "n": 1.5, "nothing": None}]}

    record = landing.read_response(write(tmp_path, payload, origin="git:abc1234"))

    assert record == {
        "dataset": "recently_played",
        "fetched_at": "2026-12-23T09:15:00Z",
        "origin": "git:abc1234",
        "request": {"path": "/me/player/recently-played", "params": {"limit": 50}},
        "payload": payload,
    }


def test_the_file_is_named_after_the_fetch_time_in_utc(tmp_path: Path) -> None:
    warsaw = timezone(timedelta(hours=1))

    file = write(tmp_path, {}, fetched_at=datetime(2026, 12, 23, 10, 15, tzinfo=warsaw))

    assert file == tmp_path / "recently_played" / "2026-12-23T091500Z.json.gz"
    assert landing.read_response(file)["fetched_at"] == "2026-12-23T09:15:00Z"


def test_writing_the_same_response_twice_changes_nothing(tmp_path: Path) -> None:
    first = write(tmp_path, {"items": [1, 2, 3]}).read_bytes()
    second = write(tmp_path, {"items": [1, 2, 3]}).read_bytes()

    assert first == second
    assert [file.name for file in (tmp_path / "recently_played").iterdir()] == [
        "2026-12-23T091500Z.json.gz"
    ]


def test_a_suffix_keeps_responses_of_the_same_second_apart(tmp_path: Path) -> None:
    write(tmp_path, {}, dataset="top_items", suffix="tracks_short_term")
    write(tmp_path, {}, dataset="top_items", suffix="artists_short_term")

    assert [file.name for file in landing.list_responses(tmp_path, "top_items")] == [
        "2026-12-23T091500Z_artists_short_term.json.gz",
        "2026-12-23T091500Z_tracks_short_term.json.gz",
    ]


def test_responses_are_listed_oldest_first(tmp_path: Path) -> None:
    for hour in (11, 9, 10):
        write(tmp_path, {}, fetched_at=FETCHED_AT.replace(hour=hour))

    names = [file.name for file in landing.list_responses(tmp_path, "recently_played")]

    assert names == sorted(names)
    assert landing.list_responses(tmp_path, "never_fetched") == []


def test_a_fetch_time_without_a_timezone_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        write(tmp_path, {}, fetched_at=datetime(2026, 12, 23, 9, 15))  # noqa: DTZ001


def test_a_response_is_never_silently_replaced_by_a_different_one(tmp_path: Path) -> None:
    file = write(tmp_path, {"items": [1]})

    with pytest.raises(FileExistsError, match="different response"):
        write(tmp_path, {"items": [2]})

    assert landing.read_response(file)["payload"] == {"items": [1]}


def test_replacing_a_response_has_to_be_asked_for(tmp_path: Path) -> None:
    write(tmp_path, {"items": []}, stem="2026-12-23T080000Z_idle")
    file = write(
        tmp_path, {"items": [], "seen": "later"}, stem="2026-12-23T080000Z_idle", replace=True
    )

    assert file.name == "2026-12-23T080000Z_idle.json.gz"
    assert landing.read_response(file)["payload"] == {"items": [], "seen": "later"}
    assert len(landing.list_responses(tmp_path, "recently_played")) == 1


def test_a_write_leaves_no_temporary_file_behind(tmp_path: Path) -> None:
    write(tmp_path, {"items": [1]})

    assert [file.name for file in (tmp_path / "recently_played").iterdir()] == [
        "2026-12-23T091500Z.json.gz"
    ]


def test_what_a_crash_leaves_behind_is_not_read_as_data(tmp_path: Path) -> None:
    """A killed process can leave its temporary file. No reader may pick it up."""
    file = write(tmp_path, {"items": [1]})
    (file.parent / ".landing-abc123.tmp").write_bytes(b"half a gzip str")
    (file.parent / ".hidden.json.gz").write_bytes(b"")

    assert landing.list_responses(tmp_path, "recently_played") == [file]
    assert landing.data_files(tmp_path, "*/*.json.gz") == [file]


def test_a_failed_write_cleans_up_after_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_space(descriptor: int) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "fsync", no_space)

    with pytest.raises(OSError, match="No space left"):
        write(tmp_path, {"items": [1]})

    assert list((tmp_path / "recently_played").iterdir()) == []


def test_the_compressed_file_carries_no_timestamp_of_its_own(tmp_path: Path) -> None:
    """gzip stores the time of compression in its header unless told not to. With it, the same
    response would give a different file every second, and nothing could be compared."""
    content = write(tmp_path, {"items": [1]}).read_bytes()

    assert content[:2] == b"\x1f\x8b"  # a gzip file
    assert content[4:8] == b"\x00\x00\x00\x00"  # whose modification-time field is empty
