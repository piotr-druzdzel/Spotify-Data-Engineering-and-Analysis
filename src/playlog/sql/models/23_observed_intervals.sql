-- Stretches of time for which the play history is known to be complete.
-- Everything between two rows of this table is a blind spot: plays may be missing there.
--
-- Fetch windows overlap and touch, so they are merged first. (A classic "gaps and islands"
-- problem: a new island starts when a window begins after every earlier window has ended.)
create or replace table observed_intervals as
with windows as (
    select observed_from, observed_until
    from fetch_windows
    where observed_from < observed_until

    union all

    -- The privacy export is complete by definition for the period it spans. Its first and last
    -- day are taken as whole days (in the listener's timezone): the export does not say when
    -- it was produced, and half of the last day must not be reported as a blind spot.
    select
        timezone(
            getvariable('timezone'),
            date_trunc('day', timezone(getvariable('timezone'), min(ts)))
        ),
        timezone(
            getvariable('timezone'),
            date_trunc('day', timezone(getvariable('timezone'), max(ts))) + interval 1 day
        )
    from raw.export_streams
    having count(ts) > 0
),

ordered as (
    select
        observed_from,
        observed_until,
        max(observed_until) over (
            order by observed_from, observed_until
            rows between unbounded preceding and 1 preceding
        ) as covered_until_before
    from windows
),

flagged as (
    select
        *,
        sum((covered_until_before is null or observed_from > covered_until_before)::integer)
            over (order by observed_from, observed_until) as island_id
    from ordered
)

select
    min(observed_from) as observed_from,
    max(observed_until) as observed_until
from flagged
group by island_id
