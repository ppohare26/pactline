# Data model

**Status:** as built at v1.0.0: the warehouse (DuckDB, Stages 3–5) holds data only; run, check, incident, alert and registry records live in the metadata store (PostgreSQL or SQLite, Stage 6 onwards, Alembic migrations `0001`–`0003`).

## 1. Warehouse (DuckDB)

### Bronze, silver, quarantine

**Time zone.** Every warehouse timestamp is UTC, stored as DuckDB `TIMESTAMP` (no zone): the simulator, the work orders and the audit columns use UTC, and weather is requested from Open-Meteo in GMT. The metadata store (§2) keeps zone-aware timestamps (`TIMESTAMPTZ` on PostgreSQL; UTC restored on read from SQLite).

| Schema | Tables | Extra columns |
|---|---|---|
| `bronze` | `engine_telemetry`, `asset_registry`, `work_orders`, `weather_hourly` | `_batch_id`, `_source_file`, `_ingested_at`, `_row_hash` |
| `silver` | same | `_batch_id`, `_run_id`, `_row_hash`, `_warned_rules VARCHAR[]` |
| `quarantine` | same | `_batch_id`, `_run_id`, `_row_hash`, `_failed_rules VARCHAR[]`, `_warned_rules VARCHAR[]`, `_quarantined_at`, `_replay_status` (`open`/`replayed`/`discarded`), `_replay_run_id` |

Silver and quarantine keep contract columns with the contract's physical types; extra (drifted) source columns stay in bronze only.

