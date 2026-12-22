# Architecture decision records

Each record captures one decision: the context, the choice, the alternatives and the consequences. Records are immutable once accepted; a later decision **supersedes** an earlier one instead of editing it.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-own-engine-on-odcs.md) | Build our own enforcement engine on the ODCS standard; Data Contract CLI as a cross-check | Accepted |
| [0002](0002-duckdb-warehouse.md) | DuckDB as the warehouse | Accepted |
| [0003](0003-separate-metadata-store.md) | PostgreSQL metadata store, separate from the warehouse (SQLite in demo mode) | Accepted |
| [0004](0004-dagster-orchestration.md) | Dagster for orchestration | Accepted |
| [0005](0005-local-filesystem-via-fsspec.md) | Local filesystem through `fsspec` instead of an S3 emulator | Accepted |
| [0006](0006-local-llm-ollama.md) | Local LLM through native Ollama | Accepted |
| [0007](0007-hybrid-native-dev-8gb.md) | Hybrid native development for an 8 GB laptop | Accepted |
| [0008](0008-pactline-rules-as-odcs-custom-quality.md) | Express Pactline-only rules as ODCS `custom` quality rules | Accepted |
| [0009](0009-single-pass-set-based-evaluation.md) | Single-pass, set-based rule evaluation with a failed-rules array | Accepted |
| [0010](0010-demo-domain-cmapss.md) | Demo domain: NASA C-MAPSS turbofan telemetry plus synthetic sources | Accepted |
| [0011](0011-rest-api.md) | REST API: FastAPI on the metadata store, API key for writes, one data layer for PostgreSQL and SQLite | Accepted |
| [0012](0012-ci-breaking-change-gate.md) | CI breaking-change gate: `pactline gate` run by its own workflow, compared with git `main` | Accepted |
| [0013](0013-ui-alerts-chaos-lab.md) | Streamlit UI over the REST API, rate-limited webhook alerts, Chaos Lab as background jobs | Accepted |
| [0014](0014-ai-anomalies-summaries-drafting.md) | Anomaly detection on batch profiles, grounded on-demand summaries, deterministic drafting, an RUL experiment | Accepted |
| [0015](0015-hosted-demo-snapshot.md) | Hosted demo: one process, API in-process, over a pinned read-only snapshot built by a manual workflow | Accepted |

New records use [template.md](template.md).
