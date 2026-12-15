# Architecture

**Status:** Stage 1 design. Components marked with a stage are built in that stage; nothing below exists as code yet.

## 1. Context

```mermaid
flowchart TB
    subgraph GH[GitHub - free, public repo]
        PR[Pull request] --> CI[GitHub Actions<br/>lint · types · tests · contract diff gate · scans]
        SNAP[Scheduled snapshot Action] --> REL[Release asset<br/>SQLite + small DuckDB]
    end
    subgraph LAPTOP[Laptop - native uv env + Postgres in Docker]
        SRC[Sources<br/>C-MAPSS via gateway simulator<br/>asset registry · work orders<br/>Open-Meteo] --> DAG[Dagster<br/>assets · partitions · retries]
        DAG --> WH[(DuckDB warehouse<br/>bronze · silver · quarantine · gold)]
        ENG[Pactline engine] <--> WH
        DAG --> ENG
        DBT[dbt-duckdb] <--> WH
        DAG --> DBT
        ENG --> META[(PostgreSQL metadata<br/>contracts · runs · checks<br/>incidents · lineage · alerts)]
        DAG --> META
        LLM[Ollama native<br/>small open model] --> META
        META --> API[FastAPI]
        API --> UI[Streamlit UI]
        API --> ALERT[Webhook alerts<br/>optional]
    end
    REL --> DEMO[Streamlit Community Cloud<br/>read-only demo mode]
```

## 2. Components

| Package / folder | Responsibility | Stage | Key choice |
|---|---|---|---|
| `pactline.contracts` | Parse, validate, version and diff ODCS contracts | 3 | Pydantic models checked against the official ODCS JSON Schema; extension schema for `engine: pactline` rules |
| `pactline.engine` | Compile rules to DuckDB SQL; route rows; reconcile | 3 | One set-based pass building `_failed_rules` ([ADR-0009](adr/0009-single-pass-set-based-evaluation.md)) |
| `pactline.sources` | Gateway simulator, synthetic registry and work orders, weather client | 4 | Seeded and reproducible; `fsspec` file access |
| `pactline.pipelines` | Dagster assets, schedules, sensors, retries, asset checks | 4–5 | Hourly partitions; atomic partition swap |
| `pactline.monitoring` | SLAs, anomalies, incidents, lineage | 5–6, 9 | Incident fingerprint `(asset, rule)` |
| `pactline.store` | Metadata repositories and migrations | 6 | SQLAlchemy 2 + Alembic; Postgres locally, SQLite in demo |
| `pactline.api` | FastAPI routes | 6 | Thin routes over services |
| `pactline.ai` | Incident summaries, contract drafting, RUL experiment | 9 | Metadata-only prompts; JSON-schema output; template fallback |
| `pactline.cli` | `validate`, `check`, `diff`, `replay`, `draft` | 3, 5, 9 | Typer; exit codes 0/1/2 |
| `app/` | Streamlit UI | 8 | Talks to the API; reads the snapshot in demo mode |
| `transform/` | dbt project | 4 | `dbt-duckdb` |
| `contracts/` | ODCS contracts | 1 | Validated in CI |

## 3. Key flows

### 3.1 One pipeline run (bronze → silver/quarantine → gold)

```mermaid
sequenceDiagram
    autonumber
    participant D as Dagster
    participant G as Gateway simulator
    participant B as bronze
    participant E as Pactline engine
    participant S as silver / quarantine
    participant M as Postgres metadata
    participant T as dbt (gold)
    D->>G: request batch for partition 2026-01-01T10
    G-->>D: batch file (fsspec)
    D->>B: append rows + audit columns (_batch_id, _source_file, _ingested_at, _row_hash)
    D->>E: check(contract vN, batch)
    E->>B: Phase 1 schema check
    alt schema failure
        E->>M: run failed, critical incident (DQ-05)
    else schema ok
        E->>E: Phase 2 dedup, Phase 3 single-pass rules
        E->>S: one transaction: insert valid → silver, failed → quarantine
        E->>E: Phase 4 dataset checks (rowCount, nullValues, sql)
        E->>M: pipeline_run (counts + reconciliation), check_results
        E->>M: open/update incidents for failed error rules
        D->>T: dbt build affected models + tests
        T->>M: lineage edges, test results
    end
```

**As built in Stage 4.** Code: `src/pactline/pipelines/`. Each source has three Dagster assets: `landing/<source>` (files in the landing zone, fsspec), `bronze/<source>`, and one engine step that materializes `silver/<source>` and `quarantine/<source>` together. Gold is one asset per dbt model (`gold/<model>`), built by `dagster-dbt`. Partitions: hourly for telemetry, daily for the registry, work orders and weather; telemetry depends on the registry partition of the same day (foreign key to the latest snapshot). Jobs: `daily_sources`, `hourly_telemetry`, `gold_build`, with schedules built from the partitioned jobs (Dagster starts them stopped). Every warehouse step is in pool `warehouse` (limit 1 in `make dagster`), so only one process writes the DuckDB file at a time; steps run in-process and retry twice, backing off exponentially from 5 s. A backfill runs as **one** run per range. The same code runs without Dagster: `pactline pipeline run` (CLI) and `Pipeline.run_days` (tests). The Postgres steps above (`pipeline_run`, incidents, lineage edges) arrive in Stage 6; until then run results go to JSON logs with `run_id` and `partition` (NFR-06), to Dagster's materialization metadata and, from Stage 5, to the warehouse's `ops` schema.

