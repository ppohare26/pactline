# ADR-0008: Express Pactline-only rules as ODCS `custom` quality rules

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** FR-01, FR-06 (extended)

## Context
The telemetry domain needs rules ODCS v3.2.0 has no native vocabulary for: per-engine monotonic counters, maximum gaps, stuck values, rate-of-change spikes, regime-conditional ranges and late-arrival windows. Contracts must still validate against the official schema so other ODCS tools can read them.

## Decision
- Use **native ODCS** wherever it exists: `required`, `unique`, `primaryKey`, `enum`, `logicalTypeOptions` (ranges, patterns, lengths), property-level `relationships` (foreign keys), `library` metrics (`rowCount`, `nullValues`, `duplicateValues`, …), `sql` checks and `slaProperties`.
- Express everything else as `type: custom` with `engine: pactline` and a structured `implementation` object, validated by Pactline's own JSON Schema ([`pactline-rule-v1.schema.json`](../../schemas/pactline/pactline-rule-v1.schema.json)).
- Use ODCS `customProperties` for Pactline metadata (`varyingByDesign`, `schemaFailureMode`, `pactlineSeverity`).
- Severity uses ODCS values: `error` → quarantine; `warning` → passes but counted; `info` → recorded only.

## Alternatives considered
| Option | Why not |
|---|---|
| Free-text `sql` rules for sequence checks | Dataset-level only (no row routing), and arbitrary SQL is harder to secure. |
| A separate Pactline rules file | Splits the contract in two; drift between files. |
| Top-level non-standard keys | Fail the official schema (`unevaluatedProperties: false`). |

## Consequences
- Contracts stay ODCS-valid; other tools ignore `engine: pactline` rules rather than failing.
- Pactline validates in three layers: ODCS schema → Pactline extension schema → semantic lint (`scripts/validate_contracts.py`, later `pactline validate`).
- The extension schema is versioned (`v1`); breaking changes to it need a new version.
