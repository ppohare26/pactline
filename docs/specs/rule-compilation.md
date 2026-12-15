# Rule-to-SQL compilation spec (v1)

**Status:** Implemented in Stage 3 (`src/pactline/engine`); changes from the Stage 1 design are marked *(Stage 3)* and listed in §10 · **Implements:** FR-05 to FR-10, FR-06 (extended), FR-11 lateness · **Decisions:** [ADR-0008](../adr/0008-pactline-rules-as-odcs-custom-quality.md), [ADR-0009](../adr/0009-single-pass-set-based-evaluation.md)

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
| `unique: true` (single column) | `unique` | value repeated within the batch, or already present in silver |
| `primaryKey` (composite) | `pk_conflict` | Same key as another row **with a different `_row_hash`** (see §7). Key: `<object>.<k1>+<k2>:pk_conflict` |
| `relationships[].to` | `fk` | `NOT EXISTS (SELECT 1 FROM silver.<target> t WHERE t.<tcol> = col)` (compiled as an anti-join) |
| Date/timestamp `minimum` / `maximum` | `range` | Same as numeric range, values cast to the column type |

All implicit rules have severity `error` unless the property sets `customProperties: [{property: pactlineSeverity, value: warning}]`.

Relationship targets are checked against `silver.<target>`. If that table does not exist yet, compilation fails with an error (it never silently passes or quarantines everything). *(Stage 3)* The check is "value exists in the target table"; restricting it to the registry's **latest snapshot** needs the snapshot loads built in Stage 4 and is implemented there.

### 4.2 Pactline extension rules (`type: custom`, `engine: pactline`)

The `implementation` object is validated against [`pactline-rule-v1.schema.json`](../../schemas/pactline/pactline-rule-v1.schema.json) before compilation. All column names in it must be declared properties (checked by lint, then quoted).

