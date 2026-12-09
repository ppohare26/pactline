# Stage 2 QA report: repository and development environment

**Date:** 2026-12-06 · **Branch:** `stage-2-dev-env` · **Recommendation:** ready for owner review once CI is green on the PR (see §7)

> **Update 2026-12-08 (recorded in Stage 3):** CI ran on PR #2: all 6 jobs passed (lint and types, tests on 3.12 and 3.13, PostgreSQL integration, security scans, full Compose profile). The owner merged the PR. The "CI: not executed" entries below are therefore now **passed**.

## 1. Deliverables

| Deliverable (from roadmap) | Location | Status |
|---|---|---|
| `uv` project, Python 3.12, lockfile | `pyproject.toml`, `uv.lock`, `.python-version` | Done |
| Package layout matching the architecture | `src/pactline/` (8 placeholder subpackages, `config`, `cli`) | Done |
| Settings from environment only; secrets never printed | `src/pactline/config.py` | Done |
| CLI skeleton with CI-friendly exit codes | `pactline --version`, `version`, `doctor` | Done |
| Docker Compose: Postgres (+ full profile) | `compose.yaml`, `Dockerfile`, `.dockerignore` | Done |
| Makefile | `Makefile` (`make help`) | Done |
| ruff / mypy (strict) / pytest config | `pyproject.toml` | Done |
| pre-commit with gitleaks | `.pre-commit-config.yaml` (14 hooks) | Done |
| CI pipeline | `.github/workflows/ci.yml` (6 jobs) | Done; **first run happens on the PR** |
| `.env.example`, Dependabot, CONTRIBUTING, SECURITY, CHANGELOG, PR template, defect issue form | repo root, `.github/` | Done |
| Branch protection on `main` | GitHub settings | **Needs you**: see §6 |

## 2. Automated results (local, MacBook M2, macOS 27.2, Docker Desktop 29.4.3)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit (config, CLI) | `make test` | 19 | 0 | 0 | 0 |
| Design checks as tests (valid contracts, traceability, 11 broken contracts, 2 usage errors) | `make test` | 15 | 0 | 0 | 0 |
| Integration (PostgreSQL 16) | `make test-integration` | 3 | 0 | 0 | 0 |
| **Total** | `pytest -m ""` | **37** | **0** | **0** | **0** |
| Lint | `ruff check`, `ruff format --check` | clean | | | |
| Types | `mypy` (strict, 14 files) | no issues | | | |
| pre-commit, all files | `pre-commit run --all-files` | 14 hooks passed | | | |
| Design scripts | `make design-check` | 4/4 contracts valid; 0 traceability gaps | | | |

**Coverage:** 97% (92 statements, 3 missed; branch coverage on). No gate yet: the NFR-09 gate starts in Stage 3, when the contract engine exists.

**CI:** not executed yet. GitHub Actions runs for the first time when the PR is opened; its results are part of sign-off.

## 3. Stage-specific tests from the master test plan

| ID | Check | Result |
|---|---|---|
| T-SEC-006 | Planted fake key (randomly generated `ghp_…` token) in a **throwaway local repo** | **Pass.** The pre-commit gitleaks hook blocked the commit (`RuleID: github-pat`). A forced commit (`--no-verify`) was then caught by the CI-style history scan (`gitleaks git`, exit 1). The real repository history scans clean (exit 0). |
| T-SEC-007 | bandit + pip-audit | **Pass.** bandit: 0 findings. pip-audit: no known vulnerabilities. |
| T-NFR-005 | ruff + mypy strict | **Pass.** |
| T-NFR-007 | Full Compose profile smoke test | **Pass locally.** `make up-full` builds the app image (433 MB) and `pactline doctor` passes inside it against Postgres (exit 0). In CI: not executed yet. |
| Done-when | Fresh clone → `make test` passes | **Pass locally.** Fresh clone of the branch → `make env && make check` passed in 9 s (uv cache warm). In CI: not executed yet. |

**About T-SEC-006 in CI:** the roadmap said to plant a fake key on a throwaway **GitHub** branch. I ran the same scan locally instead, because pushing even a fake token to a public repository leaves it in GitHub's history, and GitHub push protection may flag your account. The CI job runs the identical `gitleaks git` command. If you still want the GitHub-side test, it's a 2-minute manual step; tell me and I'll walk you through it.

## 4. Resource measurements (input to NFR-04)

| Item | Measured |
|---|---|
| Postgres container, idle after `make up` | 23 MiB of its 512 MiB cap |
| Docker Desktop VM memory setting | ~3.8 GiB (ADR-0007 budget is **2 GB**; see §6) |
| App image size | 433 MB |

Full platform memory (NFR-04) can only be measured once the engine and pipelines exist (Stages 3 and 4).

## 5. Defects and observations

| ID | Finding | Severity | Status |
|---|---|---|---|
| — | ODCS schema reported one error twice (found in Stage 1) | Low | Fixed in Stage 1 |
| Obs-1 | `make up-full` stops the dev Postgres container when the smoke test ends (`--abort-on-container-exit`, needed for CI). Data is kept in the volume. | — | Documented: run `make up` again afterwards |
| Obs-2 | Docker VM memory is ~3.8 GiB, above the 2 GB budget in ADR-0007 | — | Settings change for you (§6) |

**Open Critical: 0 · Open High: 0.**

## 6. Actions for you

1. **Open the PR** for `stage-2-dev-env` and wait for the 6 CI jobs to go green.
2. **Protect `main`** (GitHub → Settings → Branches → *Add branch ruleset*, or *Add rule* for `main`):
   - Require a pull request before merging.
   - Require status checks to pass, and select the CI jobs: *Lint and type-check*, *Unit and design tests (3.12)*, *Unit and design tests (3.13)*, *Integration tests (PostgreSQL 16)*, *Security scans*, *Full Compose profile smoke test*. They only appear in the list after CI has run once.
   - Block force pushes.
3. **Turn on** Settings → Code security → *Secret scanning*, *Push protection* and *Private vulnerability reporting* (free for public repos).
4. **Docker Desktop memory:** Settings → Resources → Memory → **2 GB**, per ADR-0007.

## 7. Sign-off

| Gate criterion | Met? |
|---|---|
| Fresh clone → `make test` passes on your machine | Yes |
| … and in CI | **Pending first CI run** |
| `make up` works | Yes (Postgres 16.16 healthy; `doctor` 4/4) |
| Secret scan catches a planted key | Yes (locally; see §3) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
