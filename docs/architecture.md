# Architecture

**Status:** as built at v1.0.0. The design was written in Stage 1 and updated as each stage landed; "As built in Stage N" notes record what each stage delivered and where it differed from the plan. The Stage column below is the stage that built each part.

## 1. Context

```mermaid
flowchart TB
    subgraph GH[GitHub - free, public repo]
        PR[Pull request] --> CI[GitHub Actions<br/>lint · types · tests · contract diff gate · scans]
        SNAP[Demo snapshot Action<br/>manual only] --> REL[Release asset<br/>SQLite + small DuckDB<br/>SHA-256 pinned in git]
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
    REL --> DEMO[Streamlit Community Cloud<br/>one process: UI + API in-process<br/>read-only demo mode]
```

## 2. Components

| Package / folder | Responsibility | Stage | Key choice |
|---|---|---|---|
| `pactline.contracts` | Parse, validate, version and diff ODCS contracts | 3 | Pydantic models checked against the official ODCS JSON Schema; extension schema for `engine: pactline` rules |
| `pactline.engine` | Compile rules to DuckDB SQL; route rows; reconcile | 3 | One set-based pass building `_failed_rules` ([ADR-0009](adr/0009-single-pass-set-based-evaluation.md)) |
| `pactline.sources` | Gateway simulator, synthetic registry and work orders, weather client | 4 | Seeded and reproducible; `fsspec` file access |
| `pactline.pipelines` | Dagster assets, jobs, retries, asset checks; two schedules that are **stopped by default** (nothing runs unless someone turns one on while `make dagster` runs) | 4–5 | Hourly partitions; atomic partition swap |
| `pactline.monitoring` | SLAs, anomalies, incidents, lineage | 5–6, 9 | Incident fingerprint `(asset, rule)` |
| `pactline.store` | Metadata repositories and migrations | 6 | SQLAlchemy 2 + Alembic; Postgres locally, SQLite in demo |
| `pactline.api` | FastAPI routes | 6 | Thin routes over services |
| `pactline.ai` | Incident summaries, contract drafting, RUL experiment | 9 | Metadata-only prompts; JSON-schema output; template fallback |
| `pactline.cli` | `validate`, `check`, `diff`, `gate`, `quarantine`, `replay`, `pipeline`, `db`, `contracts`, `incidents`, `lineage`, `serve`, `draft`, `anomalies`, `ai`, `experiment`, `demo` | 3–10 | Typer; exit codes 0/1/2 |
| `pactline.ui`, `app/` | Streamlit UI (`app/streamlit_app.py`) | 8 | Talks only to the API; key stays server-side ([ADR-0013](adr/0013-ui-alerts-chaos-lab.md)) |
| `pactline.demo`, `app/demo_app.py` | Hosted demo: snapshot build, audit, pinned download; UI with the API in-process | 10 | One process, read-only, template summaries ([ADR-0015](adr/0015-hosted-demo-snapshot.md)) |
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

**As built in Stage 4.** Code: `src/pactline/pipelines/`. Each source has three Dagster assets: `landing/<source>` (files in the landing zone, fsspec), `bronze/<source>`, and one engine step that materializes `silver/<source>` and `quarantine/<source>` together. Gold is one asset per dbt model (`gold/<model>`), built by `dagster-dbt`. Partitions: hourly for telemetry, daily for the registry, work orders and weather; telemetry depends on the registry partition of the same day (foreign key to the latest snapshot). Jobs: `daily_sources`, `hourly_telemetry`, `gold_build`, with schedules built from the partitioned jobs (Dagster starts them stopped). Every warehouse step is in pool `warehouse` (limit 1 in `make dagster`), so only one process writes the DuckDB file at a time; steps run in-process and retry twice, backing off exponentially from 5 s. A backfill runs as **one** run per range. The same code runs without Dagster: `pactline pipeline run` (CLI) and `Pipeline.run_days` (tests). Run results also go to JSON logs with `run_id` and `partition` (NFR-06) and to Dagster's materialization metadata; the Postgres steps above (`pipeline_run`, incidents, lineage edges) are built in Stage 6.

