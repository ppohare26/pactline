# Interview guide

How to explain Pactline: the concepts it rests on, the questions it tends to raise, and the
trade-offs behind each design choice. Every number here is measured; the README's
[Results](../README.md#results-measured-each-linked-to-its-evidence) table links each one to its
evidence.

## 1. The pitch (30 seconds)

Data pipelines break silently: a producer renames a column, switches a sensor to Celsius, or
re-sends yesterday's file, and the dashboards are wrong before anyone notices. Pactline makes
the agreement between producer and consumer an executable **data contract** (ODCS v3.2.0 YAML),
and enforces it in three places:

1. **In CI:** a pull request that breaks a contract is blocked unless it bumps the major version
   and is approved with a label (30 / 30 seeded breaking changes blocked).
2. **At ingestion:** each batch is checked in one pass of DuckDB SQL; bad rows go to quarantine
   with the rules they failed, good rows go on (5M rows and 78 rules in 95 s on an 8 GB laptop).
3. **In production:** freshness and volume SLAs, statistical anomalies and incidents with a
   blast radius, alerts, and a grounded AI summary that is shown only when every claim checks out.

After a fix, quarantined rows are **replayed** and reach silver exactly once.

## 2. Concepts to know

| Concept | One-line explanation | Where in Pactline |
|---|---|---|
| Data contract | A versioned, machine-checkable promise about a dataset: schema, quality rules, SLAs, owner | [`contracts/`](../contracts/), [contracts guide](contracts.md) |
| ODCS | Open Data Contract Standard (Bitol, Linux Foundation); v3.2.0 is the format used | [ADR-0001](adr/0001-own-engine-on-odcs.md) |
| Medallion layers | bronze (raw as landed), silver (validated), gold (modelled for consumers) | [architecture](architecture.md) |
| Quarantine | Failed rows kept aside with their failed rules, never silently dropped | [rule compilation spec §8](specs/rule-compilation.md) |
| Replay | Re-evaluate quarantined rows against a fixed contract; passing rows publish once | [runbook §2](runbook.md#2-replay-quarantined-rows-after-a-contract-fix) |
| Idempotency | Running the same thing twice gives the same result; here by row state, not a stored key | spec §8, DQ-14 |
| Semantic versioning for schemas | Narrowing a contract is breaking (major), loosening is not (minor) | [ADR-0012](adr/0012-ci-breaking-change-gate.md) |
| Reconciliation | rows in = valid + quarantined + deduplicated, checked every run | spec §5 |
| SLA (freshness, volume) | Time since the newest data; row count range per batch | [contracts guide](contracts.md) |
| Robust anomaly detection | median ± k·MAD over a rolling window; resistant to outliers | [ADR-0014](adr/0014-ai-anomalies-summaries-drafting.md) |
| Lineage and blast radius | Which downstream assets a failing asset feeds | `pactline lineage show` |
| Grounding | Every claim from the model must cite a fact that exists and matches | `ai/grounding.py` |
| Test oracle | An independent implementation used to check yours (Data Contract CLI) | 56 / 56 parity, T-PAR-001 |
| Property-based testing | Generated inputs check invariants (Hypothesis) | `tests/` |
| Chaos engineering | Inject faults on purpose and check they are caught | 13 / 13, Chaos Lab |

## 3. Likely questions and answers

**Why build an engine instead of using Great Expectations, Soda or the Data Contract CLI?**
Those tools give a dataset-level verdict: the batch passed or failed. Pactline needed row-level
routing (which rows go to quarantine, and why) and rules they do not express, such as ranges that
depend on the operating regime, sequence checks and stuck sensors. Rather than trust my own
engine, the Data Contract CLI runs in the test suite as an oracle: on rule types both support,
the verdicts agree 56 / 56 ([ADR-0001](adr/0001-own-engine-on-odcs.md)).

**How is it fast enough on 8 GB?**
Every rule compiles to a failure predicate, and all of them run in **one** `SELECT` that builds an
array of failed rules per row; routing is two `INSERT … SELECT` statements in one transaction
([ADR-0009](adr/0009-single-pass-set-based-evaluation.md)). DuckDB is capped at 1.5 GB and spills
to disk. Result: 5M rows, 78 rules, median 95 s, peak 1.9 GiB.

**How do you guarantee a replayed row lands exactly once?**
By state. Only `open` quarantine rows are candidates; publishing a row and marking it `replayed`
happen in one transaction with reconciliation. A second replay finds nothing to do. A stored
idempotency key (`batch + contract version`) was the first design and was rejected: it would have
refused a legitimate second replay after a second fix.

**What counts as a breaking change?**
Anything that can make a consumer's assumptions false: removing a column or enum value, a type
change, optional → required, a tighter range, a stricter pattern, and so on: 17 classes in all. The CI gate diffs each changed contract against the merge base with `main`, not the
registry, so a pull request is judged only on its own edits.

**Why not just use an LLM to detect anomalies?**
Because a baseline should be explainable and cheap. Anomalies are robust statistics (median ±
3.5 × MAD over 168 batches). A study on clean history picked the window: 1.1% of hours flagged at
48 batches, 0.48% at 168, with the same detection of the injected faults.

**How do you stop the model from making things up?**
The prompt contains structured incident metadata only, never data rows. The model must return
JSON claims, each citing fact paths; a checker drops any claim that cites a missing fact or
states a number that does not match. If nothing grounded is left, the deterministic template is
shown. The best local model reached 89.6% grounded claims against a 90% target. I reported the
miss rather than move the target, and ungrounded claims are never shown. After v1.0, a worked
example per check kind took it to 96.0%; the first try scored 99% but I rejected it, because
reading the claims showed six that were grounded yet misleading.

**Did enforcement actually matter downstream?**
I measured it: a remaining-useful-life model trained on data with the faults released to gold
was worse by 0.21 cycles RMSE (about 1%). That is small, and I report it as measured. The value
on this dataset is in catching and explaining the faults, not in a large accuracy gain.

**Why PostgreSQL and DuckDB both?**
Different jobs. DuckDB is the analytical warehouse (columnar, embedded, one writer). Metadata
(contracts, runs, incidents, alerts) needs concurrent transactional writes from the API, the
pipeline and the UI, which is what PostgreSQL is for. The same SQLAlchemy code runs on SQLite
for the hosted demo ([ADR-0003](adr/0003-separate-metadata-store.md)).

**Why Dagster and not Airflow?**
Airflow is task-centric: a DAG of tasks, scheduled by time, with data passed implicitly. Dagster
is asset-centric: each table is a software-defined asset with partitions, and checks attach to
assets, so contract results show up as asset checks and the asset graph doubles as lineage
([ADR-0004](adr/0004-dagster-orchestration.md)). Airflow concepts map across: a DAG ≈ a job, an
operator ≈ an op, a sensor is a sensor, `catchup`/backfill ≈ a partition backfill, XCom ≈ an
asset's output, and the scheduler + metadata database run in both. Airflow is also heavier to run
locally (scheduler, webserver and a database), which mattered on 8 GB. Here, the two schedules
exist but are stopped by default: runs start by hand.

**How is the public demo safe?**
It runs from a snapshot pinned by SHA-256, in one process, with every route that needs the API
key not mounted at all: absent from routing and OpenAPI, 404 even with a key. Chaos and the
model are off. It costs $0 on Streamlit Community Cloud
([ADR-0015](adr/0015-hosted-demo-snapshot.md)).

**What would you change for production?**
Object storage instead of local files (already behind `fsspec`), a managed Postgres, a queue
between landing and enforcement, per-team auth instead of one key, and retention for quarantine.
See [future work](future.md).

**What went wrong along the way?**
58 defects are logged with root causes ([defect log](qa/defect-log.md)). Two good examples:
D-052, where my own plan to overwrite the demo snapshot in place would have broken the live demo
mid-update (fixed with a new asset per build and a pinned hash); and D-048, a table column of mixed
types that made Streamlit log a conversion warning on every view, which I first fixed per cell
and had to fix again per column after it reappeared on the released snapshot.

## 4. Trade-offs

| Decision | Chosen | Alternative | Why |
|---|---|---|---|
| Contract format | ODCS v3.2.0 + a rule extension | Own format | A standard others can read; extension only where ODCS has no rule ([ADR-0008](adr/0008-pactline-rules-as-odcs-custom-quality.md)) |
| Engine | Own SQL compiler | Existing tool | Row-level routing and domain rules; an oracle keeps it honest |
| Evaluation | One set-based pass | A query per rule | One scan of the batch instead of 78 |
| Warehouse | DuckDB | Postgres, Spark | Embedded, columnar, fits 8 GB, costs nothing |
| Orchestration | Dagster assets | Airflow, cron | Partitions, asset checks and lineage built in ([ADR-0004](adr/0004-dagster-orchestration.md)) |
| Anomalies | Robust statistics | ML model | Explainable, cheap, no training data needed |
| AI | Local 4B model, grounded or not shown | Hosted API | $0, no data leaves the machine, verifiable |
| Breaking-change base | git merge base | Registry | Judges only the PR's own edits, works offline |
| Hosted demo | Read-only snapshot, one process | Live stack | Free tier, nothing to attack, reproducible |
| Running services | Only Postgres in Docker | Everything in Docker | Memory on 8 GB ([ADR-0007](adr/0007-hybrid-native-dev-8gb.md)) |

## 5. Show it

The [live demo](https://pactline-mtqdd45que9rvpn3tacjn3.streamlit.app/) in this order: Overview
→ Incidents (open #4, the foreign-key failure; its summary, timeline and blast radius) → Quarantine (rows and failed
rules) → Contracts (diff two versions) → Lineage. Locally, `make demo` shows quarantine → contract
fix → replay → gold in about two minutes.
