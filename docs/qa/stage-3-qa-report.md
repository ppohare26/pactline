# Stage 3 QA report: contract engine core

**Date:** 2026-12-08 · **Branch:** `stage-3-contract-engine` · **Recommendation:** ready for owner review once CI is green on the PR (see §8)

Scope: FR-01, FR-02 (file store), FR-03, FR-05, FR-06, FR-07, FR-08, FR-10, FR-21, the Pactline sequence and conditional rules, and the NFR-03 benchmark.

## 1. Deliverables

| Deliverable (from roadmap) | Location | Status |
|---|---|---|
| Contract loader: ODCS v3.2.0 + Pactline extension schema + semantic lint | `src/pactline/contracts/loader.py`, `lint.py`, `models.py`, `types.py` | Done |
| Versioned contract registry (immutable versions, checksums) | `src/pactline/contracts/registry.py` (file store; database store in Stage 6) | Done |
| Breaking-change diff, BC-01…BC-17 | `src/pactline/contracts/diff.py` | Done (BC-17 added: see D-005) |
| Schema phase (missing, extra, type change, widening) | `src/pactline/engine/schema.py` | Done |
| Rule compiler: implicit rules, sequence and conditional rules | `src/pactline/engine/rules.py`, `sequence.py`, `query.py` | Done |
| Dataset-level checks, `sql` rules in a sandbox | `src/pactline/engine/datasets.py`, `sandbox.py` | Done |
| Routing to silver / quarantine, dedup, reconciliation in one transaction | `src/pactline/engine/runner.py`, `warehouse.py` | Done |
| CLI: `pactline validate`, `check`, `diff` | `src/pactline/cli_contracts.py` | Done |
| C-MAPSS download and loader (checksum-verified, never committed) | `src/pactline/sources/cmapss.py`, `make data` | Done |
| Telemetry contract calibrated on real data | `contracts/engine_telemetry.odcs.yaml` v2.0.0, [profiling evidence](profiling-cmapss.md) | Done |
| Benchmark | `benchmarks/bench_engine.py`, `make bench` | Done |
| Parity check against Data Contract CLI | `scripts/parity_datacontract.py`, `make parity` | Done |
| CI: coverage gate and real-data job | `.github/workflows/ci.yml` | Done; **first run happens on the PR** |

## 2. Automated results (local: MacBook Air Mac14,2, M2, 8 GB, macOS 27.2, Python 3.12.16, DuckDB 2.0.1)

| Suite | Command | Passed | Failed | Skipped | Not executed |
|---|---|---|---|---|---|
| Unit: contracts (loader, lint, registry, diff) | `make test` | 56 | 0 | 0 | 0 |
| Unit: engine (schema, implicit, sequence, routing, security) | `make test` | 85 | 0 | 0 | 0 |
| Unit: CLI and config | `make test` | 30 | 0 | 0 | 0 |
| Property-based (Hypothesis) | `make test` | 2 | 0 | 0 | 0 |
| Design checks as tests | `make test` | 15 | 0 | 0 | 0 |
| Integration (PostgreSQL 16) | `make test-integration` | 3 | 0 | 0 | 0 |
| Real data (C-MAPSS) | `make test-data` | 8 | 0 | 0 | 0 |
| **Total** | `pytest -m "not benchmark"` | **199** | **0** | **0** | **0** |
| Lint | `ruff check`, `ruff format --check` | clean | | | |
| Types | `mypy` (strict, 32 files) | no issues | | | |
| Security | bandit / pip-audit / `gitleaks git` | 0 findings / no known vulnerabilities / no leaks | | | |
| pre-commit, all files | `pre-commit run --all-files` | 14 hooks passed | | | |

**Coverage (NFR-09, T-NFR-004):** `contracts` + `engine` packages **93%** (gate ≥ 90%); whole project **92%** (gate ≥ 75%). Branch coverage on. The gate now runs in CI (`make cov-gate`).

**CI:** not executed yet. It runs when the PR is opened. The new `real-data` job downloads the NASA archive on its first run. The NASA server is slow (the local download took about 17 minutes with retries), so the first run may be close to its 30-minute timeout. Later runs use the cache.

## 3. Stage-specific tests from the master test plan

