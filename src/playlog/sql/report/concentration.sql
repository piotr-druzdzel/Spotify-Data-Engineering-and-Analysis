-- How concentrated the listening is: a few favourites on repeat, or a long tail?
with by_artist as (
    select artist_name, count(*) as plays, coalesce(sum(listened_ms), 0) as listened_ms
    from scope_plays
    where counts_as_play and artist_name is not null and artist_name <> ''
    group by artist_name
),

ranked as (
    select listened_ms, row_number() over (order by listened_ms desc, plays desc, artist_name) as position
    from by_artist
),

by_track as (
    select track_id, count(*) as plays
    from scope_plays
    where counts_as_play
    group by track_id
)

select
    (select count(*) from by_artist) as artists,
    (select count(*) filter (where plays = 1) / nullif(count(*), 0) from by_artist)
        as artists_seen_once_share,
    (select sum(listened_ms) filter (where position <= 10) / nullif(sum(listened_ms), 0) from ranked)
        as top10_artist_share,
    (select count(*) from by_track) as tracks,
    (select count(*) filter (where plays = 1) / nullif(count(*), 0) from by_track)
        as tracks_seen_once_share,
    (select max(plays) from by_track) as most_plays_of_one_track
