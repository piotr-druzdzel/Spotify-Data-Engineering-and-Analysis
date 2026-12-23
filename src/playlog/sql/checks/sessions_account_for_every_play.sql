-- Sessions are a regrouping of plays: none may be lost or counted twice on the way.
select s.plays_in_sessions, p.plays_in_fact
from (select coalesce(sum(plays), 0) as plays_in_sessions from fct_sessions) as s,
    (select count(*) filter (where counts_as_play) as plays_in_fact from fct_plays) as p
where s.plays_in_sessions <> p.plays_in_fact