| ID | Check | Result |
|---|---|---|
| T-CON-001…006 | Contract loading, schema and semantic errors, oversized and unsafe YAML | **Pass** |
| T-CON-007 | Registry: immutable versions, idempotent re-register, checksum check, version must increase | **Pass** (file store) |
| T-DIFF-001…017 | One test per breaking-change class, plus non-breaking and version-bump checks | **Pass** |
| T-ENG-001…005 | Schema phase: missing, extra, type change, widening, `schemaFailureMode` | **Pass** |
| T-ENG-010…030, 036 | Implicit, sequence and conditional rules; severity routing | **Pass** |
| T-ENG-024 | Single +150 °R T50 spike detected; the following cycle is not flagged | **Pass** (redefined; see D-006) |
| T-ENG-026 | Clean real data produces zero row failures | **Pass.** 0 failures on 265,256 rows (train + test, FD001–FD004) |
| T-ENG-031, 032 | Dedup within a batch and against silver | **Pass** |
| T-ENG-033 | Run status `blocked` on schema failure | **Pass** |
| T-ENG-034 | `rows_in = valid + quarantined + deduplicated` on every run | **Pass** |
| T-ENG-035 | Mismatch rolls the routing transaction back | **Rollback half: Pass.** The incident half needs the incident service: **not executed, deferred to Stage 6** |
| T-PROP-001…003 | Property tests: compiled rules agree with a Python oracle; reconciliation and idempotency hold for random batches | **Pass** |
| T-SEC-003…005 | `sql` rules: only a single `SELECT`; no file, network or extension access; timeout | **Pass** |
| T-CLI-001…003 | `validate`, `check`, `diff` exit codes and JSON output | **Pass** |
| T-PAR-001 | Same verdicts as Data Contract CLI 1.2.12 on shared rule types | **Pass: 56/56 agree** |
| T-NFR-001 | 5M rows validated in < 120 s | **Pass: 86.7 s** (see §4) |
| T-NFR-002 | Peak memory within budget | **Pass without the AI model: 1.7 GiB peak RSS.** With the model: Stage 9 |

## 4. Benchmark (NFR-03)

5,000,000 rows (real C-MAPSS rows scaled up with new fictional serials), full telemetry contract, one run, same machine as §2.

| Phase | Seconds |
|---|---|
| Stage (casts, row hash) | 13.3 |
| Dedup | 4.2 |
| Evaluate rules | 59.2 |
| Dataset checks | 0.8 |
| Route (transaction) | 8.3 |
| **Total** | **86.7** (target < 120) |

Peak RSS 1.7 GiB. The first build took 276.6 s (D-007); the cause was one extra sort per sensor in the `stuckValue` rule.

## 5. Known limitations (by design, recorded in the spec)

- **Foreign keys** check "value exists in the target silver table". Restricting them to the registry's *latest snapshot* needs the snapshot loads built in Stage 4 ([rule-compilation §10](../specs/rule-compilation.md)).
- **`lateArrival`** is not evaluated when no watermark is known (first load of an object).
- **`text` and `custom` (non-Pactline) quality rules** are carried in the contract but not evaluated, as in ODCS.
- **Spike detection floor:** on real data, a single T50 spike must be about +150 °R or larger to be separable from normal variation. A +60 °R spike is not flagged; a test confirms this, so the limit is documented rather than hidden.

## 6. Defects

| ID | Finding | Severity | Status |
|---|---|---|---|
| D-004 | T2 ranges for 20k ft and 25k ft were swapped in the telemetry contract | High | Fixed; verified on real data |
| D-005 | No breaking-change class for adding a required column | Medium | Fixed (BC-17) |
| D-006 | Relative spike rule gave false positives and flagged the cycle after a spike | High | Fixed (partition by operating regime, rolling median) |
| D-007 | Benchmark 277 s, missing NFR-03 | High | Fixed (86.7 s) |
| D-008 | `pactline check` blocked a clean CSV because of inferred column types | Low | Fixed (CSV is read with the contract's types) |
| D-009 | Spec asked for a read-only connection, which DuckDB cannot open alongside the engine's | Low | Fixed (isolated in-memory sandbox) |

Details are in the [defect log](defect-log.md). **Open Critical: 0 · Open High: 0.**

## 7. Actions for you

1. **Open the PR** for `stage-3-contract-engine` and wait for CI to go green. The `real-data` job may be slow the first time (see §2).
2. **Close Dependabot PR #3** (Python 3.13 image). The project targets 3.12, and this branch adds an ignore rule so it won't be reopened.
3. **Branch protection:** if you have set it up, add the new required check *Real-data tests (NASA C-MAPSS)* once it appears after the first run. If not, follow Stage 2 report §6.
4. Still open from Stage 2: turn on secret scanning and push protection, and set Docker Desktop memory to 2 GB.

## 8. Sign-off

| Gate criterion | Met? |
|---|---|
| All Stage 3 tests pass locally | Yes (199 / 0 / 0 / 0) |
| … and in CI | **Pending first CI run** |
| Coverage ≥ 90% on engine and contracts | Yes (93%) |
| 5M rows < 120 s on the target machine | Yes (86.7 s) |
| Parity with Data Contract CLI | Yes (56/56) |
| No open Critical/High defects | Yes |
| Owner approval | **Pending** |
