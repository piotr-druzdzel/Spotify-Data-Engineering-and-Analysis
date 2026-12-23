-- One row per music stream in the "Extended streaming history" privacy export.
--
-- The export is the complete record: it also contains streams of a second or two (skips), which
-- the API never reports. Podcast episodes carry a spotify_episode_uri instead of a track URI and
-- are left out. `ts` is the moment the stream ENDED, in UTC, to the second.
create or replace table stg_export_streams as
select
    ts as ended_at,
    split_part(spotify_track_uri, ':', 3) as track_id,
    master_metadata_track_name as track_name,
    master_metadata_album_artist_name as artist_name,
    master_metadata_album_album_name as album_name,
    ms_played,
    reason_start,
    reason_end,
    shuffle as is_shuffle,
    skipped as is_skipped,
    offline as is_offline,
    incognito_mode as is_incognito,
    platform,
    conn_country as country_code
from raw.export_streams
where spotify_track_uri like 'spotify:track:%' and ts is not null
-- Two events for the same track ending in the same second are one play reported twice. The
-- longest is kept. Every remaining column is listed as a tie-breaker: which of two otherwise
-- equal rows survives must not depend on the order the engine happens to read them in.
qualify row_number() over (
    partition by ts, spotify_track_uri
    order by
        ms_played desc, reason_end, reason_start, platform, conn_country, shuffle, skipped,
        offline, incognito_mode, master_metadata_track_name, master_metadata_album_artist_name,
        master_metadata_album_album_name
) = 1