**As built in Stage 5.** After the engine step, `Pipeline.enforce` (shared by the CLI and Dagster) evaluates the contract's SLAs (freshness from `slaProperties` latency, judged at the end of the partition's window; volume from the `rowCount` rules), writes the run and every check to `ops.run_log` / `ops.check_result` in one transaction, and logs **incident candidates** (`event=incident_candidate`, fingerprint per asset and rule) for Stage 6 to turn into incidents ([data model](data-model.md#run-records-the-ops-schema-stage-5-until-stage-6)). A partition that never arrived is recorded as `no_delivery` and fails its volume rule; a batch whose column type changed is kept out of bronze and recorded as `blocked`. In Dagster the engine step reports five **asset checks** on `silver/<source>`: `contract_schema` and `reconciliation` (severity ERROR), `contract_rules`, `freshness` and `volume` (WARN: the pipeline handled the problem, the step still succeeds). Each result covers every partition of the run. After `gold_build`, the multi-asset check `gold_contracts` checks `gold/fct_flight_cycle` and `gold/ml_rul_features` against their consumer contracts. Faults for every DQ scenario can be injected with `--fault` ([data sources §2a](data-sources.md#2a-fault-injection-stage-5)).

### 3.2 Quarantine → fix → replay

```mermaid
sequenceDiagram
    autonumber
    actor U as Engineer
    participant UI as UI / CLI
    participant M as Metadata
    participant E as Engine
    participant Q as quarantine
    participant S as silver
    U->>UI: inspect quarantine batch (rows grouped by failed rule)
    U->>U: fix contract (e.g. widen a provisional range) → PR → merge
    U->>UI: pactline replay <table> [--batch B] (idempotent: only open rows are candidates)
    UI->>E: replay
    E->>Q: read rows with _replay_status = open
    E->>E: re-evaluate the batch (silver rows + open rows) against the current contract, original scope
    E->>S: insert rows that now pass (once)
    E->>Q: mark replayed / update _failed_rules for rows still failing
    E->>M: replay run + reconciliation; resolve incident if nothing remains
```

**As built in Stage 5.** `pactline quarantine` lists open batches with the rules their rows fail; `pactline replay TABLE` replays every open batch (or `--batch`), against the contracts folder or `--contract FILE`, and `--gold` rebuilds and checks gold. Replay runs are recorded in `ops.run_log` (kind `replay`); incidents are resolved in Stage 6. `make demo` walks the whole flow. Details: [spec §8](specs/rule-compilation.md#8-replay-fr-09-stage-5).

### 3.3 CI breaking-change gate (Stage 7)

```mermaid
flowchart LR
    A[PR changes contracts/*.yaml] --> B[validate all contracts]
    B -- invalid --> X[fail]
    B --> C[diff each changed contract vs main]
    C --> D{any breaking change?}
    D -- no --> OK[pass + PR comment with diff report]
    D -- yes --> E{major version bumped<br/>AND override label?}
    E -- yes --> OK
    E -- no --> X
```

## 4. Warehouse layers

| Schema | Written by | Mutability |
|---|---|---|
| `bronze` | Ingestion assets | Insert per partition; a reload replaces the partition atomically (rows are never updated in place); new source columns added, never removed. `_pl_delivery`: the columns each batch delivered |
| `silver` | Engine | Insert-only per run; partition replaced atomically on rerun |
| `quarantine` | Engine | Insert; `_replay_status` updated by replay |
| `gold` | dbt | Rebuilt per model; checked (never changed) against consumer contracts |
| `ops` | Pipelines, replay, gold checks (Stage 5) | Append-only run and check records; moves to PostgreSQL in Stage 6 |

Details and grain in [data-model.md](data-model.md).

## 5. REST API

Versioned under `/api/v1`. Error envelope `{"error": {"code", "message", "details"}}`; cursor pagination; 422 with field paths on validation errors; write routes need `X-API-Key` and are not mounted in demo mode.

| Method | Path | Purpose | Auth |
|---|---|---|---|
| GET | `/health`, `/ready` | Liveness, dependency readiness | none |
| GET | `/data-products` | Products with reliability score | read |
| GET | `/contracts`, `/contracts/{id}`, `/contracts/{id}/versions` | Browse contracts | read |
| POST | `/contracts/validate` | Validate a YAML body | read |
| POST | `/contracts/diff` | Classify changes between two versions | read |
| POST | `/contracts` | Register a new version | write |
| GET | `/runs`, `/runs/{id}`, `/runs/{id}/checks` | Run history and results | read |
| GET | `/quarantine`, `/quarantine/{id}/rows?limit=` | Quarantined batches (capped) | read |
| POST | `/quarantine/{id}/replay`, `/quarantine/{id}/discard` | Replay or discard | write |
| GET | `/incidents`, `/incidents/{id}`, `/incidents/{id}/timeline` | Incidents | read |
| PATCH | `/incidents/{id}` | Acknowledge, resolve, root cause | write |
| GET | `/lineage?asset=` | Upstream/downstream graph | read |
| POST | `/chaos/{scenario}` | Inject a fault (local mode only) | write |

## 6. Runtime layout on the 8 GB M2

See [ADR-0007](adr/0007-hybrid-native-dev-8gb.md). Postgres is the only container in development; everything else runs natively; the full Compose profile runs in CI.

## 7. Decisions

All key decisions are recorded in [docs/adr](adr/README.md).
