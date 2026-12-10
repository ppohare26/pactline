-- One row per engine per day with flights (valid or quarantined): health indicators, the
-- day's weather at the engine's base, and data-quality coverage = valid / (valid + quarantined)
-- cycles, so consumers see the cost of bad data (data-model §1).
with valid as (
    select engine_serial, date_key,
           count(*) as cycles_valid,
           max(cycle) as max_cycle,
           {{ exact_avg('t50_lpt_outlet_temp_r') }} as avg_t50_lpt_outlet_temp_r,
           {{ exact_avg('t30_hpc_outlet_temp_r') }} as avg_t30_hpc_outlet_temp_r,
           {{ exact_avg('htbleed_bleed_enthalpy') }} as avg_htbleed_bleed_enthalpy,
           count(*) filter (where has_warnings) as cycles_warned
    from {{ ref('fct_flight_cycle') }}
    group by engine_serial, date_key
),
quarantined as (
    select engine_serial, {{ date_key('event_time') }} as date_key, count(*) as cycles_quarantined
    from {{ source('quarantine', 'engine_telemetry') }}
    where _replay_status = 'open' and engine_serial is not null and event_time is not null
    group by engine_serial, date_key
),
keys as (
    select engine_serial, date_key from valid
    union
    select engine_serial, date_key from quarantined
),
weather as (
    select base_code, {{ date_key('observed_at') }} as date_key,
           {{ exact_avg('temperature_2m_c', 2) }} as avg_temperature_2m_c,
           {{ exact_avg('relative_humidity_2m_pct', 2) }} as avg_relative_humidity_2m_pct
    from {{ source('silver', 'weather_hourly') }}
    group by base_code, date_key
)
select
    k.engine_serial,
    k.date_key,
    a.asset_sk,
    a.base_code,
    coalesce(v.cycles_valid, 0) as cycles_valid,
    coalesce(q.cycles_quarantined, 0) as cycles_quarantined,
    coalesce(v.cycles_warned, 0) as cycles_warned,
    round(coalesce(v.cycles_valid, 0) / (coalesce(v.cycles_valid, 0) + coalesce(q.cycles_quarantined, 0)), 4)
        as dq_coverage,
    v.max_cycle,
    v.avg_t50_lpt_outlet_temp_r,
    v.avg_t30_hpc_outlet_temp_r,
    v.avg_htbleed_bleed_enthalpy,
    w.avg_temperature_2m_c,
    w.avg_relative_humidity_2m_pct
from keys k
join {{ ref('dim_date') }} d on d.date_key = k.date_key
join {{ ref('dim_asset') }} a
    on a.engine_serial = k.engine_serial
   and d.date_day between a.valid_from and a.valid_to
left join valid v on v.engine_serial = k.engine_serial and v.date_key = k.date_key
left join quarantined q on q.engine_serial = k.engine_serial and q.date_key = k.date_key
left join weather w on w.base_code = a.base_code and w.date_key = k.date_key
