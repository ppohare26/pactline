# Requirements traceability matrix

Every requirement maps to at least one test in the [master test plan](master-test-plan.md). This table is checked automatically by `scripts/check_traceability.py`: each requirement in [requirements.md](../requirements.md) must appear here, and each test ID here must exist in the test plan.

Status values: **designed** (test case written, not implemented) · **executed** (implemented and run; result in the stage QA report).

| Requirement | Tests | Stage | Status |
|---|---|---|---|
| FR-01 | T-CON-001, T-CON-002, T-CON-003, T-CON-004, T-CON-005, T-CON-006, T-PAR-001 | 1, 3 | executed (Stage 3): T-CON-001…006 pytest; T-PAR-001 parity 56/56 |
| FR-02 | T-CON-007, T-CON-008 | 3, 6 | executed: T-CON-007 (Stage 3, file store; since the cleanup before v1.0.0, version rules and checksums only, the store being the one registry); T-CON-008 (Stage 6: store, CLI, API, PostgreSQL trigger) |
| FR-03 | T-DIFF-001…016, T-DIFF-017, T-GATE-001…016 | 3, 7 | executed: T-DIFF (Stage 3, plus BC-17); T-GATE (Stage 7: CI gate, objective O1) |
| FR-04 | T-DRAFT-001, T-DRAFT-002, T-CLI-005 | 9 | executed (Stage 9): `tests/unit/ai/test_draft.py` (T-DRAFT-001, T-CLI-005), `tests/data/test_draft_real.py` (T-DRAFT-002: 21/21 FD001 sensors match the curated contract) |
| FR-05 | T-ENG-001, T-ENG-002, T-ENG-003, T-ENG-004, T-ENG-005 | 3 | executed (Stage 3) |
| FR-06 | T-ENG-010, T-ENG-011, T-ENG-012, T-ENG-013, T-ENG-014, T-ENG-015, T-ENG-016, T-ENG-017, T-ENG-018, T-ENG-019, T-ENG-020, T-ENG-021, T-ENG-022, T-ENG-023, T-ENG-024, T-ENG-025, T-ENG-026, T-ENG-027, T-ENG-028, T-ENG-029, T-ENG-030, T-ENG-036, T-PROP-001, T-PROP-003, T-PAR-001 | 3 | executed (Stage 3); T-ENG-026 runs on real data (`make test-data`, CI job `real-data`) |
| FR-07 | T-ENG-031, T-ENG-032, T-PROP-002 | 3 | executed (Stage 3) |
| FR-08 | T-ENG-033 | 3 | executed (Stage 3) |
| FR-09 | T-ENG-040, T-ENG-041, T-ENG-042, T-CLI-004, T-PIPE-011 | 5 | executed (Stage 5): `tests/unit/engine/test_replay.py`, `tests/unit/test_cli_replay.py`, pipeline-level replay in `tests/pipeline/test_faults.py`, `make demo` |
| FR-10 | T-ENG-034, T-ENG-035, T-PROP-002 | 3, 6 | executed: T-ENG-034, T-PROP-002 (Stage 3); T-ENG-035 rollback half (Stage 3), incident half (Stage 6, SQLite and PostgreSQL) |
| FR-11 | T-PIPE-001, T-PIPE-002, T-PIPE-003, T-PIPE-010, T-ENG-028 | 3, 4 | executed (Stages 3–4): T-PIPE-001/002/003/010 in `tests/pipeline/`, `tests/unit/sources/` |
| FR-12 | T-PIPE-004, T-PIPE-005, T-PIPE-006 | 4 | executed (Stage 4); T-PIPE-006 kills a real process (SIGKILL) |
| FR-13 | T-PIPE-007 | 4 | executed (Stage 4): a 3-day backfill as one range run per job (daily, hourly) vs 75 incremental runs; identical fingerprints |
| FR-14 | T-PIPE-008, T-PIPE-009 | 4 | executed (Stage 4): 42 dbt nodes pass, synthetic and real data |
| FR-15 | T-MON-001, T-MON-002, T-ENG-036, T-PIPE-011, T-PIPE-012 | 3, 5 | executed (Stages 3, 5): T-MON-001/002 in `tests/unit/monitoring/test_sla.py`, DQ-09/DQ-10 in `tests/pipeline/test_faults.py`; Dagster `freshness`/`volume` asset checks |
| FR-16 | T-MON-003, T-MON-004, T-MON-005 | 9 | executed (Stage 9): `tests/unit/monitoring/test_anomaly.py`, `tests/unit/store/test_anomalies.py`, `tests/pipeline/test_faults.py` (T-MON-003/004); T-MON-005 study: 0.48% of clean hours ([anomaly-study.md](anomaly-study.md)) |
| FR-17 | T-MON-006, T-MON-007 | 6 | executed (Stage 6) |
| FR-18 | T-MON-008 | 6 | executed (Stage 6) |
| FR-19 | T-MON-009, T-MON-010 | 8 | executed (Stage 8): `tests/unit/store/test_alerts.py` (mock webhook server), `tests/pipeline/test_chaos.py` |
| FR-20 | T-AI-001, T-AI-002, T-AI-003, T-AI-004 | 9 | executed (Stage 9): `tests/unit/ai/test_summary.py`, `test_grounding.py`, `test_facts.py`, `tests/unit/api/test_summaries.py`, UI page tests; T-AI-003 evaluation ([ai-evaluation.md](ai-evaluation.md)) |
| FR-21 | T-CLI-001, T-CLI-002, T-CLI-003, T-CLI-004, T-CLI-005 | 3, 5, 9 | T-CLI-001…004 executed (Stages 3, 5); T-CLI-005 executed (Stage 9) |
| FR-22 | T-API-001, T-API-002, T-API-003, T-API-004, T-API-005, T-API-006, T-SEC-010 | 6, 10 | executed: T-API-001…004, 006 (Stage 6); T-API-005 and T-SEC-010 (Stage 10, `tests/unit/api/test_demo_mode.py`) |
| FR-23 | T-UI-001…005, T-UI-006, T-API-005 | 8, 10 | T-UI-001…006 executed (Stage 8, Playwright in `tests/ui`, AppTest in `tests/unit/ui`); T-API-005 executed (Stage 10): the hosted demo is read-only, every page checked in a browser ([performance report](performance-report.md#4-hosted-demo-memory-community-cloud-limit-27-gb)) |
| FR-24 | T-CHAOS-001 | 8 | executed (Stage 8): all 13 scenarios through the API (`tests/pipeline/test_chaos.py`); CLI path in `tests/pipeline/test_faults.py` |
| FR-25 | T-EXP-001 | 9 | executed (Stage 9): `tests/unit/ai/test_rul.py`, `tests/data/test_rul_real.py`; full run RMSE +0.21 without enforcement ([rul-experiment.md](rul-experiment.md)) |
| NFR-01 | T-NFR-008 | 10 | executed (Stage 10): no paid service, trial or card ([Stage 10 QA report](stage-10-qa-report.md#5-nfr-01-cost-audit-t-nfr-008)); Stage 11: nothing runs on a schedule (Dependabot removed; Dagster schedules stopped by default, `test_schedules_are_stopped_by_default`) |
| NFR-02 | T-NFR-007 | 2, 10 | T-NFR-007 executed locally in Stage 2; CI Compose job since Stage 6 (UI added in Stage 8) |
| NFR-03 | T-NFR-001 | 3, 10 | executed: 86.7 s (Stage 3); Stage 10 median 95.2 s over 4 runs, one at 156.6 s on a swapping machine ([performance report](performance-report.md)) |
| NFR-04 | T-NFR-002 | 3, 9, 10 | executed: without the model peak 1.7 GiB (Stage 3), 1.9 GiB engine and 915 MB whole stack (Stage 10, [performance report](performance-report.md#3-nfr-04-peak-memory-t-nfr-002)); with `qwen3:4b` generating summaries (Stage 9) peak 3.28 GB, API + UI + Ollama ([ai-evaluation.md](ai-evaluation.md)) |
| NFR-05 | T-PIPE-002, T-PIPE-005, T-PIPE-006, T-PROP-003 | 3, 4 | executed (Stages 3–4) |
| NFR-06 | T-NFR-006 | 4 | executed (Stage 4) |
| NFR-07 | T-CON-005, T-CON-006, T-SEC-001, T-SEC-002, T-SEC-003, T-SEC-004, T-SEC-005, T-SEC-006, T-SEC-007, T-SEC-008, T-SEC-009, T-SEC-010, T-API-003 | 1–6, 10 | executed: T-CON-005, T-CON-006, T-SEC-001…007 (Stages 1–3); T-SEC-008, T-API-003 (Stage 6); T-SEC-007, T-SEC-009, T-SEC-010 (Stage 10, [security report](security-report.md)) |
| NFR-08 | T-NFR-005 | 2 | executed (Stage 2) |
| NFR-09 | T-NFR-004 | 3 | executed (Stage 3); gate enforced in CI |
| NFR-10 | T-NFR-003 | 10 | executed (Stage 10): fresh clone to the first demo incident in 2 min 4 s with a cold cache ([performance report](performance-report.md#5-nfr-10-clone-to-first-demo-incident--15-minutes-t-nfr-003)) |
| NFR-11 | T-UI-006 | 8 | executed (Stage 8): every status shown as icon plus word; no colour-only signal |

## Data-quality scenarios → tests

See the scenario table in the [test plan §3](master-test-plan.md#3-data-quality-and-chaos-scenarios); every DQ scenario lists at least one test ID, also checked by the script.
