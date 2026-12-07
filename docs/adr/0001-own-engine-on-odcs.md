# ADR-0001: Build our own enforcement engine on the ODCS standard; Data Contract CLI as a cross-check

- **Status:** Accepted (approved in Step 6, 2026-11-15)
- **Date:** 2026-12-06
- **Related requirements:** FR-01, FR-05 to FR-10

## Context
Pactline enforces data contracts. The Open Data Contract Standard (ODCS, Bitol / Linux Foundation) is the emerging standard format, and the open-source Data Contract CLI already tests ODCS contracts against DuckDB. But the CLI answers "does this dataset pass?". Pactline also needs to answer "which rows fail, and which rules did each fail?", so it can route bad rows to quarantine, replay them later and reconcile counts.

## Decision
- Use **ODCS v3.2.0** as the contract format, validated against the official JSON Schema.
- Build Pactline's **own enforcement engine** that compiles contracts to row-level DuckDB SQL ([rule compilation spec](../specs/rule-compilation.md)).
- Run the **Data Contract CLI in the test suite** as an independent oracle: for rule types both support, dataset-level verdicts must agree (parity suite, T-PAR-001).

## Alternatives considered
| Option | Why not |
|---|---|
| Wrap the Data Contract CLI | Dataset-level verdicts only; no row routing, quarantine or replay. Less engineering to show. |
| Great Expectations / Soda | Their own rule formats, not ODCS; row-level routing still custom work. |
| Invent a Pactline contract format | Non-standard; loses interoperability and credibility. |

## Consequences
- More code to own and test (engine coverage target ≥ 90%, NFR-09).
- Rules ODCS cannot express natively need an extension mechanism → [ADR-0008](0008-pactline-rules-as-odcs-custom-quality.md).
- The parity suite guards against the engine drifting from the standard's meaning.
