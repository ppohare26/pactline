# Pactline

**Contract-driven data reliability for a laptop budget.** Pactline turns data contracts from documents into enforced guarantees: [ODCS](https://bitol-io.github.io/open-data-contract-standard/) contracts checked in CI, at ingestion and in production, with row-level quarantine and replay, SLA monitoring, lineage-aware incidents and evaluated AI summaries. It runs entirely on a laptop for $0.

> **Status: `v0.5.0` (Stages 1–9 of 11 done).** Contracts are validated, versioned and diffed, and enforced on four sources flowing through landing → bronze → silver/quarantine → gold on Dagster. Quarantined rows are replayed after a contract fix, freshness and volume SLAs are checked on every batch, and gold tables are checked against consumer contracts. Every run, check, incident and lineage edge is recorded in PostgreSQL, and a REST API serves them. A CI gate blocks breaking contract changes unless they are versioned and approved. A Streamlit UI shows all of it, alerts go to Slack or Discord, and a Chaos Lab injects 13 data-quality faults on demand. Stage 9 adds anomaly detection, incident summaries from a local model that cite their facts, contract drafting from a data file and an experiment that measures what enforcement does for a downstream model. Stage 10 (in review) hardens it (performance, security) and adds a read-only hosted demo. See the [roadmap](docs/roadmap.md).

[![CI](https://github.com/ppohare26/pactline/actions/workflows/ci.yml/badge.svg)](https://github.com/ppohare26/pactline/actions/workflows/ci.yml)

## How it will work

1. A **producer** publishes data. A **data contract** (ODCS YAML) states what that data must look like: schema, rules, freshness and volume.
2. **Before merge**, CI diffs old and new contracts and blocks breaking changes unless the major version is bumped and the change is explicitly approved with a label.
3. **At runtime**, each batch lands untouched in **bronze**. The engine checks every row in one set-based SQL pass; good rows go to **silver**, bad rows to **quarantine** with every rule they failed.
4. **dbt** builds the **gold** star schema; SLA checks verify freshness and volume.
5. **On failure**, an incident opens with its downstream blast radius and a grounded AI summary.
6. **After a fix**, quarantined rows are **replayed**, and reconciliation proves nothing was lost or double-counted.

## Demo domain

A fictional engine-maintenance organisation monitors a turbofan fleet. Telemetry comes from **NASA C-MAPSS** run-to-failure simulations (Saxena & Goebel, 2008) replayed as hourly gateway batches, alongside a synthetic asset registry, synthetic work orders and Open-Meteo weather. All organisations, bases and serials are fictional. See [data sources](docs/data-sources.md).

## Repository map

| Path | Contents |
|---|---|
| [`contracts/`](contracts/) | ODCS v3.2.0 contracts for the four sources; [`contracts/gold/`](contracts/gold/) consumer contracts for two gold tables |
| [`docs/requirements.md`](docs/requirements.md) | Frozen v1 functional and non-functional requirements |
| [`docs/architecture.md`](docs/architecture.md) | Components, flows (Mermaid), API |
| [`docs/data-model.md`](docs/data-model.md) | Warehouse layers, gold star schema, metadata ER diagram |
| [`docs/specs/rule-compilation.md`](docs/specs/rule-compilation.md) | How contract rules compile to DuckDB SQL |
| [`docs/contracts.md`](docs/contracts.md) | Contract authoring guide and breaking-change rules |
| [`docs/adr/`](docs/adr/README.md) | Architecture decision records |
| [`docs/qa/`](docs/qa/) | Master test plan, traceability matrix, defect log, stage QA reports |
| [`schemas/`](schemas/README.md) | Vendored official ODCS schema + Pactline rule extension schema |
| [`src/pactline/`](src/pactline/) | Python package: `contracts` (load, lint, version, diff, gate), `engine` (compile, route, reconcile), `sources` (C-MAPSS, gateway simulator, fault injection, Open-Meteo, landing zone), `pipelines` (layers, Dagster assets and checks, dbt, replay, Chaos Lab), `monitoring` (SLAs, incident candidates), `store` (metadata store, incidents, alerts), `api`, `ui` (Streamlit pages), `cli` |
| [`app/`](app/) | Streamlit entry point (`make ui`) |
| [`transform/`](transform/) | dbt project: the gold star schema and its tests |
| [`tests/`](tests/) | Unit, property (Hypothesis), pipeline (reruns, backfill, crash, Dagster, chaos), real-data, design, integration and UI (Playwright) tests |
| [`benchmarks/`](benchmarks/) | NFR-03/04 engine benchmark |
| [`scripts/`](scripts/) | Design checks (contracts, traceability), dependency audit, `demo.sh` |

## Quickstart

Prerequisites: [uv](https://docs.astral.sh/uv/), Docker Desktop, `make`. uv installs Python 3.12 itself.

```bash
git clone https://github.com/ppohare26/pactline.git && cd pactline
make setup              # dependencies, git hooks, .env with random local passwords and an API key
make up                 # PostgreSQL 16 in Docker, `pactline db upgrade`, then `pactline doctor`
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
make bench                                       # 5M-row benchmark (about 90 s on an M2 8 GB)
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

### See it handle a bad batch: `make demo`

```bash
make data && make demo   # about 20 s, in an isolated workspace (data/demo)
```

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

### Anomalies, summaries, drafts and the RUL experiment (Stage 9)

```bash
brew install ollama && ollama serve            # optional, in its own terminal; then:
ollama pull qwen3:4b                           # 2.5 GB, the evaluated model
uv run pactline incidents summarize 1          # or press "Summarise with the local model" on an incident
uv run pactline draft sample.parquet --object pump_readings   # writes drafts/pump_readings.odcs.yaml
uv run pactline anomalies study --days 182     # false-positive rate on clean history
make experiment                                # RUL model: clean vs enforced vs unenforced (about 9 min)
```

**Anomalies** are on by default: after 14 hours of history, each telemetry batch's volume, null rates and sensor means are compared with the last week (median ± 3.5·MAD). An outlier opens a medium incident and never quarantines rows ([study](docs/qa/anomaly-study.md)). **Summaries:** every incident shows a template summary; the button asks the local model, and only claims whose numbers, names and states match the fields they cite are kept, each shown with those fields ([evaluation](docs/qa/ai-evaluation.md)). Without Ollama everything still works with the template. **Drafts** have `status: draft` and are never published as they are. Design: [ADR-0014](docs/adr/0014-ai-anomalies-summaries-drafting.md).

### The hosted demo (Stage 10)

A read-only copy runs on Streamlit Community Cloud (free, GitHub login only). It is the same UI over a snapshot of one demo run on real C-MAPSS data: the scripted incident that was fixed and replayed, plus two days with faults still open. One process serves it: the UI calls the API in-process, so there is no server and no key. Write routes are not mounted (404), chaos and the model are off, and summaries are the template built from each incident's facts. The snapshot (~3 MB) is a release asset whose SHA-256 is pinned in [`app/demo_snapshot.json`](app/demo_snapshot.json); the app refuses any other file.

```bash
make demo-snapshot     # build dist/pactline-demo-snapshot-<time>.tar.gz the way the workflow does (needs `make data`)
make demo-app          # run the hosted demo locally on http://127.0.0.1:8502
```

Nothing rebuilds it on a schedule: the **Demo snapshot** workflow runs only when started by hand from the Actions tab, and a new snapshot goes live only after its pin is merged. Design: [ADR-0015](docs/adr/0015-hosted-demo-snapshot.md).

**Deploying it (once, by the repository owner):** sign in at [share.streamlit.io](https://share.streamlit.io) with GitHub, choose **Create app → Deploy a public app from GitHub**, and enter repository `ppohare26/pactline`, branch `main`, main file `app/demo_app.py`; under **Advanced settings** pick Python 3.12 and add no secrets. Community Cloud installs `app/requirements.txt` and redeploys on every push to `main`. An app with no visitors for 12 hours sleeps; the next visitor wakes it with one click, and it downloads and verifies the same pinned snapshot again.

**Refreshing the snapshot:** Actions → **Demo snapshot** → **Run workflow**; copy the JSON from the run summary into `app/demo_snapshot.json` and merge that one-line change.

## Stack ($0)

Python 3.12 · DuckDB · dbt Core · Dagster · PostgreSQL · FastAPI · Streamlit · Ollama · GitHub Actions. Rationale in the [ADRs](docs/adr/README.md).

## License

[MIT](LICENSE). The vendored ODCS JSON Schema is Apache-2.0 ([notice](schemas/README.md)). C-MAPSS data is not redistributed here.
