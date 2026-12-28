# Roadmap and stage status

Effort in focused days (~6 h). Every stage starts with a plan for owner approval and ends with the QA gate in the [master test plan](qa/master-test-plan.md#1-scope-and-approach).

**Milestones:** `v0.1.0` MVP = Stages 1–5 · `v0.5.0` usable platform = Stages 6–8 · `v1.0.0` = Stages 9–11 (released 2026-12-25) · `v1.1.0` = improvements after v1.0 ([release QA](qa/release-v1.1.0-qa-report.md))

| Stage | Scope | Estimate | Status |
|---|---|---|---|
| 1 | Requirements finalization and detailed design | 2–3 d | **Done** ([QA report](qa/stage-1-qa-report.md)) |
| 2 | Repository and development environment (uv, ruff, mypy, pytest, pre-commit, gitleaks, CI, Postgres container, Makefile) | 2 d | **Done** ([QA report](qa/stage-2-qa-report.md)) |
| 3 | Contract engine core (FR-01–03, 05–08, 10, 21) + sequence and conditional rules; benchmark | 10–12 d | **Done** ([QA report](qa/stage-3-qa-report.md)) |
| 4 | Gateway simulator, ingestion pipelines, medallion layers, dbt star schema | 9–11 d | **Done** ([QA report](qa/stage-4-qa-report.md)) |
| 5 | Runtime enforcement, quarantine/replay, SLAs → `v0.1.0` | 5–6 d | **Done** ([QA report](qa/stage-5-qa-report.md)) |
| 6 | Metadata store and API | 7–8 d | **Done** ([QA report](qa/stage-6-qa-report.md)) |
| 7 | CI breaking-change gate | 3 d | **Done** ([QA report](qa/stage-7-qa-report.md)) |
| 8 | Streamlit UI, alerts, Chaos Lab → `v0.5.0` | 7–8 d | **Done** ([QA report](qa/stage-8-qa-report.md)) |
| 9 | AI: anomalies, summaries, drafting, RUL experiment | 7–8 d | **Done** ([QA report](qa/stage-9-qa-report.md)) |
| 10 | Hardening, performance, security, hosted demo | 4–5 d | **Done** ([QA report](qa/stage-10-qa-report.md)) |
| 11 | Documentation, `v1.0.0`, career assets | 4–5 d | **Done** ([QA report](qa/stage-11-qa-report.md); [release](qa/release-v1.0.0-qa-report.md)) |

Total: ~62–74 focused days.
