-- Plays by the decade of the album's release. Decades without a play in between are kept, so
-- the axis has no silent jump from the 1950s to the 1970s.
with plays as (
    select (release_year // 10) * 10 as decade, count(*) as plays
    from scope_plays
    where counts_as_play and release_year is not null
    group by 1
),

decades as (
    select unnest(generate_series(
        (select min(decade) from plays), (select max(decade) from plays), 10
    )) as decade
)

select d.decade, coalesce(p.plays, 0) as plays
from decades as d
left join plays as p using (decade)
order by d.decade