**As built in Stage 5.** After the engine step, `Pipeline.enforce` (shared by the CLI and Dagster) evaluates the contract's SLAs (freshness from `slaProperties` latency, judged at the end of the partition's window; volume from the `rowCount` rules), writes the run and every check to the metadata store in one transaction and opens or updates **incidents** (fingerprint per asset and rule; Stage 6, see below). A partition that never arrived is recorded as `no_delivery` and fails its volume rule; a batch whose column type changed is kept out of bronze and recorded as `blocked`. In Dagster the engine step reports five **asset checks** on `silver/<source>`: `contract_schema` and `reconciliation` (severity ERROR), `contract_rules`, `freshness` and `volume` (WARN: the pipeline handled the problem, the step still succeeds). Each result covers every partition of the run. After `gold_build`, the multi-asset check `gold_contracts` checks `gold/fct_flight_cycle` and `gold/ml_rul_features` against their consumer contracts. Faults for every DQ scenario can be injected with `--fault` ([data sources §2a](data-sources.md#2a-fault-injection-stage-5)).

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

**As built in Stage 5.** `pactline quarantine` lists open batches with the rules their rows fail; `pactline replay TABLE` replays every open batch (or `--batch`), against the contracts folder or `--contract FILE`, and `--gold` rebuilds and checks gold. Replay runs are recorded in the metadata store (kind `replay`). `make demo` walks the whole flow.

**As built in Stage 6.** Every engine run (load, replay, gold check, `pactline check`) is recorded by `store.runs.record_run`: the run, every check (schema, rules, dataset rules, SLAs, reconciliation), its metrics, the quarantined batch and its incidents, in one transaction on PostgreSQL (SQLite for tests and the demo). A repeat failure updates the open incident; a replay that leaves no open quarantined row failing the rule resolves it (`auto_resolved`); anything else is resolved by a person (`pactline incidents ack|resolve` or `PATCH /incidents/{id}`). Lineage is the Dagster asset graph (pipeline assets and dbt models), stored in `lineage_edge` after every gold check and by `pactline lineage refresh`; an incident's blast radius is everything downstream of its asset. Contracts are registered with `pactline contracts publish` or `POST /contracts`. Details: [spec §8](specs/rule-compilation.md#8-replay-fr-09-stage-5).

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

**As built in Stage 7** ([ADR-0012](adr/0012-ci-breaking-change-gate.md)). `pactline gate --base origin/main` does all of the above; the workflow `.github/workflows/contract-gate.yml` runs it on every pull request (also when a label is added or removed), posts the Markdown report as one PR comment updated in place, and fails the check when the gate blocks. It also writes the report to the job summary.
* **Changed contracts** are the `*.odcs.yaml` files in `contracts/` and `contracts/gold/` that differ from the merge base with the base branch. Renames are followed; uncommitted and untracked files count, so `make gate` checks edits before they are pushed.
* **Old versions** of all contracts are extracted from the merge base into a temporary folder, so relationships resolve against the contracts of the same date.
* **Outcomes per contract:** new → pass; formatting only → pass; non-breaking → pass with a newer version; breaking → pass (*approved*) with a new major version and the `breaking-change-approved` label; removed → breaking, approved by the label alone. Any invalid contract blocks.
* **Exit codes:** 0 pass, 1 blocked, 2 the gate could not run.
* The gate blocks merges once **Contract gate** is a required status check on `main`.

## 4. Warehouse layers

| Schema | Written by | Mutability |
|---|---|---|
| `bronze` | Ingestion assets | Insert per partition; a reload replaces the partition atomically (rows are never updated in place); new source columns added, never removed. `_pl_delivery`: the columns each batch delivered |
| `silver` | Engine | Insert-only per run; partition replaced atomically on rerun |
| `quarantine` | Engine | Insert; `_replay_status` updated by replay |
| `gold` | dbt | Rebuilt per model; checked (never changed) against consumer contracts |

Details and grain in [data-model.md](data-model.md).

## 5. REST API

Versioned under `/api/v1` ([ADR-0011](adr/0011-rest-api.md)). Error envelope `{"error": {"code", "message", "details"}}`; cursor pagination; 422 with field paths on validation errors; write routes need `X-API-Key` and are not mounted in demo mode: they answer 404 and are absent from OpenAPI (as built in Stage 10, T-API-005).

| Method | Path | Purpose | Auth |
|---|---|---|---|
| GET | `/health`, `/ready` | Liveness, dependency readiness | none |
| GET | `/data-products` | Products with reliability score | read |
| GET | `/contracts`, `/contracts/{id}[?version=]`, `/contracts/{id}/versions` | Browse contracts | read |
| POST | `/contracts/validate` | Validate a YAML body | read |
| POST | `/contracts/diff` | Classify changes between two versions | read |
| POST | `/contracts` | Register a new version | write |
| GET | `/runs`, `/runs/{id}`, `/runs/{id}/checks` | Run history and results | read |
| GET | `/quarantine`, `/quarantine/{id}/rows?limit=` | Quarantined batches (capped) | read |
| POST | `/quarantine/{id}/replay`, `/quarantine/{id}/discard` | Replay or discard | write |
| GET | `/incidents`, `/incidents/{id}`, `/incidents/{id}/timeline` | Incidents (detail includes the blast radius) | read |
| PATCH | `/incidents/{id}` | Acknowledge, resolve, root cause | write |
| GET | `/lineage?asset=` | Upstream/downstream graph | read |
| GET | `/alerts?status=` | Alerts sent, logged, failed or suppressed | read |
| GET | `/chaos/scenarios`, `/chaos/jobs`, `/chaos/jobs/{id}` | Chaos Lab scenarios and job progress | read |
| POST | `/chaos/{scenario}` | Inject a fault as a background job (202; 409 if one is running; 403 when chaos is turned off; not mounted in demo mode) | write |

**As built in Stage 6.** Every route above except `/chaos` (Stage 8). `pactline serve` / `make api` binds to `127.0.0.1:8000`; OpenAPI at `/api/v1/openapi.json`, interactive docs at `/docs`. Read routes need no key; write routes compare `X-API-Key` with `PACTLINE_API_KEY` in constant time (401 missing, 403 wrong or not configured). Lists return `{"items", "next_cursor"}` (`limit` 1–200, default 50); quarantined rows are capped at 100. A locked warehouse is `503 warehouse_busy`, an unreachable store `503 store_unavailable`; an unexpected error is a 500 envelope without internals. The reliability score of a data product is the share of its last 50 load and gold-check runs that succeeded with no failed error-severity check. In the Compose full profile, `migrate` runs `pactline db upgrade`, `api` serves the API and `app` runs `pactline doctor --api-url` against it.

**As built in Stage 8.** The `/chaos` routes, `/alerts`, a `version` query on `/contracts/{id}` and the alerts of an incident in `GET /incidents/{id}` ([ADR-0013](adr/0013-ui-alerts-chaos-lab.md)). `make ui` serves the Streamlit UI on `127.0.0.1:8501` against `PACTLINE_API_URL`. In the Compose full profile, `ui` runs Streamlit and `app` runs `python -m pactline.smoke`: `pactline doctor --api-url`, then the UI's health and first page.

### 5.1 Alerts and Chaos Lab (Stage 8)

```mermaid
sequenceDiagram
    participant UI as Streamlit (Chaos Lab)
    participant API as FastAPI
    participant Job as Chaos job (thread)
    participant P as Pipeline (engine, SLAs)
    participant S as Metadata store
    participant W as Webhook (optional)
    UI->>API: POST /chaos/dq06-unit-switch {start} (X-API-Key)
    API-->>UI: 202 job (queued)
    API->>Job: start (one at a time)
    Job->>P: reload the days of the fault window
    P->>S: record runs, checks, incidents (commit)
    S-->>P: incident events opened/recurred
    P->>W: alert (after commit; rate-limited; https only)
    P->>S: alert row (logged/sent/failed/suppressed)
    UI->>API: GET /chaos/jobs/{id} every 2 s
    API-->>UI: done: quarantined rows, blocked, incidents
```

### 5.2 Anomalies and summaries (Stage 9)

**Anomalies.** After staging, the engine profiles the batch in the same DuckDB connection (`engine/profile.py`). When the run is recorded, `store/anomalies.py` reads the last `PACTLINE_ANOMALY_WINDOW` (168) judged batches of each metric from `metric_observation` and flags a value outside median ± k·max(1.4826·MAD, floor) once there are `PACTLINE_ANOMALY_MIN_HISTORY` (14) of them. A flag is a `warning` check of kind `anomaly` and a medium incident; it never quarantines ([ADR-0014](adr/0014-ai-anomalies-summaries-drafting.md)).

**Summaries.** Every incident shows a summary.

```mermaid
sequenceDiagram
    participant UI as Streamlit (Incidents)
    participant API as FastAPI
    participant S as Metadata store
    participant O as Ollama (native, 127.0.0.1)
    UI->>API: GET /incidents/{id}
    API->>S: incident + stored ai_summary
    API-->>UI: model summary (stale?) or template from facts
    UI->>API: POST /incidents/{id}/summary (X-API-Key)
    API->>S: facts: incident, timeline counts, 3 checks, blast radius (session closed)
    API->>O: /api/chat, facts + JSON schema (no data rows)
    O-->>API: claims with cites
    API->>API: grounding check per claim; none left -> template
    API->>S: store a grounded model summary
    API-->>UI: summary with "Grounded in" fields
```

The facts are read and the session closed before the model is called, so a 20–40 s generation holds no database connection. The model is loaded per request (`keep_alive 0s`) and unloaded after, so it takes no memory between summaries. `pactline incidents summarize ID` does the same from the CLI.

## 6. Runtime layout on the 8 GB M2

See [ADR-0007](adr/0007-hybrid-native-dev-8gb.md). Postgres is the only container in development; everything else runs natively; the full Compose profile runs in CI. Ollama (Stage 9) runs natively on Metal; it is optional, and every page and command works without it.

### 6.1 Hosted demo (as built in Stage 10)

Streamlit Community Cloud runs `app/demo_app.py` as one process with about 2.7 GB. At start it downloads the `demo-snapshot` release asset (~3 MB), refuses it unless its SHA-256 matches `app/demo_snapshot.json`, unpacks it and builds the FastAPI app over it in demo mode. The UI's HTTP client is bound to that app in-process, so there is no server, port or key. Measured: 227 MB with five concurrent sessions ([performance report](qa/performance-report.md#4-hosted-demo-memory-community-cloud-limit-27-gb)). The snapshot is rebuilt only by the manual **Demo snapshot** workflow, and goes live only when its new pin is merged ([ADR-0015](adr/0015-hosted-demo-snapshot.md)).

## 7. Decisions

All key decisions are recorded in [docs/adr](adr/README.md).
