-- Every stream has a time, a track and a source, and is either a play or not. Every play
-- belongs to a session; a stream too short to be a play belongs to none.
select ended_at, track_id, source, counts_as_play, session_id
from fct_plays
where ended_at is null
    or track_id is null
    or source is null
    or counts_as_play is null
    or (counts_as_play and session_id is null)
    or (not counts_as_play and session_id is not null)
