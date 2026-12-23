-- One row per calendar year: only interesting once the data spans more than one.
with plays as (
    select year(local_date) as year, track_id, artist_name, listened_ms
    from scope_plays
    where counts_as_play
),

by_artist as (
    select year, artist_name, count(*) as plays
    from plays
    where artist_name is not null
    group by year, artist_name
),

top_artist as (
    select year, artist_name, plays
    from by_artist
    qualify row_number() over (partition by year order by plays desc, artist_name) = 1
),

totals as (
    select
        year,
        count(*) as plays,
        sum(listened_ms) / 3600000.0 as hours,
        count(distinct track_id) as tracks,
        count(distinct artist_name) as artists
    from plays
    group by year
)

select
    t.year,
    t.plays,
    t.hours,
    t.tracks,
    t.artists,
    a.artist_name as top_artist,
    a.plays as top_artist_plays
from totals as t
left join top_artist as a using (year)
order by t.year
