# Future work (outside v1.0 scope)

Ideas land here instead of in the v1.0 requirements, to protect the frozen scope.

| Idea | Why deferred |
|---|---|
| Retroactive quarantine of already-published silver rows when a sequence fault is detected late | Needs versioned silver and consumer notification; v1 reports affected ranges in the incident instead |
| S3-compatible landing store (SeaweedFS or Garage) | No functional gain on one laptop; `fsspec` keeps it a config change ([ADR-0005](adr/0005-local-filesystem-via-fsspec.md)) |
| Streaming validation (Kafka / Redpanda) | Different runtime model; v1 is micro-batch |
| Snowflake / Databricks SQL dialects | Requires accounts; the compiler isolates dialect functions for later |
| Multi-tenant auth / RBAC | Single-user portfolio project |
| Contract marketplace / catalogue integration | Out of scope |
| Learned (not configured) regime clustering for conditional ranges | v1 uses declared regime cases |
| Summaries that always say what failed: a worked example per check kind, a held-out evaluation set, or a larger model | `qwen3:4b` reaches 89.6% grounded claims; on 6 of 28 items the claim saying what failed is dropped ([evaluation](qa/ai-evaluation.md)). Larger models do not fit the 8 GB budget beside the pipeline |
| Direction words in the grounding check ("above", "below" a threshold) | Needs the check's comparison in the facts; today such a claim is only caught when it also breaks another rule |
| One shared sort for the sequence rules (stuck value, rate of change, monotonic cycle) | Window functions are 85% of evaluation and spill ~18 GB at 2M rows under the 1.5 GB cap; NFR-03 passes (median 95 s), so not needed yet ([performance report](qa/performance-report.md#2-engine-profile)) |
