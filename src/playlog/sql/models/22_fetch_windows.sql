-- What each "recently played" request could actually see.
--
-- The endpoint only remembers the last 50 plays. A response with fewer items than its limit
-- therefore proves that we saw everything since the requested cursor, and an empty one proves
-- that nothing was played. A full response proves nothing about the time before its oldest
-- item: older plays may have fallen out of the window before we asked.
--
-- One more case, found in the 2022 data: with a limit below 50 the API hands out the OLDEST
-- plays after the cursor, not the newest. A full response then says nothing about the time
-- after its newest item either.
create or replace table fetch_windows as
with responses as (
    select
        fetched_at,
        origin,
        make_timestamptz((request ->> '$.params.after')::bigint * 1000) as requested_after,
        -- The response states the limit it applied. Without one the API defaults to 20, not 50.
        coalesce((payload ->> '$.limit')::integer, 20) as page_limit,
        coalesce(from_json(json_extract(payload, '$.items'), '["JSON"]'), []) as items
    from raw.api_responses
    where dataset = 'recently_played'
),

measured as (
    select
        fetched_at,
        origin,
        requested_after,
        page_limit,
        len(items) as items,
        len(items) > 0 and len(items) >= page_limit as is_saturated,
        -- Items arrive newest first, so the last one is the oldest play in the window. Its
        -- full length is assumed; a track of unknown length counts as starting when it ended.
        (items[-1] ->> '$.played_at')::timestamptz
        - to_milliseconds(coalesce((items[-1] ->> '$.track.duration_ms')::bigint, 0))
            as oldest_play_started_at,
        (items[1] ->> '$.played_at')::timestamptz as newest_play_ended_at
    from responses
)

select
    fetched_at,
    origin,
    requested_after,
    items,
    is_saturated,
    oldest_play_started_at,
    newest_play_ended_at,
    case
        when is_saturated or requested_after is null then oldest_play_started_at
        else requested_after
    end as observed_from,
    case
        when is_saturated and page_limit < 50 then newest_play_ended_at
        else fetched_at
    end as observed_until
from measured
