select
    round(median(release_year))::integer as median_release_year,
    count(*) filter (where release_year is not null) / nullif(count(*), 0) as known_share,
    count(*) filter (where release_year < 1990)
    / nullif(count(*) filter (where release_year is not null), 0) as before_1990_share,
    count(*) filter (where album_type = 'compilation')
    / nullif(count(*) filter (where album_type is not null), 0) as compilation_share,
    count(*) filter (where regexp_matches(track_name, '(?i)remaster'))
    / nullif(count(*) filter (where track_name is not null), 0) as remaster_share
from scope_plays
where counts_as_play
