# Master test plan

**Status:** Stage 1 design, kept current. Test IDs are fixed here so requirements, code and results can be traced. Each test is implemented in the stage noted; until then its status is **not executed**. Executed results are in the stage QA reports (latest: [Stage 4](stage-4-qa-report.md)).

## 1. Scope and approach

| Level | Tool | Covers | Target |
|---|---|---|---|
| Unit | pytest | Parsing, lint, rule compilation, diff classification, anomaly maths | ≥ 90% line coverage on `contracts` + `engine` |
| Property-based | Hypothesis | Generated contracts and batches: compilation never crashes; routing invariants hold | 0 counterexamples |
| Parity | Data Contract CLI | Dataset-level verdicts agree on shared rule types | 100% agreement on the parity suite |
| Integration | Testcontainers (Postgres), real DuckDB files | Engine ↔ warehouse ↔ metadata; migrations up/down | All pass in CI |
| Pipeline / data | Dagster test harness, dbt tests | Incremental, backfill, idempotency, reconciliation | All invariants hold |
| API | pytest + httpx, Schemathesis | Status codes, schemas, envelope, auth, fuzzing | No 5xx under fuzzing |
| End-to-end | Playwright | Key UI journeys | 5 journeys green |
| Performance | pytest-benchmark | NFR-03, NFR-04 | Targets met; real numbers reported |
| Security | gitleaks, bandit, pip-audit, custom tests | Secrets, unsafe code, dependencies, SQL sandbox | 0 high/critical |
| AI evaluation | pytest eval set (~30 labelled incidents) | Grounding and accuracy | ≥ 90% grounded claims; shortfalls reported |
| Regression | Full suite on every PR | Nothing previously passing breaks | Required check on `main` |

**Result reporting** (every stage): passed / failed / skipped / not executed, reported separately. Nothing is rounded up.

**Entry criteria for a stage's QA gate:** code complete for the stage's FRs; all tests for those FRs implemented.
**Exit criteria:** no open Critical/High defects; coverage targets met or shortfall accepted by the owner; owner sign-off.

## 2. Test cases

Columns: **ID · what is checked · expected result · requirement · stage implemented**.

