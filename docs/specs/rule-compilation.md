# Rule-to-SQL compilation spec (v1)

**Status:** Stage 1 design · **Implements:** FR-05 to FR-10, FR-06 (extended), FR-11 lateness · **Decisions:** [ADR-0008](../adr/0008-pactline-rules-as-odcs-custom-quality.md), [ADR-0009](../adr/0009-single-pass-set-based-evaluation.md)

This spec defines how the enforcement engine turns an ODCS contract into SQL that DuckDB runs against one bronze batch, and how the result is routed to silver and quarantine. It is the reference for Stage 3 and for the tests that prove the engine's invariants.

## 1. Inputs and outputs

| | |
|---|---|
| **Input** | One active contract version; one bronze batch (`bronze.<object>` rows with a given `_batch_id`); for sequence rules, up to `lookbackRows` already-published silver rows per partition; the current event-time watermark |
| **Output** | Rows inserted into `silver.<object>` and `quarantine.<object>` in one transaction; one `check_result` per rule; run counts `rows_in`, `rows_valid`, `rows_quarantined`, `rows_warned`, `rows_deduplicated` |
| **Invariant** | `rows_in = rows_valid + rows_quarantined + rows_deduplicated` (FR-10; see §7 for why duplicates are a separate term) |

## 2. Evaluation phases

```mermaid
flowchart LR
    A[bronze batch] --> B{Phase 1<br/>schema check}
    B -- fails --> X[batch blocked<br/>critical incident]
    B -- passes --> C[Phase 2<br/>exact-duplicate removal]
    C --> D[Phase 3<br/>single-pass row evaluation<br/>builds _failed_rules / _warned_rules]
    D --> E{error rule failed?}
    E -- no --> F[silver]
    E -- yes --> G[quarantine]
    F --> H[Phase 4<br/>dataset-level checks<br/>library + sql]
    G --> H
```

| Phase | Scope | Rule sources | Effect on rows |
|---|---|---|---|
| 1. Schema | Whole batch | Declared properties: presence, physical type | Failure blocks the batch when `schemaFailureMode = blockBatch` (default). Nothing is written to silver or quarantine. |
| 2. Dedup | Whole batch + silver | `_row_hash` | Exact duplicates (same key **and** same payload hash) are dropped and counted (DQ-08). |
| 3. Row evaluation | Each row | Implicit property constraints, relationships, primary keys, `custom`/`pactline` rules | Each row gets two arrays: `_failed_rules` (error severity) and `_warned_rules` (warning severity). |
| 4. Dataset checks | Batch after routing | ODCS `library` metrics, ODCS `sql` rules | Produce `check_result` rows and incidents. Do not move rows. |

## 3. Phase 1: schema check

For each declared property, compare against `DESCRIBE bronze.<object>`:

| Situation | Classification | Default action |
|---|---|---|
| Required column missing | `schema.missing_required` | Block batch (DQ-05) |
| Optional column missing | `schema.missing_optional` | Warn; column is NULL in silver |
| Column present with incompatible physical type | `schema.type_mismatch` | Block batch (DQ-19) |
| Extra column not in contract | `schema.drift_extra` | Pass; drift event logged; column not carried to silver (DQ-04) |

Type compatibility uses a widening table: `INTEGER → BIGINT → DOUBLE` and `VARCHAR(n) → VARCHAR` are compatible; anything else is a mismatch. Narrowing is always a mismatch.

## 4. Phase 3: rule → SQL predicate

Every row rule compiles to a **failure predicate**: a SQL boolean expression that is `TRUE` when the row violates the rule. `NULL` is treated as not failing unless the rule is `required` (so a NULL in an optional column does not also fail its range rule).

### 4.1 Implicit rules (from property definitions)

Rule keys are generated as `<object>.<column>:<kind>` and are stable across contract versions.

| ODCS source | Rule key suffix | Failure predicate |
|---|---|---|
| `required: true` | `required` | `col IS NULL` |
| `logicalTypeOptions.minimum` / `maximum` | `range` | `col < :min OR col > :max` |
| `exclusiveMinimum` / `exclusiveMaximum` | `range` | `col <= :xmin OR col >= :xmax` |
| `logicalTypeOptions.pattern` (string) | `pattern` | `NOT regexp_full_match(col, :pattern)` |
| `logicalTypeOptions.minLength` / `maxLength` | `length` | `length(col) < :min OR length(col) > :max` |
| `enum` | `enum` | `col NOT IN (:v1, :v2, …)` |
| `unique: true` (single column) | `unique` | `count(*) OVER (PARTITION BY col) > 1` within batch ∪ silver keys |
| `primaryKey` (composite) | `pk_conflict` | Same key as another row **with a different `_row_hash`** (see §7) |
| `relationships[].to` | `fk` | `NOT EXISTS (SELECT 1 FROM silver.<target> t WHERE t.<tcol> = col)` (compiled as an anti-join) |
| Date/timestamp `minimum` / `maximum` | `range` | Same as numeric range, values cast to the column type |

