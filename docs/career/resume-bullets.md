# Résumé bullets

Pick three or four. Every number is measured and linked from the README's
[Results](../../README.md#results-measured-each-linked-to-its-evidence) table.

**Pactline: contract-driven data reliability platform** (personal project; Python, DuckDB,
PostgreSQL, Dagster, dbt, FastAPI, Streamlit) · github.com/ppohare26/pactline

- Built a data-contract engine that compiles ODCS v3.2.0 contracts into single-pass DuckDB SQL,
  routing failed rows to quarantine with their failed rules; validates 5M rows against 78 rules
  in 95 s on an 8 GB laptop (peak 1.9 GiB).
- Designed a CI breaking-change gate that classifies 17 kinds of contract change and blocked
  30 of 30 seeded breaking changes unless they carried a major version and an approval label.
- Implemented exactly-once replay of quarantined rows after a contract fix, with row-count
  reconciliation in the same transaction; the engine is checked against an independent oracle
  (56 of 56 verdicts agree with the Data Contract CLI) and with property-based tests.
- Added production monitoring: freshness and volume SLAs, robust anomaly detection (median ± MAD,
  0.48% false positives on clean history), incidents with lineage blast radius, and alerting with
  rate limits; caught 13 of 13 injected data-quality faults.
- Integrated a local LLM (4B, Ollama) for incident summaries with a grounding checker that drops
  any claim not backed by run metadata; evaluated on 28 labelled incidents; raised grounded
  claims from 89.6% to 96.0% (target 90%) with per-check-kind worked examples, every kept claim
  reviewed by hand.
- Shipped a read-only hosted demo (Streamlit Community Cloud, $0) from a SHA-256-pinned snapshot,
  with write routes removed at the router level; 227 MB for 5 concurrent sessions.
- Ran the project as staged releases with a QA gate per stage: 874 automated tests,
  95% coverage (lines and branches), 58 logged defects with root causes, 15 architecture decision records.

## Shorter version (one line each)

- Data-contract engine (ODCS, DuckDB): 5M rows × 78 rules in 95 s on 8 GB; quarantine and
  exactly-once replay.
- CI breaking-change gate: 30 / 30 seeded breaking changes blocked.
- Monitoring: SLAs, anomalies (0.48% false positives), incidents, alerts; 13 / 13 faults caught.
- Grounded local-LLM incident summaries; hosted read-only demo at $0.
