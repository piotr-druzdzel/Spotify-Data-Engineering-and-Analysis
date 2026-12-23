-- An estimate may never exceed the length of the track it is an estimate for.
select p.ended_at, p.track_id, p.listened_ms, t.duration_ms
from fct_plays as p
left join dim_tracks as t using (track_id)
where p.listened_ms < 0
    or (p.listened_ms_is_estimate and p.listened_ms > t.duration_ms)
