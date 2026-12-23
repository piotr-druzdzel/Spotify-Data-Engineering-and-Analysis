select
    track_id,
    min(track_name) as track_name,
    min(artist_name) as artist_name,
    count(*) as plays
from scope_plays
where counts_as_play and track_name is not null
group by track_id
order by plays desc, track_name, track_id
limit 10
