# Stage 10 QA report: hardening, performance, security, hosted demo

- **Stage:** 10 of 11 (no release; `v1.0.0` follows Stage 11)
- **Branch:** `stage-10-hardening-demo` (PR #23)
- **Date:** 2026-12-22
- **Scope (approved plan, items A–F):**
  - A: hosted demo on Streamlit Community Cloud, with the API in-process and light requirements.
  - B: a snapshot built by a manual-only workflow, published as a release asset, its SHA-256 verified; template summaries only.
  - C: demo mode with write routes not mounted (T-API-005) and a snapshot banner.
  - D: performance: NFR-03 re-run, engine profile, NFR-04, hosted-demo memory.
  - E: security: threat model, bandit, pip-audit, gitleaks, zizmor, API and SQL review, snapshot audit, Dependabot #16–#19.
  - F: NFR-10, fresh clone.
  - Also: NFR-01 cost audit, ADR-0015, docs, traceability, defect log.
- **Owner's rule (Stage 10 plan):** once the project is finished, nothing runs on its own and nothing costs money. The snapshot workflow is manual only. Dependabot stays during the build and is removed in Stage 11.
- **Changes to the approved plan:**
  - Snapshot builds are published under a new asset name each time, not overwritten (D-052).
  - `make demo-quick` was not built, because NFR-10 passed (2 min 4 s).
  - The four Dependabot bumps are included in this PR rather than merged separately.
- **Verdict:** **Pass.** No open Critical or High defects. 5 defects found (D-048…D-052), all fixed: 1 High (D-049, a YAML alias bomb on the public read-only routes), 3 Medium, 1 Low. NFR-03, NFR-04, NFR-10 and NFR-01 pass. The deployed demo's sleep/wake check (§3 #8), the stage's "done when" condition, was closed by the owner on 2026-12-24 (see §3 #8). One Python 3.13 failure was not reproduced and not identified (§2).

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| Demo mode: routes that need the key are not mounted (404, absent from OpenAPI), even on paths shared with a read | `src/pactline/api/app.py` (`_needs_key`, `_read_only`) | Done |
| Snapshot build, audit, pin, verified download, safe extraction; `pactline demo snapshot`, `pactline demo verify` | `src/pactline/demo/snapshot.py`, `src/pactline/cli_demo.py` | Done |
| Hosted demo runtime: demo settings, in-process `ApiClient` | `src/pactline/demo/hosted.py`, `src/pactline/ui/client.py` (`http=`) | Done |
| Community Cloud entry point and light requirements; snapshot banner; clear error when the snapshot cannot be loaded | `app/demo_app.py`, `app/requirements.txt`, `app/demo_snapshot.json`, `src/pactline/ui/main.py` | Done |
| Snapshot recipe and manual-only workflow | `scripts/demo_snapshot.sh`, `.github/workflows/demo-snapshot.yml`, `make demo-snapshot`, `make demo-app`, `make demo-requirements` | Done |
| Performance report | [performance-report.md](performance-report.md) | Done |
| Security report; zizmor in `make security` and CI; actions and images pinned | [security-report.md](security-report.md), `.github/workflows/`, `Makefile` | Done |
| Fixes D-048…D-052 | see §6 | Done |
| Dependabot #16–#19 (uvicorn, pyyaml, typer, dbt-duckdb) | `uv.lock`, `app/requirements.txt` | Done |
| Docs: ADR-0015, ADR-0006 amended, architecture §2, §5, §6.1, README (hosted demo, deploy steps), CHANGELOG, roadmap, future work, test plan, traceability, defect log | `docs/`, `README.md`, `CHANGELOG.md` | Done |

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2, Python 3.12)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Demo mode, T-API-005 and hostile YAML (T-SEC-010), **new** | `make test` | 12 | 0 | 0 | 0 |
| Snapshot, hosted runtime, CLI, requirements lock check, **new** | `make test` | 21 | 0 | 0 | 0 |
| UI: banner, read-only sidebar, unloadable snapshot, table cells (D-048), **new** | `make test` | 3 | 0 | 0 | 0 |
| Loader: aliases and deep nesting (D-049, D-050), **new** | `make test` | 3 | 0 | 0 | 0 |
| All other unit, design, pipeline, property and real-data tests (including the updated chaos and summary demo-mode tests) | `make test` | 789 | 0 | 0 | 0 |
| **Total** (`make cov-gate`, coverage 95%; contracts + engine gate ≥ 90% passed; 9 min 20 s) | | **828** | **0** | **0** | 25 deselected (integration, UI, benchmark) |
| UI end-to-end T-UI-001…006, lineage, runs (Playwright) | `make test-ui` | 9 | 0 | 0 | 0 |
| Integration on PostgreSQL 16 (local pgserver) | `pytest -m integration` | 16 | 0 | 0 | 0 |
| API, UI, contracts and demo suites on Python 3.13 (random order) | `uv run --python 3.13 … pytest` | 302 | 0 | 0 | 0 |
| CI on PR #23 (lint, unit 3.12 and 3.13, integration, real data, UI, Compose smoke, security with zizmor, contract gate) | GitHub Actions | 9 jobs | 0 | 0 | 0 |

**Python 3.13, not reproduced:** the first local 3.13 run (with a cold environment, 81 s instead of the usual 42 s) reported 1 failure among 302 tests. The output was filtered, so the failing test is not known. Six reruns (three with random seeds recorded) and CI's full 3.13 job all passed. This is recorded as an unidentified, intermittent failure, not as a pass; if it shows again, the seed now in the log will reproduce it.

### Static and design checks

| Check | Result |
|---|---|
| `pre-commit run --all-files` (ruff, ruff format, mypy strict, gitleaks, contract validation, …) | Pass |
| `make security` (gitleaks on history, bandit on `src`, `scripts`, `app`, zizmor auditor persona, dependency audit) | Pass; only the accepted pillow exception (D-047) |
| `mypy --strict app/demo_app.py` (outside the project's mypy paths) | Pass |
| `scripts/check_traceability.py` | Pass: 25 FR + 11 NFR, 145 tests, 19 DQ scenarios |

## 3. Hosted demo checks

| # | Check | Expected | Result |
|---|---|---|---|
| 1 | Snapshot recipe from scratch on real C-MAPSS data | Exit 0; an incident opened and resolved, faults left open | Pass: 44 s; 3 open incidents (unit switch, missing engine, an anomaly) and 1 resolved; 3.2 MB |
| 2 | `pactline demo verify` on the build | SHA-256 and every manifest entry match | Pass: 6 files verified |
| 3 | `app/demo_app.py` under Streamlit, all 7 pages in Chromium (Playwright) | Banner on every page; no exception; write buttons disabled | Pass |
| 4 | The same from a clean Python 3.12 venv with only `app/requirements.txt` (51 packages, no Dagster/dbt/sklearn, no pactline install) | All 7 pages render | Pass |
| 5 | Five concurrent sessions through all pages | Memory far under ~2.7 GB | Pass: 227 MB peak |
| 6 | A snapshot that is missing or not pinned | A message, not a traceback | Pass (AppTest) |
| 7 | Every write route in demo mode with a valid key | 404 | Pass: 6 of 6 |
| 9 | Deployed demo (https://pactline-mtqdd45que9rvpn3tacjn3.streamlit.app), all 7 pages in Chromium | Banner, no exception, released snapshot | Pass: snapshot built 2026-12-22 18:01:17 UTC by the workflow; loaded in 9 s; D-053 and D-054 found and fixed |
| 8 | Sleep and wake on Community Cloud | Same snapshot downloaded and verified on wake | **Pass, closed by the owner 2026-12-24.** The app never showed the sleep page: about two days after the reboot of 2026-12-22 it was still awake (a public link keeps getting visits). The owner accepted the cold start instead: a reboot is the same path as a wake (new container, snapshot downloaded and its SHA-256 verified), and all 7 pages passed after the reboot on 2026-12-22 and again on 2026-12-24 with the same snapshot. Locally, `test_fetch_downloads_the_pinned_asset` covers it; the app keeps no state |

## 4. Performance, security and usability

Details and every measurement are in the [performance report](performance-report.md) and the
[security report](security-report.md).

| Test | Target | Result |
|---|---|---|
| T-NFR-001 (NFR-03) | 5M rows < 120 s | **Pass:** median 95.2 s (87.6, 92.4, 98.0, 156.6). The 156.6 s run was on a machine swapping 4+ GB; an interleaved A/B against the Stage 3 engine shows no regression |
| T-NFR-002 (NFR-04) | ≤ 4.5 GB without the model | **Pass:** engine 1.69–1.90 GiB; whole stack 915 MB |
| Hosted demo memory | < ~2.7 GB | **Pass:** 227 MB with 5 sessions |
| T-NFR-003 (NFR-10) | Clone to first demo incident < 15 min | **Pass:** 2 min 4 s, cold uv cache (NASA download 65 s) |
| T-SEC-007 | bandit + pip-audit: no High/Critical | **Pass** (pillow D-047 accepted until 2027-01-21) |
| T-SEC-009 | zizmor, auditor persona: no findings | **Pass** after D-051 (was 21 High, 6 Low) |
| T-SEC-010 | Hostile YAML on public routes | **Pass** after D-049, D-050 (alias bomb refused in 0.08 s; deep nesting 200/422; 360 KB contract 1.4 s) |
| T-API-005 | Demo mode write routes not mounted | **Pass** |

Engine profile: the evaluate statement is 67% of a run, and window functions are 85% of it. In
order: stuck-value run length, rolling median, `lag` for rate of change, monotonic cycle,
duplicate keys. At 2M rows that statement spills 18 GB under the 1.5 GB cap. The profile was taken
by timing every statement through a proxy around the DuckDB connection, with DuckDB's JSON profile
saved per statement.

## 5. NFR-01 cost audit (T-NFR-008)

Every service the project touches, to build, run, test or host it:

| Service | Used for | Cost | Account or card |
|---|---|---|---|
| GitHub (public repository, Actions, Releases) | Code, CI, the demo snapshot asset | Free for public repositories (standard runners, release storage) | GitHub login |
| Streamlit Community Cloud | The hosted demo | Free | GitHub login only |
| NASA Open Data (C-MAPSS) | Telemetry source | Free, public | None |
| Open-Meteo archive API | Weather source | Free for non-commercial use, no key | None |
| PyPI, Docker Hub, GHCR | Packages, `postgres` and `python` images, gitleaks image | Free | None |
| Ollama and `qwen3:4b` | Local summaries (optional) | Free, runs on the laptop | None |
| PostgreSQL 16 | Metadata store (local, Docker or native) | Free | None |
| Slack or Discord webhook | Alerts (optional, off by default) | Free tiers | Only if the owner chooses |

Nothing in setup asks for a card, a trial or a paid tier; no API key for a paid service exists in
code, config or docs. **Recurring runs:** the CI and contract-gate workflows run only on pull
requests and pushes. The snapshot workflow runs only when started by hand. Dependabot (weekly)
is the only schedule, and it is removed in Stage 11, as the owner asked. **Pass.**

> **Correction (Stage 11, D-055):** Dependabot was not the only schedule. The Dagster definitions
> have two schedules (daily sources, hourly telemetry), **stopped by default**: they can fire only
> while `make dagster` runs on the laptop and someone turns one on in its UI. The verdict stands.

## 6. Defects

| ID | Severity | Finding | Status |
|---|---|---|---|
| D-048 | Low | UI tables logged an Arrow warning for mixed observed values (since Stage 8) | Fixed; reopened and fixed again after merge (see defect log) |
| D-049 | **High** | ~500-byte YAML alias bomb pinned the process through public read-only routes | Fixed |
| D-050 | Medium | Deeply nested YAML answered 500 | Fixed |
| D-051 | Medium | Workflows: unpinned actions and image, persisted credentials, template expansion | Fixed |
| D-052 | Medium | A snapshot refresh would have broken the live demo until the pin was merged | Fixed |
| D-053 | Low | Hosted demo showed version 0.0.0+unknown (found on the deployed demo) | Fixed after deployment |
| D-054 | Low | Hosted demo's read-only note suggested setting an API key (found on the deployed demo) | Fixed after deployment |

Full entries in the [defect log](defect-log.md). **No open Critical or High defects.**

## 7. Observations (not defects)

* **NFR-03 is sensitive to the machine's state.** The same code took 87.6 s and 156.6 s minutes
  apart. The engine spills about 18 GB per 2M rows under the 1.5 GB cap, so it competes with the
  operating system's swap on the SSD. A shared sort for the sequence rules is recorded in future
  work.
* **NFR-10 depends on NASA's server:** 65 s today, but 17 minutes once in Stage 4. The hosted
  demo shows an incident with no install.
* **Sleep and wake on Community Cloud** (§3 #8): closed by the owner on 2026-12-24 on the
  evidence of the cold start (the app had not fallen asleep).
* **The pinned snapshot is this QA build.** Its asset is published by the first run of the Demo
  snapshot workflow after merge, which also prints a new pin for a one-line PR. Until then the
  deployed demo shows "could not be loaded" (check 6).
* **Dependabot PRs #16–#19** will close themselves once `main` has these versions.
