# Security policy

Pactline is a personal portfolio project and runs locally; there is no hosted service holding user data.

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** (Security tab → *Report a vulnerability*) instead of a public issue. Expect an acknowledgement within a week.

## Practices

- No secrets in git: `.env` is ignored; gitleaks runs in pre-commit and in CI over the full history.
- Dependencies are locked (`uv.lock`), audited with pip-audit in CI (and `make security`), and updated by hand: nothing updates them on a schedule (Dependabot ran during the build and was removed at v1.0.0). A known vulnerability with **no released fix** can be accepted only in [`security/accepted-vulnerabilities.toml`](security/accepted-vulnerabilities.toml), with a reason why Pactline is not exposed and a review date within about a month. `scripts/audit_dependencies.py` fails the build again as soon as a fix is published, the review date passes or the installed version changes.

### Accepted vulnerabilities

| Package | Advisories | Since | Review by | Why Pactline is not exposed |
|---|---|---|---|---|
| orjson 3.13.0 (via dagster-dbt) | GHSA-8w9h-qcf8-jg86, GHSA-gxwc-9pfr-x84p, GHSA-xx49-6mph-j9xm, GHSA-x24x-6cph-g679 | 2026-12-11 | 2027-01-11 | No fix released. Only dagster-dbt calls orjson, and only `loads` on dbt artifacts generated locally from this repository; Pactline never calls `dumps` and never passes untrusted JSON to orjson (D-017) |
- Static analysis with bandit and ruff's security rules.
- Contract-driven SQL: identifiers are validated and quoted, values are bound as parameters, and custom SQL rules run read-only (see [the rule compilation spec](docs/specs/rule-compilation.md#6-security-of-compiled-sql-nfr-07-dq-15)).
