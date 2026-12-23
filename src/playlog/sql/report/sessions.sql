-- Complete listening sessions by the time listened. Every bucket is returned, also the empty
-- ones, so the chart keeps its natural order.
--
-- A session belongs to the report when at least one of its plays does. Sessions that run into
-- a blind spot are left out: their length is not known, only a lower bound of it.
with buckets (position, bucket, lower_minutes, upper_minutes) as (
    values
        (1, '< 15 min', 0, 15),
        (2, '15–30 min', 15, 30),
        (3, '30–60 min', 30, 60),
        (4, '1–2 h', 60, 120),
        (5, '2–4 h', 120, 240),
        (6, '4 h +', 240, 1000000)
),

in_scope as (
    select listened_ms / 60000.0 as minutes
    from fct_sessions
    where is_complete
        and session_id in (select session_id from scope_plays where counts_as_play)
)

select b.bucket, count(s.minutes) as sessions
from buckets as b
left join in_scope as s on s.minutes >= b.lower_minutes and s.minutes < b.upper_minutes
group by b.position, b.bucket
order by b.position
