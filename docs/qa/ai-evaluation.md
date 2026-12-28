# AI incident summaries: model evaluation (FR-20, T-AI-003) and memory (NFR-04)

**Update after v1.0 (2026-12-28):** with a worked example per check kind in the prompt, the grounded-claim rate is **96.0% (95 of 99 claims), meeting the 90% target**, recall 92%, and every one of the 28 items has a "what failed" claim; all 95 kept claims were read and are accurate ([below](#after-v10-a-worked-example-per-check-kind-2026-12-28)). The v1.0 result follows.

**Result at v1.0:** **`qwen3:4b`** is the summary model. On the 28 labelled incidents its grounded-claim rate is **89.6% (86 of 96 claims), 0.4 points under the 90% target**, with 100% schema-valid replies, 0% fallback, **84% required-fact recall** (template: 94%) and **22 s per summary** (max 33 s). All 10 dropped claims were caught by the grounding check, and 7 of them are one pattern the model keeps writing (below). Every claim the UI shows passed the grounding check; a dropped claim is counted, not shown, and with none left the template is used (0 times on this set).

Run on 2026-12-21: MacBook M2 8 GB, Ollama 0.40.25 natively on Metal (flash attention, q8_0 KV cache, one model loaded), temperature 0, seed 7, `think: false`, `num_ctx` 4096, `keep_alive 0s`. Reproduce with `uv run pactline ai eval --models qwen3:4b --outputs out.json` after `ollama pull qwen3:4b`.

## The labelled set

`evaluation/ai/incidents.json`, built by `scripts/build_ai_evalset.py`: two seeded pipeline runs on synthetic C-MAPSS-shaped files inject the fault scenarios (DQ-05…11, DQ-19, the CMMS new type, and the sequence rules DQ-07, DQ-16, DQ-17, DQ-18). The 14 incidents they open are read back as facts, then repeated as *acknowledged* and as *resolved with a root cause*: 28 items, 4 of them anomaly incidents. Times are derived from the batch, so the file is identical on every rebuild.

Each item lists **required** fact paths: the rule and asset (or the title, which names both), how bad (`failed_rows`, or `observed`/`detail` for checks without failing rows), the blast-radius count, and for acknowledged or resolved items the status and the root cause.

## Measures

| Measure | Meaning |
|---|---|
| Schema-valid | Replies that parse as the strict JSON schema (`claims[]` of `text` + `cites`) |
| Grounded-claim rate | Claims that pass the grounding check ÷ all claims the model wrote. **Target ≥ 90%** |
| Fallback rate | Items where no claim passed, so the template was shown |
| Required-fact recall | Required paths cited by the shown summary (model or fallback) |
| Latency | Seconds per summary, model load included (`keep_alive 0s` unloads it after each one) |

The grounding check (`ai/grounding.py`) keeps a claim only when it cites existing fact paths (a list of plain values may be cited whole), every number and identifier in it is in the cited values, every state word (resolved, blocked, …) is supported by them, and any "N of M rows" cites a `failed_rows` fact.

## Model choice (first run, three models)

Three small models that fit the 8 GB budget were pulled (5.9 GB together). **gemma4:e2b was downloaded first and deleted: 7.5 GB on disk, over the budget.** The two models not chosen were deleted after this run.

| Model | Size | Schema-valid | Claims | Grounded-claim rate | Fallback rate | Required-fact recall | Latency mean / max (s) |
|---|---|---|---|---|---|---|---|
| **`qwen3:4b`** | 2.5 GB | 100% | 104 | **86.5%** | 0% | **76%** | 22.4 / 34.4 |
| `phi4-mini` | 2.5 GB | 100% | 127 | 66.9% | 7% | 68% | 29.2 / 57.0 |
| `qwen3:1.7b` | 1.4 GB | 100% | 56 | 50.0% | 0% | 9% | 5.6 / 7.0 |

Rates are those first runs' replies re-checked with the final grounding check (replies are deterministic at temperature 0 and seed 7). `qwen3:1.7b` is fast but writes numbers not in the facts in half its claims and cites almost nothing required; `phi4-mini` invents field names (`checks[0].threshold`, `timeline.occurrences`), and on 2 items no claim survives. `qwen3:4b` was chosen.

## Tuning `qwen3:4b` (and its limit)

The prompt and the checker were changed after reading the dropped and kept claims of this same set. **There is no held-out set**, so the final rate is optimistic for incidents unlike these 14 scenarios. Each change is a general rule, not a fix for one item:

| Run | Change | Claims | Grounded-claim rate | Recall | Latency mean (s) |
|---|---|---|---|---|---|
| 1 | Prompt with rules and a worked example (above) | 104 | 86.5% | 76% | 22.4 |
| 2 | Prompt: state `checks[0].detail` (observed against expected) and `incident.root_cause` when given (D-043) | 98 | 92.9% | 87% | 22.1 |
| 3 | Eval set: each root cause now matches its scenario (D-044); prompt unchanged | 96 | 89.6% | 84% | 22.3 |
| 4 | Prompt: "N of M rows" only with `failed_rows` (the checker rule of D-045, stated to the model) | 99 | 87.9% | 82% | 29.4 |
| **Final** | **Run 3's configuration (run 4's prompt line reverted: it did not help and was slower)** | **96** | **89.6%** | **84%** | **22.3** |

Checker changes made along the way (runs re-checked with each): whole-list cites accepted (D-040; it had dropped 15 correct claims), and the "N of M rows" rule (D-045). Rates in this table are all re-checked with the final checker.

## Manual review of meaning

Grounding is mechanical: a claim can cite the right facts and still mislead. All kept claims of run 2 (97) were read:

* **6 misleading claims**, all one pattern: a share of rows for a check that counts no failing rows, built from `rows_valid` or `rows_in` ("anomaly … failed for 0 of 107 rows"; "tel_batch_volume failed for 0 of 0 rows" for an hour with no delivery; "0 of 0 rows" for all three hours when the third had 649). The checker now drops this pattern (D-045), and run 4's prompt tells the model.
* **1 wrong direction:** "649 of 649 rows … (below threshold)" for a volume above the 20–250 range. Since the post-v1.0 change below, direction words are checked as well.
* Everything else (91 claims) was accurate: rule, asset, batch, counts, state, root cause and downstream assets as the facts give them.

The final configuration's 86 kept claims were read as well: all accurate, one slightly loose ("1 missing row" for an unknown engine serial). Its 10 dropped claims: 7 "N of M rows" for checks without failing rows, 2 numbers not in the cited facts ("in the past 24 hours", an observed value cited without its field), 1 rule name cited without `incident.rule`.

**Known limit (completeness):** when the dropped claim was the one saying what failed, the shown summary has only state, root cause and downstream assets: 6 of 28 items (E02, E10, E16, E20, E21, E24). The incident page always shows the rule and asset above the summary, and recall reports the gap. The model does not follow the written row-share rule (run 4); a larger model or a worked example per check kind is the next thing to try. *Resolved after v1.0 by worked examples per check kind (below): 28 of 28 items.*

Determinism: re-running 3 items of the final configuration gave identical claims.

## After v1.0: direction words (2026-12-28)

The grounding check gained rule 6: a claim that cites a check's `observed`, `threshold` or `detail`
and says "above", "exceeds", "below", "fewer than" (and similar) must agree with the numbers. A
number threshold is compared as a number; a range (`[low, high]` or `{lower, upper}`) needs the
observed value outside it on that side. Claims with both directions, or comparing with the median,
are not judged; "over" is not a direction word ("over the last 24 hours").

| Check | Result |
|---|---|
| Every saved claim re-checked (v1.0 final run, 96 claims; three-model run 1, 306 claims) | 1 flagged: the known "649 of 649 rows … (below threshold)" for a volume above 20–250. No other claim changes |
| Live run, `qwen3:4b`, same 28 items ([outputs](../../evaluation/ai/results/2026-12-28-qwen3-4b-direction-check.json)) | 96 claims, **89.6%** grounded, 0% fallback, recall 83%, latency 13.6 s mean. Rule 6 drops the same claim, which the row-share rule already dropped, so the rate is unchanged |

So the rule closes the gap from the manual review without dropping any accurate claim; it does
not raise the rate, because the one wrong-direction claim seen so far was also caught another way.
23 of the 28 items produced the same text as the v1.0 run; 5 differ slightly (same settings,
temperature 0), hence recall 83% against 84%.

## After v1.0: a worked example per check kind (2026-12-28)

The v1.0 prompt had one worked example, a row rule ("12 of 300 rows"). The model copied it for
checks that count no rows ("0 of 107 rows" for an anomaly), the grounding check dropped those
claims, and 6 of 28 summaries lost the claim saying what failed. The prompt now shows one
what-failed claim per check kind, on fictional facts: a row rule, a volume SLA without a detail
(observed against threshold), a freshness SLA and an anomaly (both quoting `checks[0].detail`)
and a schema finding. It also says that a detail, when given, is the way to say what failed, and
that a freshness value is an age in hours. A unit test runs every example through the grounding
check, so the prompt cannot teach a claim the checker drops (it caught one: "blocked" is a state
word no cited fact held).

| Run | Change | Claims | Grounded-claim rate | Recall | Items with "what failed" | Latency mean (s) |
|---|---|---|---|---|---|---|
| v1.0 final | (above) | 96 | 89.6% | 84% | 22 / 28 | 22.3 |
| Rule 6 only | Direction check (no prompt change) | 96 | 89.6% | 83% | 22 / 28 | 13.6 |
| Attempt 1 | Examples for rule, SLA, anomaly-or-detail, schema | 100 | 99.0% | 95% | 28 / 28 | 20.6 |
| **Final** | **Attempt 1 + a freshness example, "use the detail", "freshness is hours"** | **99** | **96.0%** | **92%** | **28 / 28** | **23.6** |

**Manual review of meaning.** Attempt 1 had the best rate but was **not kept**: reading its 99
kept claims found 6 grounded but misleading ones, all on freshness incidents ("tel_freshness
failed: 6.051 events arrived, above the expected 2", where 6.051 is the age in hours). The model
had copied the volume example. The final run's 95 kept claims were all read and are accurate:
freshness now quotes its detail ("newest event_time = … as of …"), volume says "649 rows arrived,
above the expected 20 to 250", anomalies and schema findings quote their details, and states, root
causes and downstream assets match the facts. Its 4 dropped claims were rightly dropped: two "no
delivery … (observed: 0 rows)" citing no fact with the 0, one "no delivery" state not in the cited
facts, and one "3 consecutive batches" (a number the facts do not hold).

Latency rose with the longer prompt (23.6 s mean against 22.3 s at v1.0; the 13.6 s run was a
quieter machine). Outputs: [final](../../evaluation/ai/results/2026-12-28-qwen3-4b-kind-examples.json),
[attempt 1](../../evaluation/ai/results/2026-12-28-qwen3-4b-kind-examples-attempt1.json).

## Live check in the UI

API and Streamlit on the demo store (`make demo`), a DQ-06 chaos injection to open incidents, then **Summarise with the local model** pressed on three incidents in a real browser (Playwright): model summaries shown after 19.6 s (open high incident), 15.5 s (open medium anomaly incident) and 17.5 s (resolved incident), no error boxes, each claim with its "Grounded in" fields; one claim was dropped on the resolved incident and counted on the page.

## Memory (NFR-04, T-NFR-002)

Sampled every 2 s with `footprint` (physical footprint, compressed memory included) and Ollama's `/api/ps` (model weights and KV cache in unified memory):

| While | Pactline processes | Ollama | Model (`/api/ps`) | Peak total | Limit |
|---|---|---|---|---|---|
| `pactline ai eval` (28 summaries) | 78 MB | 33 MB | 2,763 MB | **2.87 GB** | 6.5 GB |
| Live UI: API + Streamlit + 3 summaries | 483 MB | 30 MB | 2,763 MB | **3.28 GB** | 6.5 GB |

Pass. Add the Stage 3 pipeline peak (1.7 GiB) for a load running during a summary: about 5.1 GB, still under 6.5 GB. The machine's own use (all apps, measured from `vm_stat`) peaked at 6.9 GB of 8 GB during these runs, mostly the editor and browser. With `keep_alive 0s` the model takes no memory between summaries.
