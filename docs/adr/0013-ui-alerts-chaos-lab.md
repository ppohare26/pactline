# ADR-0013: Streamlit UI over the REST API, rate-limited webhook alerts, Chaos Lab as background jobs

- **Status:** Accepted
- **Date:** 2026-12-21
- **Related requirements:** FR-19, FR-23, FR-24, NFR-07, NFR-11

## Context
Stage 8 makes Pactline usable without a terminal. It needs a UI for contracts, runs, quarantine, incidents and lineage (FR-23). It also needs alerts when an incident opens or recurs (FR-19) and a Chaos Lab that injects the DQ scenarios on demand (FR-24). Everything must cost $0, run on an 8 GB M2 next to Dagster and PostgreSQL, and never expose the API key or a webhook token.

## Decision
* **The UI reaches data only through the REST API** (`src/pactline/ui/`, entry point `app/streamlit_app.py`). It has no database or warehouse connection. The API key stays in the Streamlit server process, from the environment, and never reaches the browser. In demo mode the UI client has no key, so every write control is disabled. The `pactline_readonly` database role is kept for ad-hoc SQL, not for the UI.
* **Streamlit with `st.navigation`**: pages Overview, Contracts, Runs, Quarantine, Incidents, Lineage and Chaos Lab, each with its own URL. Incident links look like `/incidents?id=N`, so an alert can link to one incident. Every status, severity and verdict is shown as an icon plus a word, never by colour alone (NFR-11).
* **Alerts are sent after the run is committed** (`store/alerts.py`), for each `opened` or `recurred` incident event. They are never sent inside the transaction, and a failure to send never fails the run. Every alert is a row with status `logged`, `sent`, `failed` or `suppressed`.
  * Channel: none configured → `log`; a Slack or Discord webhook URL → that format (`auto` infers it from the host).
  * URL: `https://` only, except `http://` to `127.0.0.1`/`localhost` for local testing. It is a `SecretStr`, never stored in the table and never logged; failures record `HTTP nnn` or the exception class only. The `httpx` and `httpcore` loggers are raised to WARNING because httpx logs request URLs at INFO (D-027).
  * Timeout 5 s and one retry; a 4xx other than 429 is not retried.
  * Rate limit: one delivered alert per incident per `PACTLINE_ALERT_COOLDOWN_MINUTES` (30) and `PACTLINE_ALERT_MAX_PER_HOUR` (20) overall; anything over the limit is stored as `suppressed`.
* **Chaos Lab is an API resource**: `POST /chaos/{scenario}` (Writer key) returns 202 with a job. The job runs in a background thread, one at a time (409 `busy` otherwise). It reloads the days the fault window covers through the same pipeline code as a real run, so the whole path — engine, quarantine, SLAs, incidents, alerts — is exercised. `GET /chaos/jobs/{id}` reports partitions, quarantined rows, blocked batches, affected engines and incident ids. Jobs live in memory (the last 50).
* **Chaos is off in demo mode and switchable**: `PACTLINE_CHAOS_ENABLED` (default on locally); in demo mode it is always off (403 `chaos_disabled`).
* **13 injectable scenarios** (DQ-04…DQ-11, DQ-16…DQ-19 and the CMMS demo). DQ-01, 02, 03, 12, 13 and 15 cannot be injected through a data fault, so the page lists the automated test that covers each; DQ-14 is the Replay button on the Quarantine page.
* **UI end-to-end tests with Playwright** (headless Chromium) against a real API and Streamlit process, as their own CI job. Page logic is also unit-tested with Streamlit's `AppTest` against the in-process API.

## Alternatives considered
| Option | Why not |
|---|---|
| UI reads PostgreSQL directly with the read-only role | Duplicates the API's queries and rules; a second credential in the UI; writes would need the app role |
| React/Next.js front end | A second toolchain and build for a portfolio project; Streamlit is Python, fast to build and enough for these pages |
| Send alerts inside the run transaction | A slow or failing webhook would hold locks or fail the load |
| Store the webhook URL on the alert row | The URL contains the token |
| Chaos through a Dagster job | Needs the Dagster daemon running; the API job is simpler, testable in-process and works with `make api` alone |
| A task queue (Celery/RQ) for chaos jobs | Needs Redis; one job at a time in a thread is enough on one machine |
| Persist chaos jobs in the store | Their results already are (runs, checks, incidents); the job itself is a short-lived view |

## Consequences
* The UI cannot do anything the API does not allow, and the API stays the single place for validation and access rules.
* Chaos jobs are lost when the API restarts; the runs and incidents they produced are not.
* A chaos job reloads whole days, so on a day that was already loaded DQ-09 shows `no_delivery` runs and volume incidents rather than a freshness breach (the earlier load's rows are still there). On a day loaded for the first time it breaches freshness as in Stage 5.
* DQ-18 needs 20 earlier cycles of the chosen engine, so it picks the engine with the most flights before the window, not the busiest one (D-028).
* Playwright adds a browser download to CI (one job, ~2 min).
