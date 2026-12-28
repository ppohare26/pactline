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
| pillow 13.0.0 (via Streamlit) | CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9) | 2026-12-21 | 2027-01-21 | No fix released. A crash in `PIL.ImageMath` reachable only with a crafted 32-bit signed TIFF; Pactline never imports PIL, never decodes images and has no upload control, and Streamlit does not use ImageMath (D-047) |
- Static analysis with bandit and ruff's security rules.
- Contract-driven SQL: identifiers are validated and quoted, values are bound as parameters, and custom SQL rules run read-only (see [the rule compilation spec](docs/specs/rule-compilation.md#6-security-of-compiled-sql-nfr-07-dq-15)).