All implicit rules have severity `error` unless the property sets `customProperties: [{property: pactlineSeverity, value: warning}]`.

Relationship targets use the latest snapshot of the target table in silver. For `asset_registry`, whose key is `(engine_serial, snapshot_date)`, the FK check is "serial exists in the latest snapshot".

### 4.2 Pactline extension rules (`type: custom`, `engine: pactline`)

The `implementation` object is validated against [`pactline-rule-v1.schema.json`](../../schemas/pactline/pactline-rule-v1.schema.json) before compilation. All column names in it must be declared properties (checked by lint, then quoted).

Sequence rules need context from earlier batches. The engine builds a **carry-in** CTE: the last `lookbackRows` silver rows per partition, marked `_is_context = TRUE`. Context rows are evaluated with the batch but are never routed, because they are already published.

```sql
WITH carry_in AS (
  SELECT <cols>, TRUE AS _is_context
  FROM (
    SELECT s.*, row_number() OVER (PARTITION BY engine_serial ORDER BY event_time DESC) AS rn
    FROM silver.engine_telemetry s
    WHERE engine_serial IN (SELECT DISTINCT engine_serial FROM batch)
  ) WHERE rn <= :max_lookback
),
frame AS (
  SELECT <cols>, FALSE AS _is_context FROM batch
  UNION ALL
  SELECT * FROM carry_in
)
```

| `ruleType` | Failure predicate (over `frame`, window `w = PARTITION BY partitionBy ORDER BY orderBy`) |
|---|---|
| `monotonic` (strict) | `col <= lag(col) OVER w` |
| `monotonic` (non-strict) | `col < lag(col) OVER w` |
| `maxGap` | `col - lag(col) OVER w > :maxGap` |
| `rateOfChange` (`maxAbsDelta`) | `abs(col - lag(col) OVER w) > :maxAbsDelta` |
| `rateOfChange` (`relativeFactor`) | `abs(col - lag(col) OVER w) > :factor * median(abs_delta) OVER (w ROWS BETWEEN :window PRECEDING AND 1 PRECEDING)`; not evaluated until `window` prior deltas exist |
| `stuckValue` | Gaps-and-islands, per listed column: `run_id = sum(CASE WHEN abs(col - lag(col) OVER w) > :tol THEN 1 ELSE 0 END) OVER w`; `run_len = count(*) OVER (PARTITION BY partitionBy, run_id)`; fail when `run_len >= :minRunLength` |
| `conditionalRange` | `CASE WHEN <case1.when> THEN col NOT BETWEEN :min1 AND :max1 … ELSE :unmatched_fails END` |
| `lateArrival` | `eventTimeColumn < :watermark - INTERVAL :allowedLateness` |

**Limitation, stated on purpose:** a sequence rule can only quarantine rows in the current batch. If a stuck run started in rows that are already in silver, those rows stay published; the incident lists the affected engine and cycle range so a consumer can act. Retroactive quarantine is in [future work](../future.md).

The `stuckValue` rule reports a failure per **column**, so `_failed_rules` holds entries such as `tel_stuck_sensor[t30_hpc_outlet_temp_r]`.

### 4.3 The single-pass query

All predicates are combined into one `SELECT` so DuckDB scans the batch once:

```sql
SELECT
  f.*,
  list_filter([
    CASE WHEN cycle IS NULL                         THEN 'engine_telemetry.cycle:required' END,
    CASE WHEN cycle < 1 OR cycle > 600              THEN 'engine_telemetry.cycle:range'    END,
    CASE WHEN cycle <= lag(cycle) OVER w            THEN 'tel_cycle_monotonic'             END,
    CASE WHEN NOT EXISTS (...)                      THEN 'engine_telemetry.engine_serial:fk' END
    -- one entry per error rule
  ], x -> x IS NOT NULL) AS _failed_rules,
  list_filter([
    CASE WHEN cycle - lag(cycle) OVER w > 1         THEN 'tel_cycle_gap'                   END
    -- one entry per warning rule
  ], x -> x IS NOT NULL) AS _warned_rules
FROM frame f
WINDOW w AS (PARTITION BY engine_serial ORDER BY event_time)
```

