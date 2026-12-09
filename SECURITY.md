# Security policy

Pactline is a personal portfolio project and runs locally; there is no hosted service holding user data.

## Reporting a vulnerability

Please use GitHub's **private vulnerability reporting** (Security tab → *Report a vulnerability*) instead of a public issue. Expect an acknowledgement within a week.

## Practices

- No secrets in git: `.env` is ignored; gitleaks runs in pre-commit and in CI over the full history.
- Dependencies are locked (`uv.lock`), audited with pip-audit in CI and updated by Dependabot.
- Static analysis with bandit and ruff's security rules.
- Contract-driven SQL: identifiers are validated and quoted, values are bound as parameters, and custom SQL rules run read-only (see [the rule compilation spec](docs/specs/rule-compilation.md#6-security-of-compiled-sql-nfr-07-dq-15)).
