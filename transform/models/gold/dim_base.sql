-- One row per (fictional) maintenance base. Coordinates match pactline.sources.weather.BASES.
select base_code, base_name, climate, latitude, longitude
from {{ ref('dim_base_seed') }}
