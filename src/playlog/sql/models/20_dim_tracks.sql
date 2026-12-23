-- One row per track: the most recent metadata we know.
--
-- `artist_name` is the first artist credited on the TRACK. The 2022 version of this project used
-- the first artist of the ALBUM, which turned every compilation into the artist "Various
-- Artists" and put it at the top of the old database, level with the most played real artist.
--
-- Tracks that only appear in the privacy export have a name, an artist and an album, but no
-- catalog metadata (duration, release date) until `playlog enrich` fetches it.
create or replace table dim_tracks as
with objects as (
    select
        track ->> '$.id' as track_id,
        observed_at,
        track
    from stg_track_objects
    where track ->> '$.id' is not null
),

latest as (
    select track_id, track
    from objects
    -- The text of the object breaks ties: two endpoints fetched in the same second must not
    -- make the build depend on which one the engine happens to read first.
    qualify row_number() over (partition by track_id order by observed_at desc, track::varchar) = 1
),

-- Spotify's February 2026 changelog announces the removal of `popularity` (in December 2026 the
-- API still returned it). Keep the last value we ever saw, so that a newer response without the
-- field cannot overwrite the score with nothing.
last_popularity as (
    select
        track_id,
        arg_max((track ->> '$.popularity')::integer, observed_at) as popularity,
        max(observed_at) as popularity_observed_at
    from objects
    where track ->> '$.popularity' is not null
    group by track_id
),

from_api as (
    select
        track_id,
        track ->> '$.name' as track_name,
        from_json(track -> '$.artists', '[{"id":"VARCHAR","name":"VARCHAR"}]') as artists,
        track ->> '$.album.id' as album_id,
        track ->> '$.album.name' as album_name,
        track ->> '$.album.album_type' as album_type,
        track ->> '$.album.artists[0].name' as album_artist_name,
        track ->> '$.album.release_date' as release_date_text,
        track ->> '$.album.release_date_precision' as release_date_precision,
        (track ->> '$.duration_ms')::bigint as duration_ms,
        (track ->> '$.explicit')::boolean as is_explicit,
        track ->> '$.external_ids.isrc' as isrc
    from latest
),

from_export as (
    select
        track_id,
        arg_max(track_name, ended_at) as track_name,
        arg_max(artist_name, ended_at) as artist_name,
        arg_max(album_name, ended_at) as album_name
    from stg_export_streams
    where track_id not in (select track_id from from_api)
    group by track_id
)

select
    a.track_id,
    a.track_name,
    a.artists[1].name as artist_name,
    a.artists[1].id as artist_id,
    list_transform(a.artists, lambda artist: artist.name) as artist_names,
    a.album_id,
    a.album_name,
    a.album_type,
    a.album_artist_name,
    -- The API reports a release date as a year, a year-month or a full date, and as the
    -- year "0000" when it does not know. An unknown date is NULL here, not the year zero.
    case
        when a.release_date_text like '0000%' then null
        when a.release_date_precision = 'day' then try_strptime(a.release_date_text, '%Y-%m-%d')
        when a.release_date_precision = 'month' then try_strptime(a.release_date_text, '%Y-%m')
        when a.release_date_precision = 'year' then try_strptime(a.release_date_text, '%Y')
    end::date as release_date,
    a.release_date_precision,
    nullif(try_cast(left(a.release_date_text, 4) as integer), 0) as release_year,
    a.duration_ms,
    a.is_explicit,
    a.isrc,
    p.popularity,
    p.popularity_observed_at,
    true as has_catalog_metadata
from from_api as a
left join last_popularity as p using (track_id)

union all by name

select
    track_id,
    track_name,
    artist_name,
    [artist_name] as artist_names,
    album_name,
    false as has_catalog_metadata
from from_export
