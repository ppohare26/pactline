# ADR-0007: Hybrid native development for an 8 GB laptop

- **Status:** Accepted (from the approved Revision 1, R5)
- **Date:** 2026-12-06
- **Related requirements:** NFR-02, NFR-04

## Context
The development machine is a MacBook M2 with 8 GB of unified memory. Docker Desktop's Linux VM reserves memory, and containers cannot use the Apple GPU.

## Decision
- Only **PostgreSQL runs in Docker** day to day (Docker VM set to 2 GB, Postgres capped at 512 MB).
- Python services (Dagster, FastAPI, Streamlit, CLI) run **natively** in a `uv` virtual environment.
- DuckDB `memory_limit = 1.5GB`; Ollama native and loaded only for AI steps.
- A **full Docker Compose profile** (`make up-full`) still exists and runs in CI on Linux runners to prove reproducibility.

| Component | Budget |
|---|---|
| Docker VM (Postgres) | 2 GB |
| Python services | 1–1.5 GB |
| DuckDB | ≤ 1.5 GB |
| Ollama (only while loaded) | 1.5–3 GB |
| macOS + browser + editor | ~3 GB |

Targets (measured in Stage 3, not assumed): NFR-03 validate 5M rows in < 120 s; NFR-04 peak ≤ 4.5 GB without the model, ≤ 6.5 GB with it.

## Consequences
- Two ways to run the stack; both must be tested (native locally, Compose in CI).
- The heavy pipeline and AI generation never run at the same time.
