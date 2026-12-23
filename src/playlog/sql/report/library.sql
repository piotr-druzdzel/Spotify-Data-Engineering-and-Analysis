-- Saved tracks by the year they were added to the library.
select
    year(timezone(getvariable('timezone'), s.added_at)) as year,
    count(*) as tracks,
    median(t.release_year)::integer as median_release_year
from stg_saved_tracks as s
left join dim_tracks as t using (track_id)
group by 1
order by 1
