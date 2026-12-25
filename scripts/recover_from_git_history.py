#!/usr/bin/env python3
"""Rebuild ``data/seed`` from this repository's own git history.

From December 2022 to March 2023 the collector of this project wrote the latest API response
to ``data.json`` on every run and committed it, next to a SQLite file with four columns per
play. Each of those commits holds one complete, untouched API response. This script walks the
commits and writes every response into the same landing format the live ingest uses, so that
data flows through exactly the same code path as new data.

It also extracts two more things kept in that history:

* the final contents of the SQLite table, to reconcile it with the warehouse;
* the top-20 lists of 2013-2022, printed by a notebook of that time whose source file was never
  committed.

Three details of that history matter for getting this right:

* A commit only counts if it changed the *content* of ``data.json``. One of them changed the
  file's mode and nothing else; landing it again would vouch for a day nobody looked at.
* The moment a response was fetched is not the moment it was committed (one commit came six
  hours later). The collector always asked for "everything after now minus 24 hours", so the
  fetch time is the request's own ``after`` plus 24 hours.
* An empty page is kept. It is evidence too: nothing was played in those 24 hours.

The output is deterministic: running the script again produces the same files. It reads
history up to a pinned commit, so later commits can never change the result.

Usage::

    uv run python scripts/recover_from_git_history.py
"""

from __future__ import annotations

import csv
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playlog.landing import write_response

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = REPO_ROOT / "data" / "seed"

# The last commit of the 2022-23 collection.
LEGACY_HEAD = "0ce46a000319af9b3eb9ced65886b3eaf702e88e"

# How far back the collector looked on every run.
LEGACY_LOOKBACK = timedelta(hours=24)

# `name<2+ spaces>count`, as printed by pandas for `Series.value_counts()`.
VALUE_COUNTS_LINE = re.compile(r"^(?P<name>.*\S)\s{2,}(?P<plays>\d+)$")


def git(*args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(REPO_ROOT), *args], check=True, capture_output=True
    ).stdout


def require_history() -> None:
    probe = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "cat-file", "-e", f"{LEGACY_HEAD}^{{commit}}"],
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        sys.exit(
            f"Commit {LEGACY_HEAD[:7]} is not in this clone. "
            "If it is a shallow clone, run `git fetch --unshallow` first."
        )


def fetch_time(params: dict[str, int], committed_at: datetime) -> datetime:
    """When the response was fetched: its own ``after`` plus the collector's look-back.

    The commit time is only an upper limit. Should the arithmetic ever point past it, the
    commit time is the better guess.
    """
    if "after" not in params:
        return committed_at
    fetched_at = datetime.fromtimestamp(params["after"] / 1000, tz=UTC) + LEGACY_LOOKBACK
    return min(fetched_at, committed_at)


def recover_api_responses() -> tuple[int, int, int]:
    """Write one landing file per distinct response that was ever committed as data.json.

    Returns how many were written, how many versions held an error instead of a response, and
    how many were a second commit of the same content.
    """
    target = SEED_DIR / "api"
    staging = SEED_DIR / "api.recovering"
    shutil.rmtree(staging, ignore_errors=True)

    written = errors = repeats = 0
    previous_blob = None
    history = git("log", "--reverse", "--format=%H %aI", LEGACY_HEAD, "--", "data.json")
    for line in history.decode().splitlines():
        sha, authored_at = line.split(" ", 1)
        blob = git("rev-parse", f"{sha}:data.json").decode().strip()
        if blob == previous_blob:
            repeats += 1
            continue
        previous_blob = blob
        payload = json.loads(git("cat-file", "blob", blob))
        if not isinstance(payload.get("items"), list):
            # The "access token expired" error that the collector saved over the previous
            # good response.
            errors += 1
            continue
        query = parse_qs(urlsplit(payload.get("href", "")).query)
        params = {key: int(query[key][0]) for key in ("limit", "after", "before") if key in query}
        write_response(
            staging,
            dataset="recently_played",
            fetched_at=fetch_time(params, datetime.fromisoformat(authored_at)),
            path="/me/player/recently-played",
            params=params,
            payload=payload,
            origin=f"git:{sha[:7]}",
            suffix=sha[:7],
        )
        written += 1

    # Replace the old files only now that every new one exists.
    shutil.rmtree(target, ignore_errors=True)
    staging.replace(target)
    return written, errors, repeats


def recover_legacy_table() -> int:
    """Dump the SQLite table to CSV: text diffs well in git, a binary database does not."""
    target = SEED_DIR / "legacy" / "my_played_tracks.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        database = Path(tmp) / "legacy.sqlite"
        database.write_bytes(git("show", f"{LEGACY_HEAD}:my_played_tracks.sqlite"))
        connection = sqlite3.connect(f"file:{database}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "SELECT song_name, artist_name, played_at, timestamp "
                "FROM my_played_tracks ORDER BY played_at"
            ).fetchall()
        finally:
            connection.close()
    with target.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["song_name", "artist_name", "played_at", "timestamp"])
        writer.writerows(rows)
    return len(rows)


def recover_notebook_top_lists() -> dict[str, int]:
    """Parse the two `value_counts().head(20)` outputs that a notebook of that time left behind."""
    notebook = json.loads(git("show", f"{LEGACY_HEAD}:historicData.ipynb"))
    wanted = {
        "master_metadata_track_name": "top_tracks_2013_2022.csv",
        "master_metadata_album_artist_name": "top_artists_2013_2022.csv",
    }
    counts: dict[str, int] = {}
    for cell in notebook["cells"]:
        source = "".join(cell.get("source", []))
        for column, file_name in wanted.items():
            if f"df['{column}'].value_counts()" not in source:
                continue
            text = "".join(cell["outputs"][0]["data"]["text/plain"])
            rows = [
                (match["name"], int(match["plays"]))
                for match in map(VALUE_COUNTS_LINE.match, text.splitlines())
                if match and not match["name"].startswith("Name:")
            ]
            target = SEED_DIR / "legacy" / file_name
            with target.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(["rank", "name", "plays"])
                writer.writerows((rank, *row) for rank, row in enumerate(rows, start=1))
            counts[file_name] = len(rows)
    return counts


def main() -> None:
    require_history()
    written, errors, repeats = recover_api_responses()
    print(
        f"API responses: {written} written. Skipped: {errors} versions that held an error "
        f"message, {repeats} that repeated the version before."
    )
    print(f"Legacy SQLite table: {recover_legacy_table()} rows")
    for file_name, rows in recover_notebook_top_lists().items():
        print(f"Notebook output: {rows} rows -> {file_name}")
    print(f"Seed data is in {SEED_DIR.relative_to(REPO_ROOT)}/")


if __name__ == "__main__":
    main()
