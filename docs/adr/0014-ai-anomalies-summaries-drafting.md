# ADR-0014: Anomaly detection on batch profiles, grounded on-demand summaries, deterministic drafting, an RUL experiment

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related requirements:** FR-04, FR-16, FR-20, FR-25, NFR-01, NFR-04
- **Builds on:** ADR-0006 (local LLM through native Ollama)

## Context
Stage 9 adds the AI features: anomaly baselines (FR-16), incident summaries from metadata (FR-20), contract drafts from profiled data (FR-04) and an experiment that measures whether enforcement helps a downstream model (FR-25). Everything must cost $0, keep data on the machine, fit in 6.5 GB with the model loaded (NFR-04) and never let a model's text be taken as fact without a check.

## Decision
* **Anomalies are statistics, not a model.** Each loaded batch is profiled in DuckDB right after staging: `null_rate:<col>` for every column, `mean:<col>` for each numeric `varyingByDesign` column. Volume is judged on `rows_distinct` (`rows_in − rows_deduplicated`), so a redelivery (DQ-08) is not a volume spike.
  * Verdict: anomalous when outside median ± k·scale over the last `window` judged batches, with scale = max(1.4826·MAD, floor). Floors stop a perfectly flat metric from flagging noise: `rows_distinct` 5% of the median (at least 1), `null_rate` 0.02, `mean` 1% of |median|.
  * Defaults: **k = 3.5, window = 168, minimum history = 14** (`PACTLINE_ANOMALY_*`). The approved plan said window 48; the false-positive study (`docs/qa/anomaly-study.md`) measured 1.1% of clean hours flagged at 48 and 0.48% at 168, with detection of DQ-06, DQ-10 and 10% nulls unchanged, so 168 was chosen.
  * Only `load` runs that were not `no_delivery` or `blocked` are judged or used as history.
  * An anomaly records a check of kind `anomaly` (migration 0003) and opens a **medium** incident (rule `anomaly:<metric>`). It never quarantines or blocks: a baseline is evidence, not a contract.
* **Summaries are grounded or not shown.** `ai/facts.py` builds a flat fact set from the incident (incident, timeline counts, three newest checks with their run counts, blast radius). Never data rows. The model (Ollama `/api/chat`, JSON schema output, temperature 0, `think: false`, `keep_alive 0s`) must return claims, each citing fact paths. `ai/grounding.py` drops any claim that cites a missing path, contains a number or identifier not in its cited values, uses a state word (resolved, blocked, …) its citations do not support, or states a share of rows ("44 of 90 rows") without citing `failed_rows`, or a direction ("above", "below") that the cited check's observed value and threshold contradict (added after v1.0). A list of plain values (`blast_radius.assets`) may be cited whole. No grounded claim left → the deterministic template.
  * The template summary is automatic and always present. A model summary is **on demand**: `POST /incidents/{id}/summary` (Writer key; off in demo mode), the UI button, `pactline incidents summarize`. It is stored with the facts' hash and marked stale when the incident changes.
  * Model: **`qwen3:4b`** (2.5 GB), chosen by `pactline ai eval` on 28 labelled incidents against `phi4-mini` and `qwen3:1.7b`: 89.6% grounded claims, 84% required-fact recall, 22 s per summary on the M2 (96.0% and 92% after v1.0, with a worked example per check kind in the prompt); peak 3.3 GB with the API and UI ([evaluation](../qa/ai-evaluation.md)). The others were deleted. Ollama runs natively, started by hand (`ollama serve`); Pactline never starts it.
* **Drafting is profiling; the model only describes.** `pactline draft FILE --object NAME` profiles a CSV or Parquet file in DuckDB and writes an ODCS draft (`status: draft`): types, required, unique, ranges with a 10% margin, small enums, `varyingByDesign` for floats that vary. `--describe` asks the model for column descriptions only. The registry refuses to publish a `draft`.
* **The RUL experiment is a reproducible script.** `pactline experiment rul` / `make experiment`: the same 60 simulated days and fault schedule run three times — clean, faulted with Pactline, faulted with the quarantined rows released to silver and gold rebuilt without tests — and a scikit-learn `HistGradientBoostingRegressor` is trained per arm for 5 seeds and scored on the same clean test engines. scikit-learn is a dev dependency; Pactline itself does not need it.

## Alternatives considered
| Option | Why not |
|---|---|
| Anomaly model (isolation forest, Prophet) | Needs training data and tuning per metric, and its verdict is hard to explain in an incident; MAD is robust, explainable and costs nothing |
| Anomalies quarantine rows | A baseline moves with the data; quarantining on it would block real changes. Contract rules quarantine, baselines only warn |
| Model summary on every incident automatically | 20–45 s per summary on the M2 while the pipeline runs; memory competes with DuckDB and dbt (NFR-04) |
| Trust the model's JSON once it validates | Schema-valid output still claimed an open incident was "resolved" and cited `path: value` strings; the grounding check catches both |
| Model writes the whole draft contract | Ranges and types would be guesses; profiling is exact and reproducible |
| Larger models (gemma4:e2b, 7.5 GB) | Over the memory budget on an 8 GB machine; deleted after download |
| Accept claims that pass the schema and cite real fields | Review found claims like "anomaly … failed for 0 of 107 rows" built from `rows_valid`; a share of rows now needs a cited `failed_rows` |

## Consequences
- An anomaly incident has a clear explanation (`value outside [lower, upper]`); its timeline shows `passed_again` once the metric is back in its band, and a person resolves it, as for any incident.
- Small volume drops (around 50%) are detected in only about 1 in 5 hours at this feed size: the floor and MAD of ~27 rows an hour leave a wide band. The `tel_batch_volume` contract rule (at least 20 rows) and the volume SLA remain the guard for those.
- A summary can be less complete than the template, but never states a number, identifier or state that is not in the facts. Mechanically grounded claims can still mislead; the evaluation reports a manual review.
- Ollama is optional: with it stopped or disabled, every page and command works with the template.
