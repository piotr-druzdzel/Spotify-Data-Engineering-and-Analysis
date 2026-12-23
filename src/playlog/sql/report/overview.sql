select
    count(*) as plays,
    count(distinct track_id) as tracks,
    count(distinct artist_name) as artists,
    coalesce(sum(listened_ms), 0) / 3600000.0 as hours,
    coalesce(sum(listened_ms) filter (where listened_ms_is_estimate), 0)
    / nullif(sum(listened_ms), 0) as estimated_share,
    count(distinct local_date) as active_days,
    min(local_date) as first_day,
    max(local_date) as last_day,
    count(*) filter (where source = 'api') as api_plays,
    count(*) filter (where source = 'export') as export_plays
from scope_plays
where counts_as_play
