-- One row per engine per flight cycle: validated telemetry joined to the engine version that
-- was valid on the flight date. Late rows land on their event date ("merged into the correct
-- partition", DQ-17).
select
    t.engine_serial,
    t.cycle,
    a.asset_sk,
    {{ date_key('t.event_time') }} as date_key,
    t.event_time,
    t.gateway_received_at,
    t.gateway_batch_id,
    date_diff('second', t.event_time, t.gateway_received_at) as arrival_delay_s,
    t.operating_regime,
    t.op_setting_1,
    t.op_setting_2,
    t.op_setting_3,
    t.t2_fan_inlet_temp_r,
    t.t24_lpc_outlet_temp_r,
    t.t30_hpc_outlet_temp_r,
    t.t50_lpt_outlet_temp_r,
    t.p2_fan_inlet_pressure_psia,
    t.p15_bypass_duct_pressure_psia,
    t.p30_hpc_outlet_pressure_psia,
    t.nf_fan_speed_rpm,
    t.nc_core_speed_rpm,
    t.epr_engine_pressure_ratio,
    t.ps30_hpc_static_pressure_psia,
    t.phi_fuel_flow_ratio,
    t.nrf_corrected_fan_speed_rpm,
    t.nrc_corrected_core_speed_rpm,
    t.bpr_bypass_ratio,
    t.farb_burner_fuel_air_ratio,
    t.htbleed_bleed_enthalpy,
    t.nf_dmd_demanded_fan_speed_rpm,
    t.pcnfr_dmd_demanded_corrected_fan_speed,
    t.w31_hpt_coolant_bleed_lbms,
    t.w32_lpt_coolant_bleed_lbms,
    len(t._warned_rules) > 0 as has_warnings
from {{ source('silver', 'engine_telemetry') }} t
left join {{ ref('dim_asset') }} a
    on a.engine_serial = t.engine_serial
   and cast(t.event_time as date) between a.valid_from and a.valid_to
