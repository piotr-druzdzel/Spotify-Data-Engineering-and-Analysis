-- Six hours is far longer than any track; a release year outside this range is a parsing bug.
select track_id, duration_ms, release_year
from dim_tracks
where duration_ms <= 0
    or duration_ms > 6 * 3600 * 1000
    or release_year < 1860
    or release_year > year(current_date) + 1
