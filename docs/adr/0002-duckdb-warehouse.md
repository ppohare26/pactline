# ADR-0002: DuckDB as the warehouse

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** NFR-01, NFR-03, NFR-04, FR-14

## Context
The warehouse must cost $0, run on an 8 GB laptop, read Parquet and CSV natively, support window functions for sequence rules, and work with dbt.

## Decision
Use an embedded **DuckDB** file with schemas `bronze`, `silver`, `quarantine`, `gold`. Cap memory with `SET memory_limit = '1.5GB'` and let DuckDB spill to disk.

## Alternatives considered
| Option | Why not |
|---|---|
| PostgreSQL as warehouse | Row store; slow for analytical scans of millions of rows. |
| Spark (local) | Heavy JVM footprint on 8 GB; overkill at this scale. |
| Snowflake / Databricks free trials | Violates the $0, no-cloud-account constraint; trials expire. |

## Consequences
- Single-writer: pipeline steps that write the warehouse must be serialized (Dagster concurrency limit).
- The engine emits SQL, so another dialect (Snowflake, Databricks) is an adapter, not a rewrite. The compilation layer keeps dialect-specific functions behind one interface.
