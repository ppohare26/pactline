# Anomaly detection: false-positive study and detection rates (FR-16, T-MON-005)

**Result:** at the defaults (k = 3.5, window = 168 batches, minimum history 14), **0.48% of clean hourly batches** (21 of 4,354) raised at least one anomaly, and 0.035% of metric verdicts (69 of 195,930) were false positives. An 80% volume drop (DQ-10), a Rankine-to-Celsius switch (DQ-06) and 10% nulls were detected in every sampled hour. A 50% volume drop was detected in only **18%** of hours.

Measured on 2026-12-21 with `pactline anomalies study --days 182` on the real C-MAPSS files through the gateway simulator (seed 7), 4,368 hourly batches of about 27 rows (11–46). No faults are injected, so every flag is a false positive.

## How the defaults were chosen

The approved plan said window 48. The study measured the grid below and **window 168 (one week of hours) was chosen instead**: half the false positives of 48, and better detection of large drops. A week also covers the daily rhythm of the feed. k stays 3.5: k = 4 would cut false positives further but miss 7% of 80% drops.

| k | Window | Batches flagged (clean) | Metric verdicts flagged | 80% drop | 50% drop | DQ-06 (°R → °C) | 10% nulls |
|---|---|---|---|---|---|---|---|
| **3.5** | **168** | **0.48% (21)** | **0.035% (69)** | **100%** | **18%** | **100%** | **100%** |
| 3.5 | 48 | 1.13% (49) | 0.090% (176) | 96% | 23% | 100% | 100% |
| 4.0 | 168 | 0.18% (8) | 0.012% (24) | 93% | 5% | 100% | 100% |
| 4.0 | 48 | 0.53% (23) | 0.028% (55) | 82% | 11% | 100% | 100% |
| 4.5 | 168 | 0.07% (3) | 0.005% (10) | 73% | 1% | 100% | 100% |
| 5.0 | 168 | 0.02% (1) | 0.002% (4) | 26% | 0% | 100% | 0% |

Detection rates come from replaying every 7th hour from hour 200 (595 hours) with the fault applied to that hour's metric (the volume, the T50 mean converted to °C, or the T50 null rate set to 0.10) against the clean history before it.

## False positives by metric (defaults)

| Metric | False positives |
|---|---|
| `mean:t30_hpc_outlet_temp_r` | 7 |
| `mean:w32_lpt_coolant_bleed_lbms` | 7 |
| `rows_distinct` | 7 |
| `mean:t24_lpc_outlet_temp_r` | 6 |
| `mean:t50_lpt_outlet_temp_r` | 6 |
| `mean:w31_hpt_coolant_bleed_lbms` | 6 |
| `mean:bpr_bypass_ratio` | 5 |
| `mean:htbleed_bleed_enthalpy` | 5 |
| `mean:p30_hpc_outlet_pressure_psia` | 5 |
| `mean:phi_fuel_flow_ratio` | 5 |
| `mean:nf_fan_speed_rpm` | 4 |
| `mean:ps30_hpc_static_pressure_psia` | 4 |
| `mean:nrf_corrected_fan_speed_rpm` | 2 |

No null-rate metric raised a false positive: clean nulls are 0, and the 0.02 floor keeps a flat zero from flagging noise.

## What this means in use

* At 0.48% of hours, a clean feed raises about **one medium anomaly incident every 9 days**. When the metric is back inside its band the timeline shows `passed_again`, so a reviewer can resolve it quickly; a repeat updates the open incident rather than opening a new one (FR-17).
* **Small volume drops are hard to see at this volume.** With a median of 27 rows an hour and a MAD of 3, the band is about 27 ± 15 rows, so a 50% drop (to about 13) is often inside it. The `tel_batch_volume` contract rule (20–250 rows) and the volume SLA stay the guard for that; the anomaly adds a second signal for large drops and catches drifts no fixed range describes.

## In the pipeline (T-MON-003, T-MON-004)

`tests/pipeline/test_faults.py` runs the real pipeline with faults on synthetic data:

* No anomaly is recorded on the first 14 delivering hours (T-MON-004).
* DQ-10 at T07 opens a medium `rows_distinct` anomaly incident; DQ-06 at T10 opens a medium anomaly incident on the T50 mean, while the contract still quarantines the rows (T-MON-003).
* A blocked batch (T05) is neither judged nor used as history, and a redelivered duplicate batch (T12) raises no volume anomaly, because volume is judged on distinct rows.

## Reproduce

```bash
make data
uv run pactline anomalies study --days 182                 # defaults
uv run pactline anomalies study --days 182 --k 4 --window 48
```
