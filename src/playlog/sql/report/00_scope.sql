-- The streams this report is about: everything inside the chosen period, with the track
-- attributes the other queries need. Every report query reads from here, so "what is in scope"
-- is decided in exactly one place.
create or replace temp table scope_plays as
select
    p.ended_at,
    p.local_ended_at,
    p.local_date,
    p.local_hour,
    p.local_isodow,
    p.track_id,
    p.source,
    p.session_id,
    p.listened_ms,
    p.listened_ms_is_estimate,
    p.counts_as_play,
    p.context_type,
    p.is_shuffle,
    p.is_offline,
    p.platform,
    t.track_name,
    t.artist_name,
    t.artist_id,
    t.album_type,
    t.release_year,
    t.popularity,
    t.has_catalog_metadata
from fct_plays as p
left join dim_tracks as t using (track_id)
where p.local_date between getvariable('date_from') and getvariable('date_to')
