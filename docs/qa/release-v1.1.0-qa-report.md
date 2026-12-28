# QA report: release v1.1.0

- **Release:** `v1.1.0`, the improvements after v1.0. The version bump (minor: new behaviour, nothing removed) was delegated to Claude by the owner on 2026-12-28.
- **What it contains** (each change had its own pull request, QA verdict and owner merge):

| PR | Change | Evidence |
|---|---|---|
| #30 | Unit-test CI jobs limited to 25 minutes instead of 15 (D-058); `dev` branch workflow (CONTRIBUTING) | CI runs of 15 min 0 s would have been cancelled |
| #31 | Stale orjson exception removed (D-017 closed); SECURITY.md lists the pillow exception | `uv tree --invert`: orjson is not installed |
| #32 | Stuck-value rule: run boundaries with `IGNORE NULLS` lookups, one `lag` per sensor; sequence rules share identical `lag` expressions | Identical results row by row at 200k and 2M rows; new reference property test; ~16% faster (medians) at 2M and 5M rows ([performance report §6](performance-report.md#6-after-v10-cheaper-stuck-value-runs-2026-12-28)) |
| #33 | Grounding rule 6: a direction ("above", "below") must agree with the cited check | 402 saved claims re-checked: only the known wrong one flagged ([evaluation](ai-evaluation.md#after-v10-direction-words-2026-12-28)) |
| #34 | Summary prompt: a worked what-failed claim per check kind | `qwen3:4b`: grounded claims 89.6% → **96.0%** (target 90% met), recall 84% → 92%, 28/28 summaries say what failed; every kept claim reviewed ([evaluation](ai-evaluation.md#after-v10-a-worked-example-per-check-kind-2026-12-28)) |

- **This pull request:** version 1.1.0 (`pyproject.toml`, `uv.lock`), CHANGELOG `[1.1.0]`, roadmap milestone, README Tests row, résumé test count, this report.
- **After merge:** the owner reboots the hosted app (the API's grounding code changed; the demo shows template summaries, so nothing visible changes). Tag `v1.1.0` and a GitHub Release page only with the owner's OK.

## 1. Automated results on `dev` (local: MacBook Air M2, 8 GB, macOS 27.3)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Lint, strict types, design checks | `make lint typecheck design-check` | Pass | 0 | 0 | |
| Unit, design, pipeline, property and real-data tests (coverage **95%** lines and branches; contracts + engine gate passed) | `make cov-gate` | 849 | 0 | 0 | 25 deselected, run below |
| Integration on PostgreSQL 16 | `make test-integration` | 16 | 0 | 0 | 0 |
| Browser journeys (Playwright) | `make test-ui` | 9 | 1 on the first run, then 0 in 4 runs | 0 | 0 |
| Python 3.13, unit and property (random order) | `uv run --python 3.13 … pytest tests/unit tests/property` | 738 | 1 on the first run, then 0 in 4 runs | 0 | 0 |
| Scripted demo (faults, quarantine, replay, gold) | `make demo` | Pass | | | |
| Security (gitleaks, bandit, zizmor, pip-audit) | `make security` | Pass: only `pillow 13.0.0 CVE-2026-137940: ACCEPTED` | | | |
| Package | `uv build`; `pactline --version` | `pactline-1.1.0` wheel and sdist; `pactline 1.1.0` | | | |
| pre-commit, all files | `pre-commit run --all-files` | Pass after it fixed a doubled final newline in `performance-report.md` (from #32; fixed in this PR) | | | |
| Relative links | link check over every Markdown file | 261 checked, 0 broken | | | |
| Engine benchmark, AI evaluation | | – | – | – | Not re-run: measured in #32 and #34 on the same code |
| CI on the pull request | GitHub Actions | see PR | | | |

Total: **874 passed** (849 + 16 + 9).

**Two first-run failures, not identified and not reproduced.** The first release run had 1 browser failure and 1 Python 3.13 failure; their names were not captured (the run printed counts only). Re-run with failure names recorded: browser 9/9 three times, then 9/9 once more; Python 3.13 738/738 four times (random order, new seed each run). The first run followed the coverage run back to back on the 8 GB machine; a timing-sensitive test is the likely cause, as with the one unidentified 3.13 failure of Stage 10. CI on the pull request runs both suites again.

## 2. Defects

No new defects. D-058 (found and fixed in this cycle) is closed; D-017 is closed. Open: none. D-047 (pillow, no fix released) stays accepted until its review date, 2027-01-21.

## 3. Notes

- **QA environment:** one worktree run in the session scratchpad reported 8 CLI failures (`ImportError: rich_utils`) because the scratchpad's cleanup had deleted files from that worktree's `.venv`. Git showed no source change; the same commit passed everything in the main checkout. Release QA ran in the main checkout only.
- **Speed figures are medians of alternated runs on a busy machine** (±15% per run); the profile's CPU and spill figures are the steadier evidence.

## 4. Verdict

All executed checks pass, apart from the two first-run failures above, which did not recur in eight further runs. No open Critical or High defects. **Recommend merge**, subject to CI passing on the pull request.
