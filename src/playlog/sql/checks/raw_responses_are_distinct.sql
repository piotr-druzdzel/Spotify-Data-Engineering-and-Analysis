-- The same answer to the same request, landed twice, is one response with two timestamps.
-- That is harmless for the plays (they are deduplicated), but each copy also vouches for a
-- stretch of time, so the copy with the later timestamp claims hours nobody looked at.
-- (The same plays in answer to a different cursor are fine: that is the question asked again
-- with nothing played in between.)
with responses as (
    select origin, request::varchar as request, payload::varchar as body
    from raw.api_responses
    where dataset = 'recently_played' and json_array_length(payload, '$.items') > 0
)

select count(*) as copies, min(origin) as first_origin, max(origin) as last_origin
from responses
group by request, body
having count(*) > 1
