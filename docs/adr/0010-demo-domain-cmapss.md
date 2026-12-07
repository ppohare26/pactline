# ADR-0010: Demo domain: NASA C-MAPSS turbofan telemetry plus synthetic sources

- **Status:** Accepted (approved in Step 6 Revision 1, 2026-11-15; supersedes the NYC mobility domain in the original proposal)
- **Date:** 2026-12-06
- **Related requirements:** FR-06, FR-11, FR-24, FR-25

## Context
The demo data must be public or synthetic, free, realistic, and unrelated to the author's employer. It should exercise rules beyond "not null".

## Decision
Use **NASA C-MAPSS** run-to-failure trajectories (FD001–FD004; cited as Saxena & Goebel, 2008) replayed by a **telemetry gateway simulator** as hourly batches, plus synthetic **asset registry** and **work orders**, and **Open-Meteo** weather for three fictional bases. Contracts: [`contracts/`](../../contracts/). Source details: [data sources](../data-sources.md).

## Consequences
- Sequence rules (monotonic cycles, stuck sensors, spikes) and regime-conditional ranges become necessary, which is the interesting engineering.
- Constant-by-design channels must be declared so stuck-value rules don't flag them falsely.
- The raw dataset is **downloaded by script with checksum verification, never committed**.
- Every organisation, base and serial in the demo is fictional; personal laptop, personal time, personal GitHub only.
