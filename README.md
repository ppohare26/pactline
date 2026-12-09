# Pactline

**Contract-driven data reliability for a laptop budget.** Pactline turns data contracts from documents into enforced guarantees: [ODCS](https://bitol-io.github.io/open-data-contract-standard/) contracts checked in CI, at ingestion and in production, with row-level quarantine and replay, SLA monitoring, lineage-aware incidents and evaluated AI summaries. It runs entirely on a laptop for $0.

> **Status: Stage 3 of 11 (contract engine).** Contracts are validated, versioned and diffed, and the engine enforces them on batches: schema checks, row rules including sequence rules, quarantine, dedup and reconciliation. Pipelines arrive in Stage 4. See the [roadmap](docs/roadmap.md).

[![CI](https://github.com/ppohare26/pactline/actions/workflows/ci.yml/badge.svg)](https://github.com/ppohare26/pactline/actions/workflows/ci.yml)

## How it will work

1. A **producer** publishes data. A **data contract** (ODCS YAML) states what that data must look like: schema, rules, freshness and volume.
2. **Before merge**, CI diffs old and new contracts and blocks breaking changes.
3. **At runtime**, each batch lands untouched in **bronze**. The engine checks every row in one set-based SQL pass; good rows go to **silver**, bad rows to **quarantine** with every rule they failed.
4. **dbt** builds the **gold** star schema; SLA checks verify freshness and volume.
5. **On failure**, an incident opens with its downstream blast radius and a grounded AI summary.
6. **After a fix**, quarantined rows are **replayed**, and reconciliation proves nothing was lost or double-counted.

## Demo domain

A fictional engine-maintenance organisation monitors a turbofan fleet. Telemetry comes from **NASA C-MAPSS** run-to-failure simulations (Saxena & Goebel, 2008) replayed as hourly gateway batches, alongside a synthetic asset registry, synthetic work orders and Open-Meteo weather. All organisations, bases and serials are fictional. See [data sources](docs/data-sources.md).

## Repository map

| Path | Contents |
|---|---|
| [`contracts/`](contracts/) | ODCS v3.2.0 contracts for the four sources |
| [`docs/requirements.md`](docs/requirements.md) | Frozen v1 functional and non-functional requirements |
| [`docs/architecture.md`](docs/architecture.md) | Components, flows (Mermaid), API |
| [`docs/data-model.md`](docs/data-model.md) | Warehouse layers, gold star schema, metadata ER diagram |
| [`docs/specs/rule-compilation.md`](docs/specs/rule-compilation.md) | How contract rules compile to DuckDB SQL |
| [`docs/contracts.md`](docs/contracts.md) | Contract authoring guide and breaking-change rules |
| [`docs/adr/`](docs/adr/README.md) | Architecture decision records |
| [`docs/qa/`](docs/qa/) | Master test plan, traceability matrix, defect log, stage QA reports |
| [`schemas/`](schemas/README.md) | Vendored official ODCS schema + Pactline rule extension schema |
| [`src/pactline/`](src/pactline/) | Python package: `contracts` (load, lint, version, diff), `engine` (compile, route, reconcile), `cli` |
| [`tests/`](tests/) | Unit, property (Hypothesis), real-data, design and integration tests |
| [`benchmarks/`](benchmarks/) | NFR-03/04 engine benchmark |
| [`scripts/`](scripts/) | Design checks (contracts, traceability) |

## Quickstart

Prerequisites: [uv](https://docs.astral.sh/uv/), Docker Desktop, `make`. uv installs Python 3.12 itself.

```bash
git clone https://github.com/ppohare26/pactline.git && cd pactline
make setup              # dependencies, git hooks, .env with a random local DB password
make up                 # PostgreSQL 16 in Docker, then `pactline doctor`
make check              # lint, strict types, unit + design tests
make test-integration   # tests against the running database
```

`make help` lists every command. Details in [CONTRIBUTING.md](CONTRIBUTING.md).

### Try the engine

```bash
uv run pactline validate                         # all contracts: ODCS schema, extension schema, lint
uv run pactline diff old.odcs.yaml new.odcs.yaml # breaking-change report (exit 1 if breaking)
uv run pactline check contract.odcs.yaml batch.parquet --warehouse /tmp/demo.duckdb
make data && make test-data                      # real NASA C-MAPSS files (checksum-verified, not committed)
make bench                                       # 5M-row benchmark (about 90 s on an M2 8 GB)
```

`pactline check` exits 0 when every row passed, 1 when rows were quarantined, the batch was blocked or an error-severity dataset check failed, and 2 on errors.

## Stack ($0)

Python 3.12 · DuckDB · dbt Core · Dagster · PostgreSQL · FastAPI · Streamlit · Ollama · GitHub Actions. Rationale in the [ADRs](docs/adr/README.md).

## License

[MIT](LICENSE). The vendored ODCS JSON Schema is Apache-2.0 ([notice](schemas/README.md)). C-MAPSS data is not redistributed here.