### 2.1 Contracts (FR-01 to FR-04)

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-CON-001 | Load each shipped v3.2.0 contract | Parses; validates against the official ODCS schema | FR-01 | 1 (script), 3 (pytest) |
| T-CON-002 | Load a contract with an unknown property field | Fails with the JSON path of the offending field | FR-01 | 1, 3 |
| T-CON-003 | Load a contract with an unsupported `apiVersion` | Fails with a clear "not supported" message | FR-01 | 1, 3 |
| T-CON-004 | Pactline `implementation` with unknown `ruleType` or bad field | Fails extension-schema validation | FR-01 | 1, 3 |
| T-CON-005 | Semantic lint: unknown column, duplicate rule id, unknown FK target, stuck rule on constant channel, unsafe identifier | Each rejected with a specific message | FR-01, NFR-07 | 1, 3 |
| T-CON-006 | Malformed YAML; YAML with Python tags; file over size limit | Rejected; safe loader never executes tags | FR-01, NFR-07 | 3 |
| T-CON-007 | Register a new version | Stored with semver and SHA-256 checksum; checksum stable for identical content | FR-02 | 3 (file store), 6 (DB) |
| T-CON-008 | Modify an active version | Rejected; a new version is required | FR-02 | 6 |
| T-DIFF-001…016 | One test per breaking-change rule BC-01…BC-16 in [contracts.md](../contracts.md#breaking-change-rules) | Classified exactly as the table says | FR-03 | 3 |
| T-DIFF-017 | Diff with several changes | Verdict is the most severe change; every change listed | FR-03 | 3 |
| T-GATE-001 | CI gate: every seeded breaking scenario (BC-01…BC-09, BC-17), with a minor or major bump, no label | Blocked (O1: 100% of seeded scenarios) | FR-03, O1 | 7 |
| T-GATE-002 | CI gate: breaking change with the override label but no major bump | Blocked | FR-03, O1 | 7 |
| T-GATE-003 | CI gate: breaking change with a major bump and the override label | Passes, marked approved | FR-03, O1 | 7 |
| T-GATE-004 | CI gate: every non-breaking scenario (BC-10…BC-16) with a newer version | Passes without a label | FR-03 | 7 |
| T-GATE-005 | CI gate: changed contract whose version did not increase | Blocked, even with the label | FR-03 | 7 |
| T-GATE-006 | CI gate: an invalid contract anywhere in the contracts folders | Blocked | FR-01, FR-03 | 7 |
| T-GATE-007 | CI gate: pull request with no contract change | Passes; says no contract changed | FR-03 | 7 |
| T-GATE-008 | CI gate: new valid contract | Passes | FR-03 | 7 |
| T-GATE-009 | CI gate: contract removed (or moved out of the folder) | Blocked without the label; approved with it | FR-03, O1 | 7 |
| T-GATE-010 | CI gate: contract file renamed | Compared with its old content, not seen as remove + add | FR-03 | 7 |
| T-GATE-011 | CI gate: gold (consumer) contract changed | Gated like a source contract | FR-03 | 7 |
| T-GATE-012 | CI gate: base branch moved on after the branch was cut | Diff is against the merge base; changes on the base are not blamed | FR-03 | 7 |
| T-GATE-013 | CI gate run locally with uncommitted and untracked contract edits | Edits are gated | FR-03, FR-21 | 7 |
| T-GATE-014 | CI gate on the shipped contracts (relationships across files) | Both versions load; relationships resolve against their own tree | FR-03 | 7 |
| T-GATE-015 | CI gate Markdown report | Marker, verdict, versions, every change; table cells escaped | FR-03 | 7 |
| T-GATE-016 | `pactline gate` exit codes and `--report`; live GitHub pull requests (blocked, label only, bump + label, non-breaking) | 0 pass, 1 blocked, 2 error; PR comment posted and updated | FR-03, FR-21, O1 | 7 |
| T-DRAFT-001 | Draft a contract from a profiled dataset | Valid ODCS; `status: draft`; never activated automatically | FR-04 | 9 |
| T-DRAFT-002 | Draft on FD001 sample | Proposes constant vs varying channels from profiling | FR-04 | 9 |

### 2.2 Engine (FR-05 to FR-10)

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-ENG-001 | Required column missing | Batch blocked; nothing in silver or quarantine | FR-05 | 3 |
| T-ENG-002 | Optional column missing | Warning; column NULL in silver | FR-05 | 3 |
| T-ENG-003 | Column with incompatible type | Batch blocked (`schema.type_mismatch`) | FR-05 | 3 |
| T-ENG-004 | Extra column | Passes; drift event recorded; not carried to silver | FR-05 | 3 |
| T-ENG-005 | `schemaFailureMode: quarantineAll` | Whole batch quarantined with the schema rule id | FR-05 | 3 |
| T-ENG-010 | `required` | NULL rows fail with `:required` | FR-06 | 3 |
| T-ENG-011 | `minimum`/`maximum` | Out-of-range rows fail; boundary values pass | FR-06 | 3 |
| T-ENG-012 | `exclusiveMinimum`/`exclusiveMaximum` | Boundary values fail | FR-06 | 3 |
| T-ENG-013 | `pattern` | Non-matching strings fail (full match, not substring) | FR-06 | 3 |
| T-ENG-014 | `minLength`/`maxLength` | Length violations fail | FR-06 | 3 |
| T-ENG-015 | `enum` | Values outside the list fail | FR-06 | 3 |
| T-ENG-016 | `unique` | Repeated values (batch ∪ silver) fail | FR-06 | 3 |
| T-ENG-017 | Composite primary key, different payload | Later row fails `:pk_conflict`; first stays in silver | FR-06 | 3 |
| T-ENG-018 | Relationship (FK) | Rows with unknown target fail `:fk` (DQ-11) | FR-06 | 3 |
| T-ENG-019 | NULL in an optional column with a range | Passes (NULL is not a range failure) | FR-06 | 3 |
| T-ENG-020 | `monotonic` strict | Equal or decreasing counter fails (DQ-16) | FR-06 | 3 |
| T-ENG-021 | `monotonic` non-strict | Equal passes; decreasing fails | FR-06 | 3 |
| T-ENG-022 | `maxGap` | Gap > max fails at the configured severity | FR-06 | 3 |
| T-ENG-023 | `rateOfChange` absolute | Jump > `maxAbsDelta` fails | FR-06 | 3 |
| T-ENG-024 | `rateOfChange` relative | Spike far beyond the calibrated factor fails, the next cycle does not (DQ-18); not evaluated before `window` deltas exist | FR-06 | 3 |
| T-ENG-025 | `stuckValue` | Run ≥ `minRunLength` on a varying channel fails per column (DQ-07) | FR-06 | 3 |
| T-ENG-026 | `stuckValue` on real FD001 sample | Constant-by-design channels produce zero failures | FR-06 | 3 |
| T-ENG-027 | `conditionalRange` | Value outside its regime's range fails; °R→°C switch fails (DQ-06); unmatched regime follows `unmatched` | FR-06 | 3 |
| T-ENG-028 | `lateArrival` | Rows older than watermark − lateness quarantined as late (DQ-17) | FR-06, FR-11 | 3 |
| T-ENG-029 | Carry-in context rows | Used for windows; never inserted into silver or quarantine | FR-06 | 3 |
| T-ENG-030 | Row failing several rules | `_failed_rules` contains all of them | FR-06 | 3 |
| T-ENG-031 | Quarantine table shape | Has `_run_id`, `_failed_rules`, `_quarantined_at`, `_replay_status` | FR-07 | 3 |
| T-ENG-032 | Silver after any run | Contains no row with a non-empty error failure list | FR-07 | 3 |
| T-ENG-033 | Severity routing | `error` → quarantine; `warning` → silver + counted; `info` → recorded only | FR-08 | 3 |
| T-ENG-034 | Reconciliation | `rows_in = valid + quarantined + deduplicated`; `warned ≤ valid` | FR-10 | 3 |
| T-ENG-035 | Forced reconciliation mismatch (fault injected in test) | Run fails; critical incident | FR-10 | 6 |
| T-ENG-036 | Dataset checks | `rowCount`, `nullValues`, `duplicateValues`, `sql` evaluated with each operator | FR-06, FR-15 | 3 |
| T-ENG-040 | Replay after contract fix | Passing rows move to silver once; status updated (DQ-14) | FR-09 | 5 |
| T-ENG-041 | Replay repeated with same key | No-op; silver unchanged | FR-09 | 5 |
| T-ENG-042 | Replay where some rows still fail | Those stay quarantined with updated `_failed_rules` | FR-09 | 5 |
| T-PROP-001 | Generated contracts + batches | Compilation never raises; SQL always executes | FR-06 | 3 |
| T-PROP-002 | Generated batches | Every input row ends in exactly one of silver, quarantine, deduplicated | FR-07, FR-10 | 3 |
| T-PROP-003 | Shuffled batch order | Same routing result | FR-06, NFR-05 | 3 |
| T-PAR-001 | Parity suite vs Data Contract CLI | Same dataset-level verdict for shared rule types | FR-01, FR-06 | 3 |

### 2.3 Pipelines (FR-11 to FR-14)

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-PIPE-001 | Hourly incremental load | Each partition loads once; watermark advances on event time | FR-11 | 4 |
| T-PIPE-002 | Rerun a partition | Replaced atomically; no duplicates (DQ-01) | FR-11, NFR-05 | 4 |
| T-PIPE-003 | Late rows within lateness window | Merged into the correct partition (DQ-17) | FR-11 | 4 |
| T-PIPE-004 | Transient API errors | Retries with backoff then succeeds (DQ-13) | FR-12 | 4 |
| T-PIPE-005 | Permanent source failure | Run failed; no partial writes | FR-12, NFR-05 | 4 |
| T-PIPE-006 | Process killed mid-write | No partial partition visible; rerun succeeds (DQ-12) | FR-12, NFR-05 | 4 |
| T-PIPE-007 | Backfill 3 days as one range run per job vs the incremental runs (72 hourly telemetry + 3 daily runs per daily source) | Identical hashes (DQ-02) on silver, quarantine and gold | FR-13 | 4 |
| T-PIPE-008 | dbt build | All models build; dbt tests pass; grain tests (unique key per table) | FR-14 | 4 |
| T-PIPE-009 | `dim_asset` | Base transfer creates a new SCD2 version with correct validity | FR-14 | 4 |
| T-PIPE-010 | Gateway simulator determinism | Same seed + partition → identical file | FR-11 | 4 |
| T-PIPE-011 | Fault scenarios through the whole pipeline (`--fault`) | Each scenario gives the outcome its definition states (DQ-04…DQ-11, DQ-19); replay after a fix releases rows once | FR-09, FR-11, FR-15 | 5 |
| T-PIPE-012 | Contract checks as Dagster asset checks | Faults surface as failed silver checks while steps succeed; gold consumer contracts checked in `gold_build` | FR-06, FR-15 | 5 |

### 2.4 Monitoring, incidents, AI (FR-15 to FR-20, FR-25)

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-MON-001 | Freshness breach | `latency` SLA fails; incident (DQ-09) | FR-15 | 5 |
| T-MON-002 | Volume drop 80% | `rowCount` fails (DQ-10) | FR-15 | 5 |
| T-MON-003 | Anomaly on volume drop | MAD anomaly fires (DQ-10) | FR-16 | 9 |
| T-MON-004 | Anomaly with short history | Does not alert before minimum history | FR-16 | 9 |
| T-MON-005 | False-positive rate | Measured on clean history and reported | FR-16 | 9 |
| T-MON-006 | Repeated failure of same rule | Updates the open incident instead of opening a new one | FR-17 | 6 |
| T-MON-007 | Incident lifecycle | open → acknowledged → resolved with timestamps; invalid transitions rejected | FR-17 | 6 |
| T-MON-008 | Blast radius | Incident on `engine_telemetry` lists all downstream gold assets | FR-18 | 6 |
| T-MON-009 | Alerts without webhook | Logged and visible in UI | FR-19 | 8 |
| T-MON-010 | Alerts with webhook (local mock server) | Sent; rate limit suppresses floods | FR-19 | 8 |
| T-AI-001 | Summary prompt contents | Contains metadata fields only; no data rows (asserted on the prompt) | FR-20 | 9 |
| T-AI-002 | Summary output | Validates against JSON schema; every claim cites an existing field | FR-20 | 9 |
| T-AI-003 | Evaluation set | Grounded-claim rate reported (target ≥ 90%) | FR-20 | 9 |
| T-AI-004 | Ollama unavailable | Template fallback used; incident still has a summary | FR-20 | 9 |
| T-EXP-001 | RUL experiment | Both arms run with same seeds and faults; error difference reported as measured | FR-25 | 9 |

### 2.5 Interfaces (FR-21 to FR-24)

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-CLI-001 | `pactline validate` | 0 valid, 1 invalid, 2 usage/IO error | FR-21 | 3 |
| T-CLI-002 | `pactline check` on a Parquet file | Writes silver/quarantine; prints counts; exit 1 when rows quarantined | FR-21 | 3 |
| T-CLI-003 | `pactline diff` | Prints classified changes; exit 1 on breaking | FR-21 | 3 |
| T-CLI-004 | `pactline replay` | As T-ENG-040/041 via CLI | FR-21 | 5 |
| T-CLI-005 | `pactline draft` | As T-DRAFT-001 via CLI | FR-21 | 9 |
| T-API-001 | Every endpoint | Documented status codes and schemas | FR-22 | 6 |
| T-API-002 | Errors | Consistent envelope; 422 with field paths | FR-22 | 6 |
| T-API-003 | Write endpoints | 401 without key, 403 with wrong key | FR-22, NFR-07 | 6 |
| T-API-004 | Schemathesis fuzzing | No 5xx | FR-22 | 6 |
| T-API-005 | Demo mode | Write routes not mounted (404) | FR-22, FR-23 | 10 |
| T-API-006 | Pagination | Row endpoints capped; cursors stable | FR-22 | 6 |
| T-UI-001…005 | Playwright: open overview; inspect incident; replay batch; run chaos scenario; compare contract versions | Journey completes | FR-23 | 8 |
| T-UI-006 | Accessibility checklist | Text labels on every status colour; nothing colour-only | FR-23, NFR-11 | 8 |
| T-CHAOS-001 | Every chaos scenario | Injectable from CLI and UI; detected as in §3 | FR-24 | 8 |

### 2.6 Security and non-functional

| ID | Check | Expected | Req | Stage |
|---|---|---|---|---|
| T-SEC-001 | Identifier injection in a contract | Rejected at lint; never reaches SQL | NFR-07 | 1 (lint), 3 |
| T-SEC-002 | Values with quotes/regex metacharacters | Bound as parameters; no SQL error or injection | NFR-07 | 3 |
| T-SEC-003 | `sql` rule attempting a write | Rejected by the read-only sandbox (DQ-15) | NFR-07 | 3 |
| T-SEC-004 | `sql` rule with multiple statements or non-SELECT | Rejected | NFR-07 | 3 |
| T-SEC-005 | Slow `sql` rule | Times out; check marked errored | NFR-07 | 3 |
| T-SEC-006 | Planted fake key on a throwaway branch | gitleaks fails the build | NFR-07 | 2 |
| T-SEC-007 | bandit + pip-audit | No high/critical findings | NFR-07 | 2 |
| T-SEC-008 | Postgres roles | UI role cannot write; app role cannot run DDL | NFR-07 | 6 |
| T-SEC-009 | Workflow audit (zizmor, auditor persona) | No findings: actions pinned by SHA, least-privilege permissions, no persisted credentials | NFR-07 | 10 |
| T-SEC-010 | Hostile YAML on the public read-only routes (alias bomb, deep nesting, 1 MB contract) | Refused or answered within seconds; never a 500 or unbounded memory | NFR-07, FR-22 | 10 |
| T-NFR-001 | Benchmark 5M rows | < 120 s on M2 8 GB, DuckDB capped at 1.5 GB; real number recorded | NFR-03 | 3 |
| T-NFR-002 | Peak memory | ≤ 4.5 GB without model; ≤ 6.5 GB with model | NFR-04 | 3, 9 |
| T-NFR-003 | Fresh clone to demo incident | < 15 minutes following the README | NFR-10 | 10 |
| T-NFR-004 | Coverage | ≥ 90% contracts + engine; ≥ 75% overall | NFR-09 | 3 onward |
| T-NFR-005 | ruff, mypy strict on core | Clean | NFR-08 | 2 onward |
| T-NFR-006 | Logs | JSON lines with `run_id` on every pipeline log | NFR-06 | 4 |
| T-NFR-007 | Full Compose profile | `make up-full` passes smoke test on CI Linux runner | NFR-02 | 2, 10 |
| T-NFR-008 | Cost audit | No paid service, trial or card anywhere in setup | NFR-01 | 10 |

## 3. Data-quality and chaos scenarios

Chaos mode (FR-24) reuses these, so the demo and the tests run the same code.

| # | Scenario | Expected result | Tests |
|---|---|---|---|
| DQ-01 | Re-run the same partition twice | Silver/gold identical (hash compare); no duplicates | T-PIPE-002 |
| DQ-02 | Backfill vs incremental | Identical outputs | T-PIPE-007 |
| DQ-03 | Reconciliation | Invariant holds on every run | T-ENG-034, T-PROP-002 |
| DQ-04 | Gateway adds an optional sensor column | Non-breaking; drift event logged | T-ENG-004, T-PIPE-011 |
| DQ-05 | Gateway drops a required sensor column | Batch blocked; critical incident (candidate until Stage 6) | T-ENG-001, T-PIPE-011, T-PIPE-012 |
| DQ-06 | Temperature switches units (°R → °C) | Range rules quarantine rows; anomaly fires | T-ENG-027, T-MON-003, T-PIPE-011 |
| DQ-07 | Stuck varying sensor (30+ cycles) | Quarantined; constant-by-design channels not flagged | T-ENG-025, T-ENG-026, T-PIPE-011 |
| DQ-08 | Duplicate gateway batch | Deduplicated by `_row_hash`; counted | T-ENG-034, T-PIPE-002, T-PIPE-011 |
| DQ-09 | Gateway outage 6 h | Freshness SLA incident | T-MON-001, T-PIPE-011, T-PIPE-012 |
| DQ-10 | Batch volume drops 80% | Volume SLA + anomaly | T-MON-002, T-MON-003, T-PIPE-011 |
| DQ-11 | Engine missing from asset registry | FK rule quarantines rows | T-ENG-018, T-PIPE-011 |
| DQ-12 | Process killed mid-write | No partial partition; rerun succeeds | T-PIPE-006 |
| DQ-13 | Transient API failure (429/503) | Retries with backoff, then succeeds | T-PIPE-004 |
| DQ-14 | Replay after contract fix | Rows move to silver exactly once; idempotent | T-ENG-040, T-ENG-041, T-CLI-004, T-PIPE-011 |
| DQ-15 | Custom SQL rule attempts a write | Rejected by read-only sandbox | T-SEC-003 |
| DQ-16 | Cycle counter resets mid-life | Monotonic rule quarantines that engine's rows; the quarantine shows which engine | T-ENG-020, T-PIPE-011, T-CHAOS-001 |
| DQ-17 | Late arrivals within / beyond lateness window | Within: merged; beyond: quarantined as late | T-PIPE-003, T-ENG-028, T-PIPE-011, T-CHAOS-001 |
| DQ-18 | Single-cycle T50 spike of +150 °R (≈ 40× the median cycle-to-cycle change; redefined in Stage 3, see [profiling](profiling-cmapss.md#3-spike-rule-calibration-t50-tel_t50_spike)) | Rate-of-change rule quarantines that row only | T-ENG-024, T-PIPE-011, T-CHAOS-001 |
| DQ-19 | A sensor column changes type (DOUBLE → VARCHAR) | Schema check blocks the batch | T-ENG-003, T-PIPE-011, T-PIPE-012 |

DQ-19 restores the type-change scenario that Revision 1's renumbering dropped (see [defect log](defect-log.md) D-002).

**Chaos Lab (Stage 8).** DQ-04…DQ-11 and DQ-16…DQ-19 (plus the CMMS demo fault) are injectable from the UI and `POST /chaos/{scenario}`; T-CHAOS-001 asserts each outcome through the API. DQ-01, 02, 03, 12, 13 and 15 cannot be caused by a data fault, so the Chaos Lab lists the test that covers each; DQ-14 is the Replay button. On a day that was already loaded, DQ-09 shows `no_delivery` runs and volume incidents instead of a freshness breach ([ADR-0013](../adr/0013-ui-alerts-chaos-lab.md)).

## 4. Environments

| Environment | Used for |
|---|---|
| Laptop (M2, 8 GB, native + Postgres container) | Development, benchmarks (NFR-03/04), manual and UI tests |
| GitHub Actions Linux runner | Unit, property, integration (Testcontainers), dbt, security scans, full Compose smoke test |
| Streamlit Community Cloud | Demo-mode checks only |

## 5. Defect management

Defects are logged in [defect-log.md](defect-log.md) (mirrored as GitHub Issues) with: ID, description, steps to reproduce, expected, actual, severity (Critical/High/Medium/Low), priority, root cause, proposed resolution, testing status. A defect closes only when a test reproducing it passes.
