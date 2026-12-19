# Data model

**Status:** warehouse built (Stages 3–5); metadata store designed, built in Stage 6 (Alembic migrations). Until then, run records live in the warehouse's `ops` schema (§1, Stage 5).

## 1. Warehouse (DuckDB)

### Bronze, silver, quarantine

| Schema | Tables | Extra columns |
|---|---|---|
| `bronze` | `engine_telemetry`, `asset_registry`, `work_orders`, `weather_hourly` | `_batch_id`, `_source_file`, `_ingested_at`, `_row_hash` |
| `silver` | same | `_batch_id`, `_run_id`, `_row_hash`, `_warned_rules VARCHAR[]` |
| `quarantine` | same | `_batch_id`, `_run_id`, `_row_hash`, `_failed_rules VARCHAR[]`, `_warned_rules VARCHAR[]`, `_quarantined_at`, `_replay_status` (`open`/`replayed`/`discarded`), `_replay_run_id` |

Silver and quarantine keep contract columns with the contract's physical types; extra (drifted) source columns stay in bronze only.

**Partitions (Stage 4).** `_batch_id` is the partition: `GW-YYYYMMDDTHH` (telemetry, hourly), `REG-YYYYMMDD`, `WOX-YYYYMMDD`, `WX-YYYYMMDD` (daily). Loading a partition deletes its earlier rows and inserts the new ones in one transaction, in bronze and in silver/quarantine ([spec §9a](specs/rule-compilation.md#9a-partition-scope-stage-4)). Bronze grows additively: a new source column is added (nullable); a changed type stops the load. Telemetry `_source_file` names the landed file, so a duplicate delivery (`….r1.parquet`) stays traceable.

**Delivery record (Stage 5).** `bronze._pl_delivery` (`table_name`, `_batch_id`, `columns VARCHAR[]`, `blocked` JSON, `_ingested_at`) holds one row per batch: the columns its latest delivery actually had, and, when a column's type changed, why it was kept out of bronze. Because bronze is the union of every delivery's columns, silver reads only the delivered ones, so a dropped column is *missing* (DQ-05 blocks) rather than NULL (D-019).

**Replay (Stage 5).** A replayed quarantine row becomes `_replay_status = 'replayed'` with `_replay_run_id`; its silver copy keeps the original `_batch_id` and carries the replay's `_run_id` ([spec §8](specs/rule-compilation.md#8-replay-fr-09-stage-5)). Rows that still fail stay `open` with their current `_failed_rules`. `discarded` is reserved for Stage 6.

### Run records: the `ops` schema (Stage 5, until Stage 6)

Decision A of the Stage 5 plan: run, check and SLA results are written to DuckDB until the metadata store exists. Stage 6 moves them to `pipeline_run`, `check_result` and `sla_status` in PostgreSQL (§2).

| Table | Grain | Columns |
|---|---|---|
| `ops.run_log` | One row per engine run and batch | `run_id`, `kind` (`load`, `replay`, `gold_check`), `object`, `batch_id`, `contract_id`, `contract_version`, `status` (`succeeded`, `blocked`, `no_delivery`), `rows_in`, `rows_valid`, `rows_quarantined`, `rows_deduplicated`, `rows_warned`, `reconciled`, `duration_s`, `recorded_at` |
| `ops.check_result` | One row per check of a run | `run_id`, `object`, `batch_id`, `check_kind` (`schema`, `rule`, `dataset`, `sla`), `check_id`, `severity`, `passed` (NULL = not evaluated), `failed_rows`, `observed`, `threshold` (JSON), `detail`, `recorded_at` |

A run and its checks are written in one transaction. **Incident candidates** (decision B) are not stored: each is a JSON log event `incident_candidate` with `fingerprint = sha256(asset|rule)[:16]`, `severity` (`critical` for a blocked batch or a reconciliation mismatch, `high` for quarantined error rows, failed error dataset rules and SLA breaches), `asset`, `rule`, `batch_id`, `run_id` and `detail`. Stage 6 opens and deduplicates incidents on the same fingerprint.

### Gold (dbt star schema)

| Table | Type | Grain | Key | Main sources |
|---|---|---|---|---|
| `dim_asset` | Dimension, SCD type 2 | One row per engine per version of (base, status, model) | `asset_sk`; natural key `engine_serial` + `valid_from` | `silver.asset_registry` |
| `dim_base` | Dimension | One row per maintenance base | `base_code` | Seed |
| `dim_date` | Dimension | One row per day | `date_key` | Generated |
| `fct_flight_cycle` | Fact | One row per engine per flight cycle | `(engine_serial, cycle)` | `silver.engine_telemetry` + `dim_asset` |
| `fct_work_order` | Fact (accumulating snapshot) | One row per work order: latest state plus milestones (`started_at`, `ended_at`, `change_count`) | `work_order_id` | `silver.work_orders` (one row per change since contract v2.0.0) |
| `agg_asset_health_daily` | Aggregate | One row per engine per day | `(engine_serial, date_key)` | `fct_flight_cycle`, `weather_hourly`, quarantine counts (data-quality coverage) |
| `ml_rul_features` | Feature table | One row per engine per cycle | `(engine_serial, cycle)` | `fct_flight_cycle` (rolling means/slopes of varying sensors) |

```mermaid
erDiagram
    dim_asset ||--o{ fct_flight_cycle : "asset_sk"
    dim_asset ||--o{ fct_work_order : "asset_sk"
    dim_base  ||--o{ dim_asset : "base_code"
    dim_date  ||--o{ fct_flight_cycle : "date_key"
    dim_date  ||--o{ fct_work_order : "opened_date_key"
    dim_asset ||--o{ agg_asset_health_daily : "engine_serial"
    dim_date  ||--o{ agg_asset_health_daily : "date_key"
    fct_flight_cycle ||--|| ml_rul_features : "engine_serial, cycle"
```

**`dim_asset` (SCD type 2).** Tracked attributes: base, status, model. A new version starts on the first daily snapshot where any of them changed. `valid_to` is the day before the next version, or `9999-12-31` for the current one. The first version is valid from the install date, so telemetry and work orders from before the first snapshot still find their engine. Facts join on `engine_serial` and event date between `valid_from` and `valid_to`.

**Determinism.** Gold aggregates use exact `DECIMAL` arithmetic (`exact_avg` macro, DECIMAL regime statistics), so a rebuild gives byte-identical tables whatever the physical row order (T-PIPE-002 on gold). Floating-point sums depended on row order; this was found in Stage 4 QA (D-012).

**Consumer contracts (Stage 5).** `fct_flight_cycle` and `ml_rul_features` have ODCS contracts in `contracts/gold/`. After every gold build they are checked by the same engine on a read-only snapshot of the table (copied to Parquet, checked in memory): gold is never changed or quarantined; violations are reported, recorded in `ops` (kind `gold_check`) and raised as incident candidates. An exact duplicate row also fails, because it breaks the table's grain.

**`ml_rul_features` slopes** need at least 2 cycles in the 20-cycle window; with one cycle the slope is NULL, not NaN (D-018).

**Data-quality coverage** in `agg_asset_health_daily` = valid cycles / (valid + quarantined cycles) for that engine and day. It makes the cost of bad data visible to the consumer, not just to the platform.

## 2. Metadata store (PostgreSQL)

```mermaid
erDiagram
    data_product ||--o{ contract : has
    contract ||--o{ contract_rule : defines
    contract ||--o{ contract_change : "to_version"
    contract ||--o{ pipeline_run : "enforced by"
    pipeline_run ||--o{ check_result : produces
    contract_rule ||--o{ check_result : "evaluated as"
    pipeline_run ||--o{ quarantine_batch : creates
    pipeline_run ||--o{ metric_observation : records
    incident ||--o{ incident_event : timeline
    pipeline_run ||--o{ incident_event : triggers
    check_result ||--o{ incident_event : evidences
    incident ||--o{ alert : notifies

    data_product {
        bigint id PK
        text name UK
        text domain
        text owner
        text description
        timestamptz created_at
    }
    contract {
        bigint id PK
        bigint data_product_id FK
        text odcs_id
        text version "semver"
        text status "draft|active|deprecated"
        text yaml
        char64 checksum "sha256"
        timestamptz created_at
        text created_by
    }
    contract_rule {
        bigint id PK
        bigint contract_id FK
        text rule_key "e.g. tel_cycle_monotonic"
        text object_name
        text column_name "nullable"
        text rule_type
        text severity "error|warning|info"
        text dimension
        jsonb params
    }
    contract_change {
        bigint id PK
        bigint contract_id FK
        text from_version
        text to_version
        text classification "breaking|non_breaking"
        jsonb diff
        text source_ref "git sha / PR"
        timestamptz created_at
    }
    pipeline_run {
        bigint id PK
        text orchestrator_run_id
        text asset_key
        text partition_key
        text status
        timestamptz started_at
        timestamptz ended_at
        bigint rows_in
        bigint rows_valid
        bigint rows_quarantined
        bigint rows_deduplicated
        bigint rows_warned
        text code_version
        bigint contract_id FK
    }
    check_result {
        bigint id PK
        bigint run_id FK
        bigint rule_id FK
        bool passed
        bigint failed_rows
        jsonb observed
        jsonb threshold
        timestamptz evaluated_at
    }
    quarantine_batch {
        bigint id PK
        bigint run_id FK
        text table_ref
        bigint row_count
        text status "open|replayed|discarded"
        bigint replay_run_id FK
        timestamptz updated_at
    }
    metric_observation {
        bigint id PK
        text asset_key
        text metric
        double value
        bigint run_id FK
        timestamptz observed_at
    }
    incident {
        bigint id PK
        text fingerprint "unique while open"
        text title
        text severity "critical|high|medium|low"
        text status "open|acknowledged|resolved"
        timestamptz opened_at
        timestamptz acknowledged_at
        timestamptz resolved_at
        text root_cause
        jsonb ai_summary
        text ai_model
        timestamptz ai_generated_at
    }
    incident_event {
        bigint id PK
        bigint incident_id FK
        text event_type
        bigint run_id FK
        bigint check_result_id FK
        timestamptz at
        jsonb detail
    }
    lineage_edge {
        text upstream_asset PK
        text downstream_asset PK
        text via "dagster|dbt"
        timestamptz updated_at
    }
    alert {
        bigint id PK
        bigint incident_id FK
        text channel
        text status "sent|failed|suppressed"
        timestamptz sent_at
        text error
    }
```

### Constraints and indexes

| Table | Constraint / index | Purpose |
|---|---|---|
| `contract` | `UNIQUE (odcs_id, version)` | FR-02 |
| `contract` | trigger or service rule: no `UPDATE` of `yaml`/`checksum` when `status = 'active'` | Active versions immutable |
| `pipeline_run` | `CHECK (status <> 'succeeded' OR rows_in = rows_valid + rows_quarantined + rows_deduplicated)` | FR-10 enforced by the database, not only by code |
| `pipeline_run` | `CHECK (rows_warned <= rows_valid)` | A warned row is still valid |
| `incident` | partial unique index `ON (fingerprint) WHERE status <> 'resolved'` | One open incident per `(asset, rule)` (FR-17) |
| `metric_observation` | `INDEX (asset_key, metric, observed_at)` | Anomaly baselines |
| `contract_rule` | `UNIQUE (contract_id, rule_key)` | Stable rule keys |

SQLite (demo mode) has partial indexes but no `JSONB`; JSON is stored as `TEXT` there through a SQLAlchemy type variant.

### Database roles (NFR-07)

| Role | Rights |
|---|---|
| `pactline_migrator` | DDL; used only by Alembic |
| `pactline_app` | `SELECT/INSERT/UPDATE` on application tables; no DDL; no `DELETE` on `contract`, `pipeline_run`, `check_result` |
| `pactline_readonly` | `SELECT` only; used by the UI |
