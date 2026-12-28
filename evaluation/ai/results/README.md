# Evaluation outputs (T-AI-003)

Every summary each model wrote on `../incidents.json`, kept and dropped claims with their cites and the reason a claim was dropped. Read with [docs/qa/ai-evaluation.md](../../../docs/qa/ai-evaluation.md).

| File | What |
|---|---|
| `2026-12-21-three-models-run1.json` | Run 1: `qwen3:4b`, `phi4-mini`, `qwen3:1.7b` on the first version of the set and prompt, scored by the checker of that day (the report re-checks them with the final one) |
| `2026-12-21-qwen3-4b-final.json` | The final configuration: `qwen3:4b`, final prompt, checker and set |

Facts are synthetic (fictional bases and serials); no data rows.
| `2026-12-28-qwen3-4b-direction-check.json` | After v1.0: the final configuration re-run with grounding rule 6 (direction words) |
| `2026-12-28-qwen3-4b-kind-examples-attempt1.json` | After v1.0: first prompt with per-kind examples (99.0%, rejected after review: 6 misleading freshness claims) |
| `2026-12-28-qwen3-4b-kind-examples.json` | After v1.0: final prompt with per-kind examples (96.0%) |
