{#- Order-independent average: sums exactly as DECIMAL (sensor values have at most 4 decimals),
    so a rebuild gives identical results whatever order rows are stored in (DQ-01, DQ-02).
    Plain DOUBLE sums depend on summation order. -#}
{% macro exact_avg(expr, decimals=4) -%}
    round(cast(avg(cast({{ expr }} as decimal(18, 4))) as double), {{ decimals }})
{%- endmacro %}
