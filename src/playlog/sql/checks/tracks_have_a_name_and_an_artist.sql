select track_id, track_name, artist_name
from dim_tracks
where track_name is null or artist_name is null
