# Stage 11 QA report: documentation, career assets, wrap-up

- **Scope (approved plan A–G):**
  - A: final docs. README rewrite, `docs/runbook.md`, `docs/interview-guide.md`, and a pass bringing the docs up to date with what was built.
  - B: visuals. Screenshots, a demo GIF, Mermaid diagrams.
  - C: video. **GIF only** (owner's decision; objective O6 amended).
  - D: career assets in the public repository (`docs/career/`).
  - E: wrap-up. Remove Dependabot, audit that nothing runs on a schedule.
  - F: QA. This report.
  - G: release v1.0.0. A separate pull request, only after the owner approves it and reports the Stage 10 sleep/wake check.
- **Owner's rule:** once the project is finished, nothing runs on its own and nothing costs money (Stage 10 plan).
- **Code changes:** one test and one docstring. Everything else is documentation, so the engine benchmark and the AI evaluation were not re-run (§2, "Not executed").

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| README for v1.0: problem, live demo link, GIF, screenshots, architecture diagram, two-path quickstart, Results table with every number linked to its evidence, documentation map | `README.md` | Done |
| Screenshots (7 pages, 1440×900) and demo GIF (6 captioned frames, 469 KB), taken from the hosted demo app over the released snapshot | `docs/images/` | Done |
| Runbook: triage, replay, discard, rerun/backfill, contract change and rollback, SLA breaches, hosted demo, health checks, troubleshooting | [runbook.md](../runbook.md) | Done |
| Interview guide: pitch, concepts, likely questions (including the Airflow comparison promised in ADR-0004), trade-offs, demo route | [interview-guide.md](../interview-guide.md) | Done |
| Career notes: résumé bullets, LinkedIn post draft (measured numbers only; nothing personal or employer-related) | [docs/career/](../career/README.md) | Done |
| Docs brought up to date with what was built: architecture status and components (pipelines, CLI), data model status, requirements O6, roadmap, CHANGELOG (Stage 11, D-053, D-054), SECURITY.md, security report, traceability (NFR-01) | `docs/`, `CHANGELOG.md`, `SECURITY.md` | Done |
| Dependabot removed | `.github/dependabot.yml` deleted | Done |
| Schedule guard: Dagster schedules must stay stopped by default, no sensors | `tests/pipeline/test_dagster.py::test_schedules_are_stopped_by_default` | Done |

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Schedules stopped by default, no sensors (D-055), **new** | `make test` | 1 | 0 | 0 | 0 |
| All other unit, design, pipeline, property and real-data tests | `make test` | 831 | 0 | 0 | 0 |
| **Total** (`make cov-gate`, coverage 95% lines and branches; contracts + engine gate ≥ 90% passed; 8 min 51 s) | | **832** | **0** | **0** | 25 deselected, run below |
| Integration on PostgreSQL 16 | `make test-integration` | 16 | 0 | 0 | 0 |
| Browser journeys (Playwright, T-UI-001…006) | `make test-ui` | 9 | 0 | 0 | 0 |
| Python 3.13, unit and property tests | `uv run --python 3.13 … pytest tests/unit tests/property` | 721 | 0 | 0 | 0 |
| Engine benchmark (`make bench`) | | – | – | – | Not executed: no engine change; Stage 10 result stands |
| AI evaluation (`pactline ai eval`) | | – | – | – | Not executed: no AI change; needs Ollama |
| CI on the pull request (9 checks) | GitHub Actions | see PR | | | |

All tests together: **857 passed, 0 failed** (832 + 16 + 9). This is the figure in the README.

### Static, security and documentation checks

| Check | Result |
|---|---|
| `pre-commit run --all-files` (ruff, ruff format, mypy strict, gitleaks, contract validation) | Pass |
| `make security`: gitleaks, bandit, zizmor, pip-audit | Pass: no leaks; zizmor "No findings"; no known vulnerabilities outside accepted exceptions |
| Relative links and anchors in every Markdown file (237 links) | Pass after fixes: two stale anchors (`requirements.md` → architecture §5; `stage-5-qa-report.md` → data model "Run records") |
| External links (28 unique URLs) | Pass. Not fetchable by design: `http://api:8000` (Compose-internal) and a `…/SECRET-TOKEN` placeholder. NASA needed a 90 s timeout (302 to S3) |
| Number audit: every number in the README Results table found in the evidence it links to | Pass: 30/30 (Stage 7), 56/56 (Stage 3), 13/13 (T-CHAOS-001), median of 87.6/92.4/98.0/156.6 s = 95.2 s, peak 1.90 GiB, 78 rules, 0.48%, 89.6% on 28 incidents, +0.21 RMSE, 2 min 4 s, 227 MB, $0 (§5 of Stage 10); 17 breaking-change classes (BC-01…BC-17) and 13 injectable faults counted in code |
| Runbook commands checked against `--help` and the code: alert cooldown (30 min), severity mapping, discard API only, `--no-gold`, `breaking-change-approved`, temp-file download with SHA-256 check | Pass. Two drafting errors corrected before commit: warning rules never open incidents; medium = anomaly only |
| Screenshot captions checked against the images | Pass after two fixes (Incidents caption; interview guide pointed to a critical incident the snapshot does not have) |

## 3. Clean-machine walkthrough (fresh clone, cold uv cache)

The branch was cloned into an empty folder with an empty `UV_CACHE_DIR`, and every README quickstart command was run exactly as written.

| Step | Result | Time |
|---|---|---|
| `make setup` | Pass | 10 s |
| `make data` (NASA download, SHA-256 verified) | Pass | 197 s (NASA slow today; the README warns of this) |
| `make demo` | Pass: quarantine → fix → replay (67 rows) → gold; every exit code asserted | 53 s |
| **Clone to first demo incident** | **4 min 20 s** (target < 15 min, NFR-10) | |
| `make up` | First try **failed**: `password authentication failed` (D-056). Passed (5/5 doctor checks) with its own Compose project | |
| `make check` (lint, types, 832 tests, design checks) | Pass | 7 min 41 s |
| `make test-integration` | 16 passed | |

The walkthrough's Postgres container and volume were removed afterwards. The owner's own `pactline_pg_data` volume was not touched.

## 4. Schedule and cost audit (owner's rule)

| Item | Finding | Verdict |
|---|---|---|
| GitHub workflows | `ci.yml` and `contract-gate.yml` run on pull requests and pushes; `demo-snapshot.yml` on `workflow_dispatch` only. No `schedule:` or `cron` anywhere | Pass |
| Dependabot | Removed (`.github/dependabot.yml`). Dependency updates are by hand | Pass |
| Dagster | Two schedules (`daily_sources_schedule`, `hourly_telemetry_schedule`), **stopped by default**; they exist only while `make dagster` runs on the laptop, and nothing turns them on. No sensors. Guarded by a test | Pass (statement corrected, D-055) |
| Streamlit Community Cloud | Free; sleeps after 12 h without visitors and runs nothing on its own | Pass |
| Ollama | Started by hand only; Pactline never starts it | Pass |
| Paid services, trials, cards | None | Pass |

## 5. Objectives

| Objective | Evidence | Status |
|---|---|---|
| O6: a credible portfolio asset | Public repository, green CI, hosted demo, documentation, **demo GIF** in place of a video (owner's decision, recorded in requirements and the CHANGELOG) | Met, as amended |
| NFR-10: clone to first demo incident < 15 min | 4 min 20 s on a cold cache (§3), against 2 min 4 s in Stage 10 under the same conditions; the difference is NASA's download (197 s today) | Pass |

## 6. Defects

| ID | Severity | Finding | Status |
|---|---|---|---|
| D-055 | Low | The Stage 10 cost audit called Dependabot the only schedule; two stopped Dagster schedules were missed, and the architecture table listed sensors that do not exist | Fixed: correction note in the Stage 10 report; docs; guard test |
| D-056 | Low | A second clone's `make up` fails on password authentication because every clone shares the volume `pactline_pg_data`; nothing documented it | Fixed: runbook §9 (`COMPOSE_PROJECT_NAME`); verified in the walkthrough |

No open Critical or High defects. Details are in the [defect log](defect-log.md).

## 7. Open items

- **Stage 10 "done when":** the owner reports the hosted demo's sleep/wake check (about 12 h idle, then wake). Every page is then checked again on the live app.
- **v1.0.0 release:** a separate pull request (version 1.0.0, CHANGELOG `[1.0.0]`, roadmap Done), then the `v1.0.0` tag and a GitHub Release page. It needs the owner's approval and the item above first.
- **After this merges:** no reboot of the hosted app is needed. The only code change is the docstring of `src/pactline/pipelines/__init__.py`, which changes no behaviour (the API imports the package, so a reboot would only refresh that text).

## 8. Verdict

All executed checks pass, and there are no open Critical or High defects. **Recommend merge**, subject to CI passing on the pull request.
