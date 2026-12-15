{% set sensors = ['t24', 't30', 't50', 'p30', 'ps30', 'phi', 'bpr', 'htbleed'] %}
-- One row per engine per cycle: regime-normalised sensor features for the RUL experiment
-- (FR-25). Each sensor is standardised within its operating regime, then smoothed per engine
-- (10-cycle rolling mean) and trended (20-cycle slope). The label `rul_cycles` is known only for
-- engines whose removal is recorded as a work order. Regime statistics use exact DECIMAL sums and
-- the rolling windows run over rows sorted by (engine, cycle), so rebuilds are byte-identical.
with base as (
    select engine_serial, cycle, date_key, operating_regime,
           t24_lpc_outlet_temp_r as t24, t30_hpc_outlet_temp_r as t30, t50_lpt_outlet_temp_r as t50,
           p30_hpc_outlet_pressure_psia as p30, ps30_hpc_static_pressure_psia as ps30,
           phi_fuel_flow_ratio as phi, bpr_bypass_ratio as bpr, htbleed_bleed_enthalpy as htbleed
    from {{ ref('fct_flight_cycle') }}
),
regime_stats as (
    -- Exact sums (DECIMAL) so the mean and standard deviation do not depend on row order.
    select operating_regime,
    {%- for s in sensors %}
           sum(cast({{ s }} as decimal(18, 4))) as {{ s }}_sum,
           sum(cast({{ s }} as decimal(18, 4)) * cast({{ s }} as decimal(18, 4))) as {{ s }}_sq,
           count({{ s }}) as {{ s }}_n{{ ',' if not loop.last }}
    {%- endfor %}
    from base
    group by operating_regime
),
z as (
    select b.engine_serial, b.cycle, b.date_key, b.operating_regime,
    {%- for s in sensors %}
           (b.{{ s }} - cast(r.{{ s }}_sum as double) / r.{{ s }}_n)
             / nullif(sqrt(greatest(cast(r.{{ s }}_sq as double) / r.{{ s }}_n
                                    - power(cast(r.{{ s }}_sum as double) / r.{{ s }}_n, 2), 0)), 0)
             as z_{{ s }}{{ ',' if not loop.last }}
    {%- endfor %}
    from base b
    join regime_stats r using (operating_regime)
),
removals as (
    select engine_serial, min(engine_cycle_at_open) as removal_cycle
    from {{ ref('fct_work_order') }}
    where work_order_type = 'engine_removal'
    group by engine_serial
)
select
    z.engine_serial,
    z.cycle,
    z.date_key,
    z.operating_regime,
    {%- for s in sensors %}
    round(avg(z_{{ s }}) over w10, 6) as {{ s }}_mean_10,
    -- A slope needs two points; regr_slope over one returns NaN, which would poison training (D-018).
    case when count(z_{{ s }}) over w20 >= 2
         then round(regr_slope(z_{{ s }}, z.cycle) over w20, 6) end as {{ s }}_slope_20,
    {%- endfor %}
    count(*) over w20 as window_cycles,
    r.removal_cycle - z.cycle as rul_cycles
from z
left join removals r using (engine_serial)
window w10 as (partition by z.engine_serial order by z.cycle rows between 9 preceding and current row),
       w20 as (partition by z.engine_serial order by z.cycle rows between 19 preceding and current row)
