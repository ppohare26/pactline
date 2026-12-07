# Stage 1 QA report: requirements finalization and detailed design

**Date:** 2026-12-06 · **Branch:** `stage-1-design` · **Recommendation:** ready for owner review (see §7)

Stage 1 is design only. No application code exists yet, so the "tests" here are design checks: do the contracts validate against the official standard, do the validators catch bad input, and does every requirement trace to a test.

## 1. Deliverables

| Deliverable (from roadmap) | Location | Status |
|---|---|---|
| Frozen v1 requirements (proposal + Revision 1 merged) | [docs/requirements.md](../requirements.md) | Done |
| Architecture with sequence diagrams (run, quarantine/replay, CI gate) | [docs/architecture.md](../architecture.md) | Done |
| ADRs (first six from the proposal + four new) | [docs/adr/](../adr/README.md) | Done (10) |
| 4 sample ODCS contracts | [contracts/](../../contracts/) | Done |
| Rule-to-SQL compilation spec | [docs/specs/rule-compilation.md](../specs/rule-compilation.md) | Done |
| ER diagrams (warehouse gold + metadata store) | [docs/data-model.md](../data-model.md) | Done |
| Contract authoring guide + breaking-change rules | [docs/contracts.md](../contracts.md) | Done |
| Data sources | [docs/data-sources.md](../data-sources.md) | Done |
| Master test plan with acceptance criteria | [master-test-plan.md](master-test-plan.md) | Done (125 test IDs, 19 DQ scenarios) |
| Requirements traceability matrix | [traceability-matrix.md](traceability-matrix.md) | Done |
| Pactline rule extension schema | [schemas/pactline/](../../schemas/pactline/pactline-rule-v1.schema.json) | Done (extra) |

## 2. Automated checks

Commands (Python 3.12+ with `pyyaml` and `jsonschema`; Stage 2 will pin these with `uv`):

```bash
python3 scripts/validate_contracts.py
python3 scripts/check_traceability.py
```

| Check | Result |
|---|---|
| T-CON-001: 4 contracts vs official ODCS v3.2.0 schema + Pactline extension schema + lint | **4 passed, 0 failed** |
| Traceability: 25 FR + 11 NFR → tests; 19 DQ scenarios → tests | **0 gaps** |

Run on: macOS, Python 3.13.1, jsonschema 4.23.0, PyYAML 6.0.2.

### Totals

| Passed | Failed | Skipped | Not executed |
|---|---|---|---|
| 2 automated checks + 12 negative checks (below) | 0 | 0 | All other 125 designed test IDs (scheduled for Stages 2–10) |

## 3. Negative checks (does the validator actually reject bad input?)

Ten deliberately broken copies of the telemetry contract were run through `validate_contracts.py`; then two gaps were injected into the traceability matrix. Run manually this stage; Stage 3 turns them into pytest cases.

| # | Mutation | Expected | Result |
|---|---|---|---|
| N1 | `apiVersion: v9.9.9` | Rejected (ODCS + lint) | Rejected, exit 1 |
| N2 | Unknown property field `nullable` | Rejected with path | Rejected: `schema/0/properties/0: … 'nullable' was unexpected` |
| N3 | Top-level `id` removed | Rejected | Rejected: `'id' is a required property` |
| N4 | `ruleType: bogus` | Rejected by extension schema | Rejected |
| N5 | Stuck-value rule on constant channel T2 | Rejected by lint | Rejected with explanation |
| N6 | Misspelt column `cylce` in a rule | Rejected by lint | Rejected |
| N7 | FK to non-existent column | Rejected by lint | Rejected |
| N8 | Duplicate rule id | Rejected by lint | Rejected |
| N9 | Column `cycle; DROP TABLE x` | Rejected before any SQL | Rejected by extension schema **and** lint |
| N10 | `logicalType: int` | Rejected | Rejected with allowed values listed |
| N11 | FR-13 removed from matrix | Gap reported | Reported, exit 1 |
| N12 | Matrix cites undefined test `T-MON-099` | Gap reported | Reported, exit 1 |

One cosmetic issue found and fixed during this run: the ODCS schema reported N2 twice (two `allOf` branches); messages are now de-duplicated.

## 4. Manual review (QA-role design review)

| Area | Finding | Action |
|---|---|---|
| Reconciliation | Proposal's invariant ignores deduplicated rows → false critical incidents on every duplicate batch | **D-001 (High)**: fixed in design |
| Scenario coverage | Revision 1 renumbering dropped the type-change scenario | **D-002 (Medium)**: restored as DQ-19 |
| Standard drift | `dataProduct` deprecated in ODCS 3.1+ | **D-003 (Low)**: moved to `customProperties` |
| Breaking-change rules | Proposal did not classify "add an error-severity rule" | Classified as breaking (BC-08): it can quarantine previously valid rows |
| Sequence rules across batches | Proposal didn't say how windows see earlier batches | Carry-in context rows defined (spec §4.2), with a stated limitation (no retroactive quarantine) |
| Contract ranges | Sensor ranges are design-time envelopes, not measured | Marked `calibrationStatus: provisional`; re-derived by profiling in Stage 3 |

Full details in the [defect log](defect-log.md). **Open Critical: 0 · Open High: 0.**

## 5. Assumptions and risks to confirm in later stages

1. **Sensor ranges and T2 regime values** in `engine_telemetry` are informed estimates of C-MAPSS behaviour, not measurements. Stage 3 profiles the real files and re-versions the contract. Some rows may fail the provisional ranges until then; that's expected.
2. **Constant-by-design channels** (sensors 1, 5, 6, 10, 16, 18, 19) follow commonly reported FD001 behaviour; T-ENG-026 verifies it on real data.
3. **Volume ranges** (`rowCount` 60–250 per hourly batch) depend on the gateway simulator's schedule; calibrated in Stage 4.
4. The ODCS schema is pinned to v3.2.0 (SHA-256 `015669375144f70d5b961dcfa0fdaad4a7f6c07e4cead34bd57402e5d466762d`, copied 2026-12-06).

## 6. Not done in this stage (by design)

- No Python package, CI workflow, Docker or Makefile; those are Stage 2.
- The Step 7 items the proposal listed (repository name, license, branching and commit conventions) were settled by creating `ppohare26/pactline`. This branch proposes: **MIT license**, `main` protected, one branch and PR per stage (`stage-N-<topic>`), and Conventional Commits (`docs:`, `feat:`, `fix:`, `test:`, `chore:`). Change any of these in review if you prefer otherwise.

## 7. Sign-off

| Gate criterion | Met? |
|---|---|
| Contracts validate against the official ODCS JSON Schema | Yes |
| Every FR maps to at least one test | Yes (checked by script) |
| No open Critical/High defects | Yes |
| Owner approves the design docs | **Pending your review** |

**Recommendation:** approve Stage 1 and merge the PR, then start Stage 2. If you change any requirement, the traceability check is re-run before merge.
