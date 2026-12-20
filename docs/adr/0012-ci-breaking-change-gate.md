# ADR-0012: CI breaking-change gate as a CLI command run by its own workflow

- **Status:** Accepted
- **Date:** 2026-12-19
- **Related requirements:** O1, FR-03, FR-21

## Context
Objective O1 is that breaking contract changes never merge unnoticed: the gate must block 100% of seeded breaking-change scenarios. Architecture §3.3 fixes the rule: a pull request that changes a contract is validated and diffed against `main`. A breaking change passes only with a new major version **and** an explicit override label. The diff itself (`diff_contracts`, rules BC-01…BC-17) has existed since Stage 3. What was missing was how changed contracts are found, how the old versions are loaded, where the decision logic lives and how the result reaches the reviewer. All of it had to be $0, with no external service.

## Decision
* **A CLI command, `pactline gate`, holds all the logic** (`src/pactline/contracts/gate.py`). The workflow only runs the command, reads the PR labels and posts the report. The same command runs locally (`make gate`) and in unit tests against throwaway git repositories.
* **The base for comparison is git, not the registry.** Changed files are listed with `git diff --name-status --find-renames <merge-base>`. The merge base is with `origin/<base branch>`, so changes that landed on `main` after the branch was cut are not blamed on the PR. The comparison is against the working tree, so uncommitted and untracked edits count locally; in CI the working tree is the commit. The old versions of *all* contracts are extracted from the merge base into a temporary folder, so an old version resolves its relationships against the contracts it was written with.
* **Decisions per contract:** new and valid → pass; formatting only → pass; non-breaking → pass only with a newer version; breaking → pass only with a new major version and the label; removed (including moved out of the contract folders) → breaking, and passes only with the label. Any invalid contract at HEAD blocks the PR. A rename is followed and diffed, not treated as remove + add.
* **Override label:** `breaking-change-approved`, configurable with `--override-label`.
* **Its own workflow** (`.github/workflows/contract-gate.yml`), triggered also on `labeled`/`unlabeled`, so that adding the label reruns only the gate rather than the whole CI. It runs on every PR (cheap) so that it can be a required status check: a path filter would leave the check pending on PRs that touch no contract. Labels are read live with `gh pr view`, so re-running the job sees the current labels, and they are passed to the command as arguments, never interpolated into the script.
* **One PR comment, updated in place** (found by a hidden marker and the `github-actions[bot]` author), posted only when contracts changed or an earlier comment exists. The report is also written to the job summary, which is the only output on fork PRs, where the token is read-only.

## Alternatives considered
| Option | Why not |
|---|---|
| Logic in workflow YAML/bash | Cannot be unit-tested or run locally; harder to review |
| Compare with the metadata-store registry | CI has no store; `main` is the source of truth for what is merged (§3.3) |
| Add the gate as a job in `ci.yml` | Adding the label would rerun the whole CI, including the 30-minute real-data job |
| `pull_request_target` to comment on fork PRs | Runs with a write token next to untrusted code; not worth it for a comment, since the summary has the report |
| A third-party "sticky comment" action | Another dependency with write access; `gh api` does the same in a few lines |
| Treat a removed contract like other breaking changes (needs a major bump) | There is no new version to bump; the label alone records the decision |

## Consequences
* The gate blocks merges only when **Contract gate** is a required status check on `main` (repository settings, done by the owner).
* Every contract change must bump its version, even documentation-only changes, so the registry never sees two contents under one version.
* A breaking change always leaves two signals in history: a new major version in the file and the label on the PR.
