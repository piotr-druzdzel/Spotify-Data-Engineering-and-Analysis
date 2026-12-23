with in_scope as (
    select *
    from fct_sessions
    where session_id in (select session_id from scope_plays where counts_as_play)
),

complete as (
    select * from in_scope where is_complete
),

-- Ordered with a tie-breaker instead of arg_max(): two sessions of the same length must
-- not make the report differ from one run to the next.
longest as (
    select local_started_at, listened_ms, plays
    from complete
    order by listened_ms desc, local_started_at
    limit 1
)

select
    (select count(*) from in_scope) as sessions,
    (select count(*) from complete) as complete_sessions,
    (select count(*) from in_scope where not is_complete) as cut_off_sessions,
    (select median(listened_ms) / 60000.0 from complete) as median_minutes,
    (select avg(plays) from complete) as average_plays,
    (select listened_ms / 60000.0 from longest) as longest_minutes,
    (select local_started_at from longest) as longest_started_at,
    (select plays from longest) as longest_plays
