-- The top artists of 2013-2022 (from the old notebook's output) next to how often they were
-- played in the period of this report.
with scope_artists as (
    select lower(artist_name) as artist_key, count(*) as plays
    from scope_plays
    where counts_as_play and artist_name is not null
    group by 1
),

ranked as (
    select artist_key, plays, rank() over (order by plays desc) as position
    from scope_artists
)

select
    l.rank,
    l.name as artist_name,
    l.plays as plays_2013_2022,
    coalesce(r.plays, 0) as plays_in_period,
    r.position as rank_in_period
from raw.legacy_top_artists as l
left join ranked as r on r.artist_key = lower(l.name)
order by l.rank
