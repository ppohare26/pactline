# Pactline

**Contract-driven data reliability for a laptop budget.** Pactline turns data contracts from documents into enforced guarantees: [ODCS](https://bitol-io.github.io/open-data-contract-standard/) contracts checked in CI, at ingestion and in production, with row-level quarantine and replay, SLA monitoring, lineage-aware incidents and evaluated AI summaries. It runs entirely on a laptop for $0.

[![CI](https://github.com/ppohare26/pactline/actions/workflows/ci.yml/badge.svg)](https://github.com/ppohare26/pactline/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) [![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**▶ [Live read-only demo](https://pactline-mtqdd45que9rvpn3tacjn3.streamlit.app/)**: the real UI over a snapshot of one run on NASA turbofan data, with faults injected. If it has been idle it sleeps; one click wakes it.

![A fault through Pactline: incident, grounded summary, quarantined rows, blast radius](docs/images/demo.gif)

## The problem

A data producer renames a column, switches a sensor to Celsius or ships a new category, and nobody downstream finds out until a dashboard or a model is quietly wrong. Data contracts say what data must look like, but usually as documents nobody enforces. Pactline enforces them at three points:

1. **Before merge:** CI diffs the old and new contract and blocks a breaking change unless the major version is bumped and the change is approved with a label.
2. **At ingestion:** every batch lands untouched in **bronze**; one set-based SQL pass checks every row against every rule; good rows go to **silver**, bad rows to **quarantine** with every rule they broke. The pipeline keeps running.
3. **In production:** freshness, volume and statistical anomaly checks run on every batch; a failure opens an **incident** with its downstream blast radius and a summary that cites its facts. After a fix, quarantined rows are **replayed**, and reconciliation proves nothing was lost or counted twice.

## What it does

| Area | What you get |
|---|---|
| **Contracts** | ODCS v3.2.0 YAML, validated against the official schema plus a Pactline rule extension (ranges by operating regime, sequences, stuck sensors, spikes, late arrival); semantic version diff with 17 breaking-change classes |
| **CI gate** | A required GitHub check comments the diff on every pull request and blocks unapproved breaking changes |
| **Engine** | Rules compile to DuckDB SQL; one pass per batch; row hash dedup; quarantine with failed rules; reconciliation `rows_in = valid + quarantined + deduplicated` |
| **Pipelines** | Four sources (NASA C-MAPSS telemetry through a gateway simulator, synthetic asset registry and work orders, Open-Meteo weather) through landing → bronze → silver/quarantine → gold, orchestrated by Dagster; dbt builds a gold star schema checked by consumer contracts |
| **Operations** | Replay and discard, freshness and volume SLAs, anomaly detection (median ± 3.5·MAD), incidents with fingerprints and lineage, rate-limited Slack/Discord alerts, a Chaos Lab with 13 injectable faults |
| **Interfaces** | CLI with exit codes for scripts; REST API (FastAPI, OpenAPI); Streamlit UI with seven pages |
| **AI, local and optional** | Incident summaries from a local model (Ollama, `qwen3:4b`) where every claim must cite a fact field or is dropped; contract drafting from a data file; an experiment measuring what enforcement does for a downstream RUL model |

## Results (measured, each linked to its evidence)

| Claim | Number | Evidence |
|---|---|---|
| Breaking contract changes blocked by the CI gate | **30 / 30** seeded variants | [Stage 7 QA, T-GATE-001](docs/qa/stage-7-qa-report.md) |
| Agreement with Data Contract CLI on shared rule types | **56 / 56** verdicts | [Stage 3 QA, T-PAR-001](docs/qa/stage-3-qa-report.md) |
| Injectable data-quality faults detected as specified | **13 / 13** | [Stage 8 QA, T-CHAOS-001](docs/qa/stage-8-qa-report.md) |
| Engine throughput: 5M telemetry rows, 78 rules, DuckDB capped at 1.5 GB, M2 8 GB | **95 s** median of 4 runs (target < 120 s); peak 1.9 GiB | [Performance report](docs/qa/performance-report.md) |
| Anomaly false positives on clean history | **0.48%** of hours | [Anomaly study](docs/qa/anomaly-study.md) |
| Model summary claims that pass the grounding check | **96.0%** (target 90%; 89.6% at v1.0, raised after v1.0 with a worked example per check kind); ungrounded claims are never shown | [AI evaluation](docs/qa/ai-evaluation.md) |
| Effect of skipping enforcement on a downstream RUL model | RMSE **+0.21 cycles** (about 1%): small, and reported as measured | [RUL experiment](docs/qa/rul-experiment.md) |
| Fresh clone to the first demo incident | **2 min 4 s** (target < 15 min) | [Performance report §5](docs/qa/performance-report.md#5-nfr-10-clone-to-first-demo-incident--15-minutes-t-nfr-003) |
| Hosted demo memory, 5 concurrent sessions | **227 MB** (limit ~2.7 GB) | [Performance report §4](docs/qa/performance-report.md#4-hosted-demo-memory-community-cloud-limit-27-gb) |
| Tests | **858** passing (833 unit, property and design + 16 integration + 9 browser), **95%** coverage (lines and branches) | [Pre-release QA](docs/qa/cleanup-before-v1-qa-report.md) |
| Cost | **$0**: no paid service, trial or card | [Cost audit](docs/qa/stage-10-qa-report.md#5-nfr-01-cost-audit-t-nfr-008) |

## Architecture

```mermaid
flowchart LR
    PR[Pull request] --> GATE[CI contract gate]
    SRC[Sources<br/>C-MAPSS gateway · registry<br/>work orders · weather] --> BRZ[(bronze)]
    BRZ --> ENG[Pactline engine<br/>one SQL pass]
    ENG -->|valid| SLV[(silver)]
    ENG -->|failed rules| QUA[(quarantine)]
    QUA -->|replay after a fix| ENG
    SLV --> DBT[dbt] --> GOLD[(gold star schema)]
    ENG --> META[(metadata store<br/>runs · checks · incidents · lineage)]
    META --> API[FastAPI] --> UI[Streamlit UI]
    META --> LLM[local model<br/>grounded summaries]
```

DuckDB holds the warehouse; PostgreSQL (SQLite in the demo) holds the metadata; Dagster orchestrates. Details: [architecture](docs/architecture.md), [decisions](docs/adr/README.md), [data model](docs/data-model.md).

## Screenshots

| | |
|---|---|
| ![Overview: runs, open incidents, quarantined rows](docs/images/overview.png) **Overview** | ![Incidents: severity, status and a summary per incident](docs/images/incidents.png) **Incidents** |
| ![Quarantine: rows with the rules they failed](docs/images/quarantine.png) **Quarantine** | ![Contracts: versions and diff](docs/images/contracts.png) **Contracts** |
| ![Runs and checks](docs/images/runs.png) **Runs & checks** | ![Lineage graph](docs/images/lineage.png) **Lineage** |
| ![Chaos Lab: injectable faults](docs/images/chaos.png) **Chaos Lab** (off in the hosted demo) | |

## Demo domain

A fictional engine-maintenance organisation monitors a turbofan fleet. Telemetry comes from **NASA C-MAPSS** run-to-failure simulations (Saxena & Goebel, 2008) replayed as hourly gateway batches, alongside a synthetic asset registry, synthetic work orders and Open-Meteo weather. All organisations, bases and serials are fictional. See [data sources](docs/data-sources.md).

## Quickstart

Prerequisites: [uv](https://docs.astral.sh/uv/) and `make` (macOS, Linux, or Windows with WSL2). uv installs Python 3.12 itself.

**See an incident in about two minutes** (no Docker, no database server: the demo uses its own SQLite store):

```bash
git clone https://github.com/ppohare26/pactline.git && cd pactline
make setup              # dependencies, git hooks, .env with random local passwords and an API key
make data               # NASA C-MAPSS files, SHA-256 verified (about 1 minute; NASA's server is sometimes slow)
make demo               # a bad batch is quarantined, the contract is fixed, rows are replayed, the incident resolves
```

**Full development setup** (adds PostgreSQL 16 in Docker Desktop for the metadata store):

```bash
make up                 # PostgreSQL in Docker, `pactline db upgrade`, then `pactline doctor`
make check              # lint, strict types, unit + design tests
make test-integration   # tests against the running database
```

`make help` lists every command. Details in [CONTRIBUTING.md](CONTRIBUTING.md).

### Try the engine

```bash
uv run pactline validate                         # all contracts: ODCS schema, extension schema, lint
uv run pactline diff old.odcs.yaml new.odcs.yaml # breaking-change report (exit 1 if breaking)
make gate                                        # the CI gate on your contract edits vs origin/main
uv run pactline check contract.odcs.yaml batch.parquet --warehouse /tmp/demo.duckdb
make data && make test-data                      # real NASA C-MAPSS files (checksum-verified, not committed)
make bench                                       # 5M-row benchmark (about 95 s on an M2 8 GB)
```

`pactline check` exits 0 when every row passed, 1 when rows were quarantined, the batch was blocked or an error-severity dataset check failed, and 2 on errors.

### Run the pipelines

Needs the C-MAPSS files (`make data`). The weather source calls the free Open-Meteo API (no key).

```bash
make pipeline DAYS=3          # 3 simulated days, landing -> gold, then dbt build (about 10 s)
uv run pactline pipeline run --start 2026-01-10 --days 2 --no-gold --json
uv run pactline pipeline fingerprint   # content hash per table: compare a rerun or a backfill
make dagster                  # Dagster UI on http://127.0.0.1:3000: assets, partitions, backfills
make dbt-docs                 # gold-layer docs and lineage on http://127.0.0.1:8081
```

`pactline pipeline run` exits 0 when every batch loaded cleanly and gold passed; 1 when a batch was blocked, rows were quarantined, an SLA was breached, or a dbt model, dbt test or gold contract failed; and 2 for a day outside the simulated calendar or an unknown fault. Logs are JSON lines on stderr, each with `run_id` and `partition`. Re-running any day, or backfilling a range in one go, gives the same tables as the original hour-by-hour runs.

### What `make demo` shows

The demo registers the contracts, loads two clean days, then a day where the maintenance system starts sending a new work-order type. Those rows are quarantined (nothing bad reaches silver or gold) and an incident opens. The contract owner publishes the new type as a non-breaking minor version, `pactline replay` moves the rows to silver exactly once, the incident resolves itself, gold is rebuilt and checked, and a second replay has nothing to do. Every step's exit code is asserted. The demo uses its own SQLite metadata store, so it needs no database.

### Quarantine, replay and faults

```bash
uv run pactline quarantine                     # open quarantined batches and the rules they fail
uv run pactline replay work_orders --gold      # replay against the current contract, rebuild + check gold
uv run pactline replay work_orders --batch WOX-20260103 --contract fixed.odcs.yaml
uv run pactline pipeline faults                # the DQ scenarios you can inject
uv run pactline pipeline run --days 2 --fault dq09-outage@2026-01-02T12   # freshness + volume SLAs fire
uv run pactline pipeline gold                  # dbt build + gold consumer contracts
```

`pactline replay` exits 0 when every replayed row now passes (or nothing was open) and 1 when rows are still quarantined or gold failed. Runs and checks are recorded in the metadata store, where failures open incidents (one per asset and rule). In the Dagster UI the same results appear as asset checks (`contract_schema`, `contract_rules`, `reconciliation`, `freshness`, `volume`, and `contract` on the gold tables).

### Metadata store, incidents and the API

```bash
uv run pactline db upgrade                     # migrate PostgreSQL (make up does this)
uv run pactline contracts publish              # register every contract version (refuses a changed version)
uv run pactline incidents list                 # open incidents; then: incidents ack ID / resolve ID --root-cause ...
uv run pactline lineage show silver/engine_telemetry   # upstream and downstream assets
make api                                       # REST API on http://127.0.0.1:8000, docs at /docs
```

Pull requests that change a contract get a **Contract gate** comment with the diff. A breaking change is blocked unless it has a new major version and the `breaking-change-approved` label ([rules](docs/contracts.md#ci-gate-stage-7)).

Read routes need no key; write routes (`POST /contracts`, replay, discard, `PATCH /incidents/{id}`) need the `X-API-Key` from `.env`. Routes and rules: [architecture §5](docs/architecture.md#5-rest-api); tables: [data model §2](docs/data-model.md#2-metadata-store-postgresql).

### The UI, alerts and the Chaos Lab

```bash
make api                                       # terminal 1: the API (the UI reads everything through it)
make ui                                        # terminal 2: Streamlit on http://127.0.0.1:8501
make test-ui                                   # Playwright journeys in headless Chromium
```

Pages: **Overview** (data products, reliability, open incidents), **Contracts** (versions, compare two versions or a draft), **Runs** (checks per run), **Quarantine** (rows and failed rules; replay or discard), **Incidents** (timeline, blast radius, alerts; acknowledge and resolve), **Lineage** and **Chaos Lab**. Write buttons work only when the UI server has `PACTLINE_API_KEY`; the key never reaches the browser.

**Chaos Lab:** pick a scenario (DQ-04…11, DQ-16…19 or the CMMS demo) and a start hour, press **Inject**, and watch the job reload the affected days and report quarantined rows, blocked batches and the incidents it opened, each linked. It is off in demo mode and when `PACTLINE_CHAOS_ENABLED=false`.

**Alerts:** set `PACTLINE_ALERT_WEBHOOK_URL` to a Slack or Discord incoming webhook (https only) and every opened or recurring incident posts one line with a link to the incident page. Without a URL, alerts are only logged. At most one per incident per 30 minutes and 20 per hour (`PACTLINE_ALERT_COOLDOWN_MINUTES`, `PACTLINE_ALERT_MAX_PER_HOUR`); the rest are recorded as suppressed. Design: [ADR-0013](docs/adr/0013-ui-alerts-chaos-lab.md).

### Anomalies, summaries, drafts and the RUL experiment

```bash
brew install ollama && ollama serve            # optional, in its own terminal; then:
ollama pull qwen3:4b                           # 2.5 GB, the evaluated model
uv run pactline incidents summarize 1          # or press "Summarise with the local model" on an incident
uv run pactline draft sample.parquet --object pump_readings   # writes drafts/pump_readings.odcs.yaml
uv run pactline anomalies study --days 182     # false-positive rate on clean history
make experiment                                # RUL model: clean vs enforced vs unenforced (about 9 min)
```

**Anomalies** are on by default: after 14 hours of history, each telemetry batch's volume, null rates and sensor means are compared with the last week (median ± 3.5·MAD). An outlier opens a medium incident and never quarantines rows ([study](docs/qa/anomaly-study.md)). **Summaries:** every incident shows a template summary; the button asks the local model, and only claims whose numbers, names and states match the fields they cite are kept, each shown with those fields ([evaluation](docs/qa/ai-evaluation.md)). Without Ollama everything still works with the template. **Drafts** have `status: draft` and are never published as they are. Design: [ADR-0014](docs/adr/0014-ai-anomalies-summaries-drafting.md).

### The hosted demo

A read-only copy runs on Streamlit Community Cloud (free, GitHub login only). It is the same UI over a snapshot of one demo run on real C-MAPSS data: the scripted incident that was fixed and replayed, plus two days with faults still open. One process serves it: the UI calls the API in-process, so there is no server and no key. Write routes are not mounted (404), chaos and the model are off, and summaries are the template built from each incident's facts. The snapshot (~3 MB) is a release asset whose SHA-256 is pinned in [`app/demo_snapshot.json`](app/demo_snapshot.json); the app refuses any other file.

```bash
make demo-snapshot     # build dist/pactline-demo-snapshot-<time>.tar.gz the way the workflow does (needs `make data`)
make demo-app          # run the hosted demo locally on http://127.0.0.1:8502
```

Nothing rebuilds it on a schedule: the **Demo snapshot** workflow runs only when started by hand from the Actions tab, and a new snapshot goes live only after its pin is merged. Design: [ADR-0015](docs/adr/0015-hosted-demo-snapshot.md).

**Deploying it (once, by the repository owner):** sign in at [share.streamlit.io](https://share.streamlit.io) with GitHub, choose **Create app → Deploy a public app from GitHub**, and enter repository `ppohare26/pactline`, branch `main`, main file `app/demo_app.py`; under **Advanced settings** pick Python 3.12 and add no secrets. Community Cloud installs `app/requirements.txt` and pulls every push to `main`, but modules the running app has already imported stay as they were: after merging a code change, open **Manage app → ⋮ → Reboot app** (a cold start, which also re-downloads and verifies the snapshot). An app with no visitors for 12 hours sleeps; the next visitor wakes it with one click, and it downloads and verifies the same pinned snapshot again.

**Refreshing the snapshot:** Actions → **Demo snapshot** → **Run workflow**; copy the JSON from the run summary into `app/demo_snapshot.json` and merge that one-line change.

## Repository and documentation map

| Path | Contents |
|---|---|
| [`contracts/`](contracts/) | ODCS v3.2.0 contracts for the four sources; [`contracts/gold/`](contracts/gold/) consumer contracts for two gold tables |
| [`docs/requirements.md`](docs/requirements.md) | Frozen v1 functional and non-functional requirements |
| [`docs/architecture.md`](docs/architecture.md) | Components, flows (Mermaid), API |
| [`docs/data-model.md`](docs/data-model.md) | Warehouse layers, gold star schema, metadata ER diagram |
| [`docs/specs/rule-compilation.md`](docs/specs/rule-compilation.md) | How contract rules compile to DuckDB SQL |
| [`docs/contracts.md`](docs/contracts.md) | Contract authoring guide and breaking-change rules |
| [`docs/adr/`](docs/adr/README.md) | Architecture decision records |
| [`docs/runbook.md`](docs/runbook.md) | Operating it: triage an incident, replay or discard, backfill, roll back a contract, refresh the demo |
| [`docs/qa/`](docs/qa/) | Master test plan, traceability matrix, defect log, stage QA reports, [performance](docs/qa/performance-report.md) and [security](docs/qa/security-report.md) reports |
| [`docs/interview-guide.md`](docs/interview-guide.md) | Concepts, likely questions with answers, trade-offs |
| [`docs/career/`](docs/career/) | Résumé bullets and a LinkedIn post, every number from the results above |
| [`schemas/`](schemas/README.md) | Vendored official ODCS schema + Pactline rule extension schema |
| [`src/pactline/`](src/pactline/) | Python package: `contracts` (load, lint, version, diff, gate), `engine` (compile, route, reconcile), `sources` (C-MAPSS, gateway simulator, fault injection, Open-Meteo, landing zone), `pipelines` (layers, Dagster assets and checks, dbt, replay, Chaos Lab), `monitoring` (SLAs, anomalies, incident candidates), `store` (metadata store, incidents, alerts), `api`, `ui` (Streamlit pages), `ai` (summaries, drafting, RUL experiment), `demo` (hosted-demo snapshot), `cli` |
| [`app/`](app/) | Streamlit entry points: `streamlit_app.py` (`make ui`) and `demo_app.py` (the hosted demo, with its `requirements.txt` and snapshot pin) |
| [`transform/`](transform/) | dbt project: the gold star schema and its tests |
| [`tests/`](tests/) | Unit, property (Hypothesis), pipeline (reruns, backfill, crash, Dagster, chaos), real-data, design, integration and UI (Playwright) tests |
| [`benchmarks/`](benchmarks/) | NFR-03/04 engine benchmark |
| [`scripts/`](scripts/) | Design checks (contracts, traceability), dependency audit, `demo.sh`, `demo_snapshot.sh`, AI evaluation-set builder |
| [`evaluation/`](evaluation/) | Labelled incidents and saved model outputs for the summary evaluation |

## Stack ($0)

Python 3.12 · DuckDB · dbt Core · Dagster · PostgreSQL · FastAPI · Streamlit · Ollama · GitHub Actions. Rationale in the [ADRs](docs/adr/README.md).

## License

[MIT](LICENSE). The vendored ODCS JSON Schema is Apache-2.0 ([notice](schemas/README.md)). C-MAPSS data is not redistributed here.
