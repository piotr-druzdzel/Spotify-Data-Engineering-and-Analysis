-- Migration check: every row of the SQLite table kept in 2022-23 must exist in the staging table.
-- (Passes trivially when the legacy seed file is absent.)
select l.played_at, l.song_name
from raw.legacy_played_tracks as l
anti join stg_recently_played as r using (played_at)
