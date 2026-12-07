# ADR-0003: PostgreSQL metadata store, separate from the warehouse (SQLite in demo mode)

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** FR-02, FR-10, FR-17, FR-22, NFR-05

## Context
Contracts, runs, check results, incidents and lineage are transactional data: small rows, many concurrent small writes (pipeline, API, UI), and integrity constraints (unique open incident per fingerprint, reconciliation check). The warehouse is analytical and single-writer.

## Decision
Keep metadata in **PostgreSQL 16** (in Docker, capped at 512 MB) behind a SQLAlchemy 2 repository layer, with Alembic migrations. The same repository code runs on **SQLite** for the read-only hosted demo snapshot.

## Alternatives considered
| Option | Why not |
|---|---|
| Store metadata in DuckDB | Single-writer contention with the pipeline; weaker OLTP constraints. |
| SQLite everywhere | No concurrent writers; partial-index and JSONB behaviour differ from production-style setups. |

## Consequences
- Two databases to run locally (DuckDB is embedded, so only Postgres needs a container).
- Postgres-only features used in constraints (partial unique index for open incidents, `JSONB`) need SQLite equivalents or must be enforced in the service layer for demo mode; integration tests run on both.
