-- Spotify's popularity score (0-100) of each played track, in bands of ten.
with bands as (
    select unnest(generate_series(0, 90, 10)) as band
),

plays as (
    select least(popularity // 10, 9) * 10 as band, count(*) as plays
    from scope_plays
    where counts_as_play and popularity is not null
    group by 1
)

select b.band, coalesce(p.plays, 0) as plays
from bands as b
left join plays as p using (band)
order by b.band
