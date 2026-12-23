select
    count(*) filter (where popularity is not null) / nullif(count(*), 0) as known_share,
    median(popularity) as median_popularity,
    count(*) filter (where popularity < 30)
    / nullif(count(*) filter (where popularity is not null), 0) as deep_cut_share,
    count(*) filter (where popularity >= 70)
    / nullif(count(*) filter (where popularity is not null), 0) as hit_share
from scope_plays
where counts_as_play
