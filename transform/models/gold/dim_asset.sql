-- SCD type 2: one row per engine per version of (base, status, model), from daily registry
-- snapshots. A new version starts on the first snapshot where any tracked attribute changed.
-- The first version is valid from the install date, so earlier events still find their engine.
with snapshots as (
    select engine_serial, snapshot_date, cmapss_subset, engine_model, base_code, install_date, status,
           concat_ws('|', base_code, status, engine_model) as tracked
    from {{ source('silver', 'asset_registry') }}
),
flagged as (
    select *, lag(tracked) over (partition by engine_serial order by snapshot_date) as prev_tracked
    from snapshots
),
versions as (
    select * from flagged where prev_tracked is null or prev_tracked <> tracked
),
dated as (
    select *,
           row_number() over (partition by engine_serial order by snapshot_date) as version,
           lead(snapshot_date) over (partition by engine_serial order by snapshot_date) as next_from
    from versions
)
select
    md5(engine_serial || '|' || cast(snapshot_date as varchar)) as asset_sk,
    engine_serial,
    version,
    cmapss_subset,
    engine_model,
    base_code,
    install_date,
    status,
    case when version = 1 then least(install_date, snapshot_date) else snapshot_date end as valid_from,
    coalesce(next_from - 1, date '9999-12-31') as valid_to,
    next_from is null as is_current,
    snapshot_date as first_seen_snapshot
from dated
