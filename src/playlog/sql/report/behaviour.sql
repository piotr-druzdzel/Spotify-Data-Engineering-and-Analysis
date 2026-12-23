-- How the listening happens. Only the privacy export records these fields.
select
    count(*) as streams,
    count(*) filter (where not counts_as_play) / nullif(count(*), 0) as skipped_early_share,
    count(*) filter (where is_shuffle) / nullif(count(*) filter (where is_shuffle is not null), 0)
        as shuffle_share,
    count(*) filter (where is_offline) / nullif(count(*) filter (where is_offline is not null), 0)
        as offline_share
from scope_plays
where source = 'export'
