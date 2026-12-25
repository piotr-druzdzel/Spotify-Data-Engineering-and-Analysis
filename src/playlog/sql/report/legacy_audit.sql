-- Reconciles the SQLite table kept in 2022-23 with the staging table. Three questions: is every
-- row of the table in the warehouse, which plays of the same responses are not in the table,
-- and how many of its rows name the album's artist instead of the track's?
--
-- Only the plays from the 2022-23 responses take part, and each with the
-- artist that response itself credited. Data that arrived later (your own plays, newer
-- metadata of the same track, an artist who renamed themselves) must not move the result.
with legacy as (
    select played_at, artist_name from raw.legacy_played_tracks
),

rebuilt as (
    select played_at, track ->> '$.artists[0].name' as artist_name
    from stg_recently_played
    where origin like 'git:%'
),

first_load as (
    select min(played_at) as started_at from legacy
),

album_artist as (
    select legacy.artist_name as legacy_artist
    from legacy
    inner join rebuilt using (played_at)
    where legacy.artist_name <> rebuilt.artist_name
)

select
    (select count(*) from legacy) as legacy_rows,
    (select count(*) from legacy inner join rebuilt using (played_at)) as legacy_rows_recovered,
    (select count(*) from rebuilt, first_load
        where rebuilt.played_at >= first_load.started_at
            and rebuilt.played_at not in (select played_at from legacy)) as missing_from_the_table,
    (select count(*) from rebuilt, first_load where rebuilt.played_at < first_load.started_at)
        as fetched_before_the_table_existed,
    (select count(*) from album_artist) as rows_with_album_artist,
    (select count(*) from album_artist where legacy_artist = 'Various Artists')
        as album_artist_rows_named_various_artists
