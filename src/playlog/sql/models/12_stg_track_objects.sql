-- Every track object the API has ever handed us, whichever endpoint it came from.
--
-- Four endpoints return the same track object. Collecting them in one place means the track
-- dimension has a single definition, and a new source of track objects is one more UNION here.
create or replace table stg_track_objects as
select first_fetched_at as observed_at, track
from stg_recently_played

union all

select fetched_at, unnest(from_json(json_extract(payload, '$.items'), '["JSON"]'))
from raw.api_responses
where dataset = 'top_items' and request ->> '$.path' = '/me/top/tracks'

union all

select fetched_at, unnest(from_json(json_extract(payload, '$.items'), '["JSON"]')) -> '$.track'
from raw.api_responses
where dataset = 'saved_tracks'

union all

-- "Get several tracks" returns null in the slot of an id it does not know.
select observed_at, track
from (
    select fetched_at as observed_at, unnest(from_json(json_extract(payload, '$.tracks'), '["JSON"]')) as track
    from raw.api_responses
    where dataset = 'tracks'
)
where track is not null
