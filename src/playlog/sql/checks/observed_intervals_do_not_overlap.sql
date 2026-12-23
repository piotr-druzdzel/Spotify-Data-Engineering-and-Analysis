-- The observed stretches are the result of a merge. If two of them still overlap or touch,
-- the merge is broken and the time in the overlap is counted twice.
select observed_from, observed_until, previous_until
from (
    select
        observed_from,
        observed_until,
        lag(observed_until) over (order by observed_from) as previous_until
    from observed_intervals
)
where observed_from <= previous_until or observed_until <= observed_from
