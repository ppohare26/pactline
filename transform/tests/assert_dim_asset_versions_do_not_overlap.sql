-- T-PIPE-009: SCD2 versions of one engine are contiguous and never overlap; exactly one is current.
with v as (
    select engine_serial, valid_from, valid_to, is_current,
           lead(valid_from) over (partition by engine_serial order by valid_from) as next_from
    from {{ ref('dim_asset') }}
)
select engine_serial, valid_from, valid_to, next_from
from v
where valid_to < valid_from
   or (next_from is not null and next_from <> valid_to + 1)
   or (next_from is null and not is_current)