Sequence rules need context from earlier batches. The engine builds a **carry-in** CTE: the last `lookbackRows` silver rows per partition, marked `_is_context = TRUE`. *(Stage 3)* `lookbackRows` is a minimum: the engine raises it to what the rule needs (`minRunLength − 1` for `stuckValue`, `window + 1` for relative `rateOfChange`). Rules with different partitions get one carry-in each, combined with `UNION`; extra context rows are real published history, so they never change a verdict. Context rows are evaluated with the batch but are never routed, because they are already published.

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
| `rateOfChange` (`relativeFactor`) | *(Stage 3, D-006)* `abs(col - median(col) OVER (w ROWS BETWEEN :window PRECEDING AND 1 PRECEDING)) > :factor * median(abs_delta) OVER (same frame)`, and the median delta is > 0; not evaluated until `window` prior deltas exist. The reference is the rolling median, not the previous value, so the cycle after a spike is not flagged too. Partition by the operating regime as well when levels differ by regime |
| `stuckValue` | Gaps and islands, per listed column. A run starts where `abs(col - lag(col)) > :tol` (or either is NULL). *(Stage 3, D-007)* Run length = (position of the next run start − 1) − (position of this run's start) + 1, computed with `max`/`min` window frames over the **same** `w`, so all columns share one sort. Fail every row of a run with `run_len >= :minRunLength` |
| `conditionalRange` | `CASE WHEN <case1.when> THEN col NOT BETWEEN :min1 AND :max1 … ELSE :unmatched_fails END` |
| `lateArrival` | `eventTimeColumn < :watermark - INTERVAL :allowedLateness`. *(Stage 3)* The watermark is the newest event time already published in silver (or an explicit value passed to the run). Before anything is published there is no watermark and the rule is reported as *not evaluated* |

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

Windows order by `orderBy`, then the primary-key columns, then `_row_hash`, so ties are broken the same way whatever order the batch arrived in (T-PROP-003). Rule keys are bound as parameters too, not written into the SQL text.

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
3. **`type: sql` rules** never run on the warehouse connection. *(Stage 3, D-009)* The deduplicated batch is copied to a fresh **in-memory** DuckDB; then `enable_external_access = false`, extension auto-loading off and `lock_configuration = true`. The query must parse with DuckDB's own parser (`json_serialize_sql`) as **exactly one `SELECT`**, runs with a timeout (default 10 s, via `interrupt()`), and must return one number. A write, a second statement, a file read or a reference to a warehouse table is rejected or fails inside the throwaway copy. (A `READ_ONLY` connection to the warehouse file, as first designed, cannot be opened while the engine holds the file read-write.)
4. The only text substitution allowed in `sql` rules is `${object}`, replaced by an engine-generated view name.

## 7. Duplicates and the reconciliation invariant

Duplicate gateway batches (DQ-08) are expected and harmless when the payload is identical. Treating them as quarantined would inflate the error rate, so they get their own term:

| Situation | Detection | Outcome |
|---|---|---|
| Same key, same `_row_hash`, in silver, in quarantine *(Stage 3)*, or earlier in the batch | Phase 2 | Dropped; counted in `rows_deduplicated`. Including quarantine means a re-delivered bad row is not quarantined twice; the way to release it is replay (§8) |
| Same key, different `_row_hash` | `pk_conflict` rule | Later arrival quarantined; the first published version stays in silver. *(Stage 3)* Two different versions of one key **inside the same batch** are both quarantined: neither can be trusted, and the result does not depend on arrival order |

`_row_hash` = `sha256` of the canonical JSON of the contract columns (audit columns excluded), so it is stable across re-ingestion of the same file.

Reconciliation, checked on every run and stored in `pipeline_run`:

```
rows_in = rows_valid + rows_quarantined + rows_deduplicated
rows_warned ⊆ rows_valid   (a warned row is still valid)
```

A mismatch is a critical incident (FR-10). This refines the proposal's original invariant (`rows_in = rows_valid + rows_quarantined`), which did not account for deduplication; see the [defect log](../qa/defect-log.md) entry D-001.

## 8. Replay (FR-09, Stage 5)

Replay re-evaluates the **open** quarantined rows of one batch against the **current** contract (or a contract given on the command line), so rows that a contract fix now accepts reach silver (`src/pactline/engine/replay.py`, `pactline replay`).

1. **Frame.** The batch is rebuilt as the engine first saw it: its rows already in silver plus its open rows in quarantine. Re-evaluating the whole batch, not only the quarantined rows, keeps in-batch rules (`unique`, `pk_conflict`, sequence rules over the batch) as they were. Context comes from the same scope as the original run: earlier batches for a pipeline partition (`Scope(prior_only=True)` plus the registry snapshot), every other batch otherwise (`Scope(others_only=True)`).
2. **Candidates.** Each open quarantine row is identified by its `rowid` and its row hash, recomputed exactly as the stage computes it, so it can be matched to its verdict.
3. **Routing, in one transaction:**
   * an open row that now passes is inserted into silver **once**, keeps its original `_batch_id` and gets the replay `_run_id`; its quarantine row becomes `replayed` with `_replay_run_id`;
   * an open row whose key and content are already published (dedup, §7) is marked `replayed` and counted in `rows_deduplicated`, and nothing is inserted;
   * an open row that still fails stays `open`, with `_failed_rules` and `_warned_rules` updated to the current verdict and `_replay_run_id` set.
4. **Reconciliation.** `rows_in` (open rows) = `rows_valid` (now in silver) + `rows_quarantined` (still open) + `rows_deduplicated`. A mismatch raises and the transaction rolls back (FR-10).
5. **Idempotent by state.** Only `open` rows are candidates, so a repeat finds nothing to do (`nothing_to_replay`) and a row reaches silver exactly once (DQ-14). No separate idempotency key is stored; the Stage 1 key (`batch + contract_version`) would wrongly refuse a second replay after a second fix.

**Replay and partition reruns (closes the §9a open point).** Replayed rows keep their batch id, so a later rerun of that partition replaces them along with the rest of the batch and re-derives them from bronze under the then-current contract. With the fixed contract the rerun reaches the same silver as replay did (`test_a_rerun_after_replay_reaches_the_same_silver`). With the old contract the rows return to quarantine, which is the correct verdict for that contract.

## 9. Schema-failure modes and routing transaction

`schemaFailureMode: quarantineAll` copies every row to quarantine with the schema rule keys in `_failed_rules` (values that cannot be cast become NULL there; the original stays in bronze). Routing (both inserts) and the reconciliation check run inside one transaction; a mismatch raises and rolls back, so nothing partial is ever visible (FR-10, NFR-05).

## 9a. Partition scope (Stage 4)

Pipelines load time partitions: an hourly gateway batch, or a daily registry, work-order or weather extract. A rerun or a backfill must give exactly the result of the original incremental run (FR-11, FR-13, DQ-01, DQ-02). The engine therefore takes an optional `Scope` (`src/pactline/engine/scope.py`). Without one it behaves exactly as in Stage 3, which is what `pactline check` uses.

With `Scope(prior_only=True)`:

| Read or write | Unscoped (Stage 3) | Partition scope |
|---|---|---|
| Dedup against silver and quarantine (§7) | Every row | Rows whose `_batch_id` sorts **before** this batch |
| `unique`, `pk_conflict` | Every row | Same: earlier batches only |
| Carry-in rows for sequence rules, `lateArrival` watermark | Every row | Same |
| `duplicateValues` dataset metric | Every row | Same |
| Routing | Insert | Delete this batch's earlier rows from silver **and** quarantine, then insert, in the same transaction (§9) |
| Foreign key to a snapshot table | Any row in the target | The target's **latest snapshot on or before the batch date** (`Snapshot(column, as_of)`) |

Consequences:

* **Batch ids must sort in time order.** They do: `GW-YYYYMMDDTHH`, `REG-YYYYMMDD`, `WOX-YYYYMMDD`, `WX-YYYYMMDD`. In a scoped run a batch id must match `^[A-Za-z0-9_.:-]{1,128}$`; it is the only value formatted into SQL, and only after that check.
* **A rerun replaces, never appends.** Rerunning a partition gives the same silver and quarantine rows. Rerunning an *earlier* partition after later ones does not see the later ones, so its result is the one the original run produced (T-PIPE-002, T-PIPE-007).
* **A blocked rerun** (schema failure) routes nothing, so the previous result for that batch stays published.
* **Replay (§8) together with partition replace.** Replayed rows keep their batch id; a rerun re-derives them from bronze (§8).
* **A dropped column is missing, not NULL.** Bronze is the union of every delivery's columns, so the loader records which columns each batch actually sent (`bronze._pl_delivery`) and gives the engine only those. A batch that drops a required column is blocked by the schema check (DQ-05) instead of quarantining every row for `required` (D-019). A batch whose column *type* changed (DQ-19) never reaches bronze; its delivery record keeps the reason, so the silver step reports the block.

## 10. Changes from the Stage 1 design (Stages 3–5)

| Area | Stage 1 design | Implemented | Why |
|---|---|---|---|
| Relative `rateOfChange` | Compared with the previous value | Compared with the rolling median; partition by regime | D-006: false positives and flagged recovery rows on real data |
| `stuckValue` run length | `count(*)` over an extra partition per column | Window frames over the shared partition | D-007: NFR-03 missed by 2.3× |
| Dedup | Against silver and the batch | Also against quarantine | A re-delivered bad row should not be quarantined twice |
| In-batch key conflicts | Unspecified | Both versions quarantined | Order-independent (T-PROP-003) |
| `sql` sandbox | Read-only connection to the warehouse | Throwaway in-memory copy, locked down | D-009 |
| FK to snapshot tables | Latest snapshot | Stage 3: any row in the target. **Stage 4:** latest snapshot as of the batch date, in partitioned runs (§9a) | Snapshot loads arrived in Stage 4 |
| Reruns and backfills | Partition replaced atomically | Partition scope (§9a): context from earlier batches only; delete and insert in one transaction | Same result whatever order partitions are run in (D-011) |
| Missing FK target table | Unspecified | Compile error | Fail loudly rather than pass or quarantine everything |
| Replay frame | The quarantined rows as the batch | The batch's silver rows plus its open quarantine rows, original scope (§8) | In-batch rules see the same batch as the first run |
| Replay idempotency | Key `batch + contract_version` | By state: only `open` rows are candidates | A second fix must be able to replay what the first left open |
| Others-only scope | — | `Scope(others_only=True)`: context from every other batch | Replay outside a partitioned pipeline (`pactline check` batches) |

## 11. Test hooks

Each section above maps to tests in the [master test plan](../qa/master-test-plan.md): §3 → T-ENG-001…004, §4.1 → T-ENG-010…019, §4.2 → T-ENG-020…029, §4.3 → T-PROP-001…003, §6 → T-SEC-001…005, §7 → DQ-03/DQ-08, §8 → T-ENG-040…042 and DQ-14 (`tests/unit/engine/test_replay.py`, `tests/pipeline/test_faults.py`), §9a → T-PIPE-002/007 and `tests/unit/engine/test_scope.py`. Implementation: `tests/unit/engine/`, `tests/property/`, `tests/data/`, `tests/pipeline/`.
