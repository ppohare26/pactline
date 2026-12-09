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

Turns static trajectories into a live-looking feed so ingestion has to deal with event time, arrival time and lateness.

| Behaviour | Design |
|---|---|
| Fleet | The 709 training engines, each assigned to one of 3 bases and a start date (seeded) |
| Schedule | Each engine flies 2–6 cycles per day at seeded times; `event_time` = simulated flight end |
| Batches | One batch per hour (`gateway_batch_id = GW-YYYYMMDDTHH`) containing rows whose `gateway_received_at` falls in that hour |
| Realism (default on, low rates) | small arrival delay; occasional late rows (beyond the hour); occasional duplicate delivery of a whole batch; out-of-order rows within a batch |
| Chaos faults (off by default) | DQ-04 to DQ-19 injected on demand, each with a seed and an expected outcome |
| Determinism | Same seed + same partition → byte-identical batch file (needed for DQ-01/DQ-02) |

## 3. Synthetic asset registry and work orders (our code, Stage 4)

- **Asset registry:** one row per engine per daily snapshot; model `TF-200A` (FD001/FD002, one fault mode) or `TF-200B` (FD003/FD004, two fault modes); occasional seeded base transfers and status changes to exercise SCD type 2.
- **Work orders:** generated from each trajectory: routine inspections at intervals, borescope inspections more likely late in life, an `engine_removal` near end of life. Daily incremental extracts.

## 4. Open-Meteo historical weather

- **API:** Open-Meteo Historical Weather (archive) API, hourly `temperature_2m` and `relative_humidity_2m`. Free, **no API key**, non-commercial use, rate-limited.
- **Locations:** three fictional bases placed at public airport coordinates (desert, northern and coastal climates). Coordinates live in configuration, not in the contract.
- **Why it's here:** a real external API with rate limits and failures, to exercise retries with backoff (FR-12, DQ-13).

## 5. Scaled synthetic telemetry (performance only)

`benchmarks/bench_engine.py` scales the real training files to 5M+ rows by replicating each trajectory under new serials with tiny seeded noise, so distributions, regimes and sequences stay realistic. Used for NFR-03/04 only; never for the RUL experiment.
