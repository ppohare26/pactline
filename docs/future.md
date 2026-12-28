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