**Partitions (Stage 4).** `_batch_id` is the partition: `GW-YYYYMMDDTHH` (telemetry, hourly), `REG-YYYYMMDD`, `WOX-YYYYMMDD`, `WX-YYYYMMDD` (daily). Loading a partition deletes its earlier rows and inserts the new ones in one transaction, in bronze and in silver/quarantine ([spec §9a](specs/rule-compilation.md#9a-partition-scope-stage-4)). Bronze grows additively: a new source column is added (nullable); a changed type stops the load. Telemetry `_source_file` names the landed file, so a duplicate delivery (`….r1.parquet`) stays traceable.

**Delivery record (Stage 5).** `bronze._pl_delivery` (`table_name`, `_batch_id`, `columns VARCHAR[]`, `blocked` JSON, `_ingested_at`) holds one row per batch: the columns its latest delivery actually had, and, when a column's type changed, why it was kept out of bronze. Because bronze is the union of every delivery's columns, silver reads only the delivered ones, so a dropped column is *missing* (DQ-05 blocks) rather than NULL (D-019).

**Replay (Stage 5).** A replayed quarantine row becomes `_replay_status = 'replayed'` with `_replay_run_id`; its silver copy keeps the original `_batch_id` and carries the replay's `_run_id` ([spec §8](specs/rule-compilation.md#8-replay-fr-09-stage-5)). Rows that still fail stay `open` with their current `_failed_rules`. A discarded batch's rows become `discarded` (Stage 6, `POST /quarantine/{id}/discard`).

### Run records

Stage 5 kept run and check records in a DuckDB `ops` schema; Stage 6 replaced it with the metadata store (§2, [ADR-0003](adr/0003-separate-metadata-store.md)). The warehouse now holds data only. The rows behind a quarantined batch stay in `quarantine.<object>`; the store keeps one `quarantine_batch` row per batch. Discarding a batch marks its rows `_replay_status = 'discarded'` (kept for audit, never replayed).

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
        text status "open|replayed|discarded|cleared"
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
        text event_type "opened|recurred"
        text channel "log|slack|discord"
        text status "logged|sent|failed|suppressed"
        timestamptz created_at
        timestamptz sent_at
        text error
    }
```

### As built in Stage 6

The tables above, with these additions:

* `pipeline_run`: `kind` (`load`, `replay`, `gold_check`, `check`), `object_name`, `duration_s`, `contract_odcs_id`, `contract_version` (kept even when the contract is not registered; `contract_id` is set when it is). `orchestrator_run_id` is the engine run id (Dagster's run id under Dagster). `asset_key` is `silver/<object>` or `gold/<table>`, `partition_key` the batch id. `status`: `succeeded`, `blocked`, `no_delivery`, `nothing_to_replay`, `failed`.
* `check_result`: `check_kind` (`schema`, `rule`, `dataset`, `sla`, `reconciliation`; `anomaly` from Stage 9), `check_key` (the rule key), `severity`, `detail`; `rule_id` is set when the contract is registered. `passed` NULL = not evaluated.
* `quarantine_batch`: `batch_id`, unique per `(table_ref, batch_id)`; `status` adds `cleared` (a later load of the partition quarantined nothing). `row_count` is the rows still open.
* `incident`: `asset_key`, `rule_key`, `last_seen_at`, `occurrences`. `incident_event.event_type`: `opened`, `recurred`, `passed_again`, `acknowledged`, `resolved`, `auto_resolved`, `note`; `actor` says who.
* `metric_observation`: per run, `rows_*`, `quarantine_rate`, `duration_s` and every numeric dataset and SLA observation (for Stage 9 baselines).
* `alert` exists; sending arrives in Stage 8 (below).

Incident rules (FR-17, Stage 6 decision B): a failure's fingerprint is `sha256(asset|rule)[:16]`; severity is `critical` for a blocked batch or a reconciliation mismatch and `high` for quarantined error rows, failed error dataset rules, gold duplicate rows and SLA breaches. A repeat updates the open incident; a later passing run adds `passed_again`; a replay that leaves no open quarantined row failing the rule resolves it (`auto_resolved`); otherwise a person acknowledges and resolves it (`open -> acknowledged -> resolved`, or `open -> resolved`).

### As built in Stage 8

Migration `0002_alert_sending` changes `alert` only ([ADR-0013](adr/0013-ui-alerts-chaos-lab.md)):

* `event_type` (`opened` or `recurred`, the incident event that caused the alert) and `created_at` (NOT NULL, indexed).
* `status` is `logged` (no webhook configured), `sent`, `failed` (after one retry; `error` is `HTTP nnn` or the exception class, never the URL) or `suppressed` (over the rate limit). `channel` is `log`, `slack` or `discord`; both are CHECK constraints.
* Index on `incident_id` for the per-incident cooldown and the incident detail.
* The webhook URL is never stored. Rate limits count only `logged` and `sent` alerts.

Downgrade restores the Stage 6 table; `logged` alerts become `sent` on channel `log`, and an upgrade maps them back (D-031).

### As built in Stage 9

Migration `0003_anomaly_checks` changes one CHECK constraint ([ADR-0014](adr/0014-ai-anomalies-summaries-drafting.md)):

* `check_result.check_kind` adds `anomaly`. An anomaly check has `check_key` `anomaly:<metric>` (`rows_distinct`, `null_rate:<column>`, `mean:<column>`), severity `warning`, the value in `observed`, `{lower, upper, median, history, k}` in `threshold` and the explanation (`value outside [lower, upper]`) in `detail`. Rows are written only for a metric that is anomalous now or has an open anomaly incident, so a later pass adds `passed_again`.
* `metric_observation` gains `rows_distinct` and the batch profile (`null_rate:<column>` for every column, `mean:<column>` for numeric `varyingByDesign` columns): the history the baselines read.
* Anomaly incidents are `medium`, rule `anomaly:<metric>`, and never quarantine.
* `incident.ai_summary` holds the stored model summary (`claims` with their `cites`, `model`, `generated_at`), with `ai_model` and `ai_generated_at`. It is written only for a grounded model summary; the API marks it `stale` when the incident changed after it was written, and shows a template built from the current facts when there is none.

Downgrade maps `anomaly` checks to `dataset` (the constraint before 0003 has no `anomaly`); an upgrade maps rows whose key starts with `anomaly:` back.

### Constraints and indexes

| Table | Constraint / index | Purpose |
|---|---|---|
| `contract` | `UNIQUE (odcs_id, version)` | FR-02 |
| `contract` | trigger `contract_immutable` (PL/pgSQL on PostgreSQL, `RAISE(ABORT)` on SQLite): no change to `odcs_id`, `version`, `yaml` or `checksum`, and no `DELETE`, while `status = 'active'` | Active versions immutable (FR-02); the status itself may change |
| `pipeline_run` | `CHECK (status <> 'succeeded' OR rows_in = rows_valid + rows_quarantined + rows_deduplicated)` | FR-10 enforced by the database, not only by code |
| `pipeline_run` | `CHECK (status <> 'succeeded' OR rows_warned <= rows_valid)` | A warned row is still valid. A run whose counts do not add up is stored as `failed` with a critical incident (T-ENG-035) |
| every status-like column | `CHECK (column IN (...))` | Only the values the code knows |
| `incident` | `CHECK (status <> 'resolved' OR resolved_at IS NOT NULL)` | A resolved incident says when |
| `incident` | partial unique index `ON (fingerprint) WHERE status <> 'resolved'` | One open incident per `(asset, rule)` (FR-17) |
| `metric_observation` | `INDEX (asset_key, metric, observed_at)` | Anomaly baselines |
| `contract_rule` | `UNIQUE (contract_id, rule_key)` | Stable rule keys |

SQLite (unit tests, `make demo`) has partial indexes but no `JSONB` and no time zones: JSON is stored as text through a SQLAlchemy type variant, and timestamps are stored in UTC and read back as UTC. One Alembic migration (`src/pactline/store/migrations`) builds both; a test checks that it matches the models exactly. SQLite does not enforce `VARCHAR` lengths, so a test checks that every allowed value fits its column (PostgreSQL caught one in Stage 6 QA).

### Database roles (NFR-07)

| Role | Rights |
|---|---|
| `pactline_migrator` | DDL; used only by `pactline db upgrade` (Alembic). In Compose this is the database owner `PACTLINE_PG_USER` |
| `pactline_app` | `SELECT/INSERT/UPDATE` on application tables; `DELETE` only on `lineage_edge` (rebuilt on refresh); no DDL, no `TRUNCATE`, read-only on `alembic_version`. The CLI, pipelines and API connect as this role once `PACTLINE_PG_APP_PASSWORD` is set |
| `pactline_readonly` | `SELECT` only; for the UI (Stage 8) |

The migration creates both roles without a login and grants their rights (plus `ALTER DEFAULT PRIVILEGES` for later tables); `pactline db upgrade` then gives them `LOGIN` with the passwords from `.env` (`make env` generates them). T-SEC-008 checks every refusal on PostgreSQL.
