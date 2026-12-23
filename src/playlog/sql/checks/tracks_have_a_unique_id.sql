select track_id, count(*) as copies
from dim_tracks
group by track_id
having count(*) > 1
