# Stage 5 QA report: runtime enforcement, quarantine/replay, SLAs → `v0.1.0`

**Date:** 2026-12-15 · **Branch:** `stage-5-runtime-enforcement` · **Recommendation:** ready for owner review: local and CI gates green ([PR #10](https://github.com/ppohare26/pactline/pull/10))

Scope: FR-09 (replay), FR-15 (SLAs: freshness and volume), FR-21 (`pactline replay`, `pactline quarantine`), contract checks as Dagster asset checks, consumer contracts on gold, fault injection for DQ-04…DQ-11 and DQ-19, and `make demo`. Approved decisions: **A**, run, check and SLA records live in a DuckDB `ops` schema until the Stage 6 metadata store; **B**, incidents are logged as `incident_candidate` events with a fingerprint per (asset, rule) until Stage 6 opens real incidents.

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| Replay: re-evaluate open quarantined rows in their original batch and scope; publish once; idempotent; reconciled in one transaction | `src/pactline/engine/replay.py`, [spec §8](../specs/rule-compilation.md#8-replay-fr-09-stage-5) | Done |
| `pactline quarantine`, `pactline replay TABLE [--batch] [--contract] [--gold]` | `src/pactline/cli_replay.py`, `src/pactline/pipelines/recovery.py` | Done |
| SLAs: freshness (latency, simulated clock) and volume (`rowCount`); undelivered partitions | `src/pactline/monitoring/sla.py` | Done |
| Run and check records (`ops.run_log`, `ops.check_result`); incident candidates with fingerprints | `src/pactline/monitoring/runlog.py`, [data model](../data-model.md#run-records-the-ops-schema-stage-5-until-stage-6) | Done |
| Contract checks as Dagster asset checks (5 per silver asset, 1 per gold contract); one enforcement path for CLI and Dagster | `src/pactline/pipelines/definitions.py`, `Pipeline.enforce` | Done |
| Consumer contracts on gold (deferred from Stage 4) | `contracts/gold/fct_flight_cycle.odcs.yaml`, `contracts/gold/ml_rul_features.odcs.yaml`, `gold.check_contracts` | Done |
| Fault injection, 10 scenarios (DQ-04…DQ-11, DQ-19, demo) | `src/pactline/sources/faults.py`, `--fault`, `pactline pipeline faults` | Done |
| Delivery record per bronze batch (columns sent, type-change block) | `bronze._pl_delivery`, `src/pactline/pipelines/layers.py` | Done (D-019) |
| `make demo`: quarantine → fix contract → replay → gold, from a clean clone | `scripts/demo.sh` | Done |
| `pactline check` runs recorded in `ops` | `src/pactline/cli_contracts.py` | Done |
| Version `0.1.0`, CHANGELOG release section | `pyproject.toml`, `CHANGELOG.md` | Done; tag after merge |

## 2. Automated results (local: MacBook Air Mac14,2, M2, 8 GB, macOS 27.2, Python 3.12.16, DuckDB 2.0.1, Dagster 1.13.32, dbt-core 1.12.8, dbt-duckdb 1.11.1)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit: contracts | `make test` | 56 | 0 | 0 | 0 |
| Unit: engine (incl. **10 new** replay tests) | `make test` | 108 | 0 | 0 | 0 |
| Unit: sources (incl. **14 new** fault tests) | `make test` | 59 | 0 | 0 | 0 |
| Unit: monitoring (SLA, run log, incidents), **new** | `make test` | 18 | 0 | 0 | 0 |
| Unit: CLI, config, logs (incl. **8 new** replay/quarantine/fault CLI tests) | `make test` | 48 | 0 | 0 | 0 |
| Property-based (Hypothesis) | `make test` | 2 | 0 | 0 | 0 |
| Design checks as tests (incl. **3 new** audit fail-closed tests) | `make test` | 27 | 0 | 0 | 0 |
| Pipeline (incl. **14 new** fault-scenario tests, **3 new** Dagster asset-check tests, **2 new** gold-contract tests) | `make test` | 51 | 0 | 0 | 0 |
| Real data (C-MAPSS + live Open-Meteo) | `make test` / `make test-data` | 12 | 0 | 0 | 0 |
| Integration (PostgreSQL 16) | `make test-integration` | 0 | 0 | 0 | **3 locally** (Docker Desktop did not start, §6); run in CI |
| **Total, local** | `make cov-gate` | **381** | **0** | **0** | **3** |
| Same suite on Python 3.13.1 (CI matrix) | `pytest` in a 3.13 venv | 381 | 0 | 0 | 3 (integration) |
| Lint | `ruff check`, `ruff format --check` | clean | | | |
| Types | `mypy` (strict, 50 files) | no issues | | | |
| Security | `gitleaks git` / bandit / dependency audit | no leaks / 0 findings / only the 4 accepted orjson advisories (D-017) | | | |
| pre-commit, all files | `pre-commit run --all-files` | 14 hooks passed | | | |
| Design checks | `make design-check` | 6 contracts valid (4 source + 2 gold); traceability OK (127 tests, 19 DQ scenarios) | | | |
| Contract parity | `make parity` | 56/56 verdicts agree | | | |
| Container smoke test | `make up-full` | **Not executed locally** (Docker, §6); run in CI | | | |

**Coverage (NFR-09):** `contracts` + `engine` **94%** (gate ≥ 90%); whole project **94%** (gate ≥ 75%); `pipelines` + `sources` + `monitoring` **93%**. New modules: `engine/replay.py` 100%, `monitoring/sla.py` 100%, `monitoring/runlog.py` 100%, `sources/faults.py` 100%, `pipelines/recovery.py` 96%, `cli_replay.py` 92%.

**Warnings:** 454 in the Dagster tests, all from `dagster-dbt` and Dagster internals (`AssetExecutionContext.op`, `utcfromtimestamp`); none from Pactline.

**CI** ([run 49523590855](https://github.com/ppohare26/pactline/actions/runs/49523590855), commit `533580e`): all 7 jobs pass.

| Job | Result |
|---|---|
| Lint and type-check | Pass |
| Unit and design tests, Python 3.12 / 3.13 | 369 passed, 12 skipped, 3 deselected (each). The 12 skipped are the real-data tests: no C-MAPSS files on that runner, by design. Coverage 94% |
| Real-data tests (NASA C-MAPSS) | 12 passed, including the live Open-Meteo calls |
| Integration tests (PostgreSQL 16) | 3 passed |
| Security scans | Pass |
| Full Compose profile smoke test | Pass (`pactline doctor` in the image: 4/4 checks against PostgreSQL 16) |

Across the jobs, every one of the 384 tests ran and passed at least once in CI, including the 3 integration tests and the Compose smoke test that could not run locally.

## 3. End-to-end runs (real C-MAPSS data unless stated)

| Run | What | Result |
|---|---|---|
| `make demo` | 2 clean days; day 3 with `cmms-new-type`; quarantine; replay with the old contract; contract 2.0.0 → 2.1.0 (`diff`: non-breaking, BC-13); replay `--gold`; replay again | **Pass**, every exit code asserted. 67 work-order changes quarantined by the enum rule, 67 replayed, 0 left; 45 work orders in `gold.fct_work_order` now `oil_analysis` (one row per work order, latest change); gold and both gold contracts pass; second replay: "nothing to replay". About 20 s |
| 9 faults over 2 days | dq04, dq05, dq06, dq08, dq09, dq10, dq11, dq19, cmms-new-type | **Pass** after fixing D-019 (dq05 now blocks: `missing_required`, critical candidate). Drift recorded for dq04; dq06 65 rows quarantined by the T50 range; dq08 51 deduplicated; dq09 6 `no_delivery` hours, freshness 2.03 → 6.03 h, backlog of 393 rows next hour; dq10 8 rows, volume breached; dq11 FK quarantine in 6 hours; dq19 blocked before bronze; 23 incident candidates, 7 fingerprints |
| dq11 recovery | Rerun the 2026-01-02 registry partition without the fault, then `pactline replay engine_telemetry` | **Pass.** The 6 FK rows reached silver once; the unit-switch and missing-column batches stayed open with their own rules; exit 1 because rows remain |
| dq07, 7 days | Stuck bleed enthalpy on the busiest FD001 engine for 144 h | **Pass.** 8 rows of that engine quarantined (`tel_stuck_sensor`) from the 30th repeat on; no other engine affected. 26 s |
| Dagster UI | `make dagster`; GraphQL lists the checks | **Pass.** UI starts on 127.0.0.1:3000; every `silver/<source>` has `contract_schema`, `contract_rules`, `reconciliation`, `freshness`, `volume`; `gold/fct_flight_cycle` and `gold/ml_rul_features` have `contract`, next to the dbt tests |

## 4. Stage-specific tests from the master test plan

| ID | Check | Result |
|---|---|---|
| T-ENG-040 | Replay after a contract fix: passing rows move to silver once, quarantine rows marked `replayed` (DQ-14) | **Pass** (engine, CLI, pipeline, demo) |
| T-ENG-041 | Repeat replay: no-op, silver unchanged | **Pass** |
| T-ENG-042 | Rows that still fail stay open with updated `_failed_rules` | **Pass** |
| T-CLI-004 | `pactline replay` / `pactline quarantine` exit codes and output, pipeline tables and `pactline check` tables | **Pass** |
| T-MON-001 | Freshness: within limit passes; stale breaches; judged on the partition's view; no rows = breach; unsupported SLAs reported as not evaluated (DQ-09) | **Pass** |
| T-MON-002 | Volume from `rowCount` rules; an undelivered batch fails it (DQ-10) | **Pass** |
| T-PIPE-011 | Every fault scenario gives its stated outcome through the whole pipeline (DQ-04…DQ-11, DQ-19); replay after the registry fix releases the FK rows once | **Pass** |
| T-PIPE-012 | Faults surface as failed Dagster asset checks while steps succeed; gold contracts run as asset checks in `gold_build` | **Pass** |
| T-PIPE-007 | Backfill = incremental (regression, now with SLA/ops steps in the asset bodies) | **Pass** |
| — | Replay then rerun of the same partition reaches the same silver (closes the Stage 4 open point, spec §9a) | **Pass** |
| — | Reconciliation failure during replay rolls everything back | **Pass** |
| — | Gold contract check: passes on clean gold; catches a NaN slope and an exact duplicate row; never changes gold | **Pass** |

## 5. Benchmark (NFR-03, regression check)

The engine changed (`evaluate_batch` extracted from the run path, `others_only` scope), so the 5M-row benchmark was rerun against `main` under the same conditions.

| Run | Code | Engine seconds | Evaluate phase | Peak RSS | Note |
|---|---|---|---|---|---|
| A | branch | 112.5 | 85.0 | 1.69 GiB | Right after the test, coverage and 3.13 runs; machine warm |
| B | `main` (Stage 4 + orjson fix) | **94.4** | 75.4 | 2.13 GiB | Back to back with C |
| C | branch | **93.5** | 72.2 | 1.84 GiB | Back to back with B |

**Verdict: no regression.** Under the same conditions the branch is within 1 s of `main` (B vs C), and every run meets NFR-03 (< 120 s). As in Stage 4, the first run on a warm machine is slower. The benchmark output was 5M rows in, all valid, reconciled.

## 6. Known limitations and deferred items

- **Docker Desktop did not start on the QA machine** (its error dialog came up and the daemon socket never appeared), so the PostgreSQL integration tests and the Compose smoke test were not executed locally. Both run in CI (§2). Stage 5 changes nothing in the database code or the image definition; the image copies `contracts/` recursively, so it includes the gold contracts.
- **Incidents are candidates only** (decision B): logged with fingerprints, not stored, deduplicated or resolved. Stage 6 builds incidents on the same fingerprints.
- **Run records live in DuckDB** (decision A) and move to PostgreSQL in Stage 6.
- **Asset checks are not partitioned.** Each check result covers every partition of the run (a single-run backfill can cover many), and names the failing batches in its metadata.
- **`frequency` SLAs are reported as not evaluated**; freshness and volume cover delivery. No shipped contract has one.
- **Replay of a blocked batch** (a dropped or retyped column) is not a replay case: nothing was quarantined. The fix is a corrected redelivery and a rerun of the partition, which replaces the batch.
- **The volume rule counts rows as received**, so a duplicate delivery (DQ-08) counts twice and the 6-hour backlog after DQ-09 breaches the upper bound (393 > 250). Both are the documented behaviour of `tel_batch_volume`; the anomaly detector (Stage 9) is the long-term answer to volume.
- **`discarded` replay status** is reserved for the Stage 6 UI/API.

## 7. Defects

| ID | Finding | Severity | Status |
|---|---|---|---|
| D-018 | `ml_rul_features` slopes NaN for a one-cycle window (375 rows × 8 columns); found by the new gold contract | Medium | Fixed |
| D-019 | A batch that dropped a required column was not blocked; every row was quarantined instead | High | Fixed before commit |
| D-020 | `pactline replay` reported counts accumulated over earlier batches | Medium | Fixed before commit |
| — | `scripts/audit_dependencies.py` crashed with a `JSONDecodeError` when pip-audit returned no report (seen once, transient) | Low | Fixed: fails closed with a clear message; 3 tests |

Details are in the [defect log](defect-log.md). **Open Critical: 0 · Open High: 0.**

## 8. Actions for you

1. **Review [PR #10](https://github.com/ppohare26/pactline/pull/10)**; the QA verdict is posted on it as a comment (GitHub does not let me approve my own PR). Merging is yours.
2. **After merging, tag `v0.1.0`**; I will ask before creating the tag or a GitHub release.
3. **Try it:** `make demo`; then `make dagster` and open a silver asset's **Checks** tab.
4. **Docker Desktop** showed an error dialog on start; please look at it so local integration and Compose runs work again.
5. Still open from earlier stages: close Dependabot PR #3; add *Real-data tests (NASA C-MAPSS)* to branch protection; turn on secret scanning and push protection; set Docker Desktop memory to 2 GB.

## 9. Sign-off

| Gate criterion | Met? |
|---|---|
| All Stage 5 tests pass locally | Yes (381 / 0 / 0; 3 integration not executed locally, Docker) |
| … and in CI | Yes (all 7 jobs, §2; integration and Compose included) |
| Replay publishes once, is idempotent and reconciles | Yes (T-ENG-040…042, T-PIPE-011, demo) |
| SLAs and every DQ fault scenario behave as specified | Yes (T-MON-001/002, T-PIPE-011/012) |
| Coverage ≥ 90% on engine and contracts | Yes (94%) |
| NFR-03 still met, no engine regression | Yes (branch 93.5 s vs `main` 94.4 s back to back; all runs < 120 s) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
