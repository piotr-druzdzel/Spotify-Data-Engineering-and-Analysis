-- Ranked by time listened, not by number of plays: twenty one-minute tracks are not more
-- music than five symphonic movements.
select
    artist_name,
    min(artist_id) as artist_id,
    count(*) as plays,
    count(distinct track_id) as tracks,
    coalesce(sum(listened_ms), 0) / 3600000.0 as hours
from scope_plays
where counts_as_play and artist_name is not null and artist_name <> ''
group by artist_name
order by hours desc, plays desc, artist_name
limit 15
