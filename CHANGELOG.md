# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Stage 2: `uv` project (Python 3.12), package skeleton, settings from environment, `pactline` CLI (`--version`, `version`, `doctor`).
- Docker Compose with PostgreSQL 16 (512 MB cap) and a `full` profile; application Dockerfile.
- Makefile, pre-commit hooks (ruff, mypy, gitleaks, contract validation), GitHub Actions CI (lint, tests on 3.12/3.13, integration on Postgres, security scans, Compose smoke test), Dependabot.
- CONTRIBUTING, SECURITY, PR template and defect issue form.
- Stage 1: requirements, architecture, ADRs, ODCS contracts, compilation spec, test plan and traceability.
