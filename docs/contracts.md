# Writing Pactline contracts

Pactline contracts are [Open Data Contract Standard (ODCS)](https://bitol-io.github.io/open-data-contract-standard/) **v3.2.0** YAML files in [`contracts/`](../contracts/), named `<object>.odcs.yaml`. They must validate against the official ODCS JSON Schema; Pactline adds a small, schema-valid extension for rules ODCS cannot express ([ADR-0008](adr/0008-pactline-rules-as-odcs-custom-quality.md)).

Validate locally:

```bash
uv run pactline validate                       # or: make design-check
```

## Minimal contract

```yaml
apiVersion: v3.2.0
kind: DataContract
id: pactline-example
name: Example
version: 1.0.0
status: active
schema:
  - name: example
    logicalType: object
    physicalType: table
    properties:
      - name: id
        logicalType: string
        required: true
        primaryKey: true
        primaryKeyPosition: 1
```

## Supported rule types

### Native ODCS (row level, implicit from properties)

| You write | Pactline checks | Rule key |
|---|---|---|
| `required: true` | value is not NULL | `<object>.<col>:required` |
| `unique: true` | no repeated value (batch ∪ silver) | `…:unique` |
| `primaryKey` + `primaryKeyPosition` | composite key unique; same key with different payload is a conflict | `…:pk_conflict` |
| `enum: [{value: …}]` | value is one of the list | `…:enum` |
| `logicalTypeOptions.minimum/maximum` (and `exclusive…`) | numeric, date or timestamp range | `…:range` |
| `logicalTypeOptions.pattern` | full regex match (strings) | `…:pattern` |
| `logicalTypeOptions.minLength/maxLength` | string length | `…:length` |
| `relationships: [{to: other.col}]` | value exists in `silver.other` | `…:fk` |

### Native ODCS (dataset level, in `quality`)

| You write | Pactline checks |
|---|---|
| `type: library`, `metric: rowCount` | batch row count against the operator (volume SLA) |
| `metric: nullValues` (+ `arguments.properties`, `unit: percent`) | null rate |
| `metric: duplicateValues` (+ `arguments.properties`) | duplicate keys |
| `metric: invalidValues`, `missingValues` | invalid or missing counts |
| `type: sql` + `query` | a single read-only `SELECT` returning one number; `${object}` is the batch |
| `slaProperties: latency` | freshness: newest `element` value is not older than `value unit` |

Operators: `mustBe`, `mustNotBe`, `mustBeGreaterThan`, `mustBeGreaterOrEqualTo`, `mustBeLessThan`, `mustBeLessOrEqualTo`, `mustBeBetween`, `mustNotBeBetween`.

### Pactline extension (`type: custom`, `engine: pactline`)

`implementation` is validated by [`pactline-rule-v1.schema.json`](../schemas/pactline/pactline-rule-v1.schema.json). Semantics and SQL are in the [compilation spec](specs/rule-compilation.md#42-pactline-extension-rules-type-custom-engine-pactline).

| `ruleType` | Use it for | Required fields |
|---|---|---|
| `monotonic` | counters that must increase per asset | `partitionBy`, `orderBy`, `column`, `lookbackRows` |
| `maxGap` | missing steps in a counter | + `maxGap` |
| `stuckValue` | a varying sensor repeating the same value | `columns`, `minRunLength`, `lookbackRows` |
| `rateOfChange` | spikes | `column` + `maxAbsDelta` (vs previous value) and/or `relativeFactor` (vs rolling median, + `window`) |
| `conditionalRange` | ranges that depend on operating regime | `column`, `cases[].when`, min/max per case |
| `lateArrival` | rows behind the event-time watermark | `eventTimeColumn`, `allowedLateness` (ISO-8601, e.g. `PT6H`) |

### Pactline conventions

- **Every `quality` rule needs an `id`** (ODCS StableId: no dots, slashes or spaces). It is the key stored in `_failed_rules`.
- **`severity`** must be `error` (quarantine), `warning` (pass, counted) or `info` (record only).
- **Varying vs constant channels:** add `customProperties: [{property: varyingByDesign, value: true|false}]` to sensor columns. Lint rejects a `stuckValue` rule on a channel not declared varying.
- **Contract-level `customProperties`:** `pactlineContractKey` (object key), `dataProduct`, `schemaFailureMode` (`blockBatch` default, or `quarantineAll`), `calibrationStatus` (`provisional` while ranges are design-time guesses).

## Breaking-change rules

Comparing version *A* (old) with *B* (new). A change is **breaking** if data valid under *B* could break a consumer of *A*, or data valid under *A* would now be rejected by *B*. Breaking changes require a **major** version bump; the CI gate (Stage 7) also requires an explicit override label, `breaking-change-approved` (see [CI gate](#ci-gate-stage-7)).

| # | Change | Class | Why |
|---|---|---|---|
| BC-01 | Remove a column | **Breaking** | Consumers lose a field |
| BC-02 | Rename a column | **Breaking** | Seen as remove + add |
| BC-03 | Narrow a type (e.g. `number` → `integer`, `DOUBLE` → `INTEGER`) | **Breaking** | Previously valid data rejected |
| BC-04 | Optional → required | **Breaking** | NULLs now rejected |
| BC-05 | Remove an enum value | **Breaking** | Previously valid values rejected |
| BC-06 | Tighten a range or pattern | **Breaking** | Previously valid values rejected |
| BC-07 | Tighten an SLA (lower `latency`, narrower `rowCount`) | **Breaking** | Producer obligation increases |
| BC-08 | Add a rule with `severity: error` | **Breaking** | Previously valid rows may be quarantined |
| BC-09 | Change primary key columns | **Breaking** | Grain changes |
| BC-10 | Add an optional column | Non-breaking | Additive |
| BC-11 | Widen a type (`integer` → `number`) | Non-breaking* | *Breaking for consumers that assumed integers; flagged as a warning in the diff report |
| BC-12 | Required → optional | Non-breaking* | *Consumers may now see NULLs; flagged as a warning |
| BC-13 | Add an enum value | Non-breaking* | *Consumers with exhaustive handling may break; flagged as a warning |
| BC-14 | Loosen a range, pattern or SLA | Non-breaking | Additive |
| BC-15 | Add or change a `warning`/`info` rule | Non-breaking | Never moves rows |
| BC-16 | Description, tags, team, examples only | Non-breaking | Documentation |
| BC-17 | Add a **required** column (added in Stage 3, [D-005](qa/defect-log.md)) | **Breaking** | Producers that do not send it have every batch blocked |

The diff output lists each change with its class and BC number, and the overall verdict is the most severe change found. `pactline diff old new` prints it and exits 1 when any change is breaking; it also says when the version bump does not match (a breaking change needs a new major version). A change the engine cannot prove safe (for example an edited error-severity `sql` or `custom` rule, or a changed `pattern`) is classified as **breaking** with the reason stated. Fields outside the table are reported as `UNCLASSIFIED` (non-breaking, flagged) so nothing is silently ignored.

## CI gate (Stage 7)

Every pull request runs **Contract gate** (`pactline gate`, [ADR-0012](adr/0012-ci-breaking-change-gate.md)). It validates all contracts and diffs each changed one against the merge base with `main`, then posts the report as a PR comment.

| Change in the PR | Needs to pass |
|---|---|
| New contract | Valid |
| Formatting or comments only | Nothing |
| Non-breaking changes (BC-10…BC-16) | A newer version (patch or minor) |
| Breaking changes (BC-01…BC-09, BC-17) | A new **major** version **and** the `breaking-change-approved` label |
| Contract removed (or moved out of `contracts/`) | The `breaking-change-approved` label |
| Any contract invalid | Cannot pass; fix it |

Adding or removing the label reruns the check. Run the same gate on local edits before pushing with `make gate` (`LABEL=breaking-change-approved` to see the approved outcome).

## Registry (Stage 6)

`pactline contracts publish [PATHS]` (or `POST /api/v1/contracts`) registers contract versions in the metadata store with their YAML, checksum, data product (`dataProduct`, else the contract id; owner from `team.name`), compiled rules and the classified diff from the previous version. The rules (FR-02):

* the same id and version with the same checksum is a no-op; with other content it is **refused**: publish a new version (T-CON-008);
* a new version must be greater than every registered one, and a breaking change needs a major bump (the same rule as `pactline diff`);
* publishing an `active` version deprecates the earlier active ones; an active version cannot be edited or deleted in the database (trigger);
* relationships resolve against the files published together and every contract already registered.

`pactline.contracts.registry` holds the version rules (MAJOR.MINOR.PATCH, `parse_semver`) that the store, the diff and the API share; the Stage 3 file-backed registry was removed before v1.0.0, so the metadata store is the only registry.

## Shipped contracts

| Contract | Object | Columns | Explicit rules | Notes |
|---|---|---|---|---|
| [`engine_telemetry`](../contracts/engine_telemetry.odcs.yaml) | `engine_telemetry` | 30 | 8 | v2.1.0. Sequence rules, regime-conditional T2 range, lateness. Ranges **profiled** on the real data in Stage 3 ([results](qa/profiling-cmapss.md)). 2.1.0 (Stage 4): hourly volume rule recalibrated to the simulated feed, `[20, 250]` rows ([data sources §2](data-sources.md#2-telemetry-gateway-simulator-our-code-stage-4)); non-breaking |
| [`asset_registry`](../contracts/asset_registry.odcs.yaml) | `asset_registry` | 8 | 2 | Master data; FK target |
| [`work_orders`](../contracts/work_orders.odcs.yaml) | `work_orders` | 11 | 3 | v2.0.0. `sql` cross-column checks. 2.0.0 (Stage 4): one row per **change**, primary key `(work_order_id, updated_at)`; `work_order_id` is no longer unique. Breaking (BC-09), hence the major version |
| [`weather_hourly`](../contracts/weather_hourly.odcs.yaml) | `weather_hourly` | 5 | 2 | External API source |

### Consumer contracts on gold (Stage 5)

| Contract | Object | Columns | Explicit rules | Notes |
|---|---|---|---|---|
| [`fct_flight_cycle`](../contracts/gold/fct_flight_cycle.odcs.yaml) | `fct_flight_cycle` | 34 | 1 | v1.0.0. Key `(engine_serial, cycle)`; every sensor required; regime enum; non-negative arrival delay; the table must not be empty |
| [`ml_rul_features`](../contracts/gold/ml_rul_features.odcs.yaml) | `ml_rul_features` | 22 | 1 | v1.0.0. Rolling means required and bounded; slopes bounded and nullable (a one-cycle window has none, D-018); `window_cycles` 1–20; `rul_cycles` ≥ 0 |

A consumer contract states what a downstream user (here the RUL model) relies on. It lives in `contracts/gold/` and is checked after every gold build (`pactline pipeline run`, `pactline pipeline gold`, `pactline replay --gold`, the Dagster `gold_build` job as asset checks). The check never changes gold: a violation fails the run (exit 1), is recorded in `ops` and raises an incident candidate. Unlike a source batch, an exact duplicate row is a violation, because it breaks the grain. dbt tests (grain, keys, relationships, reconciliation with silver) still run as part of the build. `pactline validate` with no argument checks both folders.
