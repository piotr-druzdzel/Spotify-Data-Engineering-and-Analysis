-- How much of the period the pipeline can vouch for, and how often a fetch hit the API's limit.
with period as (
    select
        timezone(getvariable('timezone'), getvariable('date_from')::timestamp) as starts_at,
        timezone(getvariable('timezone'), (getvariable('date_to') + 1)::timestamp) as ends_at
),

observed as (
    select
        coalesce(sum(
            epoch(least(o.observed_until, p.ends_at) - greatest(o.observed_from, p.starts_at))
        ), 0) as seconds
    from period as p
    inner join observed_intervals as o
        on o.observed_from < p.ends_at and o.observed_until > p.starts_at
),

export_span as (
    select min(ts) as covered_from, max(ts) as covered_until from raw.export_streams
),

-- A full response only matters where the export does not already hold the complete record.
fetches as (
    select count(*) as fetches, count(*) filter (where w.is_saturated) as saturated_fetches
    from fetch_windows as w, period as p, export_span as e
    where w.fetched_at >= p.starts_at
        and w.fetched_at < p.ends_at
        and (e.covered_until is null or w.fetched_at < e.covered_from or w.fetched_at > e.covered_until)
)

select
    observed.seconds / epoch(period.ends_at - period.starts_at) as observed_share,
    fetches.fetches,
    fetches.saturated_fetches
from observed, period, fetches
