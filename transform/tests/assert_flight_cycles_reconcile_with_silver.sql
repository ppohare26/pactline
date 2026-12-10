-- Source-to-target reconciliation: every silver telemetry row is one fact row, and back.
select 'silver_only' as side, count(*) as n
from {{ source('silver', 'engine_telemetry') }} s
anti join {{ ref('fct_flight_cycle') }} f using (engine_serial, cycle)
having count(*) > 0
union all
select 'gold_only', count(*)
from {{ ref('fct_flight_cycle') }} f
anti join {{ source('silver', 'engine_telemetry') }} s using (engine_serial, cycle)
having count(*) > 0
