-- The fact table: one row per stream of a track, from whichever source knows it best.
--
-- Two sources, one rule. The privacy export is complete and exact, so it wins for the whole
-- period it spans. API plays are used for the time before and after it. Without that rule
-- every play in the overlap would be counted twice.
--
-- The two sources do not agree on what a play is, and that cannot be repaired here:
--   * export: every stream, with the exact time listened (`ms_played`). A stream counts as a
--             play from 30 seconds, the threshold Spotify itself uses.
--   * API:    plays only, already selected by Spotify's own rule (which lets through a track
--             shorter than 30 seconds that was played to the end), and only the moment a play
--             ENDED. In the 2022-23 data `played_at` minus the previous `played_at` equals the
--             length of the current track (within 2 s) for 88% of the plays that follow the
--             previous one within ten minutes. Only 3 of 2,193 consecutive pairs fit the
--             length of the previous track and not that of the current one.
-- For API plays the time listened is therefore an estimate: the track's length, capped by the
-- time that actually passed since the previous play ended. It is an upper bound.
create or replace table fct_plays as
with export_span as (
    select min(ts) as covered_from, max(ts) as covered_until
    from raw.export_streams
),

api_plays as (
    select
        r.played_at as ended_at,
        r.track_id,
        r.context_type
    from stg_recently_played as r, export_span as s
    where (
        s.covered_until is null
        or r.played_at < s.covered_from
        -- The export counts in whole seconds, the API in milliseconds: a play that ended at
        -- 10:05:00.432 is the export's stream of 10:05:00, not a later one.
        or r.played_at >= s.covered_until + interval 1 second
    )
    -- At the two edges of the export the same play can still sit on both sides of the line,
    -- reported a few seconds apart. The same track ending within five seconds is one play.
    and not exists (
        select 1
        from stg_export_streams as e
        where e.track_id = r.track_id
            and abs(epoch_ms(e.ended_at) - epoch_ms(r.played_at)) <= 5000
    )
),

unioned as (
    select
        ended_at,
        track_id,
        'export' as source,
        ms_played,
        reason_start,
        reason_end,
        is_shuffle,
        is_skipped,
        is_offline,
        is_incognito,
        platform
    from stg_export_streams

    union all by name

    select ended_at, track_id, 'api' as source, context_type
    from api_plays
),

measured as (
    select
        u.*,
        t.duration_ms,
        date_diff(
            'millisecond',
            lag(u.ended_at) over (order by u.ended_at, u.track_id),
            u.ended_at
        ) as ms_since_previous_stream
    from unioned as u
    left join dim_tracks as t using (track_id)
),

timed as (
    select
        *,
        case
            when ms_played is not null then ms_played
            -- least() skips NULLs, so an unknown duration has to be ruled out explicitly:
            -- otherwise the "estimate" would be the whole gap since the previous play.
            when duration_ms is null then null
            when ms_since_previous_stream is null then duration_ms
            else least(duration_ms, ms_since_previous_stream)
        end as listened_ms,
        source = 'api' or coalesce(ms_played >= 30000, false) as counts_as_play
    from measured
),

-- Sessions are made of plays. A stream of two seconds is somebody skipping through a list:
-- it neither starts a listening session nor keeps one alive.
plays as (
    select
        ended_at,
        track_id,
        ended_at - to_milliseconds(coalesce(listened_ms, 0)) as started_at,
        lag(ended_at) over (order by ended_at, track_id) as previous_play_ended_at
    from timed
    where counts_as_play
),

sessionised as (
    select
        ended_at,
        track_id,
        sum(
            coalesce(
                started_at - previous_play_ended_at
                > to_minutes(getvariable('session_gap_minutes')),
                true
            )::integer
        ) over (order by ended_at, track_id) as session_id
    from plays
)

select
    t.ended_at,
    t.track_id,
    t.source,
    t.ended_at - to_milliseconds(coalesce(t.listened_ms, 0)) as started_at,
    t.listened_ms,
    t.ms_played is null as listened_ms_is_estimate,
    t.counts_as_play,
    s.session_id,
    -- Wall-clock time where the listener lives: "what hour was it for me", not for UTC.
    timezone(getvariable('timezone'), t.ended_at) as local_ended_at,
    timezone(getvariable('timezone'), t.ended_at)::date as local_date,
    hour(timezone(getvariable('timezone'), t.ended_at)) as local_hour,
    isodow(timezone(getvariable('timezone'), t.ended_at)) as local_isodow,
    t.context_type,
    t.reason_start,
    t.reason_end,
    t.is_shuffle,
    t.is_skipped,
    t.is_offline,
    t.is_incognito,
    t.platform
from timed as t
left join sessionised as s using (ended_at, track_id)
