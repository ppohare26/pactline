{#- yyyymmdd integer key for dim_date from a DATE or TIMESTAMP expression. -#}
{% macro date_key(expr) -%}
    cast(strftime(cast({{ expr }} as date), '%Y%m%d') as integer)
{%- endmacro %}
