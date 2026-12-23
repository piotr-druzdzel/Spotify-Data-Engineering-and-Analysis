-- What a play was started from. Only the API knows this; the export has no such field.
select coalesce(context_type, 'other') as context, count(*) as plays
from scope_plays
where counts_as_play and source = 'api'
group by 1
order by plays desc, context
