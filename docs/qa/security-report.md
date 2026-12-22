# Security report (Stage 10)

Scope: the code at the end of Stage 10, the three GitHub workflows, the dependencies and the hosted
demo with its snapshot. Reviewed and tested 2026-12-22. Related: NFR-07, [SECURITY.md](../../SECURITY.md),
[ADR-0015](../adr/0015-hosted-demo-snapshot.md).

## 1. Threat model

| Surface | Who can reach it | Assets at risk | Main threats | Controls |
|---|---|---|---|---|
| **Hosted demo** (Streamlit Community Cloud, public link) | Anyone on the internet | Availability of the one shared process (~2.7 GB); the demo's integrity | Denial of service through input; tampering with what the demo shows; using the demo to write | No write route mounted (404, T-API-005); chaos and model off; no key in the process; the only free-text input reaching the API is the draft YAML for `diff` (D-049, D-050 fixed); snapshot pinned by SHA-256 in git |
| **Local API** (`pactline serve`, 127.0.0.1 by default) | The owner; anything on the machine | Contracts, incidents, quarantined rows | Unauthorised writes; injection; crashes from bad input | API key for every write (`hmac.compare_digest`); bounded ids, cursors, query strings and bodies (1 MB YAML); Schemathesis fuzzing (T-API-004); Pydantic validation; parameterised values and quoted identifiers |
| **Contract engine** | Contract authors (pull requests) | The warehouse | SQL injection through identifiers or values; writes through `sql` rules | Identifiers validated by lint and quoted; values bound as parameters; read-only sandbox for `sql` rules (T-SEC-001…005) |
| **CI and release workflows** | Pull-request authors; whoever controls an action's tag | The repository token, the demo-snapshot release | A moved action tag running new code; token theft through artifacts; script injection | Every action pinned to a commit SHA, images by digest; `persist-credentials: false`; least-privilege `permissions`; no `pull_request_target`; zizmor in CI |
| **Snapshot pipeline** | The owner (manual workflow) | Privacy (paths, names, secrets in published files) | Publishing local paths, secrets or model output | Builder audit refuses absolute local paths and stored model summaries; manifest of SHA-256s; extraction with the tarfile `data` filter; gitleaks and a pattern scan on the snapshot (§3) |
| **Dependencies** | Upstream maintainers | Everything | Known vulnerabilities; typosquats | `uv.lock` with hashes; pip-audit with time-limited, reasoned exceptions; Dependabot during the build, removed in Stage 11; updates are now by hand |

## 2. Tool results

| Tool | Scope | Result |
|---|---|---|
| gitleaks 8.30.1 | Full git history (2.5 MB) | No leaks |
| bandit | `src`, `scripts`, `app` | No issues (every `nosec` carries its reason) |
| pip-audit (`scripts/audit_dependencies.py`) | Locked environment; `app/requirements.txt` is a subset at the same versions | No vulnerabilities outside the accepted pillow CVE-2026-137940 (D-047, review by 2027-01-21) |
| zizmor 1.33.1, auditor persona | All three workflows | **Before:** 21 High (unpinned actions), 6 Low (credentials persisted by checkout), plus an unpinned service image and a template expansion in a script, shown only by the auditor persona (D-051). **After:** no findings. Now part of `make security` and the CI security job |

## 3. Reviews and tests

| Check | How | Result |
|---|---|---|
| Demo mode write routes | `tests/unit/api/test_demo_mode.py`: every write route with a valid key; OpenAPI of demo and local apps | 404 for all six (including the two that share a path with a read, which would otherwise be 405); absent from OpenAPI; validate and diff stay; the local app is unchanged |
| YAML alias bomb on the public routes | ~480-byte document with 9 levels of aliases (10^9 values) to `/contracts/validate` and `/contracts/diff` in demo mode | **Before:** 7 levels took 1 s and 383 MB; 9 levels ran past a 90 s timeout and was killed (**D-049, High**). **After:** refused in 0.08 s ("aliases are not allowed"), memory flat |
| Deeply nested YAML | 5,000 nested brackets (~10 KB) | **Before:** HTTP 500 (`RecursionError`, **D-050, Medium**). **After:** "not valid YAML: nested too deeply" |
| Large contracts | 130 KB and 360 KB valid contracts through validate and diff | 0.6 s and 1.4 s; linear; at the 1 MB cap about 4 s. Accepted |
| API key check | Code review of `require_key` | Constant-time comparison; 401 without a key, 403 with a wrong one or none configured |
| SQL built from strings | Review of every f-string statement in `api`, `store`, `engine` (70 sites) | Identifiers come from validated contracts and are quoted (`q()`); values are bound parameters; the API's only DuckDB access is read-only. No change needed |
| HTML in the UI | Search for `unsafe_allow_html`, `st.html`, components | None. Markdown f-strings render through Streamlit's sanitiser; in the demo their data comes from the snapshot |
| Snapshot contents | gitleaks on the unpacked snapshot; pattern scan of both stores for emails, private IPs, home paths, the owner's names, webhook URLs, key prefixes | Nothing found |
| Snapshot integrity | `tests/unit/test_demo_snapshot.py` | A tarball whose SHA-256 is not pinned is refused before unpacking; links out of the folder, unexpected files and changed files are refused; an oversized download stops at 200 MB; the pin must be `https` |
| Workflow permissions | Review | `ci.yml` and `contract-gate.yml`: `contents: read`. `demo-snapshot.yml`: `permissions: {}` at the top, `contents: write` for its one job, `workflow_dispatch` only |
| Secrets in the hosted demo | Review of `demo_settings` | `api_key=None`; webhook unset; a stray `.env` is ignored (`_env_file=None`) |

## 4. Findings

| ID | Finding | Severity | Status |
|---|---|---|---|
| D-049 | A ~500-byte YAML alias bomb pinned the process (public on the hosted demo) | High | Fixed before release of the demo |
| D-050 | Deeply nested YAML answered 500 | Medium | Fixed |
| D-051 | Workflows: unpinned actions and image, persisted checkout credentials, template expansion in a script | Medium | Fixed |
| D-047 | pillow CVE-2026-137940, no fix released (also installed by the hosted demo, through Streamlit) | Medium | Accepted until 2027-01-21: the demo has no upload and never decodes an image |

**No open Critical or High findings.**

## 5. Residual risks (accepted)

- **The hosted demo is one shared process.** A visitor can still make it work: a 1 MB contract
  through `diff` costs about 4 s of CPU. Community Cloud restarts a crashed app; the demo holds no
  state, so a restart loses nothing.
- **Root cause text is shown as Markdown** in the local UI. Only someone holding the API key can
  write it, so the owner could put a link there; in the demo nobody can write it.
- **NASA and Open-Meteo** are fetched over HTTPS; C-MAPSS is checked against a pinned SHA-256,
  and the weather is validated by its contract like any other source.
