"""Builders for fake Spotify data.

They produce the smallest payload that still has the shape of the real thing, so a test states
only what it is about: ``play("2026-01-05T10:00:00Z", track("t1", duration_ms=180_000))``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from playlog import landing
from playlog.config import Settings


def at(text: str) -> datetime:
    """'2026-01-05 10:00' or '2026-01-05 10:00:30' (UTC) as an aware datetime."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def track(
    track_id: str = "t1",
    name: str | None = None,
    *,
    artists: tuple[str, ...] = ("Artist",),
    album: str = "Album",
    album_artist: str | None = None,
    album_type: str = "album",
    release_date: str = "1999-05-17",
    precision: str = "day",
    duration_ms: int = 180_000,
    popularity: int | None = 50,
    explicit: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": track_id,
        "name": name or f"Track {track_id}",
        "artists": [{"id": f"artist-{a.lower()}", "name": a} for a in artists],
        "album": {
            "id": f"album-{album.lower()}",
            "name": album,
            "album_type": album_type,
            "artists": [{"id": "x", "name": album_artist or artists[0]}],
            "release_date": release_date,
            "release_date_precision": precision,
        },
        "duration_ms": duration_ms,
        "explicit": explicit,
        "external_ids": {"isrc": f"ISRC{track_id}"},
    }
    if popularity is not None:
        payload["popularity"] = popularity
    return payload


def play(
    played_at: str | datetime, item: dict[str, Any], *, context: str | None = "playlist"
) -> dict[str, Any]:
    moment = at(played_at) if isinstance(played_at, str) else played_at
    return {
        "played_at": iso(moment),
        "track": item,
        "context": {"type": context, "uri": f"spotify:{context}:1"} if context else None,
    }


def land_plays(
    settings: Settings,
    fetched_at: str,
    plays: list[dict[str, Any]],
    *,
    after: str | None = None,
    limit: int = 50,
) -> Path:
    """Land one 'recently played' response, newest play first, as the API returns it."""
    params: dict[str, Any] = {"limit": limit}
    if after:
        params["after"] = int(at(after).timestamp() * 1000)
    return landing.write_response(
        settings.raw_dir / "api",
        dataset="recently_played",
        fetched_at=at(fetched_at),
        path="/me/player/recently-played",
        params=params,
        payload={
            "items": sorted(plays, key=lambda p: p["played_at"], reverse=True),
            "limit": limit,
        },
    )


def stream(
    ended_at: str,
    track_id: str | None = "t1",
    *,
    ms_played: int = 180_000,
    name: str = "Song",
    artist: str | None = "Artist",
    album: str = "Album",
    **extra: Any,
) -> dict[str, Any]:
    """One record of the privacy export, including the fields we must never keep."""
    record: dict[str, Any] = {
        "ts": at(ended_at).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "username": "secret-account-name",
        "platform": "iOS 17.1 (iPhone14,2)",
        "ms_played": ms_played,
        "conn_country": "PL",
        "ip_addr_decrypted": "203.0.113.7",
        "ip_addr": "203.0.113.7",
        "user_agent_decrypted": "secret-user-agent",
        "master_metadata_track_name": name if track_id else None,
        "master_metadata_album_artist_name": artist if track_id else None,
        "master_metadata_album_album_name": album if track_id else None,
        "spotify_track_uri": f"spotify:track:{track_id}" if track_id else None,
        "episode_name": None,
        "episode_show_name": None,
        "spotify_episode_uri": None,
        "reason_start": "trackdone",
        "reason_end": "trackdone",
        "shuffle": False,
        "skipped": False,
        "offline": False,
        "offline_timestamp": 0,
        "incognito_mode": False,
    }
    record.update(extra)
    return record
