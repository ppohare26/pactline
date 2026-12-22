# ADR-0006: Local LLM through native Ollama

- **Status:** Accepted
- **Date:** 2026-12-06
- **Related requirements:** FR-04, FR-20, NFR-01, NFR-07

## Context
AI features (incident summaries, contract drafting) must cost $0, need no API keys, and must not send data anywhere.

## Decision
Use **Ollama as the native macOS app** (Metal GPU) with a small open model (about 1–4B parameters, 4-bit), chosen in Stage 9 by evaluation against a labelled set. Prompts contain **structured run metadata only**, never data rows; output must validate against a JSON schema; every claim must cite a metadata field; a deterministic template is the fallback.

## Alternatives considered
| Option | Why not |
|---|---|
| Hosted LLM APIs | Cost, keys to manage, data leaves the machine. |
| Ollama in Docker | No GPU access on macOS; several times slower on CPU. |

## Consequences
- Summary quality is limited by small models; results are reported as measured (FR-20).
- The hosted demo shows template summaries built at read time, not pre-generated ones ([ADR-0015](0015-hosted-demo-snapshot.md), Stage 10).
