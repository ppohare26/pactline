# Pactline

**Contract-driven data reliability for a laptop budget.** Pactline turns data contracts from documents into enforced guarantees: [ODCS](https://bitol-io.github.io/open-data-contract-standard/) contracts checked in CI, at ingestion and in production, with row-level quarantine and replay, SLA monitoring, lineage-aware incidents and evaluated AI summaries. It runs entirely on a laptop for $0.

> **Status: Stage 1 of 11 (design).** There is no runnable platform yet. This repository currently holds the frozen v1 requirements, architecture, decision records, sample contracts and the test plan. See the [roadmap](docs/roadmap.md).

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
| [`scripts/`](scripts/) | Stage 1 design checks |

## Check the design

Requires Python 3.12+ with `pyyaml` and `jsonschema`:

```bash
python3 scripts/validate_contracts.py   # contracts vs official ODCS schema + Pactline extension + lint
python3 scripts/check_traceability.py   # every requirement maps to a defined test
```

## Planned stack ($0)

Python 3.12 · DuckDB · dbt Core · Dagster · PostgreSQL · FastAPI · Streamlit · Ollama · GitHub Actions. Rationale in the [ADRs](docs/adr/README.md).

## License

[MIT](LICENSE). The vendored ODCS JSON Schema is Apache-2.0 ([notice](schemas/README.md)). C-MAPSS data is not redistributed here.
