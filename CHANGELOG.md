# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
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
