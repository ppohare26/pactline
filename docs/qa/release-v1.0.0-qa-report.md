# QA report: release v1.0.0

- **Release:** `v1.0.0` = Stages 9–11 plus the code review before v1.0.0 ([report](cleanup-before-v1-qa-report.md)). Approved by the owner on 2026-12-24, together with closing Stage 10.
- **Changes in this pull request:** release bookkeeping only; no code changes.
  - Package version 0.5.0 → **1.0.0** (`pyproject.toml`, `uv.lock`).
  - CHANGELOG: the `[Unreleased]` entries become `[1.0.0] - 2026-12-25` (the release PR merged on 2026-12-25; it first said 2026-12-24), with a compare link.
  - Roadmap: Stages 10 and 11 **Done**.
  - Stage 10 report: the sleep/wake check (§3 #8) closed (below).
  - Stage 11 report: open items closed.
- **After merge:** the annotated tag `v1.0.0` on the merge commit and a GitHub Release page whose notes are the CHANGELOG `[1.0.0]` section. Then reboot the hosted app so its sidebar shows `Pactline 1.0.0`.

## 1. Stage 10 "done when": sleep and wake

| Check | Expected | Result |
|---|---|---|
| Owner opens the hosted demo after a long idle period | The sleep page, then the app after one click | The app had not fallen asleep: about two days after the reboot of 2026-12-22 it loaded straight away with the right snapshot (built 2026-12-22 18:01:17 UTC). A public link keeps getting visits (crawlers, link checkers), which reset the idle timer |
| Cold start (reboot on 2026-12-22, after PR #27) | New container downloads the pinned snapshot, checks its SHA-256, serves all pages | Pass: all 7 pages in Chromium, banner shown, no exception, no error |
| Live pages again on 2026-12-24 | Same | Pass: all 7 pages, 0 exceptions, 0 errors |

**Decision (owner, 2026-12-24):** close Stage 10 on the cold-start evidence. A wake from sleep takes the same path as a reboot (new container, download, SHA-256 check); only Streamlit's own wake button differs. The app keeps no state, and `test_fetch_downloads_the_pinned_asset` covers a start with an empty cache.

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Lint, strict types, tests, design checks | `make check` | Pass (833 tests) | 0 | 0 | |
| Unit, design, pipeline, property and real-data tests (coverage **95%** lines and branches; contracts + engine gate passed) | `make cov-gate` | 833 | 0 | 0 | 25 deselected, run below |
| Integration on PostgreSQL 16 | `make test-integration` | 16 | 0 | 0 | 0 |
| Browser journeys (Playwright) | `make test-ui` | 9 | 0 | 0 | 0 |
| Python 3.13, unit and property (random order) | `uv run --python 3.13 … pytest tests/unit tests/property` | 722 | 0 | 0 | 0 |
| Engine benchmark, AI evaluation, clean clone | | – | – | – | Not executed: no code changed since the cleanup and Stage 11 runs |
| CI on the pull request | GitHub Actions | see PR | | | |

### Release checks

| Check | Result |
|---|---|
| `pactline --version` from the repository | `pactline 1.0.0` |
| `uv build` | `pactline-1.0.0-py3-none-any.whl` and `pactline-1.0.0.tar.gz` |
| The wheel installed in a fresh Python 3.12 venv | `pactline --version` → `pactline 1.0.0` |
| The hosted demo reads the version from `pyproject.toml` (D-053) | Shows `Pactline 1.0.0` after the post-merge reboot (checked then) |
| `make security` (gitleaks, bandit, zizmor, pip-audit) | Pass: zizmor "No findings"; no vulnerabilities outside accepted exceptions |
| `pre-commit run --all-files` | Pass |
| Relative links in all Markdown files | 253 checked, 0 broken |
| Nothing runs on a schedule (owner's rule) | No `schedule:` trigger in any workflow; no Dependabot; the two Dagster schedules are `STOPPED` by default (`test_schedules_are_stopped_by_default`) |

## 3. Defects

None found. No open Critical or High defects (57 logged in total, all closed: [defect log](defect-log.md)).

## 4. Known limitations at release

- **Accepted vulnerability review dates.** The pillow exception (CVE-2026-137940, D-047) must be reviewed by 2027-01-21. After that date the dependency audit fails until pillow is upgraded or the exception is renewed. Nothing runs on a schedule, so this shows up only on the next manual run or pull request.
- **A stale exception.** The orjson entry (D-017) no longer matches anything: orjson is not in `uv.lock` any more. It is harmless (exceptions apply only to findings) and can be removed in the next maintenance change.
- **The hosted demo stays on snapshot `20261222T180117Z`** until someone runs the manual Demo snapshot workflow and pins a new one (runbook §7).

## 5. Verdict

All executed checks pass, and there are no open Critical or High defects. **Recommend merge**, subject to CI passing on the pull request; then tag `v1.0.0` and publish the Release page.
