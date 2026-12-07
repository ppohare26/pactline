# ADR-0009: Single-pass, set-based rule evaluation with a failed-rules array

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** FR-06, FR-07, FR-10, NFR-03

## Context
A batch must be split into valid and quarantined rows, and every failing row must record **all** rules it failed. Performance target: 5M rows in < 120 s on 8 GB.

## Decision
Compile every row rule into a failure predicate and evaluate them all in **one SQL `SELECT`** that builds `_failed_rules` and `_warned_rules` arrays per row (`list_filter([CASE … END, …], x -> x IS NOT NULL)`). Route with two `INSERT … SELECT` statements in one transaction. Details in the [rule compilation spec](../specs/rule-compilation.md).

## Alternatives considered
| Option | Why not |
|---|---|
| Python row loop (pandas `apply`) | Orders of magnitude slower; memory-bound. |
| One query per rule, then join | N scans of the batch; complex to reconcile. |
| Stop at first failure per row | Loses information needed for triage and replay. |

## Consequences
- Query size grows with the number of rules; tested with generated contracts (property tests, T-PROP-001).
- Window functions for sequence rules share one `WINDOW` clause when partition and order match, to avoid extra sorts.
