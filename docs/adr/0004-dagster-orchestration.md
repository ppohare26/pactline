# ADR-0004: Dagster for orchestration

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** FR-11, FR-12, FR-13, FR-18

## Context
Pipelines are incremental (hourly gateway batches), need retries, backfills and partitions, and lineage between data products.

## Decision
Use open-source **Dagster**: software-defined assets per data product, time partitions, retry policies, asset checks for contract results, and its asset graph as a lineage source.

## Alternatives considered
| Option | Why not |
|---|---|
| Apache Airflow | Task-centric rather than asset-centric; heavier to run locally (scheduler, webserver, metadata DB). Concepts covered in the [interview guide](../interview-guide.md#3-likely-questions-and-answers) instead. |
| Prefect | Good, but its asset and partition model is less direct for "data products with contracts". |
| Cron + scripts | No backfills, retries, lineage or UI. |

## Consequences
- Dagster runs natively in the `uv` environment (see [ADR-0007](0007-hybrid-native-dev-8gb.md)); its run storage stays local and git-ignored.
- A concurrency limit of 1 is set on warehouse-writing and AI steps to protect the 8 GB budget.
