-- A few single facts worth a sentence each. Every "the most ..." is picked with an explicit
-- tie-breaker, so equal candidates always resolve the same way.
with days as (
    select local_date, count(*) as plays, coalesce(sum(listened_ms), 0) / 3600000.0 as hours
    from scope_plays
    where counts_as_play
    group by local_date
),

busiest as (
    select * from days order by plays desc, local_date limit 1
),

replays as (
    select local_date, track_id, min(track_name) as track_name,
        min(artist_name) as artist_name, count(*) as plays
    from scope_plays
    where counts_as_play
    group by local_date, track_id
),

most_replayed as (
    select * from replays order by plays desc, local_date, track_id limit 1
),

calendar as (
    select unnest(generate_series(
        getvariable('date_from')::timestamp, getvariable('date_to')::timestamp, interval 1 day
    )) as day
)

select
    (select local_date from busiest) as busiest_day,
    (select plays from busiest) as busiest_day_plays,
    (select hours from busiest) as busiest_day_hours,
    (select track_name from most_replayed) as replay_track,
    (select track_id from most_replayed) as replay_track_id,
    (select artist_name from most_replayed) as replay_artist,
    (select local_date from most_replayed) as replay_day,
    (select plays from most_replayed) as replay_plays,
    (
        select count(*) filter (where local_isodow >= 6) / nullif(count(*), 0)
        from scope_plays
        where counts_as_play
    ) as weekend_share,
    -- What an even spread over the days of this particular period would give.
    (select count(*) filter (where isodow(day) >= 6) / count(*) from calendar) as weekend_day_share
