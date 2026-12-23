-- One row per play reported by the "recently played" endpoint.
--
-- Consecutive API responses overlap, so the same play arrives several times. That is fine and
-- expected: the pipeline is idempotent because this model deduplicates on the natural key
-- (when the play ended, which track), not because the loader avoids fetching a play twice.
-- The first sighting wins: it is the closest in time to the play itself.
--
-- A play of a local file has no track id. It cannot be told apart from any other local file,
-- so it is left out here rather than counted under a key that means nothing.
create or replace table stg_recently_played as
with items as (
    select
        fetched_at,
        origin,
        unnest(from_json(json_extract(payload, '$.items'), '["JSON"]')) as item
    from raw.api_responses
    where dataset = 'recently_played'
),

parsed as (
    select
        (item ->> '$.played_at')::timestamptz as played_at,
        item ->> '$.track.id' as track_id,
        item ->> '$.context.type' as context_type,
        item ->> '$.context.uri' as context_uri,
        item -> '$.track' as track,
        fetched_at,
        origin
    from items
)

select
    played_at,
    track_id,
    context_type,
    context_uri,
    track,
    fetched_at as first_fetched_at,
    origin
from parsed
where played_at is not null and track_id is not null
qualify row_number() over (partition by played_at, track_id order by fetched_at, origin) = 1
