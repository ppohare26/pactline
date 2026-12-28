# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [1.1.0] - 2026-12-28

Improvements after v1.0 from the future-work list: faster stuck-value rules, a direction check for summary claims and per-check-kind worked examples that bring summaries to the 90% grounding target; also the `dev` branch workflow and two maintenance fixes. Nothing new runs on its own or costs money.

### Added
- Summary prompt: a worked "what failed" claim per check kind (row rule, volume, freshness, anomaly, schema), each tested against the grounding check. `qwen3:4b` on the 28 labelled incidents: grounded claims 89.6% → **96.0%** (target 90% met), recall 84% → 92%, every summary says what failed (was 22 of 28); every kept claim read by hand ([evaluation](docs/qa/ai-evaluation.md#after-v10-a-worked-example-per-check-kind-2026-12-28)).
- Summary grounding rule 6: a claim that says a cited check is "above" or "below" its threshold must agree with the observed value and threshold (number, `[low, high]` or `{lower, upper}`). Re-checked on 402 saved claims and a live 28-item run: it drops only the known wrong-direction claim (ADR-0014, [evaluation](docs/qa/ai-evaluation.md#after-v10-direction-words-2026-12-28)).

### Changed
- The stuck-value rule finds run boundaries with `last_value`/`first_value ... IGNORE NULLS` and reads `lag` once per sensor; sequence rules share identical `lag` expressions. Same results (checked row by row at 200k and 2M rows and by a new property test against a plain-Python definition); about 16% faster at 2M and 5M rows (medians), with half the CPU for the stuck-value step and 25% less spill ([performance report §6](docs/qa/performance-report.md#6-after-v10-cheaper-stuck-value-runs-2026-12-28)).
- Work happens on a long-lived `dev` branch; `main` holds released code and changes only through a pull request from `dev` (CONTRIBUTING). CI also runs on pushes to `dev`. Pull requests are merged with a merge commit only.

### Fixed
- The unit-test jobs no longer hit their CI time limit: raised from 15 to 25 minutes (D-058).

### Security
- Removed the orjson exception (D-017) from `security/accepted-vulnerabilities.toml`: orjson is no longer a dependency (dagster-dbt stopped using it, PR #11), so the entry matched nothing. Only the pillow exception remains (review by 2027-01-21). SECURITY.md now lists it; its table had shown only orjson.

## [1.0.0] - 2026-12-25

Stages 9–11, a code review and the closing of Stage 10. The project is finished: nothing runs on a schedule and nothing costs money; every run is started by hand.

### Added
- **Stage 9: AI features** (FR-04, FR-16, FR-20, FR-25, ADR-0014).
  - Anomaly detection (FR-16): each telemetry batch is profiled (null rate per column, mean of each varying sensor, distinct rows) and judged against the last 168 batches with median ± 3.5·MAD after 14 batches of history. An anomaly is a `warning` check of kind `anomaly` and a **medium** incident; it never quarantines. Migration `0003_anomaly_checks`. `pactline anomalies study` measures the false-positive rate (0.48% of clean hours; `docs/qa/anomaly-study.md`). Settings `PACTLINE_ANOMALY_ENABLED`, `_K`, `_WINDOW`, `_MIN_HISTORY`.
  - Incident summaries (FR-20): every incident has a template summary built from its metadata. A model summary from a local Ollama model (`qwen3:4b`) is on demand: `POST /api/v1/incidents/{id}/summary` (Writer key; off in demo mode), the **Summarise** button on the Incidents page, or `pactline incidents summarize ID`. The prompt holds metadata only, never data rows. The model must answer in a JSON schema, and each claim must cite fact fields. A grounding check drops any claim with a number, identifier or state its cited facts do not hold; with none left, the template is used. Each claim is shown with the fields it is grounded in; a stored summary is marked stale when the incident changes. `pactline ai eval` scores models on 28 labelled incidents (`evaluation/ai/incidents.json`, `docs/qa/ai-evaluation.md`). Settings `PACTLINE_AI_ENABLED`, `PACTLINE_OLLAMA_URL`, `PACTLINE_AI_MODEL`, `PACTLINE_AI_TIMEOUT_S`, `PACTLINE_AI_KEEP_ALIVE`.
  - Contract drafting (FR-04): `pactline draft FILE --object NAME` profiles a CSV or Parquet file and writes an ODCS draft (`status: draft`) with types, required, unique, ranges, small enums and `varyingByDesign`; `--describe` adds column descriptions from the local model. The registry refuses to publish a draft.
  - RUL experiment (FR-25): `pactline experiment rul` / `make experiment` trains a gradient-boosting RUL model on clean, enforced and unenforced gold under the same faults (5 seeds). Measured: RMSE +0.21 cycles (about 1%) without enforcement (`docs/qa/rul-experiment.md`). scikit-learn is a dev dependency.

- **Stage 10: hardening, performance, security, hosted demo** (FR-22, FR-23, NFR-01, NFR-03, NFR-04, NFR-07, NFR-10, ADR-0015).
  - Hosted demo for Streamlit Community Cloud: `app/demo_app.py` serves the same UI with the API called in-process (one process, no server, no key) over a read-only snapshot. `app/requirements.txt` lists only what the API and UI import (no Dagster, dbt or scikit-learn), pinned to `uv.lock` (`make demo-requirements`).
  - Demo snapshot: `pactline demo snapshot` packs the metadata store, warehouse and contracts of `scripts/demo_snapshot.sh` (the scripted demo plus two faulted days on real C-MAPSS data) with a manifest of SHA-256s; the audit refuses local paths and stored model summaries. `pactline demo verify` checks a snapshot against its pin. The demo downloads the `demo-snapshot` release asset, refuses it unless its SHA-256 matches `app/demo_snapshot.json`, and unpacks it safely. Workflow **Demo snapshot**: manual only (`workflow_dispatch`), `contents: write` on its one job. `make demo-snapshot`, `make demo-app`.
  - Demo mode (`PACTLINE_ENV=demo`) no longer mounts routes that need the API key: they answer 404 and are absent from OpenAPI (T-API-005). Before, summary and chaos answered 403.
  - Template summaries in the hosted demo instead of pre-generated ones (ADR-0006 amended).
  - Performance and security reports (`docs/qa/performance-report.md`, `docs/qa/security-report.md`); zizmor in `make security` and CI.

- **Stage 11: documentation and career assets.**
  - README rewritten for v1.0: the problem, a demo GIF and screenshots (`docs/images/`), an architecture diagram, a two-path quickstart and a Results table in which every number links to its evidence.
  - `docs/runbook.md`: triage an incident, replay or discard quarantined rows, rerun or backfill partitions, change or roll back a contract, refresh the demo snapshot and reboot the hosted app.
  - `docs/interview-guide.md` (concepts, likely questions, trade-offs) and `docs/career/` (résumé bullets, LinkedIn post draft).

### Changed
- Every GitHub Action is pinned to a commit SHA and every container image used by CI to a digest; checkouts no longer keep the token (D-051).
- Dependabot is removed: after v1.0.0 nothing in the repository runs on a schedule (owner's rule); dependencies are updated by hand.
- Code review before v1.0.0: contract files are read by one helper (`contracts.loader.read_documents`) instead of two copies; unused parameters removed; NaN check written as `math.isnan`; no loop variable is reassigned. No behaviour change. The data model states the time-zone convention.
- Objective O6 asks for a demo GIF instead of a demo video (owner's decision in Stage 11).
- Dependencies: uvicorn 0.58.0, pyyaml 6.0.5, typer 0.29.5, dbt-duckdb 1.12.0 (Dependabot #16–#19).

### Removed
- The Stage 3 file-backed `ContractRegistry` (replaced by the metadata-store registry in Stage 6; only its own tests used it), and two functions nothing called (`params_snapshot`, `simulation.utc_now`). Code review before v1.0.0 ([report](docs/qa/cleanup-before-v1-qa-report.md)).

### Fixed
- Contract YAML with aliases is refused: a ~500-byte alias bomb could pin the process through `/contracts/validate` or `/contracts/diff` (D-049). Deeply nested YAML is invalid YAML, not a 500 (D-050).
- A chaos job is never reported as finished without its end time: the worker set the status before `ended_at` (D-057).
- UI tables no longer log an Arrow conversion warning for a check's observed value (D-048).
- The hosted demo showed version `0+unknown`: the version now falls back to `pyproject.toml` when the package is not installed (D-053).
- The hosted demo no longer asks for an API key next to disabled actions; it says the demo is read-only (D-054).

## [0.5.0] - 2026-12-21

The usable-platform milestone (Stages 6–8): run history, incidents and lineage in PostgreSQL behind a REST API, a CI gate for breaking contract changes, and a Streamlit UI with alerts and a Chaos Lab.

### Added
- **Stage 8: Streamlit UI, alerts, Chaos Lab** (FR-19, FR-23, FR-24, NFR-11, ADR-0013).
  - Streamlit UI (`make ui`, `app/streamlit_app.py`) with Overview, Contracts (version compare and draft compare), Runs, Quarantine (replay, discard), Incidents (timeline, blast radius, alerts; acknowledge, resolve, root cause), Lineage (graph) and Chaos Lab pages. It reads everything through the REST API; the API key stays on the server; read-only in demo mode. Every status is an icon plus a word.
  - Alerts for opened and recurring incidents: Slack or Discord webhook (https only; http only to this machine), 5 s timeout and one retry, sent after the run commits. Rate limit of one per incident per 30 min and 20 per hour, configurable; the rest are stored as `suppressed`. The URL is never stored or logged. Migration `0002_alert_sending`.
  - Chaos Lab: `POST /api/v1/chaos/{scenario}` runs a fault as a background job (one at a time; off in demo mode or with `PACTLINE_CHAOS_ENABLED=false`); `GET /chaos/scenarios`, `/chaos/jobs`, `/chaos/jobs/{id}`. 13 injectable scenarios; the others are listed with the tests that cover them.
  - New faults DQ-16 (cycle counter reset), DQ-17 (8 h late beyond the window) and DQ-18 (single-cycle T50 spike).
  - `GET /alerts`; `GET /contracts/{id}?version=`; alerts in `GET /incidents/{id}`.
  - Compose full profile: `ui` service; `app` runs `python -m pactline.smoke` (API and UI).
  - CI job **UI end-to-end** (Playwright, headless Chromium); `make test-ui`.
- **Stage 7: CI breaking-change gate** (O1, ADR-0012).
  - `pactline gate --base REF [--label …] [--report FILE]`: validates every contract and diffs each changed one (renames followed, gold contracts included) against the merge base. A breaking change passes only with a new major version and the `breaking-change-approved` label; a removed contract needs the label; any change needs a newer version. Exit codes 0 pass, 1 blocked, 2 error. `make gate` runs it on local edits.
  - Workflow **Contract gate** on every pull request (and on label changes): one PR comment with the report, updated in place, plus the job summary.
- **Stage 6: metadata store and API.**
  - PostgreSQL 16 metadata store (SQLite for unit tests and `make demo`) with SQLAlchemy 2 models and one packaged Alembic migration: data products, contracts, rules, contract changes, runs, check results, quarantined batches, metrics, incidents and their timelines, lineage edges and alerts (ADR-0003). The database enforces reconciliation for succeeded runs, one open incident per fingerprint, valid status values and an immutable active contract version (trigger).
  - Least-privilege roles (NFR-07): `pactline_app` (no DDL, no DELETE on history) and `pactline_readonly`; `pactline db upgrade` migrates as the owner and gives both a login from `.env`. `make env` generates the new passwords and an API key.
  - Every engine run (load, replay, gold check, `pactline check`) is recorded with every check, its metrics and quarantined batch in one transaction, and opens or updates incidents (FR-17): a repeat updates the open incident, a later pass adds `passed_again`, a replay that clears the rule's quarantined rows resolves it. A reconciliation mismatch is a `failed` run with a critical incident (T-ENG-035).
  - Contract registry: `pactline contracts publish` / `POST /contracts` with checksums, compiled rules and the classified diff; a changed version is refused (T-CON-008).
  - Lineage from the Dagster asset graph (pipeline assets and dbt models), refreshed after gold checks and by `pactline lineage refresh`; `pactline lineage show`; blast radius on incidents (FR-18).
  - REST API (FastAPI, ADR-0011) under `/api/v1`: data products with a reliability score, contracts, runs and checks, quarantine with capped rows, replay and discard, incidents with timeline and `PATCH`, lineage. Error envelope, cursor pagination, `X-API-Key` for writes. `pactline serve`, `make api`. Fuzzed with Schemathesis.
  - CLI: `pactline db upgrade|current`, `pactline incidents list|ack|resolve`, `pactline doctor` checks the metadata store and (`--api-url`) the API.
  - Compose full profile: `migrate`, `api` and a smoke check of both.

### Changed
- Run records moved from the warehouse's `ops` schema to the metadata store; `monitoring.runlog` is now `monitoring.signals` (incident detection only).
- `make up` runs `pactline db upgrade`; `make demo` registers contracts and shows an incident open and resolve.
- Empty settings in `.env` count as unset.

## [0.1.0] - 2026-12-14

The MVP milestone (Stages 1–5): contracts are designed, validated, diffed and enforced at runtime on four sources, from landing to gold, with quarantine, replay and SLAs.

### Added
- **Stage 5: runtime enforcement, quarantine/replay, SLAs.**
  - `pactline replay TABLE [--batch …] [--contract FILE] [--gold]` and `pactline quarantine`: open quarantined rows are re-evaluated against the current (or a given) contract in their original batch and scope; rows that now pass reach silver exactly once, rows that still fail stay open with their current rules, and a repeat is a no-op (FR-09, DQ-14). Reconciliation holds for every replay, in one transaction.
  - SLA checks from the contract on every batch: freshness (`latency`, judged at the end of the partition's window) and volume (`rowCount` rules); an undelivered partition is recorded as `no_delivery` and fails its volume rule (FR-15, DQ-09, DQ-10).
  - Run and check records in the warehouse's `ops` schema (`ops.run_log`, `ops.check_result`) for pipeline loads, replays, gold checks and `pactline check`, until the Stage 6 metadata store. Incident candidates logged as `incident_candidate` events with a fingerprint per asset and rule.
  - Consumer contracts for `gold.fct_flight_cycle` and `gold.ml_rul_features` (`contracts/gold/`), checked after every gold build without changing gold; `pactline pipeline gold`. `pactline validate` checks both folders by default.
  - Dagster asset checks: `contract_schema`, `contract_rules`, `reconciliation`, `freshness`, `volume` on every silver asset, and `contract` on the two gold tables. The CLI and Dagster share one enforcement path (`Pipeline.enforce`).
  - Fault injection for DQ-04…DQ-11, DQ-19 and a demo scenario: `pactline pipeline run --fault ID[@START]`, `pactline pipeline faults`.
  - `make demo` (`scripts/demo.sh`): a new work-order type is quarantined, the contract gets a non-breaking minor version, the rows are replayed and gold is rebuilt and checked, in an isolated workspace with every exit code asserted.
  - Engine: `Scope(others_only=True)` for replaying batches outside a partitioned pipeline; `Engine.evaluate_batch` shared by runs and replays.
- **Stage 4: pipelines.** Ingestion for four sources through landing (fsspec) → bronze → silver/quarantine → gold, on Dagster (hourly and daily partitions, single-run backfills, one warehouse writer, retries) and without it (`pactline pipeline run`, `pactline pipeline fingerprint`).
  - Seeded fleet simulation from C-MAPSS: hourly gateway batches with late rows and duplicate deliveries, daily asset-registry snapshots with base transfers, work-order change records. Open-Meteo client with retries and backoff.
  - Engine partition scope: reruns and backfills see only earlier batches and replace their own batch atomically; foreign keys check the latest registry snapshot as of the batch date.
  - dbt project `transform/`: `dim_date`, `dim_base`, `dim_asset` (SCD type 2), `fct_flight_cycle`, `fct_work_order`, `agg_asset_health_daily`, `ml_rul_features`, with 34 dbt tests (30 generic, 4 singular) including reconciliation with silver.
  - JSON logs with `run_id` and `partition` on every pipeline line (NFR-06).
  - `make pipeline`, `make dagster`, `make dbt-docs`; pipeline, crash (SIGKILL) and Dagster test suites.
- **Stage 3: contract engine.** `pactline.contracts` (safe loading, ODCS + extension schema validation, semantic lint, SHA-256 checksums, file-backed version registry, breaking-change diff BC-01…BC-17) and `pactline.engine` (schema phase, dedup, single-pass rule compilation incl. monotonic, maxGap, stuckValue, rateOfChange, conditionalRange, lateArrival, carry-in context, quarantine routing in one transaction, reconciliation, dataset checks, locked-down `sql` sandbox).
  - CLI: `pactline validate`, `check`, `diff`.
  - NASA C-MAPSS download (`make data`, SHA-256 verified), real-data tests, Hypothesis property tests, 5M-row benchmark (`make bench`), coverage gate (NFR-09).
- **Stage 2: development environment.** `uv` project (Python 3.12), package skeleton, settings from environment, `pactline` CLI (`--version`, `version`, `doctor`).
  - Docker Compose with PostgreSQL 16 (512 MB cap) and a `full` profile; application Dockerfile.
  - Makefile, pre-commit hooks (ruff, mypy, gitleaks, contract validation), GitHub Actions CI (lint, tests on 3.12/3.13, integration on Postgres, security scans, Compose smoke test), Dependabot.
  - CONTRIBUTING, SECURITY, PR template and defect issue form.
- **Stage 1: design.** Requirements, architecture, ADRs, ODCS contracts, compilation spec, test plan and traceability.

### Changed
- `pactline pipeline run` also exits 1 when rows were quarantined, an SLA was breached or a gold contract failed, and reports missing batches, SLA breaches and incident candidates (Stage 5).
- Bronze records which columns each batch delivered (`bronze._pl_delivery`), so a dropped column is missing rather than NULL (Stage 5).
- `engine_telemetry` contract 2.1.0: hourly volume rule calibrated to the simulated feed (D-015). `work_orders` contract 2.0.0: one row per change, primary key `(work_order_id, updated_at)` (D-014, breaking).
- `pactline diff` resolves relationships for contract files outside `contracts/` and gains `--contracts-dir` (D-010).
- The app image includes the dbt project.
- `engine_telemetry` contract 2.0.0: profiled against the real data; T2 regime ranges fixed (D-004), new required `operating_regime` column, spike rule recalibrated (D-006). Breaking by BC-08/BC-17, hence the major version.
- Breaking-change table gains BC-17 (add a required column).
- Dependabot only proposes patch updates of the Python base image.

### Fixed
- `ml_rul_features` slopes are NULL, not NaN, when the window holds one cycle (D-018).
- A batch that drops a required column is blocked by the schema check instead of having every row quarantined (D-019).

### Security
- orjson 3.13.0 advisories (PYSEC-2026-4403…4406) have no fix yet; accepted until 2027-01-11 after an exposure review (D-017). The dependency audit now runs through `scripts/audit_dependencies.py`, which fails again as soon as a fix is published or the exception expires.

[Unreleased]: https://github.com/ppohare26/pactline/compare/v1.1.0...HEAD
[1.1.0]: https://github.com/ppohare26/pactline/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ppohare26/pactline/compare/v0.5.0...v1.0.0
[0.5.0]: https://github.com/ppohare26/pactline/compare/v0.1.0...v0.5.0
[0.1.0]: https://github.com/ppohare26/pactline/releases/tag/v0.1.0
