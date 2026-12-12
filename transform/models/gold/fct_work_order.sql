-- Accumulating snapshot: one row per work order, latest state plus milestone timestamps,
-- rebuilt from the change records in silver (contract pactline-work-orders v2).
with changes as (
    select * from {{ source('silver', 'work_orders') }}
),
latest as (
    select * from changes
    qualify row_number() over (partition by work_order_id order by updated_at desc) = 1
),
milestones as (
    select work_order_id,
           min(updated_at) filter (where status = 'in_progress') as started_at,
           min(updated_at) filter (where status in ('closed', 'cancelled')) as ended_at,
           count(*) as change_count
    from changes
    group by work_order_id
)
select
    l.work_order_id,
    a.asset_sk,
    l.engine_serial,
    l.base_code,
    l.work_order_type,
    l.priority,
    l.status as current_status,
    l.engine_cycle_at_open,
    l.opened_at,
    m.started_at,
    l.closed_at,
    m.ended_at,
    l.labor_hours,
    {{ date_key('l.opened_at') }} as opened_date_key,
    case when l.closed_at is not null then {{ date_key('l.closed_at') }} end as closed_date_key,
    round(date_diff('second', l.opened_at, m.ended_at) / 3600.0, 2) as hours_to_end,
    m.change_count,
    l.updated_at as last_updated_at
from latest l
join milestones m using (work_order_id)
left join {{ ref('dim_asset') }} a
    on a.engine_serial = l.engine_serial
   and cast(l.opened_at as date) between a.valid_from and a.valid_to
