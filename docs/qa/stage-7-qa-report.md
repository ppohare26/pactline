# Stage 7 QA report: CI breaking-change gate

**Date:** 2026-12-19 · **Branch:** `stage-7-ci-gate` · **Recommendation:** ready for owner review. Local, CI and live GitHub gates are green ([PR #13](https://github.com/ppohare26/pactline/pull/13)).

Scope: objective O1 (the CI gate blocks 100% of seeded breaking-change scenarios), FR-03 (breaking-change detection, now enforced before merge), FR-21 (`pactline gate` exit codes). The design is architecture §3.3 and [ADR-0012](../adr/0012-ci-breaking-change-gate.md). The owner approved the plan and decisions D1–D5 before the work started:

* **D1.** The override label is `breaking-change-approved`. It was created in the repository.
* **D2.** A removed contract is breaking. Only the label approves it, because there is no version left to bump.
* **D3.** Any classified change needs a newer version, even a non-breaking one.
* **D4.** A new contract passes if it is valid.
* **D5.** The gate compares with git `main` (the merge base), not with the Stage 6 registry.

## 1. Deliverables

| Deliverable | Location | Status |
|---|---|---|
| `pactline gate --base REF [--label …] [--report FILE] [--override-label …] [--contracts-dir …] [--repo …]` | `src/pactline/contracts/gate.py`, `src/pactline/cli_contracts.py` | Done |
| `make gate` (`BASE=`, `LABEL=`) for local edits before pushing | `Makefile` | Done |
| Workflow **Contract gate**: every PR and every label change; one PR comment updated in place; job summary; least privilege | `.github/workflows/contract-gate.yml` | Done |
| `breaking-change-approved` label | GitHub repository | Done |
| Docs: architecture §3.3 as built, contracts.md "CI gate", ADR-0012, README, roadmap, CHANGELOG, master test plan (T-GATE-001…016), traceability | `docs/`, `README.md`, `CHANGELOG.md` | Done |

## 2. Automated results (local: MacBook Air M2, 8 GB, macOS 27.2, Python 3.12, git 2.x)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit: CI gate (T-GATE-001…016), **new** | `make test` | 100 | 0 | 0 | 0 |
| All other unit, design, pipeline and property tests (unchanged) | `make test` | 441 | 0 | 0 | 0 |
| **Total** (`make cov-gate`) | | **541** | **0** | **0** | 16 deselected (integration, run in CI) |
| Contract tests on Python 3.13 | `uv run --python 3.13 pytest tests/unit/contracts tests/unit/test_cli_contracts.py` | 169 | 0 | 0 | 0 |

The 100 gate tests break down as follows:

* T-GATE-001: 15 breaking scenarios × 2 versions = 30
* T-GATE-002: 15
* T-GATE-003: 15
* T-GATE-004: 16 non-breaking scenarios
* 24 tests for the remaining cases

Coverage is 94% in total; `src/pactline/contracts/gate.py` is at **100%**. The engine and contracts gate (≥ 90%) and the overall gate (≥ 75%) pass.

Other local checks:

| Check | Result |
|---|---|
| `pre-commit run --all-files` (14 hooks: ruff, mypy strict, gitleaks, contract validation, …) | Pass |
| `make security` (gitleaks, bandit, dependency audit) | Pass. Only the accepted orjson exceptions (D-017) |
| `scripts/check_traceability.py` | Pass: 25 FR + 11 NFR, 143 tests defined (16 new) |
| `actionlint` on both workflows | Pass |
| `zizmor` on the new workflow | 2 `unpinned-uses` remain. They match the existing `ci.yml` convention of version tags (13 of the same there). Two other findings were fixed before the first commit: credentials are no longer persisted after checkout, and the gate's exit code no longer goes into the script as a template expression. |
| `make gate` on this branch (no contract change) | `gate: PASSED`, exit 0 |
| `pactline gate` on a real local edit (`work_orders.closed_at` optional → required) | Blocked; with a major bump and the label, approved |

### CI on PR #13 (commit 6ea4a3a)

| Job | Result |
|---|---|
| Lint and type-check | Pass |
| Unit and design tests (3.12) | Pass |
| Unit and design tests (3.13) | Pass |
| Real-data tests (NASA C-MAPSS) | Pass |
| Integration tests (PostgreSQL 16) | Pass |
| Security scans | Pass |
| Full Compose profile smoke test | Pass |
| **Contract gate** (new workflow) | Pass. No contract changed, so no comment was posted (as designed) |

## 3. End-to-end on GitHub (live)

Two throwaway PRs targeted the Stage 7 branch, so the new workflow ran exactly as it will on `main`. Both were closed without merging, and their branches and leftover CI runs were removed.

| # | Step | Expected | Actual | Result |
|---|---|---|---|---|
| 1 | #14: `work_orders.closed_at` optional → required, version unchanged | Gate fails; PR comment lists BC-04, both reasons (no major bump, no label) | Run 50560579316 failed; comment "❌ Blocked … BC-04 … optional -> required" | Pass |
| 2 | #14: add `breaking-change-approved` only | Gate reruns on `labeled`; still blocked (no major bump); same comment updated | Run 50560779408 failed; 1 bot comment, "label … present", updated 00:42:42Z | Pass |
| 3 | #14: bump 2.0.0 → 3.0.0 (label still on) | Gate passes, marked approved | Success; comment "✅ Passed … ⚠️ approved … 2.0.0 → 3.0.0 · BREAKING" | Pass |
| 4 | #14: remove the label | Gate reruns on `unlabeled`; blocked again | Failure at the "Verdict" step (gate and comment steps succeeded); still 1 comment | Pass |
| 5 | #15: non-breaking change (team description, BC-16) with 1.0.0 → 1.0.1 | Gate passes; comment shows NON-BREAKING | Run 50560581863 succeeded; comment "✅ pass … BC-16" | Pass |
| 6 | #13: no contract change | Gate passes; no comment | Pass; no bot comment | Pass |

## 4. Stage-specific tests from the master test plan

| ID | What | Result |
|---|---|---|
| T-GATE-001 | Every seeded breaking scenario (BC-01…BC-09, BC-17; 15 variants) blocked without the label, with a minor or a major bump. **O1: 30 / 30 blocked** | Pass |
| T-GATE-002 | Label but no major bump → blocked (15 / 15) | Pass |
| T-GATE-003 | Major bump + label → approved (15 / 15) | Pass |
| T-GATE-004 | Every non-breaking scenario (BC-10…BC-16; 16 variants) with a newer version passes, no label | Pass |
| T-GATE-005 | Change without a newer version → blocked even with the label (D3) | Pass |
| T-GATE-006 | Any invalid contract → blocked; report lists the problems | Pass |
| T-GATE-007 | No contract change (other files, non-contract YAML) → pass | Pass |
| T-GATE-008 | New valid contract → pass (D4) | Pass |
| T-GATE-009 | Removed or moved-out contract → blocked; the label approves (D2) | Pass |
| T-GATE-010 | Rename followed, diffed against the old content | Pass |
| T-GATE-011 | Gold consumer contract gated | Pass |
| T-GATE-012 | Merge base: changes merged to `main` later are not blamed on the PR | Pass |
| T-GATE-013 | Uncommitted and untracked edits counted (local use) | Pass |
| T-GATE-014 | Shipped contracts with relationships: both sides load against their own tree (D-010 scenario) | Pass |
| T-GATE-015 | Markdown report: marker, verdict, versions, every change, escaped table cells | Pass |
| T-GATE-016 | CLI exit codes 0/1/2, `--report`, `--override-label`; live PRs (§3) | Pass |

Extra negative cases: an unknown base ref, a folder that is not a repository and git missing each give exit 2. An unparseable version is blocked, as is a base version that does not load. An unparseable neighbouring contract is skipped when the relationships are resolved.

## 5. Performance

The gate ran in about 18 s end to end in CI, most of it `uv sync` (the gate step itself takes about 2 s). The local run on the repository takes about 1.5 s. Nothing in the engine, pipelines or API changed, so the benchmark and memory tests were not rerun (not executed: no change in scope).

## 6. Known limitations

* **The gate blocks merges only once Contract gate is a required status check on `main`.** That is a repository setting, and it is the owner's to change (§8).
* Fork PRs get a read-only token, so they see the report only in the job summary. The report comment step is allowed to fail (`continue-on-error`) for them. Running with a write token through `pull_request_target` was rejected (ADR-0012).
* Actions are pinned to version tags, not commit SHAs. This matches `ci.yml`; pinning all of them belongs in Stage 10 (hardening).
* Every contract change needs a version bump, even one to documentation only (D3). This is intended, so that the registry never holds two contents under one version.

## 7. Defects

None found in Stage 7. The two zizmor findings in §2 were fixed before the first commit, so they were never defects in the delivered code.

## 8. Actions for you

1. **Review [PR #13](https://github.com/ppohare26/pactline/pull/13).** The QA verdict is posted on it as a comment. Merging is yours.
2. **Make the gate required:** Settings → Branches → add a rule (or ruleset) for `main` → "Require status checks to pass" → choose **Contract gate**. Optionally require the other CI jobs too. I can do this with `gh api` if you ask.
3. **Try it:** edit a contract, run `make gate`, then `make gate LABEL=breaking-change-approved`.

## 9. Sign-off

| Gate criterion | Met? |
|---|---|
| All Stage 7 tests pass locally | Yes (541 / 0 / 0; gate tests also on Python 3.13) |
| … and in CI | Yes (8 / 8 checks, including the new Contract gate) |
| O1: the gate blocks 100% of seeded breaking-change scenarios | Yes (30 / 30 in unit tests; live on GitHub, §3) |
| Breaking change passes only with a major bump **and** the label | Yes (T-GATE-002, 003; live steps 2–4) |
| Coverage ≥ 90% on engine and contracts | Yes (gate.py 100%; total 94%) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
