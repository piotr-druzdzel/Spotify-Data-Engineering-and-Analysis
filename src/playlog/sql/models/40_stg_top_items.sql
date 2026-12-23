-- The listener's top tracks and artists as computed by Spotify, one snapshot per fetch.
--
-- This is the only place the API exposes anything like a yearly summary: `long_term` is
-- "calculated from ~1 year of data". It is a ranking only, without play counts.
create or replace table stg_top_items as
with pages as (
    select
        fetched_at as snapshot_at,
        split_part(request ->> '$.path', '/', 4) as item_type,
        request ->> '$.params.time_range' as time_range,
        coalesce((payload ->> '$.offset')::integer, 0) as page_offset,
        from_json(json_extract(payload, '$.items'), '["JSON"]') as items
    from raw.api_responses
    where dataset = 'top_items'
),

items as (
    select
        snapshot_at,
        item_type,
        time_range,
        page_offset + generate_subscripts(items, 1) as rank,
        unnest(items) as item
    from pages
)

select
    snapshot_at,
    item_type,
    time_range,
    rank,
    item ->> '$.id' as item_id,
    item ->> '$.name' as item_name,
    item ->> '$.artists[0].name' as artist_name
from items
