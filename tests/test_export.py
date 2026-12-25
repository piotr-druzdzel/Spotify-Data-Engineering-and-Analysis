from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from playlog import export
from playlog.config import Settings
from playlog.errors import ExportError
from tests.factories import stream

FORBIDDEN = (
    "203.0.113.7",
    "secret-account-name",
    "secret-user-agent",
    "ip_addr",
    "user_agent",
    "username",
)


def write_export(folder: Path, name: str, records: list[dict[str, Any]]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    file = folder / name
    file.write_text(json.dumps(records), encoding="utf-8")
    return file


def imported(settings: Settings) -> dict[str, list[dict[str, Any]]]:
    target = settings.raw_dir / "export" / "streaming_history"
    result = {}
    for file in sorted(target.glob("*.jsonl.gz")):
        with gzip.open(file, "rt", encoding="utf-8") as handle:
            result[file.name] = [json.loads(line) for line in handle]
    return result


def test_only_the_allow_listed_fields_leave_the_export(settings: Settings, tmp_path: Path) -> None:
    source = tmp_path / "my_spotify_data"
    write_export(
        source / "Spotify Extended Streaming History",
        "Streaming_History_Audio_2025-2026_0.json",
        [stream("2026-01-05 10:03", "t1", brand_new_field="who knows what this is")],
    )

    result = export.import_streaming_history(source, settings)

    assert (result.files, result.streams, result.music_streams) == (1, 1, 1)
    files = imported(settings)
    assert list(files) == ["Streaming_History_Audio_2025-2026_0.jsonl.gz"]
    (record,) = files["Streaming_History_Audio_2025-2026_0.jsonl.gz"]
    assert set(record) == set(export.STREAM_FIELDS)
    assert record["ts"] == "2026-01-05T10:03:00Z"
    assert record["spotify_track_uri"] == "spotify:track:t1"


def test_no_personal_identifier_reaches_the_landing_zone(
    settings: Settings, tmp_path: Path
) -> None:
    source = write_export(
        tmp_path, "Streaming_History_Audio_2025_0.json", [stream("2026-01-05 10:03")]
    )

    export.import_streaming_history(source, settings)

    for file in (settings.raw_dir / "export").rglob("*"):
        if file.is_file():
            content = gzip.decompress(file.read_bytes()).decode()
            for secret in FORBIDDEN:
                assert secret not in content


def test_a_zip_straight_from_spotify_works_without_unpacking(
    settings: Settings, tmp_path: Path
) -> None:
    archive = tmp_path / "my_spotify_data.zip"
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr(
            "Spotify Extended Streaming History/Streaming_History_Audio_2013-2019_0.json",
            json.dumps([stream("2019-01-05 10:03", "a"), stream("2019-01-05 10:07", "b")]),
        )
        zipped.writestr(
            "Spotify Extended Streaming History/Streaming_History_Audio_2019-2026_1.json",
            json.dumps([stream("2026-01-05 10:03", "c")]),
        )
        zipped.writestr(
            "Spotify Extended Streaming History/Streaming_History_Video_2020.json", "[]"
        )
        zipped.writestr("Spotify Extended Streaming History/ReadMeFirst.pdf", "not json")

    result = export.import_streaming_history(archive, settings)

    assert (result.files, result.streams) == (2, 3)
    assert list(imported(settings)) == [
        "Streaming_History_Audio_2013-2019_0.jsonl.gz",
        "Streaming_History_Audio_2019-2026_1.jsonl.gz",
    ]


def test_older_export_file_names_and_number_formats_are_still_understood(
    settings: Settings, tmp_path: Path
) -> None:
    source = write_export(
        tmp_path,
        "endsong_0.json",
        [
            stream("2022-12-18 15:16", "a", skipped=1.0, shuffle=True),
            stream("2022-12-18 15:20", "b", skipped=0.0),
            stream("2022-12-18 15:22", "c", skipped=None),
        ],
    )

    export.import_streaming_history(source, settings)

    records = imported(settings)["endsong_0.jsonl.gz"]
    assert [record["skipped"] for record in records] == [True, False, None]
    assert records[0]["shuffle"] is True


def test_podcasts_are_imported_but_not_counted_as_music(settings: Settings, tmp_path: Path) -> None:
    episode = stream("2026-01-05 11:00", None, spotify_episode_uri="spotify:episode:e1")
    source = write_export(
        tmp_path, "Streaming_History_Audio_2026_0.json", [stream("2026-01-05 10:03"), episode]
    )

    result = export.import_streaming_history(source, settings)

    assert (result.streams, result.music_streams) == (2, 1)


def test_a_newer_export_replaces_the_older_one(settings: Settings, tmp_path: Path) -> None:
    old = write_export(
        tmp_path / "old", "Streaming_History_Audio_2013-2024_0.json", [stream("2024-01-05 10:03")]
    )
    new = write_export(
        tmp_path / "new", "Streaming_History_Audio_2013-2026_0.json", [stream("2026-01-05 10:03")]
    )

    export.import_streaming_history(old.parent, settings)
    export.import_streaming_history(new.parent, settings)

    assert list(imported(settings)) == ["Streaming_History_Audio_2013-2026_0.jsonl.gz"]


def test_importing_twice_gives_identical_files(settings: Settings, tmp_path: Path) -> None:
    source = write_export(
        tmp_path, "Streaming_History_Audio_2026_0.json", [stream("2026-01-05 10:03")]
    )
    target = (
        settings.raw_dir
        / "export"
        / "streaming_history"
        / "Streaming_History_Audio_2026_0.jsonl.gz"
    )

    export.import_streaming_history(source, settings)
    first = target.read_bytes()
    export.import_streaming_history(source, settings)

    assert target.read_bytes() == first


def test_a_broken_file_leaves_the_previous_import_untouched(
    settings: Settings, tmp_path: Path
) -> None:
    good = write_export(
        tmp_path / "good", "Streaming_History_Audio_2026_0.json", [stream("2026-01-05 10:03")]
    )
    export.import_streaming_history(good.parent, settings)
    before = imported(settings)
    bad = tmp_path / "bad"
    write_export(bad, "Streaming_History_Audio_2026_0.json", [stream("2026-02-01 10:00")])
    (bad / "Streaming_History_Audio_2026_1.json").write_text(
        '[{"ts": "2026-02-02T10:', encoding="utf-8"
    )

    with pytest.raises(ExportError, match="not valid JSON"):
        export.import_streaming_history(bad, settings)

    assert imported(settings) == before
    assert not list((settings.raw_dir / "export").glob("*.importing"))


def test_the_wrong_package_is_recognised_and_explained(settings: Settings, tmp_path: Path) -> None:
    source = write_export(
        tmp_path / "MyData",
        "StreamingHistory_music_0.json",
        [{"endTime": "2026-01-05 10:03", "artistName": "A", "trackName": "T", "msPlayed": 1}],
    )

    with pytest.raises(ExportError, match="smaller 'Account data' package") as raised:
        export.import_streaming_history(source.parent, settings)
    assert "Extended streaming history" in str(raised.value)


def test_a_folder_without_any_history_says_what_to_look_for(
    settings: Settings, tmp_path: Path
) -> None:
    (tmp_path / "empty").mkdir()

    with pytest.raises(ExportError, match=r"Streaming_History_Audio_\*\.json") as raised:
        export.import_streaming_history(tmp_path / "empty", settings)
    assert "Account data" not in str(raised.value)


def test_a_path_that_does_not_exist_is_an_error(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="does not exist"):
        export.import_streaming_history(tmp_path / "nowhere.zip", settings)


def test_a_file_that_is_not_a_list_of_streams_is_rejected(
    settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "Streaming_History_Audio_2026_0.json"
    source.write_text('{"not": "a list"}', encoding="utf-8")

    with pytest.raises(ExportError, match="does not contain a list"):
        export.import_streaming_history(source, settings)


def test_two_exports_in_one_folder_are_refused_instead_of_merged(
    settings: Settings, tmp_path: Path
) -> None:
    """Their files have the same names. One would quietly replace the other."""
    downloads = tmp_path / "Downloads"
    write_export(
        downloads / "export-2024",
        "Streaming_History_Audio_2013-2024_0.json",
        [stream("2024-01-05 10:03")],
    )
    write_export(
        downloads / "export-2026",
        "Streaming_History_Audio_2013-2024_0.json",
        [stream("2023-01-05 10:03")],
    )

    with pytest.raises(ExportError, match="more than once"):
        export.import_streaming_history(downloads, settings)

    assert imported(settings) == {}


def test_other_json_files_next_to_the_export_are_not_even_read(
    settings: Settings, tmp_path: Path
) -> None:
    folder = tmp_path / "Downloads"
    write_export(folder, "Streaming_History_Audio_2026_0.json", [stream("2026-01-05 10:03")])
    (folder / "something-else.json").write_text("this is not JSON and must not matter")

    result = export.import_streaming_history(folder, settings)

    assert result.files == 1


@pytest.mark.parametrize("content", [b"PK\x03\x04 cut short", b"not a zip at all"])
def test_a_damaged_archive_is_reported_as_what_it_is(
    settings: Settings, tmp_path: Path, content: bytes
) -> None:
    archive = tmp_path / "my_spotify_data.zip"
    archive.write_bytes(content)

    with pytest.raises(ExportError, match="not a readable zip archive"):
        export.import_streaming_history(archive, settings)


def test_a_history_file_of_absurd_size_inside_an_archive_is_not_unpacked(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(export, "MAX_HISTORY_FILE_BYTES", 1000)
    archive = tmp_path / "my_spotify_data.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("Streaming_History_Audio_2026_0.json", "[" + " " * 5000 + "]")

    with pytest.raises(ExportError, match="Refusing to read it"):
        export.import_streaming_history(archive, settings)


def test_a_list_of_things_that_are_not_streams_is_rejected(
    settings: Settings, tmp_path: Path
) -> None:
    source = tmp_path / "Streaming_History_Audio_2026_0.json"
    source.write_text('["a string", 5]', encoding="utf-8")

    with pytest.raises(ExportError, match="does not contain a list of streams"):
        export.import_streaming_history(source, settings)
