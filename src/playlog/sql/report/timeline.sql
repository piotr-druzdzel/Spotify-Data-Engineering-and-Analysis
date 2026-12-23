-- Plays per time bucket, with empty buckets kept (a day without plays is a zero, not a hole)
-- and the share of each bucket the pipeline could actually vouch for.
with period as (
    select
        timezone(getvariable('timezone'), getvariable('date_from')::timestamp) as starts_at,
        timezone(getvariable('timezone'), (getvariable('date_to') + 1)::timestamp) as ends_at
),

buckets as (
    select unnest(generate_series(
        date_trunc(getvariable('grain'), getvariable('date_from')::timestamp),
        date_trunc(getvariable('grain'), getvariable('date_to')::timestamp),
        ('1 ' || getvariable('grain'))::interval
    )) as bucket
),

-- A week or a month can stick out of the period at either end. Only the part inside it is
-- measured: the rest was never meant to be covered.
bounds as (
    select
        b.bucket::date as bucket,
        greatest(timezone(getvariable('timezone'), b.bucket), p.starts_at) as starts_at,
        least(
            timezone(getvariable('timezone'), b.bucket + ('1 ' || getvariable('grain'))::interval),
            p.ends_at
        ) as ends_at
    from buckets as b, period as p
),

plays as (
    select date_trunc(getvariable('grain'), local_date)::date as bucket, count(*) as plays
    from scope_plays
    where counts_as_play
    group by 1
),

-- An inner join on purpose: least() and greatest() skip NULLs, so a bucket without any
-- observed interval would otherwise come out as fully observed.
coverage as (
    select
        b.bucket,
        sum(epoch(least(o.observed_until, b.ends_at) - greatest(o.observed_from, b.starts_at)))
        / epoch(b.ends_at - b.starts_at) as observed_share
    from bounds as b
    inner join observed_intervals as o
        on o.observed_from < b.ends_at and o.observed_until > b.starts_at
    group by b.bucket, b.starts_at, b.ends_at
)

select
    b.bucket,
    coalesce(p.plays, 0) as plays,
    coalesce(c.observed_share, 0) as observed_share
from bounds as b
left join plays as p using (bucket)
left join coverage as c using (bucket)
order by b.bucket
