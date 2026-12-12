# Stage 4 QA report: pipelines, medallion layers, gold star schema

**Date:** 2026-12-09 · **Branch:** `stage-4-pipelines` · **Recommendation:** ready for owner review: local and CI gates green ([PR #5](https://github.com/ppohare26/pactline/pull/5))

Scope: FR-11 (incremental ingestion), FR-12 (retries and recovery), FR-13 (backfill), FR-14 (dbt gold layer), NFR-05 (no partial writes) and NFR-06 (structured logs). The gateway simulator, the asset-registry and work-order sources, and the Open-Meteo client are included.

## 1. Deliverables

| Deliverable (from roadmap) | Location | Status |
|---|---|---|
| Telemetry gateway simulator (hourly batches, late rows, duplicate deliveries), seeded | `src/pactline/sources/simulation.py` | Done |
| Synthetic asset registry (daily snapshots, base transfers) and work orders (change records) | same | Done |
| Open-Meteo client: retries with backoff, HTTPS only | `src/pactline/sources/weather.py` | Done |
| Landing zone on any fsspec filesystem, atomic writes | `src/pactline/sources/landing.py` | Done |
| Bronze (additive schema evolution) and silver/quarantine loads per partition | `src/pactline/pipelines/layers.py`, `core.py` | Done |
| Engine partition scope: reruns and backfills replace their batch; FK to the latest snapshot | `src/pactline/engine/scope.py`, [spec §9a](../specs/rule-compilation.md#9a-partition-scope-stage-4) | Done |
| Dagster assets, partitions, jobs, schedules, single-run backfills, one warehouse writer, retries | `src/pactline/pipelines/definitions.py`, `make dagster` | Done |
| dbt gold star schema: 7 models, 34 tests | `transform/`, `make dbt-docs` | Done |
| CLI: `pactline pipeline run`, `pactline pipeline fingerprint` | `src/pactline/cli_pipeline.py`, `make pipeline` | Done |
| JSON logs with `run_id` and `partition` | `src/pactline/logs.py` | Done |
| Contracts calibrated to the sources | `engine_telemetry` v2.1.0, `work_orders` v2.0.0 | Done (D-014, D-015) |
| Consumer-side contracts for two gold tables | — | **Moved to Stage 5** (see §6) |

## 2. Automated results (local: MacBook Air Mac14,2, M2, 8 GB, macOS 27.2, Python 3.12.16, DuckDB 2.0.1, Dagster 1.13.32, dbt-core 1.12.8, dbt-duckdb 1.11.1)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit: contracts | `make test` | 56 | 0 | 0 | 0 |
| Unit: engine (incl. 13 new partition-scope tests) | `make test` | 98 | 0 | 0 | 0 |
| Unit: sources (simulator, landing, weather), **new** | `make test` | 45 | 0 | 0 | 0 |
| Unit: CLI, config, logs | `make test` | 41 | 0 | 0 | 0 |
| Property-based (Hypothesis) | `make test` | 2 | 0 | 0 | 0 |
| Design checks as tests | `make test` | 15 | 0 | 0 | 0 |
| Pipeline: reruns, late rows, retries, gold, logs, crash (SIGKILL), Dagster end to end, **new** | `make test` | 32 | 0 | 0 | 0 |
| Real data (C-MAPSS + live Open-Meteo) | `make test-data` | 12 | 0 | 0 | 0 |
| Integration (PostgreSQL 16) | `make test-integration` | 3 | 0 | 0 | 0 |
| **Total** | `pytest -m ""` | **304** | **0** | **0** | **0** |
| Same suite on Python 3.13 (CI matrix) | `pytest` in a 3.13 venv | 301 | 0 | 0 | 3 (integration, run separately above) |
| Lint | `ruff check`, `ruff format --check` | clean | | | |
| Types | `mypy` (strict, 43 files) | no issues | | | |
| Security | bandit / pip-audit / `gitleaks git` | 0 findings / no known vulnerabilities / no leaks | | | |
| pre-commit, all files | `pre-commit run --all-files` | 14 hooks passed | | | |
| Contract parity | `make parity` | 56/56 verdicts agree | | | |
| Container smoke test | `make up-full` | app exit 0; `pactline pipeline` and `transform/` present in the image | | | |

`gitleaks dir` on the working folder finds one secret: the git-ignored `.env` holding the random local database password. It is expected and is never committed; `gitleaks git` (history) is clean.

**Coverage (NFR-09):** `contracts` + `engine` **94%** (gate ≥ 90%); whole project **93%** (gate ≥ 75%); new `pipelines` + `sources` packages **90%**. Branch coverage on. The lowest file is `sources/cmapss.py` (46%): its download path runs in the `real-data` CI job, not in unit tests.

**Warnings:** two Dagster deprecations in our code (`partitions_def` on asset jobs, `context.run_id`) were fixed. The remaining warnings come from `dagster-dbt` internals and Dagster's beta `backfill_policy`; none are from Pactline.

**CI** ([run 48465291373](https://github.com/ppohare26/pactline/actions/runs/48465291373), commit `a5e7a7f`): all 7 jobs pass.

| Job | Result |
|---|---|
| Lint and type-check | Pass |
| Unit and design tests, Python 3.12 / 3.13 | 289 passed, 12 skipped, 3 deselected (each). The 12 skipped are the real-data tests: no C-MAPSS files on that runner, by design. Coverage 93% |
| Real-data tests (NASA C-MAPSS) | 12 passed, including the live Open-Meteo calls |
| Integration tests (PostgreSQL 16) | 3 passed |
| Security scans | Pass |
| Full Compose profile smoke test | Pass |

Across the jobs, every one of the 304 tests ran and passed at least once in CI.

## 3. End-to-end runs

| Run | What | Result |
|---|---|---|
| `make pipeline DAYS=2` (real C-MAPSS, live Open-Meteo) | 2 days: 2 registry, 2 work-order, 2 weather and 48 telemetry batches, then `dbt build` | **Pass.** 1,418 + 260 + 144 + 2,728 rows in, all valid, 0 quarantined; 42 dbt nodes pass; 10.8 s wall clock |
| `pactline pipeline run --days 3` (real data) | 3 days | **Pass.** 0 quarantined; 49 rows deduplicated on 2026-01-03 09:00 (a duplicate gateway delivery, DQ-08); 7.3 s without gold |
| Dagster, one real day | `daily_sources` 1.0 s, `hourly_telemetry` over 24 partitions in one range run 1.7 s, `gold_build` 5 s | **Pass** |
| `make dagster` | UI starts on 127.0.0.1:3000; GraphQL lists `daily_sources`, `hourly_telemetry`, `gold_build` | **Pass** |
| Rerun and backfill | Covered by T-PIPE-002 and T-PIPE-007 (§4) on the synthetic fixture; same fingerprints | **Pass** |

## 4. Stage-specific tests from the master test plan

| ID | Check | Result |
|---|---|---|
| T-PIPE-001 | Each partition loads once; watermark advances on event time | **Pass** |
| T-PIPE-002 | Rerun a partition, and rerun earlier partitions after later ones: silver, quarantine and gold fingerprints unchanged; landing files rewritten byte-identically; no duplicates (DQ-01) | **Pass** |
| T-PIPE-003 | Late rows (1–5 h) within the 6 h window merge into their event date (DQ-17, within) | **Pass.** *Beyond* the window is T-ENG-028 (Stage 3, pass); the simulator does not inject such rows until the Chaos Lab |
| T-PIPE-004 | HTTP 429/5xx, timeouts and connection errors retried with backoff, then load (DQ-13); 4xx not retried | **Pass** |
| T-PIPE-005 | Permanent source failure: run fails after 3 retries, nothing written to landing, bronze or silver | **Pass** |
| T-PIPE-006 | Process killed (SIGKILL) inside the routing transaction (first load and rerun) and inside the bronze transaction: nothing partial is visible; the rerun succeeds (DQ-12) | **Pass** |
| T-PIPE-007 | 3-day backfill as one range run per job vs 75 incremental Dagster runs: identical silver, quarantine and gold fingerprints (DQ-02) | **Pass** |
| T-PIPE-008 | `dbt build`: 7 models, 1 seed, 34 tests (grain, keys, relationships, reconciliation with silver, DQ coverage range) | **Pass** on synthetic and real data; rebuild byte-identical |
| T-PIPE-009 | A base transfer creates a new `dim_asset` version; validity ranges do not overlap | **Pass** |
| T-PIPE-010 | Same seed + partition → byte-identical batch file; different seed → different feed | **Pass** |
| T-NFR-006 | Every `pactline` log line is JSON with `run_id` and `partition`, also under Dagster | **Pass** |
| DQ-03 | Reconciliation holds on every pipeline run | **Pass** |
| DQ-08 | Duplicate gateway delivery deduplicated and counted | **Pass** (synthetic and real) |

## 5. Benchmark (NFR-03, regression check)

The engine changed (partition scope), so the 5M-row benchmark was rerun. The benchmark does not use partition scope, so its SQL is the same as Stage 3.

| Run | Code | Engine seconds | Evaluate phase | Peak RSS | Note |
|---|---|---|---|---|---|
| A | branch | 149.8 | 124.6 | 1.55 GiB | Right after two long test runs; machine hot |
| B | `main` (Stage 3) | **97.0** | 73.6 | 1.68 GiB | Back to back with C, quiet machine |
| C | branch | **98.0** | 75.1 | 1.82 GiB | Back to back with B |
| D | branch | **102.7** | 80.0 | 1.61 GiB | Quiet machine |

**Verdict: no regression.** Under the same conditions the branch and `main` differ by 1 s (B vs C). All quiet runs meet NFR-03 (< 120 s), and peak memory stays within the 1.5 GB DuckDB limit plus Python overhead. Two points need watching. Run A shows that a hot 8 GB machine can push the benchmark past 120 s. Today's quiet runs are also about 10 s slower than the 86.7 s recorded in Stage 3, on both `main` and the branch, which points to the machine rather than the code. Stage 10 (hardening, performance) should re-baseline with a cooled machine and several runs.

## 6. Known limitations and deferred items

- **Consumer-side contracts on gold** (`fct_flight_cycle`, `ml_rul_features`) move to **Stage 5**, where contracts are enforced at runtime on every layer. In Stage 4 gold is guarded by its 34 dbt tests. This was a note in `docs/contracts.md`, not an FR.
- **Replay together with partition replace** (spec §9a): a rerun of a batch whose quarantined rows were replayed would delete them. Replay is built in Stage 5 and must handle this; recorded in the spec.
- **Chaos faults** (DQ-04…DQ-19 on demand, including a type change in bronze) are not injected by the simulator yet: Stage 5 (runtime) and Stage 8 (Chaos Lab). The engine-level tests for them passed in Stage 3.
- **Run metadata in PostgreSQL** (`pipeline_run`, incidents, lineage edges) arrives in Stages 5–6. In Stage 4, run results are in JSON logs and Dagster materialization metadata.
- **Dagster step retries** are configured (2 retries, exponential from 5 s) and checked by a test, but no test forces a step to fail and retry; FR-12 retries are exercised at the source (HTTP client), where transient errors happen.
- **Live API tests** (`real-data` job) depend on Open-Meteo being reachable. An outage fails that job; rerun it before treating the failure as a defect.
- **Image size:** the app image is 2.48 GB with Dagster and dbt. It is used only for the CI smoke test and the full Compose profile.

## 7. Defects

| ID | Finding | Severity | Status |
|---|---|---|---|
| D-010 | `pactline diff` refused a contract copy outside `contracts/` when it had a relationship | Medium | Fixed |
| D-011 | Rerunning a partition duplicated its silver rows | High | Fixed before commit |
| D-012 | Gold rebuild not byte-identical (floating-point aggregates depend on row order) | Medium | Fixed (exact DECIMAL) |
| D-013 | Log lines lost `run_id`/`partition`; Dagster log capture then crashed on them | Medium | Fixed |
| D-014 | `work_orders` v1.0.0 could not accept its own change records | High | Fixed (contract v2.0.0) |
| D-015 | `tel_batch_volume` range set for a far busier feed | Medium | Fixed (contract v2.1.0) |
| D-016 | In-process dbt kept the warehouse file open | Medium | Fixed (dbt as a subprocess) |

Details are in the [defect log](defect-log.md). **Open Critical: 0 · Open High: 0.**

## 8. Actions for you

1. **Review [PR #5](https://github.com/ppohare26/pactline/pull/5)**; the QA verdict is posted on it. GitHub does not let me approve a PR I opened, so the verdict is a review comment. Merging is yours.
2. **Try it:** `make pipeline DAYS=3`, then `make dagster` and open http://127.0.0.1:3000 (Assets → Lineage shows landing → gold).
3. Still open from earlier stages: close Dependabot PR #3 (Python 3.13 image); add *Real-data tests (NASA C-MAPSS)* to branch protection; turn on secret scanning and push protection; set Docker Desktop memory to 2 GB.

## 9. Sign-off

| Gate criterion | Met? |
|---|---|
| All Stage 4 tests pass locally | Yes (304 / 0 / 0 / 0) |
| … and in CI | Yes (all 7 jobs, §2) |
| Reruns and backfills reproduce the original result | Yes (T-PIPE-002, T-PIPE-007) |
| No partial writes on failure or kill | Yes (T-PIPE-005, T-PIPE-006) |
| Coverage ≥ 90% on engine and contracts | Yes (94%) |
| NFR-03 still met, no engine regression | Yes on a quiet machine (97–103 s; `main` 97.0 s); one hot-machine run at 149.8 s (§5) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
