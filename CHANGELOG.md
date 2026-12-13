# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Security
- orjson 3.13.0 advisories (PYSEC-2026-4403…4406) have no fix yet; accepted until 2027-01-11 after an exposure review (D-017). The dependency audit now runs through `scripts/audit_dependencies.py`, which fails again as soon as a fix is published or the exception expires.

### Added
- Stage 4: ingestion pipelines for four sources through landing (fsspec) → bronze → silver/quarantine → gold, on Dagster (hourly and daily partitions, single-run backfills, one warehouse writer, retries) and without it (`pactline pipeline run`, `pactline pipeline fingerprint`).
- Seeded fleet simulation from C-MAPSS: hourly gateway batches with late rows and duplicate deliveries, daily asset-registry snapshots with base transfers, work-order change records. Open-Meteo client with retries and backoff.
- Engine partition scope: reruns and backfills see only earlier batches and replace their own batch atomically; foreign keys check the latest registry snapshot as of the batch date.
- dbt project `transform/`: `dim_date`, `dim_base`, `dim_asset` (SCD type 2), `fct_flight_cycle`, `fct_work_order`, `agg_asset_health_daily`, `ml_rul_features`, with 34 dbt tests (30 generic, 4 singular) including reconciliation with silver.
- JSON logs with `run_id` and `partition` on every pipeline line (NFR-06).
- `make pipeline`, `make dagster`, `make dbt-docs`; pipeline, crash (SIGKILL) and Dagster test suites.

### Changed
- `engine_telemetry` contract 2.1.0: hourly volume rule calibrated to the simulated feed (D-015). `work_orders` contract 2.0.0: one row per change, primary key `(work_order_id, updated_at)` (D-014, breaking).
- `pactline diff` resolves relationships for contract files outside `contracts/` and gains `--contracts-dir` (D-010).
- The app image includes the dbt project.

- Stage 3: `pactline.contracts` (safe loading, ODCS + extension schema validation, semantic lint, SHA-256 checksums, file-backed version registry, breaking-change diff BC-01…BC-17) and `pactline.engine` (schema phase, dedup, single-pass rule compilation incl. monotonic, maxGap, stuckValue, rateOfChange, conditionalRange, lateArrival, carry-in context, quarantine routing in one transaction, reconciliation, dataset checks, locked-down `sql` sandbox).
- CLI: `pactline validate`, `check`, `diff`.
- NASA C-MAPSS download (`make data`, SHA-256 verified), real-data tests, Hypothesis property tests, 5M-row benchmark (`make bench`), coverage gate (NFR-09).

### Changed
- `engine_telemetry` contract 2.0.0: profiled against the real data; T2 regime ranges fixed (D-004), new required `operating_regime` column, spike rule recalibrated (D-006). Breaking by BC-08/BC-17, hence the major version.
- Breaking-change table gains BC-17 (add a required column).
- Dependabot only proposes patch updates of the Python base image.

- Stage 2: `uv` project (Python 3.12), package skeleton, settings from environment, `pactline` CLI (`--version`, `version`, `doctor`).
- Docker Compose with PostgreSQL 16 (512 MB cap) and a `full` profile; application Dockerfile.
- Makefile, pre-commit hooks (ruff, mypy, gitleaks, contract validation), GitHub Actions CI (lint, tests on 3.12/3.13, integration on Postgres, security scans, Compose smoke test), Dependabot.
- CONTRIBUTING, SECURITY, PR template and defect issue form.
- Stage 1: requirements, architecture, ADRs, ODCS contracts, compilation spec, test plan and traceability.
