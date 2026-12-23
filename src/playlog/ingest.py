"""Extract: fetch from the API and land the responses untouched.

Nothing here interprets what the API returns. Each function asks a question, writes the answer
to the landing zone and reports what it did. Deciding what the data means is the warehouse's
job, and it can change its mind later because the raw answer is still there.

The only thing checked on the way in is that an answer has the shape of an answer. A response
that does not is refused loudly: stored as it is, it would poison every later run.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any, Protocol

from playlog import landing, warehouse
from playlog.config import Settings
from playlog.errors import PlaylogError, SpotifyApiError

logger = logging.getLogger(__name__)

# The most the API returns per request, and also all it remembers: there is no second page.
RECENTLY_PLAYED_LIMIT = 50
PAGE_SIZE = 50
# Fifty ids per request has always been accepted, and quota is counted per track, so a larger
# batch would save nothing.
TRACK_BATCH_SIZE = 50
# How many of the newest landed files the cursor looks at. More than one, so that a single file
# written with the clock set wrong cannot pin the cursor.
CURSOR_LOOKBACK_FILES = 20

TOP_ITEM_TYPES = ("tracks", "artists")
TIME_RANGES = ("short_term", "medium_term", "long_term")

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class ApiClient(Protocol):
    def get(self, path: str, params: dict[str, str | int] | None = None) -> dict[str, Any]: ...


@dataclass(frozen=True)
class IngestResult:
    dataset: str
    items: int
    files: list[Path] = field(default_factory=list)
    saturated: bool = False


def _api_dir(settings: Settings) -> Path:
    return settings.raw_dir / "api"


def epoch_milliseconds(timestamp: str) -> int:
    """'2023-03-23T17:04:56.625Z' -> 1679591096625, in integer arithmetic.

    The cursor has to name the exact millisecond: one too low and the API returns the newest
    play again on every run, as if it were new. Integers cannot be off. A float can: the
    obvious ``int(dt.timestamp() * 1000)`` is a millisecond low for about one timestamp in five
    in 2038 and 2039.
    """
    return (datetime.fromisoformat(timestamp) - _EPOCH) // timedelta(milliseconds=1)


def _items(payload: dict[str, Any], key: str, path: str) -> list[Any]:
    """The list under ``key``, or an error if the answer does not have the expected shape.

    An answer without the list is not "nothing new". If Spotify renamed the field tomorrow,
    treating its absence as an empty list would look like silence for ever.
    """
    items = payload.get(key)
    if not isinstance(items, list):
        raise SpotifyApiError(200, f"the answer of {path} has no list called {key!r}")
    return items


def latest_play_cursor(settings: Settings) -> int | None:
    """When the newest play we already hold ended, as the cursor the API expects.

    The cursor is read from the landed plays themselves on every run. There is no separate
    state file that could drift away from what is really on disk.
    """
    newest: int | None = None
    files = landing.list_responses(_api_dir(settings), "recently_played")
    for file in files[-CURSOR_LOOKBACK_FILES:]:
        try:
            items = landing.read_response(file)["payload"].get("items") or []
            ended = max((epoch_milliseconds(item["played_at"]) for item in items), default=None)
        except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError) as error:
            # Guessing a cursor around a damaged file could skip plays for good. Stop instead.
            raise PlaylogError(
                f"The landed file {file} cannot be read ({type(error).__name__}). "
                "Move it out of the way and run the ingest again."
            ) from error
        if ended is not None:
            newest = ended if newest is None else max(newest, ended)
    return newest


def ingest_recently_played(client: ApiClient, settings: Settings, *, now: datetime) -> IngestResult:
    """Fetch the plays that ended after the newest one we already have.

    Running this twice in a row is harmless: the second run asks for plays after the same
    cursor and gets none. Running it too rarely is not: the API forgets everything but the last
    50 plays, so a full response means some may already be lost.
    """
    params: dict[str, str | int] = {"limit": RECENTLY_PLAYED_LIMIT}
    cursor = latest_play_cursor(settings)
    if cursor is not None:
        params["after"] = cursor

    path = "/me/player/recently-played"
    payload = client.get(path, params)
    items = _items(payload, "items", path)
    if any(
        not isinstance(item, dict) or not isinstance(item.get("played_at"), str) for item in items
    ):
        raise SpotifyApiError(200, f"the answer of {path} contains a play without a time")

    if not items:
        if cursor is not None:
            # An empty answer is information too: it proves that nothing was played since the
            # cursor. One small file per cursor records until when that has been confirmed.
            landing.write_response(
                _api_dir(settings),
                dataset="recently_played",
                fetched_at=now,
                path=path,
                params=params,
                payload=payload,
                stem=landing.file_stem(_EPOCH + timedelta(milliseconds=cursor), "idle"),
                replace=True,
            )
        return IngestResult(dataset="recently_played", items=0)

    file = landing.write_response(
        _api_dir(settings),
        dataset="recently_played",
        fetched_at=now,
        path=path,
        params=params,
        payload=payload,
    )
    saturated = len(items) >= RECENTLY_PLAYED_LIMIT
    if saturated:
        logger.warning(
            "the response is full (%d plays): older plays may have been missed. "
            "Run the ingest more often.",
            len(items),
        )
    return IngestResult("recently_played", len(items), [file], saturated)


def ingest_top_items(client: ApiClient, settings: Settings, *, now: datetime) -> IngestResult:
    """Snapshot Spotify's own ranking of top tracks and artists for all three time ranges."""
    # Ask everything first and write afterwards: a run that fails half-way leaves no trace,
    # instead of two lists out of six that look like the newest snapshot.
    answers: list[tuple[str, dict[str, str | int], str, dict[str, Any]]] = []
    for item_type in TOP_ITEM_TYPES:
        for time_range in TIME_RANGES:
            path = f"/me/top/{item_type}"
            params: dict[str, str | int] = {"time_range": time_range, "limit": PAGE_SIZE}
            payload = client.get(path, params)
            _items(payload, "items", path)
            answers.append((path, params, f"{item_type}_{time_range}", payload))

    files = [
        landing.write_response(
            _api_dir(settings),
            dataset="top_items",
            fetched_at=now,
            path=path,
            params=params,
            payload=payload,
            suffix=suffix,
        )
        for path, params, suffix, payload in answers
    ]
    return IngestResult("top_items", sum(len(a[3]["items"]) for a in answers), files)


