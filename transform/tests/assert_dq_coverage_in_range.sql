-- dq_coverage is a share and matches its counts.
select engine_serial, date_key, dq_coverage, cycles_valid, cycles_quarantined
from {{ ref('agg_asset_health_daily') }}
where dq_coverage < 0 or dq_coverage > 1
   or abs(dq_coverage - cycles_valid / (cycles_valid + cycles_quarantined)) > 0.0001
