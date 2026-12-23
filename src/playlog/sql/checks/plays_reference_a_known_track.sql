select p.ended_at, p.track_id
from fct_plays as p
anti join dim_tracks as t using (track_id)
