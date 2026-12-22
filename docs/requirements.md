# Requirements (v1.0 scope, frozen in Stage 1)

**Status:** Frozen for v1.0 on 2026-12-06, pending owner approval of the Stage 1 design. New ideas go to [future.md](future.md), not here.
**Source:** the approved technical proposal (Step 5) and its Revision 1 (Step 6, 2026-11-15). Where the two differ, Revision 1 wins; this page is the merged result.

Each requirement has acceptance criteria (AC). Every FR maps to at least one test in the [traceability matrix](qa/traceability-matrix.md).

## Objectives

| # | Objective | Measured by |
|---|---|---|
| O1 | Prevent breaking contract changes from merging | CI gate blocks 100% of seeded breaking-change scenarios |
| O2 | Isolate bad data at row level without stopping the pipeline | Reconciliation invariant holds on every run |
| O3 | Make reruns and backfills safe | Re-running a partition gives byte-identical silver/gold output |
| O4 | Detect freshness, volume, distribution and sequence problems | All seeded chaos faults detected within one pipeline run |
| O5 | Shorten time from failure to understanding | Every failure produces an incident listing affected downstream assets |
| O6 | Be a credible portfolio asset | Public repo, green CI, hosted demo, docs, demo GIF (owner's decision in Stage 11: an animated GIF in the README replaces the demo video) |

**Out of scope for v1.0:** multi-tenant auth/RBAC, streaming (Kafka) validation, cloud-warehouse connectors, contract marketplace, retroactive quarantine of already-published rows.

## Functional requirements

### Contracts

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-01 | Load and validate ODCS contracts | A valid v3.2.0 contract parses. An invalid one fails with path-specific errors from the official ODCS JSON Schema. Pactline `custom` rules are validated against the Pactline extension schema. An unsupported `apiVersion` gives a clear error. |
| FR-02 | Contract versioning | Each change stores a new semantic version with a SHA-256 checksum. Active versions are immutable. |
| FR-03 | Breaking-change detection | Removed column, narrowed type, optional→required, removed enum value, tightened range, tightened SLA, added error-severity rule = **breaking**. Added optional column, loosened constraint, added warning rule = **non-breaking**. Full table in [contracts.md](contracts.md#breaking-change-rules). Each case has a test. |
| FR-04 | Contract drafting from profiled data | Given a dataset, produce a *draft* contract (types, null rates, ranges, candidate varying/constant channels). Drafts are never activated automatically. |

### Enforcement

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-05 | Schema checks | Missing, extra and retyped columns are detected. A schema failure blocks the batch by default (`schemaFailureMode`). |
| FR-06 | Row-level rules | Supports required, unique/primary key, enum, range, pattern, length, foreign key, and **sequence rules**: per-asset monotonic counter, max gap, stuck value (only on channels declared varying), rate-of-change spike, regime-conditional range, late arrival. Each failing row records *all* failed rule IDs. |
| FR-07 | Quarantine | Failed rows go to `quarantine.<table>` with `_run_id`, `_failed_rules`, `_quarantined_at`, `_replay_status`. Silver never contains a row that failed an error-severity rule. |
| FR-08 | Severity levels | `error` → quarantine; `warning` → row passes, counted and reported; `info` → recorded only. |
| FR-09 | Replay | A quarantined batch can be replayed against the current contract. Passing rows reach silver exactly once; replay is idempotent. |
| FR-10 | Reconciliation | Every run records counts and checks `rows_in = rows_valid + rows_quarantined + rows_deduplicated`. A mismatch is a critical incident. |

### Pipelines

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-11 | Incremental ingestion | The unit is an **hourly gateway batch**. Watermarks are on event time, with a configurable lateness window. Re-running a partition replaces it atomically (no duplicates). Late rows within the window merge correctly; beyond it they are quarantined as late, never silently dropped. |
| FR-12 | Retries and failure recovery | Transient source errors (HTTP 429/503, timeouts) retry with exponential backoff, max 3. Permanent failure marks the run failed with no partial writes. |
| FR-13 | Backfill | Any date range can be backfilled with results identical to the original incremental runs. |
| FR-14 | Transformations | dbt builds silver → gold: `dim_asset` (type 2), `dim_base`, `dim_date`, `fct_flight_cycle`, `fct_work_order`, `agg_asset_health_daily`, `ml_rul_features`, with dbt tests. |

### Monitoring and incidents

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-15 | SLA monitoring | Freshness (`latency`) and volume (`rowCount`) from the contract are evaluated each run. |
| FR-16 | Anomaly detection | Per-metric baselines (row count, null rate, mean of key sensors) flag outliers with median ± k·MAD, after a minimum history. |
| FR-17 | Incidents | Failures open or update an incident, deduplicated per `(asset, rule)` fingerprint. Lifecycle open → acknowledged → resolved with timestamps. |
| FR-18 | Lineage and blast radius | Lineage captured from Dagster and dbt. An incident lists all downstream assets. |
| FR-19 | Alerts | Optional Slack/Discord webhook. Without one, alerts are logged and shown in the UI. Rate-limited. |
| FR-20 | AI incident summary | Generated only from structured run metadata (never data rows). Every claim cites a metadata field; checked against a labelled evaluation set. Deterministic template fallback. |

### Interfaces

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-21 | CLI | `pactline validate`, `check`, `diff`, `replay`, `draft`. Exit codes 0 pass, 1 violations, 2 error. |
| FR-22 | REST API | Endpoints in [architecture.md](architecture.md#5-rest-api), OpenAPI-documented; write endpoints need an API key. |
| FR-23 | Streamlit UI | Pages: Overview, Contracts, Runs & Checks, Quarantine, Incidents, Lineage, Chaos Lab. Read-only in the hosted demo. |
| FR-24 | Chaos mode | Scripted fault scenarios (DQ-04 to DQ-19 in the [test plan](qa/master-test-plan.md)) injectable locally on demand. |

### Experiment

| ID | Requirement | Acceptance criteria |
|---|---|---|
| FR-25 | Data-quality impact experiment | A baseline RUL model (scikit-learn) trained on gold data **with** vs **without** Pactline enforcement under the same injected faults. Reports the measured difference in model error, whatever it is. |

## Non-functional requirements

| ID | Category | Requirement |
|---|---|---|
| NFR-01 | Cost | $0 to build, run, test and host. No paid tier or trial in the critical path. |
| NFR-02 | Portability | macOS (primary: M2, 8 GB), Linux, Windows via WSL2. Native `uv` environment plus Postgres in Docker; full Compose profile runs in CI. |
| NFR-03 | Performance | Validate **5M telemetry rows in < 120 s** on the M2 8 GB with DuckDB capped at 1.5 GB. Measured in Stage 3. |
| NFR-04 | Resource use | Peak **≤ 4.5 GB** without the AI model loaded; **≤ 6.5 GB** while generating summaries. |
| NFR-05 | Reliability | Idempotent runs; atomic partition writes; no partial state after a crash. |
| NFR-06 | Observability | Structured JSON logs with `run_id` correlation; every run produces metrics. |
| NFR-07 | Security | No secrets in git (scanned); least-privilege DB roles; identifiers validated and quoted; values parameterised; read-only sandbox for `sql` rules. |
| NFR-08 | Maintainability | Python 3.12, mypy strict on core, ruff clean, modules under ~400 lines, ADRs for key decisions. |
| NFR-09 | Test coverage | ≥ 90% line coverage on `contracts` + `engine`; ≥ 75% overall. Reported as measured. |
| NFR-10 | Usability | Clone to first demo incident in < 15 minutes following the README. |
| NFR-11 | Accessibility | Native Streamlit components; text labels on status colours; nothing conveyed by colour alone. |
