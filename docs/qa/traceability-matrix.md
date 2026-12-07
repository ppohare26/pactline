# Requirements traceability matrix

Every requirement maps to at least one test in the [master test plan](master-test-plan.md). This table is checked automatically by `scripts/check_traceability.py`: each requirement in [requirements.md](../requirements.md) must appear here, and each test ID here must exist in the test plan.

Status values: **designed** (test case written, not implemented) · **executed** (implemented and run; result in the stage QA report).

| Requirement | Tests | Stage | Status |
|---|---|---|---|
| FR-01 | T-CON-001, T-CON-002, T-CON-003, T-CON-004, T-CON-005, T-CON-006, T-PAR-001 | 1, 3 | T-CON-001…005 executed in Stage 1, automated as pytest in Stage 2; rest designed |
| FR-02 | T-CON-007, T-CON-008 | 3, 6 | designed |
| FR-03 | T-DIFF-001…016, T-DIFF-017 | 3 | designed |
| FR-04 | T-DRAFT-001, T-DRAFT-002, T-CLI-005 | 9 | designed |
| FR-05 | T-ENG-001, T-ENG-002, T-ENG-003, T-ENG-004, T-ENG-005 | 3 | designed |
| FR-06 | T-ENG-010, T-ENG-011, T-ENG-012, T-ENG-013, T-ENG-014, T-ENG-015, T-ENG-016, T-ENG-017, T-ENG-018, T-ENG-019, T-ENG-020, T-ENG-021, T-ENG-022, T-ENG-023, T-ENG-024, T-ENG-025, T-ENG-026, T-ENG-027, T-ENG-028, T-ENG-029, T-ENG-030, T-ENG-036, T-PROP-001, T-PROP-003, T-PAR-001 | 3 | designed |
| FR-07 | T-ENG-031, T-ENG-032, T-PROP-002 | 3 | designed |
| FR-08 | T-ENG-033 | 3 | designed |
| FR-09 | T-ENG-040, T-ENG-041, T-ENG-042, T-CLI-004 | 5 | designed |
| FR-10 | T-ENG-034, T-ENG-035, T-PROP-002 | 3, 6 | designed |
| FR-11 | T-PIPE-001, T-PIPE-002, T-PIPE-003, T-PIPE-010, T-ENG-028 | 3, 4 | designed |
| FR-12 | T-PIPE-004, T-PIPE-005, T-PIPE-006 | 4 | designed |
| FR-13 | T-PIPE-007 | 4 | designed |
| FR-14 | T-PIPE-008, T-PIPE-009 | 4 | designed |
| FR-15 | T-MON-001, T-MON-002, T-ENG-036 | 5 | designed |
| FR-16 | T-MON-003, T-MON-004, T-MON-005 | 9 | designed |
| FR-17 | T-MON-006, T-MON-007 | 6 | designed |
| FR-18 | T-MON-008 | 6 | designed |
| FR-19 | T-MON-009, T-MON-010 | 8 | designed |
| FR-20 | T-AI-001, T-AI-002, T-AI-003, T-AI-004 | 9 | designed |
| FR-21 | T-CLI-001, T-CLI-002, T-CLI-003, T-CLI-004, T-CLI-005 | 3, 5, 9 | designed |
| FR-22 | T-API-001, T-API-002, T-API-003, T-API-004, T-API-005, T-API-006 | 6, 10 | designed |
| FR-23 | T-UI-001…005, T-UI-006, T-API-005 | 8, 10 | designed |
| FR-24 | T-CHAOS-001 | 8 | designed |
| FR-25 | T-EXP-001 | 9 | designed |
| NFR-01 | T-NFR-008 | 10 | designed |
| NFR-02 | T-NFR-007 | 2, 10 | T-NFR-007 executed locally in Stage 2 |
| NFR-03 | T-NFR-001 | 3 | designed |
| NFR-04 | T-NFR-002 | 3, 9 | designed |
| NFR-05 | T-PIPE-002, T-PIPE-005, T-PIPE-006, T-PROP-003 | 3, 4 | designed |
| NFR-06 | T-NFR-006 | 4 | designed |
| NFR-07 | T-CON-005, T-CON-006, T-SEC-001, T-SEC-002, T-SEC-003, T-SEC-004, T-SEC-005, T-SEC-006, T-SEC-007, T-SEC-008, T-API-003 | 1–6 | T-CON-005, T-SEC-001 (lint level), T-SEC-006, T-SEC-007 executed in Stages 1–2; rest designed |
| NFR-08 | T-NFR-005 | 2 | executed (Stage 2) |
| NFR-09 | T-NFR-004 | 3 | designed |
| NFR-10 | T-NFR-003 | 10 | designed |
| NFR-11 | T-UI-006 | 8 | designed |

## Data-quality scenarios → tests

See the scenario table in the [test plan §3](master-test-plan.md#3-data-quality-and-chaos-scenarios); every DQ scenario lists at least one test ID, also checked by the script.
