"""Import the "Extended streaming history" from a Spotify privacy export.

This is the complete record of an account: every stream since the day it was created, with the
exact time listened. The API cannot compete with it (it remembers 50 plays), so for history the
export is the primary source and the API only tops it up afterwards.

Privacy by design. Each record in the export also carries the IP address it was streamed from
and, in older exports, the user agent and the account name. None of that is needed to analyse
listening, so none of it is copied: only the fields in ``STREAM_FIELDS`` leave the original
file. It is an allow-list, not a block-list, on purpose: a field Spotify adds next year is
dropped until somebody decides that it is needed.
"""

from __future__ import annotations

import functools
import gzip
import json
import math
import shutil
import zipfile
import zlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from playlog.config import Settings
from playlog.errors import ExportError

# field -> type in the warehouse. The single definition of what we keep from the export.
STREAM_FIELDS: dict[str, str] = {
    "ts": "TIMESTAMPTZ",
    "platform": "VARCHAR",
    "ms_played": "BIGINT",
    "conn_country": "VARCHAR",
    "master_metadata_track_name": "VARCHAR",
    "master_metadata_album_artist_name": "VARCHAR",
    "master_metadata_album_album_name": "VARCHAR",
    "spotify_track_uri": "VARCHAR",
    "spotify_episode_uri": "VARCHAR",
    "reason_start": "VARCHAR",
    "reason_end": "VARCHAR",
    "shuffle": "BOOLEAN",
    "skipped": "BOOLEAN",
    "offline": "BOOLEAN",
    "incognito_mode": "BOOLEAN",
}

# Current exports, and the name the same files had until 2023.
HISTORY_FILE_PATTERNS = ("Streaming_History_Audio_*.json", "endsong*.json")
# The other, smaller package: one year of history without track ids. Not what we need.
ACCOUNT_DATA_PATTERN = "StreamingHistory*.json"
# Spotify splits the history into files of about 12 MB. Anything far beyond that inside an
# archive is not a history file, whatever its name says.
MAX_HISTORY_FILE_BYTES = 200 * 1024 * 1024


@dataclass(frozen=True)
class ImportResult:
    files: int
    streams: int
    music_streams: int


def _clean(field: str, value: Any) -> Any:
    if isinstance(value, float) and math.isnan(value):
        return None
    if STREAM_FIELDS[field] == "BOOLEAN" and value is not None:
        # Old exports wrote `skipped` as 0.0 / 1.0.
        return bool(value)
    return value


def _is_history(name: str) -> bool:
    return any(fnmatch(name, pattern) for pattern in HISTORY_FILE_PATTERNS)


def _named_files(source: Path) -> Iterator[tuple[str, Callable[[], bytes]]]:
    """Yield (file name, reader) for every JSON file in a zip archive, a folder or a file.

    The content is only read when the caller asks for it: an export sits next to other files,
    and there is no reason to load a file whose name already says it is not ours.
    """
    if source.is_dir():
        for file in sorted(source.rglob("*.json")):
            yield file.name, file.read_bytes
    elif source.is_file() and source.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(source) as archive:
                for member in sorted(archive.infolist(), key=lambda info: info.filename):
                    name = PurePosixPath(member.filename).name
                    if not name.endswith(".json"):
                        continue
                    if _is_history(name) and member.file_size > MAX_HISTORY_FILE_BYTES:
                        raise ExportError(
                            f"{name} would unpack to {member.file_size / 1e6:.0f} MB, far more "
                            "than a streaming history file. Refusing to read it."
                        )
                    yield name, functools.partial(archive.read, member)
        except (zipfile.BadZipFile, zlib.error, EOFError) as error:
            raise ExportError(f"{source} is not a readable zip archive: {error}") from error
    elif source.is_file():
        yield source.name, source.read_bytes
    else:
        raise ExportError(f"{source} does not exist.")


def import_streaming_history(source: Path, settings: Settings) -> ImportResult:
    """Copy the streaming history into the landing zone, keeping only the allow-listed fields.

    An export is always the full history, so importing one replaces the previous import instead
    of adding to it. The new files are written next to the old ones and swapped in at the end:
    a failure while reading or writing leaves the previous import untouched.
    """
    target = settings.raw_dir / "export" / "streaming_history"
    staging = target.with_name(target.name + ".importing")
    retired = target.with_name(target.name + ".replaced")
    shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(retired, ignore_errors=True)
    staging.mkdir(parents=True)

    files = streams = music_streams = 0
    saw_account_data = False
    try:
        for name, read in _named_files(source):
            if not _is_history(name):
                saw_account_data = saw_account_data or fnmatch(name, ACCOUNT_DATA_PATTERN)
                continue
            try:
                records = json.loads(read())
            except ValueError as error:
                raise ExportError(f"{name} is not valid JSON: {error}") from error
            if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
                raise ExportError(f"{name} does not contain a list of streams.")

            output = staging / f"{PurePosixPath(name).stem}.jsonl.gz"
            if output.exists():
                # Two files of the same name are two exports. One would silently replace the
                # other, and with it a part of the history.
                raise ExportError(
                    f"{source} contains {name} more than once. Point me at a single export."
                )
            with (
                output.open("wb") as raw,
                gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
            ):
                for record in records:
                    kept = {field: _clean(field, record.get(field)) for field in STREAM_FIELDS}
                    gz.write(json.dumps(kept, ensure_ascii=False, separators=(",", ":")).encode())
                    gz.write(b"\n")
                    streams += 1
                    music_streams += bool(kept["spotify_track_uri"])
            files += 1

        if files == 0:
            hint = (
                " It contains the smaller 'Account data' package, which covers one year and "
                "has no track ids."
                if saw_account_data
                else ""
            )
            raise ExportError(
                f"No streaming history found in {source}.{hint} Request 'Extended streaming "
                "history' on your Spotify privacy page; its files are named "
                "Streaming_History_Audio_*.json."
            )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    # Two renames instead of "delete, then rename": at no point is the old import gone while
    # the new one is not yet in place under some name.
    if target.exists():
        target.replace(retired)
    staging.replace(target)
    shutil.rmtree(retired, ignore_errors=True)
    return ImportResult(files=files, streams=streams, music_streams=music_streams)
