## What and why

<!-- One or two sentences. Link the stage or issue. -->

## Requirements / tests

- Requirements: <!-- FR-xx, NFR-xx -->
- Tests added or changed: <!-- T-XXX-nnn -->

## Checklist

- [ ] `make check` passes locally (lint, types, tests, design checks)
- [ ] Integration tests pass if the change touches the database (`make up && make test-integration`)
- [ ] Docs updated (requirements, ADR, traceability matrix) if behaviour or scope changed
- [ ] No secrets, data files or DuckDB files committed
- [ ] Contract changes: version bumped correctly (major for breaking changes, see docs/contracts.md)