Routing is then two inserts from the same temporary result, inside one transaction:

```sql
INSERT INTO silver.engine_telemetry
  SELECT <cols> FROM evaluated WHERE NOT _is_context AND len(_failed_rules) = 0;
INSERT INTO quarantine.engine_telemetry
  SELECT <cols>, :run_id, _failed_rules, now(), 'open' FROM evaluated
  WHERE NOT _is_context AND len(_failed_rules) > 0;
```

Every failing row records **all** the rules it failed, not just the first (FR-06).

## 5. Phase 4: dataset-level checks

| ODCS rule | SQL | Compared with |
|---|---|---|
| `metric: rowCount` | `SELECT count(*) FROM batch` | operator (`mustBe`, `mustBeBetween`, …) |
| `metric: nullValues` (+ `unit: percent`) | `SELECT 100.0 * count(*) FILTER (col IS NULL) / count(*)` | operator |
| `metric: duplicateValues` | `SELECT count(*) - count(DISTINCT (k1, k2))` over batch ∪ silver | operator |
| `metric: invalidValues` | count of rows failing `arguments.validValues` / `pattern` | operator |
| `metric: missingValues` | count of NULL or values in `arguments.missingValues` | operator |
| `type: sql` | The query, with `${object}` replaced by the batch view name | operator |
| `type: text` | Not executed; shown in the UI | — |

Dataset checks with `severity: error` open an incident; they never move rows, because the failure is a property of the batch rather than of a row.

## 6. Security of compiled SQL (NFR-07, DQ-15)

1. **Identifiers** come only from declared property names that match `^[a-z_][a-z0-9_]{0,62}$`, and they are always double-quoted. An identifier that is not a declared property is a compile error.
2. **Values** (`minimum`, `pattern`, enum values, thresholds) are always bound as parameters, never formatted into SQL text.
3. **`type: sql` rules** run on a separate **read-only** DuckDB connection (`access_mode = READ_ONLY`), with a statement allowlist (a single `SELECT`, parsed with DuckDB's own parser via `json_serialize_sql`, rejecting anything else), and a timeout.
4. The only text substitution allowed in `sql` rules is `${object}`, replaced by an engine-generated view name.

## 7. Duplicates and the reconciliation invariant

Duplicate gateway batches (DQ-08) are expected and harmless when the payload is identical. Treating them as quarantined would inflate the error rate, so they get their own term:

| Situation | Detection | Outcome |
|---|---|---|
| Same key, same `_row_hash`, in silver or earlier in the batch | Phase 2 | Dropped; counted in `rows_deduplicated` |
| Same key, different `_row_hash` | `pk_conflict` rule | Later arrival quarantined; the first published version stays in silver |

`_row_hash` = `sha256` of the canonical JSON of the contract columns (audit columns excluded), so it is stable across re-ingestion of the same file.

Reconciliation, checked on every run and stored in `pipeline_run`:

```
rows_in = rows_valid + rows_quarantined + rows_deduplicated
rows_warned ⊆ rows_valid   (a warned row is still valid)
```

A mismatch is a critical incident (FR-10). This refines the proposal's original invariant (`rows_in = rows_valid + rows_quarantined`), which did not account for deduplication; see the [defect log](../qa/defect-log.md) entry D-001.

## 8. Replay (FR-09)

Replay re-evaluates the rows of one `quarantine_batch` against the **current** active contract:

1. Select rows from `quarantine.<object>` with `_replay_status = 'open'` for that batch.
2. Run phases 2–3 with those rows as the batch (carry-in still comes from silver).
3. In one transaction: insert passing rows into silver, set their `_replay_status = 'replayed'` and `_replay_run_id`; update `_failed_rules` on rows that still fail.
4. Replay takes an idempotency key (`quarantine_batch_id + contract_version`). Repeating it is a no-op, so a row reaches silver exactly once (DQ-14).

## 9. Test hooks

Each section above maps to tests in the [master test plan](../qa/master-test-plan.md): §3 → T-ENG-001…004, §4.1 → T-ENG-010…019, §4.2 → T-ENG-020…029, §4.3 → T-PROP-001…003, §6 → T-SEC-001…005, §7 → DQ-03/DQ-08, §8 → DQ-14.
