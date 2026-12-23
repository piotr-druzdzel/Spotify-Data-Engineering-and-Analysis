-- Listening by weekday and hour, next to how much of each slot the pipeline was watching.
--
-- A slot nobody observed has no plays for a different reason than a slot in which nothing was
-- played. The report needs to tell the two apart, so every slot comes with the hours it was
-- observed for and the hours it had in the period.
with hours as (
    select unnest(generate_series(
        getvariable('date_from')::timestamp,
        (getvariable('date_to') + 1)::timestamp,
        interval 1 hour
    )) as local_start
),

-- Each local hour as an interval of real time. The end of one is the start of the next, so
-- the intervals tile the period exactly, also across a change to or from summer time.
bounds as (
    select
        local_start,
        timezone(getvariable('timezone'), local_start) as starts_at,
        lead(timezone(getvariable('timezone'), local_start)) over (order by local_start) as ends_at
    from hours
),

-- An inner join on purpose: least() and greatest() skip NULLs (see timeline.sql).
observed as (
    select
        b.local_start,
        sum(epoch(least(o.observed_until, b.ends_at) - greatest(o.observed_from, b.starts_at)))
            as observed_seconds
    from bounds as b
    inner join observed_intervals as o
        on o.observed_from < b.ends_at and o.observed_until > b.starts_at
    where b.ends_at is not null
    group by b.local_start
),

slots as (
    select
        isodow(b.local_start) as isodow,
        hour(b.local_start) as hour,
        sum(epoch(b.ends_at - b.starts_at)) / 3600.0 as total_hours,
        coalesce(sum(o.observed_seconds), 0) / 3600.0 as observed_hours
    from bounds as b
    left join observed as o using (local_start)
    where b.ends_at is not null
    group by 1, 2
),

listened as (
    select
        local_isodow as isodow,
        local_hour as hour,
        count(*) as plays,
        coalesce(sum(listened_ms), 0) / 60000.0 as minutes
    from scope_plays
    where counts_as_play
    group by 1, 2
)

select
    s.isodow,
    s.hour,
    s.total_hours,
    s.observed_hours,
    coalesce(l.plays, 0) as plays,
    coalesce(l.minutes, 0) as minutes
from slots as s
left join listened as l using (isodow, hour)
order by s.isodow, s.hour
