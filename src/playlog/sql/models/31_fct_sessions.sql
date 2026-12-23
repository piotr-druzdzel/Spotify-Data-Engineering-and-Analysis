-- One row per listening session: a run of plays with no pause longer than the configured gap.
--
-- `is_complete` says whether we saw the session begin and end. It is complete when the
-- pipeline was watching for a whole gap before its first play and a whole gap after its last
-- one. Otherwise the session runs into a blind spot: what we have is a part of it, and its
-- length is only a lower bound. In data collected through the API such a session often has
-- exactly 50 plays, which is the limit of the API and not a habit of the listener.
create or replace table fct_sessions as
with sessions as (
    select
        p.session_id,
        min(p.started_at) as started_at,
        max(p.ended_at) as ended_at,
        count(*) as plays,
        count(distinct p.track_id) as tracks,
        count(distinct t.artist_name) as artists,
        coalesce(sum(p.listened_ms), 0) as listened_ms
    from fct_plays as p
    left join dim_tracks as t using (track_id)
    where p.session_id is not null
    group by p.session_id
)

select
    s.session_id,
    s.started_at,
    s.ended_at,
    timezone(getvariable('timezone'), s.started_at) as local_started_at,
    s.plays,
    s.tracks,
    s.artists,
    s.listened_ms,
    exists (
        select 1
        from observed_intervals as o
        where o.observed_from <= s.started_at - to_minutes(getvariable('session_gap_minutes'))
            and o.observed_until >= s.ended_at + to_minutes(getvariable('session_gap_minutes'))
    ) as is_complete
from sessions as s
