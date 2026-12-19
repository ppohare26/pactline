# Stage 6 QA report: metadata store and API

**Date:** 2026-12-19 · **Branch:** `stage-6-metadata-api` · **Recommendation:** ready for owner review: local and CI gates green ([PR #12](https://github.com/ppohare26/pactline/pull/12))

Scope: FR-02 (contract registry in the store), FR-10 (reconciliation enforced by the database; T-ENG-035), FR-17 (incidents), FR-18 (lineage and blast radius), FR-22 (REST API), NFR-07 (least-privilege database roles, API key for writes). The owner approved decisions A–D before the work started:

* **A.** One SQLAlchemy data layer for PostgreSQL (local runs, CI) and SQLite (unit tests, `make demo`); PostgreSQL-only parts get integration tests.
* **B.** Incident resolution: a replay that clears every quarantined row behind an incident resolves it; a later passing run only adds `passed_again`; otherwise people resolve them.
* **C.** API auth: read routes need no key (bound to 127.0.0.1); write routes need `X-API-Key`.
* **D.** `POST /chaos` and alert delivery are deferred to Stage 8.

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| Metadata store: 12 tables, constraints, triggers, roles; one packaged Alembic migration for both databases | `src/pactline/store/models.py`, `src/pactline/store/migrations/`, [data model §2](../data-model.md#2-metadata-store-postgresql) | Done |
| Connections, migrations on first use (SQLite) or by `pactline db upgrade` (PostgreSQL), app role login | `src/pactline/store/db.py`, `pactline db upgrade|current` | Done |
| Every engine run recorded with checks, metrics, quarantined batch and incidents in one transaction (replaces the DuckDB `ops` schema) | `src/pactline/store/runs.py`; call sites in `pipelines/core.py`, `recovery.py`, `gold.py`, `cli_contracts.py` | Done |
| Incident lifecycle: open/dedup, `passed_again`, auto-resolve after replay, ack/resolve, root cause | `src/pactline/store/incidents.py`, `pactline incidents list|ack|resolve` | Done |
| Contract registry: publish with checksum, rules, data product, classified diff | `src/pactline/store/registry.py`, `pactline contracts publish` | Done |
| Lineage from the Dagster asset graph; blast radius | `src/pactline/store/lineage.py`, `pactline lineage refresh|show` | Done |
| REST API, all architecture §5 routes except `/chaos` (Stage 8) | `src/pactline/api/`, `pactline serve`, `make api`, [ADR-0011](../adr/0011-rest-api.md) | Done |
| `pactline doctor`: metadata store and `--api-url` checks | `src/pactline/cli.py` | Done |
| Compose full profile: `migrate`, `api`, smoke check of both; `make up` migrates | `compose.yaml`, `Makefile` | Done (CI only, §6) |
| `make demo`: registers contracts; an incident opens and resolves itself | `scripts/demo.sh` | Done |
| Docs: data model, architecture, ADR-0011, contracts registry, README, roadmap, CHANGELOG, traceability, defect log | `docs/` | Done |

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2, Python 3.12, PostgreSQL 16.2, SQLAlchemy 2.1.10, Alembic 1.20.1, FastAPI 0.168.3, Schemathesis 4.36.4)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit: contracts | `make test` | 56 | 0 | 0 | 0 |
| Unit: engine | `make test` | 108 | 0 | 0 | 0 |
| Unit: sources | `make test` | 59 | 0 | 0 | 0 |
| Unit: monitoring (SLA, incident signals) | `make test` | 16 | 0 | 0 | 0 |
| Unit: store (runs, incidents, registry, lineage, constraints, migration), **new** | `make test` | 29 | 0 | 0 | 0 |
| Unit: API (routes, auth, errors, pagination, replay/discard, locked warehouse), **new** | `make test` | 21 | 0 | 0 | 0 |
| Unit: API fuzzing (Schemathesis, 21 operations), **new** | `make test` | 2 | 0 | 0 | 0 |
| Unit: CLI, config, logs (incl. **10 new** store CLI tests) | `make test` | 58 | 0 | 0 | 0 |
| Property-based (Hypothesis) | `make test` | 2 | 0 | 0 | 0 |
| Design checks as tests | `make test` | 27 | 0 | 0 | 0 |
| Pipeline (run records now read from the store) | `make test` | 51 | 0 | 0 | 0 |
| Real data (C-MAPSS + live Open-Meteo) | `make test` | 12 | 0 | 0 | 0 |
| **Total, local** | `make cov-gate` | **441** | **0** | **0** | 0 |
| Same suite on Python 3.13 (CI matrix) | `uv run --python 3.13 pytest` | 441 | 0 | 0 | 0 |
| Integration (PostgreSQL 16.2, **13 new**) | `pytest -m integration` against a throwaway local server (§6) | **16** | 0 | 0 | 0 |
| Lint / types | `ruff check`, `ruff format --check` / `mypy` (strict, 61 files) | clean / no issues | | | |
| Security | gitleaks / bandit / dependency audit | no leaks / 0 findings / only the 4 accepted orjson advisories (D-017) | | | |
| pre-commit, all files (after `git add`) | `pre-commit run --all-files` | 14 hooks passed | | | |
| Design checks | `make design-check` | 6 contracts valid; traceability OK | | | |
| Contract parity | `make parity` | 56/56 verdicts agree | | | |
| Wheel | `uv build`, install in a clean venv, `pactline db upgrade`, `/ready` | migrations ship in the wheel; ready | | | |
| Container smoke test | `make up-full` | **Not executed locally** (Docker, §6); passed in CI (§2) | | | |

**Coverage (NFR-09):** `contracts` + `engine` 94% (gate ≥ 90%); whole project **94%** (gate ≥ 75%). New modules: `store/models.py` 100%, `api/schemas.py` 100%, `store/runs.py` 98%, `store/lineage.py` 98%, `store/registry.py` 96%, `api/app.py` 95%, `store/incidents.py` 95%, `store/db.py` 94%, `cli_store.py` 84% (the uncovered lines are the PostgreSQL role-password path, covered by the integration suite).

**CI** ([run 50554603382](https://github.com/ppohare26/pactline/actions/runs/50554603382), commit `f397294`): all 7 jobs pass. The first run (`d6db4cb`) failed both unit jobs on one test, a Linux-only test defect (D-026), fixed in `f397294`.

| Job | Result |
|---|---|
| Lint and type-check | Pass |
| Unit and design tests, Python 3.12 / 3.13 | 429 passed, 12 skipped, 16 deselected (each). The 12 skipped are the real-data tests (no C-MAPSS files on that runner, by design). Coverage 94% |
| Real-data tests (NASA C-MAPSS) | 12 passed |
| Integration tests (PostgreSQL 16) | 16 passed (T-SEC-008, constraints, trigger, registry, lineage, API) |
| Security scans | Pass |
| Full Compose profile smoke test | Pass: `migrate` ran `pactline db upgrade`; `api` became healthy; `pactline doctor --api-url http://api:8000` passed 6/6 (python, settings, contracts, postgres 16.16, metadata as the app role at revision 0001, api `/ready` 200) |

Across local and CI runs, every one of the 457 tests ran and passed at least once.

## 3. End-to-end runs

| Run | What | Result |
|---|---|---|
| `make demo` (SQLite store) | Publish 6 contracts; 2 clean days; `cmms-new-type`; incident #1 opens (`work_orders.work_order_type:enum`, high); replay with the old contract (`recurred`); publish 2.1.0 (`diff: non-breaking`); replay `--gold` | **Pass** in 27 s; the incident auto-resolves (timeline `opened, recurred, passed_again, auto_resolved`); every exit code asserted |
| API on the demo data | Data products, contracts, runs, quarantine, incidents, timeline, version diff, lineage | **Pass**; all 200, documented shapes |
| Pipeline on PostgreSQL as `pactline_app` | Publish contracts; 1 day with `dq05-missing-column@2026-01-01T03`; `pactline doctor --api-url` | **Pass**: 6/6 doctor checks (`metadata` connects as `pactline_app`); batch blocked; one critical incident `…t50_lpt_outlet_temp_r:schema.missing_required` |
| Live `pactline serve` over HTTP on PostgreSQL | `/ready`; write without key; incident detail; ack then resolve with root cause; runs filtered by status; reliability scores | **Pass**: `401` without key; blast radius = 4 gold assets; timeline `opened, acknowledged (api), resolved (api)`; telemetry score 0.9583 (23 of 24 runs clean) |

## 4. Stage-specific tests from the master test plan

| ID | Check | Result |
|---|---|---|
| T-CON-008 | Republishing an active version with other content is refused; a new version is required | **Pass** (store, CLI, API `409`, PostgreSQL trigger) |
| T-ENG-035 | Forced reconciliation mismatch: run stored as `failed`, critical incident; the database refuses a `succeeded` run that does not reconcile | **Pass** (SQLite and PostgreSQL) |
| T-MON-006 | A repeat failure updates the open incident (`recurred`, occurrences, severity escalates) | **Pass** (SQLite and PostgreSQL); one open incident per fingerprint also enforced by a partial unique index |
| T-MON-007 | Lifecycle open → acknowledged → resolved with timestamps; open → resolved; every other transition refused (`409`) | **Pass** |
| T-MON-008 | Incident on `engine_telemetry` lists all downstream gold assets | **Pass** (API and live run) |
| T-API-001 | Every route documented in OpenAPI with status codes and schemas | **Pass** (21 operations; responses validated by Schemathesis) |
| T-API-002 | Error envelope everywhere; 422 with field paths; unexpected errors are a 500 envelope without internals | **Pass** |
| T-API-003 | Write routes: 401 without key, 403 with a wrong key or no key configured | **Pass** (4 write routes) |
| T-API-004 | Schemathesis fuzzing: no 5xx, responses match the schema | **Pass** after D-021…D-023 |
| T-API-006 | Pagination: cursors walk every row once, newest first; limit capped at 200; quarantined rows capped at 100 | **Pass** |
| T-SEC-008 | `pactline_app`: no DELETE on history, no DDL, no TRUNCATE, cannot touch `alembic_version`; `pactline_readonly`: no writes | **Pass** (PostgreSQL 16) |
| — | Decision B: a partial replay keeps the incident open; a full replay resolves it; a passing run adds `passed_again` only | **Pass** |
| — | Lineage equals the Dagster asset graph; refresh replaces, never duplicates | **Pass** |
| — | The migration matches the models exactly (autogenerate finds nothing); downgrade and upgrade round-trip | **Pass** |
| — | A locked warehouse returns `503 warehouse_busy`, an unreachable store `503`, never a 500; the password is never shown | **Pass** |
| — | Every Stage 5 behaviour with the store as the record (fault scenarios, Dagster asset checks, replay, gold contracts) | **Pass** (pipeline suite, 51) |

## 5. Performance and memory

The engine did not change, so the 5M-row benchmark (NFR-03) was not rerun. The pipeline now writes to the store after every batch, so it was timed against `main`, 3 simulated days back to back:

| Run | Code | Seconds | Peak RSS |
|---|---|---|---|
| 1 | `main` | 29.4 (cold caches) | |
| 2 | branch | 13.8 | |
| 3 | `main` | 13.1 | 437 MiB |
| 4 | branch | 13.7 | 584 MiB |

**Verdict:** about 0.6 s (5%) for 84 recorded runs plus gold. Peak memory rises by about 150 MiB because the lineage refresh after the gold check loads the Dagster definitions; it stays far inside the 8 GB budget. The API process uses 108 MiB; list routes answer in under 70 ms on the demo data.

## 6. Known limitations and deferred items

- **Docker Desktop still does not start on the QA machine**, so `make up` / `make up-full` were not run locally. The PostgreSQL tests ran instead against a throwaway PostgreSQL 16.2 server (from the `pgserver` wheel in a scratch venv, not a project dependency) over a Unix socket. The Compose smoke test (`migrate` → `api` → `doctor --api-url`) runs only in CI.
- **T-API-004 leaves out Schemathesis' "positive data acceptance" check**: a string can match the schema and still not be a contract, so a 422 there is correct. Every other default check runs.
- **One migration (`0001`)**: Stage 6 introduces the store, so the schema starts at one revision; later stages add migrations.
- **Lineage refresh is best effort**: a failure is logged and never fails a gold check.
- **`/chaos/{scenario}` and alert delivery** are Stage 8 (decision D); the `alert` table exists.
- **Demo mode** (write routes not mounted, T-API-005) is Stage 10.
- **Key rotation** needs an API restart.

## 7. Defects

| ID | Finding | Severity | Status |
|---|---|---|---|
| D-021 | 405 responses had no `Allow` header (Schemathesis) | Low | Fixed before commit |
| D-022 | Path ids above 2^63−1 caused a 500 (Schemathesis) | Medium | Fixed before commit |
| D-023 | SQLite timestamps came back without a time zone (Schemathesis) | Low | Fixed before commit |
| D-024 | `check_kind` `VARCHAR(10)` too short for `reconciliation`: recording failed on PostgreSQL only | High | Fixed before commit; a unit test now catches it on SQLite |
| D-025 | Publishing one contract could not resolve its relationship to an already-registered contract (`make demo`) | Medium | Fixed before commit |
| D-026 | The locked-warehouse test mixed multiprocessing contexts and failed on Linux CI only (test defect) | Low | Fixed |

Details are in the [defect log](defect-log.md). **Open Critical: 0 · Open High: 0.**

## 8. Actions for you

1. **Review [PR #12](https://github.com/ppohare26/pactline/pull/12)**; the QA verdict is posted on it as a comment (GitHub does not let me approve my own PR). Merging is yours.
2. **Run `make env`** once after pulling: it adds `PACTLINE_PG_APP_PASSWORD`, `PACTLINE_PG_READONLY_PASSWORD` and `PACTLINE_API_KEY` to your existing `.env`. Then `make up` migrates the store.
3. **Try it:** `make demo`, or `make up && make api` and open http://127.0.0.1:8000/docs.
4. **Docker Desktop** still shows its error dialog; please look at it so local integration and Compose runs work again.

## 9. Sign-off

| Gate criterion | Met? |
|---|---|
| All Stage 6 tests pass locally | Yes (441 / 0 / 0, Python 3.12 and 3.13; 16 integration on PostgreSQL 16) |
| … and in CI | Yes (all 7 jobs, §2; integration and Compose included) |
| Store enforces reconciliation, one open incident per fingerprint, immutable active contracts | Yes (T-ENG-035, T-MON-006, T-CON-008, on both databases) |
| Least privilege (NFR-07) | Yes (T-SEC-008, T-API-003) |
| API: documented, consistent errors, no 5xx under fuzzing | Yes (T-API-001…004, 006) |
| Coverage ≥ 90% on engine and contracts | Yes (94%) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
