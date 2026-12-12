-- Source-to-target reconciliation: one fact row per distinct work order in silver.
select (select count(distinct work_order_id) from {{ source('silver', 'work_orders') }}) as silver_orders,
       (select count(*) from {{ ref('fct_work_order') }}) as gold_orders
where silver_orders <> gold_orders
