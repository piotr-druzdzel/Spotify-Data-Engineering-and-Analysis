-- The listener's saved ("liked") tracks, as of the most recent complete snapshot.
--
-- A snapshot is a full dump of the library, fetched page by page, so only a whole one describes
-- the library. A snapshot is whole when its pages add up to the total Spotify reported. One
-- that was interrupted is ignored instead of making most of the library look deleted.
-- `added_at` goes back to the day the account was created: it is a long history that the
-- 50-play window of the "recently played" endpoint can never give.
create or replace table stg_saved_tracks as
with pages as (
    select
        fetched_at as snapshot_at,
        (payload ->> '$.total')::integer as total,
        coalesce(from_json(json_extract(payload, '$.items'), '["JSON"]'), []) as items
    from raw.api_responses
    where dataset = 'saved_tracks'
),

snapshots as (
    select snapshot_at
    from pages
    group by snapshot_at
    having max(total) is null or sum(len(items)) >= max(total)
),

items as (
    select p.snapshot_at, unnest(p.items) as item
    from pages as p
    where p.snapshot_at = (select max(snapshot_at) from snapshots)
)

select
    snapshot_at,
    (item ->> '$.added_at')::timestamptz as added_at,
    item ->> '$.track.id' as track_id
from items
where item ->> '$.track.id' is not null
qualify row_number() over (partition by item ->> '$.track.id' order by item ->> '$.added_at') = 1
