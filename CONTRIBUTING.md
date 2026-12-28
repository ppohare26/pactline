# Contributing

## Set up (macOS, Linux or WSL2)

Prerequisites: [uv](https://docs.astral.sh/uv/), Docker Desktop (or Docker Engine), `make`, `git`. uv installs Python 3.12 for you.

```bash
git clone https://github.com/ppohare26/pactline.git && cd pactline
make setup        # Python 3.12 + dependencies + git hooks + .env with a random local DB password
make up           # PostgreSQL in Docker, then `pactline doctor`
make check        # lint, types, unit + design tests
make test-integration
```

`make help` lists every command.

On an 8 GB Mac, set Docker Desktop's memory to **2 GB** (Settings → Resources) and quit Docker Desktop when you don't need the database ([ADR-0007](docs/adr/0007-hybrid-native-dev-8gb.md)).

## Branches

- `main` holds released code; the hosted demo runs from it. It is protected: changes arrive only through a pull request from `dev`, with green CI (the Contract gate is required).
- `dev` is where work happens: commit to it directly (or to a short branch merged into `dev`). CI runs on every push to `dev`. It is protected against deletion and force-pushes.
- To release work: open a pull request from `dev` into `main` and merge it with **Create a merge commit**, the only method allowed (squash and rebase merges would give `main` different commits from `dev`). Then fast-forward `dev` to `main` (`git checkout dev && git merge --ff-only origin/main && git push`), so the two stay identical.
- Stages 1–11 used one branch per stage (`stage-N-<topic>`), merged straight into `main`; those branches are deleted.
- The pre-commit hooks refuse direct commits to `main`.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`

| Type | Use for |
|---|---|
| `feat` | New behaviour |
| `fix` | Bug fix |
| `docs` | Documentation only |
| `test` | Tests only |
| `refactor` | No behaviour change |
| `build` / `ci` | Packaging, dependencies, workflows |
| `chore` | Anything else |

## Quality bar

- `make check` passes; integration tests pass when the database is involved.
- New behaviour comes with tests, and its test IDs are added to the [traceability matrix](docs/qa/traceability-matrix.md).
- Significant design choices get an [ADR](docs/adr/README.md).
- Defects are logged with the fields in the [defect log](docs/qa/defect-log.md) (or the **Defect** issue form).

## Never commit

`.env`, passwords, API keys, webhook URLs, downloaded datasets, `*.duckdb`, `*.parquet`, model files. `.gitignore`, gitleaks (pre-commit and CI) and GitHub secret scanning back this up.
