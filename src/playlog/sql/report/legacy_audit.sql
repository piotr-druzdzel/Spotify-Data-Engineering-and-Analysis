-- Reconciles the SQLite table written by the 2022 version against the rebuilt staging table.
-- Three questions: did we recover everything the old pipeline had, what did the old loader
-- fetch but never store, and how many rows did it attribute to the wrong artist?
--
-- Only the plays from the responses of the 2022-23 pipeline take part, and each with the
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

wrong_artist as (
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
            and rebuilt.played_at not in (select played_at from legacy)) as fetched_but_never_stored,
    (select count(*) from rebuilt, first_load where rebuilt.played_at < first_load.started_at)
        as fetched_before_the_table_existed,
    (select count(*) from wrong_artist) as rows_with_wrong_artist,
    (select count(*) from wrong_artist where legacy_artist = 'Various Artists')
        as wrong_artist_rows_named_various_artists
