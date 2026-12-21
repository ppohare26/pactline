# Stage 8 QA report: Streamlit UI, alerts, Chaos Lab

- **Stage:** 8 of 11 (milestone `v0.5.0`)
- **Branch:** `stage-8-ui-alerts-chaos`
- **Date:** 2026-12-21
- **Scope (approved plan, decisions A–E):** a Streamlit UI that reaches data only through the REST API (A); DQ-16, DQ-17 and DQ-18 as injectable faults, 13 in total (B); Slack/Discord webhook alerts, https only, 5 s timeout and one retry, URL never stored or logged (C); a rate limit of one alert per incident per 30 min and 20 per hour, the rest stored as `suppressed` (D); Playwright UI end-to-end tests as a CI job (E). Also: `POST /chaos/{scenario}` as a background job, the `ui` Compose service and smoke check, ADR-0013 and docs.
- **Verdict:** **Pass.** No open Critical or High defects. 9 defects found and fixed (D-027…D-035; D-035 in CI); 1 of them High (D-027, webhook token in the log).

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| Streamlit UI: Overview, Contracts (version and draft compare), Runs & Checks, Quarantine (replay, discard), Incidents (timeline, blast radius, alerts; acknowledge, resolve, root cause), Lineage (graph), Chaos Lab | `src/pactline/ui/`, `app/streamlit_app.py`, `make ui` | Done |
| Alerts for opened and recurring incidents: log, Slack, Discord; rate limit; never fails a run | `src/pactline/store/alerts.py`, `store/runs.py`, `pipelines/recovery.py` | Done |
| Migration `0002_alert_sending` (event type, creation time, status and channel checks, indexes) | `src/pactline/store/migrations/versions/` | Done |
| Chaos Lab API: `GET /chaos/scenarios`, `POST /chaos/{scenario}`, `GET /chaos/jobs[/{id}]`; off in demo mode or with `PACTLINE_CHAOS_ENABLED=false` | `src/pactline/api/chaos.py`, `src/pactline/pipelines/chaos.py` | Done |
| New faults DQ-16 (cycle reset), DQ-17 (8 h late), DQ-18 (+150 °R spike) | `src/pactline/sources/faults.py` | Done |
| `GET /alerts`, `GET /contracts/{id}?version=`, alerts in `GET /incidents/{id}` | `src/pactline/api/app.py` | Done |
| Compose `ui` service; `app` runs `python -m pactline.smoke` (doctor + UI health) | `compose.yaml`, `src/pactline/smoke.py`, `Dockerfile` | Done |
| CI job **UI end-to-end** (Playwright, headless Chromium); `make test-ui` | `.github/workflows/ci.yml`, `Makefile` | Done |
| Docs: ADR-0013, architecture §2, §5, §5.1, data model, data sources, README, roadmap, CHANGELOG, test plan, traceability, defect log | `docs/`, `README.md`, `CHANGELOG.md` | Done |

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2, Python 3.12)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Alerts T-MON-009/010 (mock webhook server), **new** | `make test` | 20 | 0 | 0 | 0 |
| Chaos API (access, errors, busy, trim), **new** | `make test` | 20 | 0 | 0 | 0 |
| UI pages (Streamlit `AppTest` against the in-process API) and client/labels, **new** | `make test` | 54 | 0 | 0 | 0 |
| T-CHAOS-001: all 13 scenarios through the API, plus incidents and alerts, **new** | `make test` | 15 | 0 | 0 | 0 |
| DQ-16/17/18 pipeline test, migration round trip with alert rows, smoke, **new** | `make test` | 4 | 0 | 0 | 0 |
| All other unit, design, pipeline and property tests | `make test` | 549 | 0 | 0 | 0 |
| **Total** (`make cov-gate`, coverage 94%; contracts + engine gate ≥ 90% passed) | | **662** | **0** | **0** | 25 deselected (integration, UI, benchmark) |
| UI end-to-end T-UI-001…006, lineage, runs (Playwright, real API and Streamlit processes) | `make test-ui` | 9 | 0 | 0 | 0 |
| Integration on PostgreSQL 16 (local pgserver) | `pytest -m integration` | 16 | 0 | 0 | 0 |
| Stage 8 suites on Python 3.13 (store, API, UI, sources, smoke, CLI store) | `uv run --python 3.13 pytest …` | 226 | 0 | 0 | 0 |

Real-data tests (NASA C-MAPSS) were not run locally (17-minute download); they run in CI.

### Static and design checks

| Check | Result |
|---|---|
| `pre-commit run --all-files` (ruff, ruff format, mypy strict, gitleaks, contract validation, …) | Pass |
| `make security` (gitleaks on history, bandit, dependency audit) | Pass. Only the accepted orjson exceptions (D-017). `gitleaks dir` flags `.env` and a file in `.venv`; both are git-ignored |
| `scripts/check_traceability.py` | Pass: 25 FR + 11 NFR, 143 tests, 19 DQ scenarios |
| `actionlint` | Pass |
| `zizmor` on `ci.yml` | The new job adds 3 `unpinned-uses`, matching the file's convention of version tags; `persist-credentials: false` set on its checkout |
| `docker compose --profile full config` | Valid; `ui` service and the new smoke command present. Images not built locally (Docker Desktop broken; the CI Compose job builds them) |

