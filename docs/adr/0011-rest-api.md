# ADR-0011: REST API: FastAPI on the metadata store, API key for writes, one data layer for PostgreSQL and SQLite

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related requirements:** FR-02, FR-17, FR-18, FR-22, NFR-07

## Context
Stage 6 gives the UI (Stage 8) and scripts one way to read contracts, runs, quarantine, incidents and lineage, and to act on them (register a contract, replay or discard a batch, acknowledge or resolve an incident). The project runs on one laptop at $0 and must also run as a read-only demo on SQLite (ADR-0003, Stage 10). Stage 6 decisions A–D were approved by the owner before the work started.

## Decision
- **FastAPI** app (`pactline.api.app.create_app`) served by uvicorn (`pactline serve`, `make api`), versioned under `/api/v1`, with its OpenAPI document published at `/api/v1/openapi.json`.
- **One data layer** (decision A): SQLAlchemy 2 models and one Alembic migration serve PostgreSQL 16 (local runs, CI) and SQLite (unit tests, `make demo`). PostgreSQL-only parts (roles, grants, the PL/pgSQL trigger) are created only there and have integration tests. SQLite migrates on first use; PostgreSQL migrates only through `pactline db upgrade`, and the app refuses a store that is behind.
- **Auth** (decision C): the API binds to 127.0.0.1. Read routes need no key; write routes need `X-API-Key`, compared with `PACTLINE_API_KEY` by `hmac.compare_digest`: 401 when missing, 403 when wrong or when no key is configured. Demo mode (write routes not mounted) is Stage 10.
- **Shapes**: every error is `{"error": {"code", "message", "details"}}`; validation errors are 422 with field paths; lists use an id cursor (`limit` 1–200); quarantined rows are capped at 100.
- **Incidents** (decision B): a replay that clears every quarantined row behind an incident resolves it; a later passing run only adds `passed_again`; otherwise people resolve them.
- `POST /chaos/{scenario}` and alert delivery are Stage 8 (decision D); the `alert` table and per-run metrics exist now.

## Alternatives considered
| Option | Why not |
|---|---|
| Flask / Django REST | No generated OpenAPI from types (Flask) or too heavy for a single-laptop service (Django) |
| GraphQL | One more query language for a small, fixed set of resources; REST is what the UI and curl need |
| Raw SQL per database | Two code paths for PostgreSQL and SQLite; the models and one migration keep them identical and testable |
| OAuth / JWT | Needs an identity provider; a single local operator needs only a shared write key |
| Offset pagination | Pages shift while runs are being written; an id cursor is stable |

## Consequences
- The UI and any script use the same documented routes; Schemathesis fuzzes every route from the OpenAPI document in the unit tests (no 5xx, responses match the schema).
- SQLite does not enforce `VARCHAR` lengths or time zones: tests check value lengths and the store returns UTC timestamps on both databases.
- The API writes the warehouse when it replays or discards, so it can collide with a running pipeline: a locked DuckDB file is a `503 warehouse_busy`, never a 500. The single-writer rule of ADR-0002 still holds.
- Rotating the write key means editing `.env` and restarting the API.
