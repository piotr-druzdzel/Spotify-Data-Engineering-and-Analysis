-- The same track ending twice within five seconds is one play that reached us on two paths
-- (typically once from the privacy export and once from the API, at the edge between them).
-- The unique key cannot see this, because the two timestamps differ.
select track_id, ended_at, previous_ended_at
from (
    select
        track_id,
        ended_at,
        lag(ended_at) over (partition by track_id order by ended_at) as previous_ended_at
    from fct_plays
    where counts_as_play
)
where epoch_ms(ended_at) - epoch_ms(previous_ended_at) <= 5000
