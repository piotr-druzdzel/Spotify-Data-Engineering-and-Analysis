-- Spotify's own ranking of the listener's favourites. Each of the six lists (tracks and
-- artists, three time ranges) is taken from its own most recent snapshot, so a run that was
-- interrupted after two lists does not blank out the other four.
select
    item_type,
    time_range,
    rank,
    item_id,
    item_name,
    artist_name,
    snapshot_at
from stg_top_items
where rank <= 10
qualify snapshot_at = max(snapshot_at) over (partition by item_type, time_range)
order by item_type, time_range, rank
