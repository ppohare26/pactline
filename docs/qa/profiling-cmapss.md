# C-MAPSS profiling (Stage 3)

**Date:** 2026-12-08 · **Purpose:** check the `engine_telemetry` contract's design-time assumptions against the real NASA files before the engine enforces them ([data-sources.md](../data-sources.md), "verified by profiling in Stage 3").
**Data:** `CMAPSSData.zip` from `https://data.nasa.gov/docs/legacy/CMAPSSData.zip`, SHA-256 `74bef434a34db25c7bf72e668ea4cd52afe5f2cf8e44367c55a82bfd91a5a34f`. Training files: 160,359 rows, 709 engines. Test files: 104,897 rows, 707 engines. Raw data is not committed; `make data` downloads and verifies it.
**Method:** DuckDB queries over all four subsets (FD001–FD004), train and test. The queries are reproduced by `tests/data/test_cmapss_real.py` (`make test-data`).

## 1. Results at a glance

| Assumption in contract v1.0.0 | Finding | Action |
|---|---|---|
| Provisional ranges (op settings, 21 sensors, cycle) contain real data | **Confirmed.** Every observed value in train and test is inside its range, with margin | Kept; `calibrationStatus: profiled` |
| T2 regime ranges: 20k ft ≈ 460–465 °R, 25k ft ≈ 489–493 °R | **Wrong: swapped.** 20k ft is 491.19 °R and 25k ft is 462.54 °R | Fixed in v2.0.0 ([D-004](defect-log.md)) |
| Sensors 1, 5, 6, 10, 16, 18, 19 are constant by design | **Confirmed, with nuance.** 1, 5, 18, 19 have exactly one value per regime; 6, 10, 16 are quantised and take 2–17 values per regime (near-constant). None is a useful stuck-sensor signal | Kept excluded from `tel_stuck_sensor` |
| Varying sensors never repeat for 30 cycles | **Confirmed.** Longest run of identical consecutive values on any varying sensor: 11 cycles (htBleed, an integer-valued channel). All others ≤ 5 | `minRunLength: 30` kept; **0 false positives** |
| T50 spike rule (×10 previous change, per engine) is safe on clean data | **Wrong.** FD002/FD004 change regime almost every cycle, so T50 jumps between regime levels: 470 false positives | Spike rule redesigned ([D-006](defect-log.md)) |

## 2. Operating regimes

`op_setting_1` (altitude, kft) identifies six regimes; values sit within ±0.01 of the nominal altitude.

| Regime | Altitude | Rows (train) | T2 (°R), single value |
|---|---|---|---|
| sea_level | 0 | 62,633 | 518.67 |
| alt_10k | 10 | 17,320 | 489.05 |
| alt_20k | 20 | 17,213 | **491.19** |
| alt_25k | 25 | 17,141 | **462.54** |
| alt_35k | 35 | 17,199 | 449.44 |
| alt_42k | 42 | 28,853 | 445.00 |

The test files show the same six regimes and the same T2 values.

## 3. Spike rule calibration (T50, `tel_t50_spike`)

False positives on the 160,359 clean training rows, relative rule with a 20-cycle window:

| Partition | Reference | Factor 10 | Factor 20 |
|---|---|---|---|
| engine | previous value | 475 | 241 |
| engine | rolling median | 371 | 182 |
| engine + regime | previous value | 9 | 0 |
| engine + regime | rolling median | 68 | 0 |

Ratio of |value − rolling median| to the median cycle-to-cycle change, per engine and regime, on clean data: **maximum 16.3** (FD004), 99.99th percentile 14.9.

Median cycle-to-cycle change of T50 within a regime: **3.9 °R** in every subset (99th percentile ≈ 15 °R).

**Decision (contract v2.0.0):** partition by engine **and** `operating_regime`, use the rolling median as the reference (so the cycle after a spike is not also flagged), factor **25** (about 1.5× the largest clean ratio). The detection floor is therefore about 25 × 3.9 ≈ **100 °R** above the recent level. A "10× normal" spike, as Stage 1 worded DQ-18, cannot be told apart from noise on this data; DQ-18 is now defined as a +150 °R single-cycle spike (≈ 40× normal), and a test checks that a +60 °R spike is *not* flagged.

## 4. Engine result on clean data

| Data | Rows | Valid | Quarantined | Row-rule failures |
|---|---|---|---|---|
| Train FD001–FD004 | 160,359 | 160,359 | 0 | 0 |
| Test FD001–FD004 | 104,897 | 104,897 | 0 | 0 |

(Dataset check `tel_batch_volume` fails in these runs by design: the whole file is one batch, not an hourly gateway batch.)

## 5. Seeded faults on real data

| Scenario | Fault injected | Detected as |
|---|---|---|
| DQ-07 stuck sensor | Nc held at 9050.0 for 40 cycles on one engine | `tel_stuck_sensor[nc_core_speed_rpm]`: exactly 40 rows; no other channel |
| DQ-18 spike | +150 °R on T50 for one cycle | `tel_t50_spike`: exactly 1 row (not the next cycle) |
| DQ-18 below floor | +60 °R on T50 | Not flagged (by design) |
| DQ-06 unit switch | T2 converted to °C for one engine | `tel_t2_regime_range`: every row of that engine |
| DQ-16 counter reset | One cycle counter reduced by 100 | `tel_cycle_monotonic` |
| DQ-11 unknown engine | Engine removed from the registry | `engine_serial:fk`: every row of that engine |
