# Data sources

**Rules for the whole project:** public or synthetic data only; every organisation, base, engine serial and work order is fictional; raw data is never committed to git.

## 1. NASA C-MAPSS turbofan degradation data (core telemetry)

- **What:** simulated run-to-failure trajectories of turbofan engines. Each row is one engine at one flight cycle: unit number, cycle, 3 operating settings and 21 sensors.
- **Citation (required):** A. Saxena and K. Goebel (2008). *Turbofan Engine Degradation Simulation Data Set*. NASA Prognostics Data Repository, NASA Ames Research Center, Moffett Field, CA.
- **Access:** public download from NASA (`https://data.nasa.gov/docs/legacy/CMAPSSData.zip`, listed in the [data.gov catalog](https://catalog.data.gov/dataset/cmapss-jet-engine-simulated-data); also the NASA Prognostics Center of Excellence repository). No account. The server is slow and sometimes drops connections; the downloader retries with backoff.
- **Handling:** `make data` (Stage 3, `pactline.sources.cmapss`) fetches the archive into `data/landing/cmapss/`, **verifies its SHA-256** (`74bef434…a5a34f`, pinned in code) and refuses to proceed on mismatch. `data/` is git-ignored. Profiling results: [qa/profiling-cmapss.md](qa/profiling-cmapss.md).

| Subset | Training engines | Operating conditions | Fault modes |
|---|---|---|---|
| FD001 | 100 | 1 (sea level) | 1 (HPC degradation) |
| FD002 | 260 | 6 | 1 |
| FD003 | 100 | 1 | 2 (HPC + fan) |
| FD004 | 249 | 6 | 2 |
| **Total** | **709** | | |

The raw files are space-separated with no header. The gateway simulator maps columns to contract names:

| Raw position | Contract column | Symbol | Unit | Varying by design? |
|---|---|---|---|---|
| 1 | (→ `engine_serial` = `ESN-<subset>-<unit:03d>`) | unit | — | — |
| 2 | `cycle` | time | cycles | — |
| 3–5 | `op_setting_1..3` | altitude, Mach, TRA | kft, –, ° | — |
| 6 | `t2_fan_inlet_temp_r` | T2 | °R | **No** |
| 7 | `t24_lpc_outlet_temp_r` | T24 | °R | Yes |
| 8 | `t30_hpc_outlet_temp_r` | T30 | °R | Yes |
| 9 | `t50_lpt_outlet_temp_r` | T50 | °R | Yes |
| 10 | `p2_fan_inlet_pressure_psia` | P2 | psia | **No** |
| 11 | `p15_bypass_duct_pressure_psia` | P15 | psia | **No** (near-constant) |
| 12 | `p30_hpc_outlet_pressure_psia` | P30 | psia | Yes |
| 13 | `nf_fan_speed_rpm` | Nf | rpm | Yes |
| 14 | `nc_core_speed_rpm` | Nc | rpm | Yes |
| 15 | `epr_engine_pressure_ratio` | epr | – | **No** |
| 16 | `ps30_hpc_static_pressure_psia` | Ps30 | psia | Yes |
| 17 | `phi_fuel_flow_ratio` | phi | pps/psi | Yes |
| 18 | `nrf_corrected_fan_speed_rpm` | NRf | rpm | Yes |
| 19 | `nrc_corrected_core_speed_rpm` | NRc | rpm | Yes |
| 20 | `bpr_bypass_ratio` | BPR | – | Yes |
| 21 | `farb_burner_fuel_air_ratio` | farB | – | **No** |
| 22 | `htbleed_bleed_enthalpy` | htBleed | – | Yes |
| 23 | `nf_dmd_demanded_fan_speed_rpm` | Nf_dmd | rpm | **No** |
| 24 | `pcnfr_dmd_demanded_corrected_fan_speed` | PCNfR_dmd | % | **No** |
| 25 | `w31_hpt_coolant_bleed_lbms` | W31 | lbm/s | Yes |
| 26 | `w32_lpt_coolant_bleed_lbms` | W32 | lbm/s | Yes |

"Varying by design" follows the commonly reported behaviour of FD001, where sensors 1, 5, 6, 10, 16, 18 and 19 are constant or near-constant. **Verified by profiling in Stage 3** ([results](qa/profiling-cmapss.md)): within a regime, sensors 1, 5, 18 and 19 take exactly one value, and 6, 10 and 16 are quantised near-constants; no varying channel repeats for more than 11 cycles.

**Operating regime** (contract column `operating_regime`, added in contract 2.0.0): the gateway labels each snapshot with its flight condition from `op_setting_1` (altitude 0, 10, 20, 25, 35 or 42 kft → `sea_level`, `alt_10k` … `alt_42k`). Sensor levels differ by regime, so sequence rules on sensors compare cycles within a regime.

## 2. Telemetry gateway simulator (our code, Stage 4)

Turns static trajectories into a live-looking feed, so ingestion has to deal with event time, arrival time and lateness. Code: `src/pactline/sources/simulation.py`. Everything is computed in DuckDB SQL from md5-based uniforms seeded by `PACTLINE_SIM_SEED`, so the output does not depend on Python's random state, thread scheduling or row order.

| Behaviour | As built |
|---|---|
| Calendar | 60 days from go-live 2026-01-01 (`PACTLINE_SIM_START`, `PACTLINE_SIM_DAYS`); seed 7 |
| Fleet | The 709 training engines. Each gets a fictional base (`BASE-DSRT`, `BASE-NRTH`, `BASE-CSTL`), a model (`TF-200A` for FD001/FD002, `TF-200B` for FD003/FD004) and a flight rate of 2–6 cycles per day |
| Stationary fleet | The first flight is uniform in `[-life, days)` days from go-live, so engines that "started" before go-live are mid-life on day one. Roughly the same number of engines fly every day, instead of the whole fleet starting together |
| Schedule | Flight `c` ends at `t0 + (c − 1 + 0.4u) × 24 h / k`: event times strictly increase per engine; `event_time` is the flight end |
| Arrival | Event time plus a delay of a few minutes (capped at 40). About 0.4% of rows arrive 1–5 h late, inside the contract's 6 h lateness window (DQ-17, "within") |
| Batches | One per UTC hour, `GW-YYYYMMDDTHH`: every row received in that hour, in a shuffled but deterministic order. Landed as zstd Parquet under `telemetry/` |
| Duplicate delivery | About 1% of hours are delivered twice (a second file, `….r1.parquet`) with identical rows (DQ-08) |
| Chaos faults | Off. DQ-04…DQ-19 injection on demand arrives with the Chaos Lab (Stages 5 and 8) |
| Determinism | Same seed + same partition → byte-identical file (T-PIPE-010) |

**Calibration on the real data** (seed 7, 60 days): 32–78 rows per hour, mean 54.5. The telemetry contract's `tel_batch_volume` rule was first written for a far busier feed; it is now `[20, 250]` (contract v2.1.0, non-breaking). On the 640-engine synthetic test fixture the range is 71–178.

## 3. Synthetic asset registry and work orders (our code, Stage 4)

Both come from the same fleet plan as the telemetry, so they agree with it.

- **Asset registry** (`REG-YYYYMMDD`, Parquet): one row per engine in every daily snapshot, `snapshot_date` = the day. Status follows the flight plan: `in_shop` before the first flight, `in_service`, then `removed` after the last. About 8% of engines are transferred to another base on a seeded day, which is what gives `dim_asset` its type 2 versions.
- **Work orders** (`WOX-YYYYMMDD`, Parquet): routine inspections every 60 cycles, borescope inspections late in life, rare sensor and module replacements, and an `engine_removal` at the last cycle. About 3% are cancelled. Each work order emits **change records** (`open`, `in_progress`, `closed` or `cancelled`). A daily extract holds the records whose `updated_at` falls on that day. The contract grain is therefore one row per change, with primary key `(work_order_id, updated_at)` (contract v2.0.0); gold `fct_work_order` folds them into one row per work order.

## 4. Open-Meteo historical weather

- **API:** Open-Meteo Historical Weather (archive) API, hourly `temperature_2m` and `relative_humidity_2m`. Free, **no API key**, non-commercial use, rate-limited. HTTPS only; the client refuses plain `http` except to `localhost` (tests).
- **Locations:** three fictional bases placed at public airport coordinates (desert 33.43, −112.01; northern 64.82, −147.86; coastal 38.77, −9.13). Coordinates live in code, not in the contract.
- **Requests:** one request per day for all three bases, in UTC. The raw JSON response is landed as-is under `weather/` (`WX-YYYYMMDD`); a day that is already landed is not fetched again.
- **Retries (FR-12, DQ-13):** HTTP 429, 500, 502, 503 and 504, timeouts and connection errors are retried with exponential backoff, up to 3 retries (tenacity). Then the run fails with nothing written. Other 4xx responses fail at once, without a retry.
- **Why it's here:** a real external API with rate limits and failures, to exercise retries with backoff.

## 5. Scaled synthetic telemetry (performance only)

`benchmarks/bench_engine.py` scales the real training files to 5M+ rows by replicating each trajectory under new serials with tiny seeded noise, so distributions, regimes and sequences stay realistic. Used for NFR-03/04 only; never for the RUL experiment.
