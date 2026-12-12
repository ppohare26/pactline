-- One row per day covering every date that any fact refers to.
with bounds as (
    select least(
               (select min(cast(event_time as date)) from {{ source('silver', 'engine_telemetry') }}),
               (select min(cast(opened_at as date)) from {{ source('silver', 'work_orders') }}),
               (select min(snapshot_date) from {{ source('silver', 'asset_registry') }})
           ) as first_day,
           greatest(
               (select max(cast(event_time as date)) from {{ source('silver', 'engine_telemetry') }}),
               (select max(cast(coalesce(closed_at, updated_at) as date)) from {{ source('silver', 'work_orders') }}),
               (select max(snapshot_date) from {{ source('silver', 'asset_registry') }})
           ) as last_day
),
days as (
    select cast(d as date) as date_day
    from bounds, generate_series(first_day, last_day, interval 1 day) as g(d)
    where first_day is not null
)
select
    {{ date_key('date_day') }} as date_key,
    date_day,
    extract(year from date_day) as year,
    extract(quarter from date_day) as quarter,
    extract(month from date_day) as month,
    strftime(date_day, '%B') as month_name,
    extract(day from date_day) as day_of_month,
    isodow(date_day) as day_of_week,
    strftime(date_day, '%A') as day_name,
    weekofyear(date_day) as iso_week,
    isodow(date_day) in (6, 7) as is_weekend
from days
