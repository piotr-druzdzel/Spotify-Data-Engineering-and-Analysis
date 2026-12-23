-- A play is identified by when it ended and which track it was. A duplicate means the
-- deduplication in staging is broken and every number downstream is inflated.
select ended_at, track_id, count(*) as copies
from fct_plays
group by ended_at, track_id
having count(*) > 1