## 3. Migration on PostgreSQL 16

| Step | Expected | Result |
|---|---|---|
| `pactline db upgrade` from 0001 | At 0002; roles keep their logins | Pass |
| Columns, checks, indexes at 0002 | `event_type`, `created_at`; `ck_alert_status`, `ck_alert_channel`; `ix_alert_incident_id`, `ix_alert_created_at` | Pass |
| Downgrade to 0001 with `logged` alerts present | Back at 0001, rows kept | **Failed first** (D-031); pass after the fix |
| Upgrade again | Same schema; `logged` rows restored | Pass (6 rows `log/logged` kept) |
| Insert a bad status or channel as `pactline_app` | Rejected by the checks | Pass (`CheckViolation` both) |
| Downgrade as `pactline_app` | Refused (no DDL for the app role, NFR-07) | Pass (`must be owner`) |

## 4. Live walkthrough (demo data, API on :8010, UI on :8511)

| # | Step | Expected | Actual | Result |
|---|---|---|---|---|
| 1 | Open all 7 pages | Each renders, no error box | 1.7–1.8 s each, 0 error boxes | Pass |
| 2 | UI without `PACTLINE_API_KEY` | Write buttons disabled | Inject disabled (seen live); every write control covered by `test_read_only_disables_actions` | Pass |
| 3 | Chaos Lab: DQ-04 at the default start | Job succeeds, drift only | 27 partitions, 0 quarantined, no incident | Pass |
| 4 | Chaos Lab: DQ-06 from the UI | All rows of the hour quarantined; incident and alert | 7 s; 44 rows quarantined; incident #2 opened, linked; alert `logged` | Pass |
| 5 | Open `/incidents?id=2` | Detail with blast radius and timeline | 4 gold assets downstream; timeline from the run | Pass |
| 6 | Overview after the fault | 1 open incident; recent alerts | As expected; the earlier recurrence shown `suppressed` | Pass |
| 7 | `python -m pactline.smoke` against the live stack | UI ok; doctor result | UI ok; exit 1 only because no PostgreSQL ran on :5432 (doctor checks it since Stage 6; Compose has it) | Pass (as designed) |
| 8 | Memory after the chaos job | Fits the 8 GB budget and the 512 MB Compose limit | Streamlit 152 MB RSS, API 101 MB | Pass |
| 9 | `make demo` | Unchanged result, now mentions the UI | Pass in 31 s | Pass |

Two cosmetic defects were found here (D-032, D-033), fixed and checked again by screenshot.

## 5. Stage-specific tests from the master test plan

| ID | What | Result |
|---|---|---|
| T-MON-009 | No webhook: alert logged and stored, visible in the UI | Pass |
| T-MON-010 | Webhook on a local mock server: Slack and Discord formats, one retry on 5xx, none on 4xx, unreachable host fails the alert not the run, URL never logged, cooldown and hourly limit suppress floods, https only | Pass |
| T-UI-001 | Overview journey | Pass |
| T-UI-002 | Inspect and acknowledge an incident; an incident link opens it | Pass |
| T-UI-003 | Replay a quarantined batch | Pass |
| T-UI-004 | Run a chaos scenario and follow the job | Pass |
| T-UI-005 | Compare two contract versions | Pass |
| T-UI-006 / NFR-11 | Every status, severity and verdict is an icon plus a word; headings and labelled inputs | Pass |
| T-CHAOS-001 | All 13 injectable scenarios detected as the DQ table says; DQ-01/02/03/12/13/15 listed with their tests; DQ-14 is Replay | Pass |
| T-NFR-007 | Compose full profile with the UI | Config valid locally; build and run in the CI Compose job |

## 6. Defects (all fixed)

| ID | Severity | Summary |
|---|---|---|
| D-027 | High | httpx logged the webhook URL (token) at INFO |
| D-028 | Medium | DQ-18 chose an engine without 20 earlier cycles, so nothing was detected |
| D-029 | Medium | Incident vanished from the page after Acknowledge under the Open filter |
| D-030 | Low | Lineage page opened with an error box |
| D-031 | Medium | Migration 0002 downgrade failed once alerts were logged (found on PostgreSQL) |
| D-032 | Low | Overview metric label cut off |
| D-033 | Low | "None" shown in timeline and alert cells |
| D-034 | Medium | `AppTest` left `__main__` replaced, breaking a later spawn-based test in the full suite (test-only) |
| D-035 | Medium | T-UI-004 clicked during a Streamlit rerun on the CI runner, so the chaos job never started (test-only; found by the new CI job) |

Also corrected: `test_db_upgrade_and_current` asserted revision `0001`; it now compares with the head revision.

## 7. Observations (not defects)

* A chaos job reloads whole days, so on an already-loaded day DQ-09 shows `no_delivery` and volume incidents rather than a freshness breach. Documented in data-sources and ADR-0013.
* An incident's timeline gets a `passed again` event for every later passing hour of a reload (Stage 6 behaviour). Readable, but long; a candidate for grouping in Stage 10.
* Chaos jobs are kept in memory (last 50) and are lost on an API restart; the runs and incidents they produced are not.
* The repository's `.env` has no `PACTLINE_API_KEY`, so a local UI is read-only until `make env` is run.
