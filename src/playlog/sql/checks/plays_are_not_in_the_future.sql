-- A check such as "every play is from the last 24 hours" fails as soon as a run is late. The invariant that really holds is simpler: nobody listens in the future.
select ended_at, track_id
from fct_plays
where ended_at > now() + interval 1 day
