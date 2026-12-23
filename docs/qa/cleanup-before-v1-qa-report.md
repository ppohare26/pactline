# QA report: code review and cleanup before v1.0.0

- **Scope:** fixes 1–7 approved by the owner, from a full code review against common Python standards.
  - **Tools beyond the project's own checks:**
    - vulture (dead code)
    - deptry (dependencies)
    - pylint (duplicate code)
    - 22 extra ruff rule families (unused arguments, commented-out code, complexity, timezone use, broad excepts and others)
  - **Not changed, on purpose:**
    - about 450 style-only findings that are not common practice (exception-message style, type-only imports, boolean arguments)
    - 12 functions over the complexity limit (mostly rule tables; restructuring them before a release risks well-tested code)
    - framework hooks the tools cannot see being called (CLI commands, routes, Pydantic fields, migrations, SQLAlchemy and Dagster hooks)
    - a deliberate best-effort `except` (the lineage refresh)
    - five small helpers used only by tests
    - two dependencies (`numpy`, `starlette`) imported directly but always installed by scikit-learn and FastAPI
  - **Not found:** commented-out code, TODO notes, unused scripts or Make targets, Stage 5 leftovers.
- **Behaviour:** unchanged, except the D-057 fix found during this regression.

## 1. Changes

| # | Change | Files |
|---|---|---|
| 1 | Removed the Stage 3 file-backed `ContractRegistry`: the metadata-store registry replaced it in Stage 6, and only its own two tests used it. The version rules it held (`SEMVER`, `parse_semver`, `RegistryError`) stay, with a new test for malformed versions. The store's registry tests already cover immutability, idempotent repeats and increasing versions (T-CON-008) | `contracts/registry.py`, `tests/unit/contracts/test_loader.py`, `docs/contracts.md`, traceability |
| 2 | Removed `params_snapshot` and `simulation.utc_now`; nothing called them | `engine/rules.py`, `sources/simulation.py` |
| 3 | Removed unused parameters: `contract` of `Runner._evaluate_and_route`, `api` of the Chaos page's `_job_view` | `engine/runner.py`, `ui/pages/chaos.py` |
| 4 | Contract files are read by one helper, `contracts.loader.read_documents`, instead of two copies (`validate_paths` and `contracts publish`). New test: an unreadable file given to `contracts publish` is reported and nothing is published | `contracts/loader.py`, `cli_store.py`, `tests/unit/test_cli_store.py` |
| 5 | The NaN check reads `math.isnan(v)` instead of `v != v` | `api/app.py` |
| 6 | No loop variable is reassigned inside its loop (3 places) | `api/app.py`, `pipelines/core.py` |
| 7 | The time-zone convention is documented: warehouse timestamps are UTC without a zone; the metadata store's are zone-aware | `docs/data-model.md` |
| D-057 | A chaos job sets `ended_at` before `status`, so the API never shows a finished job without an end time | `pipelines/chaos.py`, `tests/unit/api/test_chaos_api.py` |

After the changes, the extra ruff rules for unused arguments, reassigned loop variables, comparing a value with itself and commented-out code report only the three framework-required signatures (a FastAPI exception handler, a Dagster translator hook, a SQLAlchemy type hook).

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit, design, pipeline, property and real-data tests (coverage 95% lines and branches; contracts + engine gate passed) | `make cov-gate` | 833 | 0 | 0 | 25 deselected, run below |
| Integration on PostgreSQL 16 | `make test-integration` | 16 | 0 | 0 | 0 |
| Browser journeys (Playwright) | `make test-ui` | 9 | 0 | 0 | 0 |
| Python 3.13, unit and property (3 consecutive runs, random order) | `uv run --python 3.13 … pytest tests/unit tests/property` | 722 ×3 | 0 | 0 | 0 |
| Scripted demo (publishes every contract through the merged reader, quarantine → replay → gold) | `make demo` | Pass | | | |
| `make check` (lint, strict types, tests, design checks) | | Pass | | | |
| Engine benchmark, AI evaluation | | – | – | – | Not executed: no change to evaluation or the AI code |
| CI on the pull request (9 checks) | GitHub Actions | see PR | | | |

Total: **858 passed, 0 failed** (833 + 16 + 9). The README's Tests row now links to this report.

The test count changed from 832 to 833: two file-registry tests were removed, the malformed-version test was added, and the D-057 test runs twice (failed and succeeded jobs). The unreadable-file case was added to an existing test.

### Static and security checks

| Check | Result |
|---|---|
| `pre-commit run --all-files` | Pass |
| `make security` (gitleaks, bandit, zizmor, pip-audit) | Pass: no leaks, zizmor "No findings", no vulnerabilities outside accepted exceptions |
| New test proves the fix | `test_a_job_looks_finished_only_once_it_has_an_end_time` fails on the old order (both outcomes) and passes with the fix |

## 3. Defects

| ID | Severity | Finding | Status |
|---|---|---|---|
| D-057 | Low | A chaos job could be read as finished with no end time (worker set `status` before `ended_at`, logging in between). Found when one Python 3.13 run failed `test_a_failing_job_reports_its_error`; present since Stage 8 | Fixed, with a test that fails on the old order |

No open Critical or High defects.

## 4. After merging

The hosted demo imports the changed API and UI modules. Reboot it: **Manage app → ⋮ → Reboot app** on share.streamlit.io. Nothing in the demo should look different.

## 5. Verdict

All executed checks pass, and there are no open Critical or High defects. **Recommend merge**, subject to CI passing on the pull request.