def ingest_saved_tracks(client: ApiClient, settings: Settings, *, now: datetime) -> IngestResult:
    """Snapshot the whole library of saved tracks.

    Every page of one run carries the same ``fetched_at``: that is what makes them one snapshot.
    The pages are only written once the last one has arrived, and the warehouse ignores a
    snapshot whose pages do not add up to the total Spotify reported.
    """
    path = "/me/tracks"
    pages: list[tuple[dict[str, str | int], dict[str, Any]]] = []
    offset = 0
    while True:
        params: dict[str, str | int] = {"limit": PAGE_SIZE, "offset": offset}
        payload = client.get(path, params)
        page = _items(payload, "items", path)
        pages.append((params, payload))
        # `next` only tells us whether there is more. Following the URL itself would mean
        # sending the access token wherever a response says.
        if not page or not payload.get("next"):
            break
        offset += PAGE_SIZE

    files = [
        landing.write_response(
            _api_dir(settings),
            dataset="saved_tracks",
            fetched_at=now,
            path=path,
            params=params,
            payload=payload,
            suffix=f"page-{number:04d}",
        )
        for number, (params, payload) in enumerate(pages)
    ]
    return IngestResult("saved_tracks", sum(len(payload["items"]) for _, payload in pages), files)


def tracks_without_metadata(settings: Settings) -> list[str]:
    """Tracks the warehouse knows by name only and has not asked Spotify about yet.

    A track Spotify answered ``null`` for stays without metadata, but it is not asked for
    again: every id that was ever sent is on record in the landed requests.
    """
    if not settings.warehouse_path.exists():
        return []
    connection = warehouse.connect(settings.warehouse_path, read_only=True)
    try:
        rows = connection.execute(
            """
            select track_id
            from dim_tracks
            where not has_catalog_metadata
                and regexp_full_match(track_id, '[0-9A-Za-z]{22}')
                and track_id not in (
                    select unnest(string_split(request ->> '$.params.ids', ','))
                    from raw.api_responses
                    where dataset = 'tracks'
                )
            order by track_id
            """
        ).fetchall()
    finally:
        connection.close()
    return [row[0] for row in rows]


def enrich_tracks(client: ApiClient, settings: Settings, *, now: datetime) -> IngestResult:
    """Look up duration, album and release date for tracks that only the export mentions.

    Each batch is landed as soon as it arrives, so a run that stops half-way (an exhausted
    quota, say) keeps what it got and the next one continues where it stopped.
    """
    files: list[Path] = []
    found = 0
    path = "/tracks"
    for batch in batched(tracks_without_metadata(settings), TRACK_BATCH_SIZE):
        ids = ",".join(batch)
        params: dict[str, str | int] = {"ids": ids}
        payload = client.get(path, params)
        found += sum(1 for track in _items(payload, "tracks", path) if track)
        files.append(
            landing.write_response(
                _api_dir(settings),
                dataset="tracks",
                fetched_at=now,
                path=path,
                params=params,
                payload=payload,
                # Named after what was asked, not after a running number: two runs in the same
                # second then write different files instead of colliding on "batch 0".
                suffix=f"batch-{hashlib.sha256(ids.encode()).hexdigest()[:12]}",
            )
        )
    return IngestResult("tracks", found, files)
