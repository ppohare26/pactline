"""CI breaking-change gate (Stage 7, O1, FR-03): compare a branch's contracts with a base ref.

The gate:

1. validates every contract at HEAD (the source folder and its `gold/` consumer contracts);
2. lists the contract files changed between the merge base of `base` and HEAD and the working
   tree (like `git diff base...`, renames followed; uncommitted and untracked files count, so a
   developer can run it before pushing);
3. diffs each changed contract against its version at the merge base with `diff_contracts`;
4. decides, per contract:

   * new contract: passes (it was validated in step 1);
   * no classified change (whitespace, comments, key order): passes;
   * non-breaking changes: pass only with a newer version;
   * breaking changes: pass only with a new **major** version **and** the override label on the
     pull request;
   * removed contract: breaking for every consumer; passes only with the override label (there is
     no version left to bump).

The old version is extracted with all the other contracts at the merge base, so its relationships
resolve against the contracts it was written with. Nothing here touches the network or the
metadata store: the gate reads git and files only.
"""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs git with fixed arguments, never a shell
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from pactline.contracts.diff import Change, DiffReport, diff_contracts
from pactline.contracts.loader import (
    CONTRACT_GLOB,
    GOLD_CONTRACTS,
    ContractError,
    known_objects,
    load_contract,
    read_yaml,
    validate_paths,
)
from pactline.contracts.models import Contract

OVERRIDE_LABEL = "breaking-change-approved"
COMMENT_MARKER = "<!-- pactline-contract-gate -->"
CONTRACT_SUFFIX = CONTRACT_GLOB.lstrip("*")  # ".odcs.yaml"

NEW, REMOVED, CHANGED = "new", "removed", "changed"
PASS, APPROVED, BLOCKED = "pass", "approved", "blocked"


class GateError(Exception):
    """The gate could not run (git missing, unknown base ref, not a repository): exit code 2."""


@dataclass
class ContractResult:
    path: str  # path at HEAD (old path for a removed contract), relative to the repository root
    status: str  # new | removed | changed
    outcome: str = PASS  # pass | approved | blocked
    old_path: str | None = None  # set when the file was renamed
    contract_id: str = ""
    old_version: str | None = None
    new_version: str | None = None
    verdict: str = ""  # breaking | non-breaking | no changes (changed contracts only)
    changes: list[Change] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)


@dataclass
class GateResult:
    base: str
    merge_base: str
    override_label: str
    labelled: bool
    invalid: dict[str, list[str]] = field(default_factory=dict)  # path -> problems at HEAD
    contracts: list[ContractResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.invalid and all(c.outcome != BLOCKED for c in self.contracts)

    @property
    def breaking(self) -> bool:
        return any(c.status == REMOVED or c.verdict == "breaking" for c in self.contracts)


# ---------------------------------------------------------------- git
def _git(repo: Path, *args: str) -> str:
    exe = shutil.which("git")
    if exe is None:
        raise GateError("git is not installed")
    proc = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [exe, "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0:
        raise GateError(f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def repo_root(start: Path) -> Path:
    return Path(_git(start, "rev-parse", "--show-toplevel").strip())


def merge_base(repo: Path, base: str) -> str:
    _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    return _git(repo, "merge-base", base, "HEAD").strip()


def contract_dirs(contracts_dir: PurePosixPath) -> tuple[PurePosixPath, ...]:
    return (contracts_dir, contracts_dir / GOLD_CONTRACTS)


def _is_contract(path: str, dirs: tuple[PurePosixPath, ...]) -> bool:
    p = PurePosixPath(path)
    return p.name.endswith(CONTRACT_SUFFIX) and p.parent in dirs


def changed_contracts(
    repo: Path, base_commit: str, contracts_dir: PurePosixPath
) -> list[tuple[str, str | None, str | None]]:
    """(status letter, old path, new path) for each contract file that differs between
    `base_commit` and the working tree (committed or not; untracked contract files count as new),
    so the gate checks exactly the files it validates. In CI the working tree is the commit.

    A rename is followed (R: old and new path). A file moved into or out of the contract folders
    shows as added or deleted."""
    dirs = contract_dirs(contracts_dir)
    out = _git(repo, "diff", "--name-status", "-z", "--find-renames", base_commit, "--")
    fields = out.split("\0")
    changes: list[tuple[str, str | None, str | None]] = []
    i = 0
    while i < len(fields) and fields[i]:
        letter = fields[i][0]
        if letter in "RC":
            old, new = fields[i + 1], fields[i + 2]
            i += 3
        else:
            old = new = fields[i + 1]
            i += 2
        old_in, new_in = _is_contract(old, dirs), _is_contract(new, dirs)
        if letter == "R" and old_in and new_in:
            changes.append(("R", old, new))
        elif letter == "R":  # moved across the folder boundary
            if old_in:
                changes.append(("D", old, None))
            if new_in:
                changes.append(("A", None, new))
        elif letter in "AC" and new_in:
            changes.append(("A", None, new))
        elif letter == "D" and old_in:
            changes.append(("D", old, None))
        elif letter in "MT" and new_in:
            changes.append(("M", old, new))
    untracked = _git(repo, "ls-files", "-z", "--others", "--exclude-standard", "--", str(contracts_dir))
    changes += [("A", None, path) for path in filter(None, untracked.split("\0")) if _is_contract(path, dirs)]
    return changes


def extract_tree(repo: Path, commit: str, contracts_dir: PurePosixPath, dest: Path) -> None:
    """Write the contract files as they were at `commit` under `dest`, keeping their paths."""
    dirs = contract_dirs(contracts_dir)
    listing = _git(repo, "ls-tree", "-r", "-z", "--name-only", commit, "--", str(contracts_dir))
    for path in filter(None, listing.split("\0")):
        if not _is_contract(path, dirs):
            continue
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_git(repo, "show", f"{commit}:{path}"), encoding="utf-8")


# ---------------------------------------------------------------- loading
def _load(path: Path, root: Path, contracts_dir: PurePosixPath) -> Contract:
    """Load a contract, resolving relationships against every contract in the same tree."""
    docs = []
    for d in contract_dirs(contracts_dir):
        for other in sorted((root / d).glob(CONTRACT_GLOB)):
            if other.resolve() == path.resolve():
                continue
            try:
                docs.append(read_yaml(other))
            except ContractError:
                continue  # reported when that file itself is validated
    return load_contract(path, known_objects(docs))


# ---------------------------------------------------------------- decisions
def decide(result: ContractResult, report: DiffReport, labelled: bool, label: str) -> None:
    """Set the outcome and reasons of a changed contract from its diff report."""
    result.verdict = report.verdict
    result.changes = report.changes
    if not report.changes:
        result.reasons.append("no classified change (formatting or comments only)")
        return
    problem = report.version_problem
    if problem:
        result.outcome = BLOCKED
        result.reasons.append(problem)
    if report.breaking:
        if labelled and not problem:
            result.outcome = APPROVED
            result.reasons.append(
                f"breaking change approved: major version bumped and label `{label}` present"
            )
        elif not labelled:
            result.outcome = BLOCKED
            result.reasons.append(f"breaking changes need the `{label}` label on the pull request")


def run_gate(
    repo: Path,
    base: str,
    labels: list[str] | None = None,
    contracts_dir: str = "contracts",
    override_label: str = OVERRIDE_LABEL,
) -> GateResult:
    """Run the gate for HEAD of `repo` against `base`. Raises GateError if it cannot run."""
    root = repo_root(repo)
    cdir = PurePosixPath(contracts_dir)
    labelled = override_label in (labels or [])
    mb = merge_base(root, base)
    result = GateResult(base=base, merge_base=mb, override_label=override_label, labelled=labelled)

    head_dirs = [root / d for d in contract_dirs(cdir) if (root / d).is_dir()]
    for report in validate_paths(head_dirs):
        if report.contract is None:
            result.invalid[Path(report.source).relative_to(root).as_posix()] = report.problems

    changes = changed_contracts(root, mb, cdir)
    if not changes:
        return result
    with tempfile.TemporaryDirectory(prefix="pactline-gate-") as tmp:
        old_root = Path(tmp)
        extract_tree(root, mb, cdir, old_root)
        for letter, old_path, new_path in changes:
            result.contracts.append(
                _one(letter, old_path, new_path, root, old_root, cdir, result, labelled, override_label)
            )
    return result


def _one(
    letter: str,
    old_path: str | None,
    new_path: str | None,
    root: Path,
    old_root: Path,
    cdir: PurePosixPath,
    gate: GateResult,
    labelled: bool,
    label: str,
) -> ContractResult:
    if letter == "D" and old_path is not None:
        r = ContractResult(path=old_path, status=REMOVED)
        try:
            old = _load(old_root / old_path, old_root, cdir)
            r.contract_id, r.old_version = old.id, old.version
        except ContractError:
            pass  # removed anyway; the id is cosmetic
        if labelled:
            r.outcome = APPROVED
            r.reasons.append(f"removal approved: label `{label}` present")
        else:
            r.outcome = BLOCKED
            r.reasons.append(f"removing a contract breaks its consumers; needs the `{label}` label")
        return r

    if new_path is None:  # pragma: no cover - git reports a new path for A, M and R
        raise GateError(f"git reported {letter} without a path")
    status = NEW if letter == "A" else CHANGED
    r = ContractResult(path=new_path, status=status, old_path=old_path if letter == "R" else None)
    if new_path in gate.invalid:
        r.outcome = BLOCKED
        r.reasons.append("invalid at HEAD (see the validation problems)")
        return r
    new = _load(root / new_path, root, cdir)
    r.contract_id, r.new_version = new.id, new.version
    if status == NEW:
        r.reasons.append("new contract (valid)")
        return r
    if old_path is None:  # pragma: no cover - git reports the old path for M and R
        raise GateError(f"git reported {letter} without the old path")
    try:
        old = _load(old_root / old_path, old_root, cdir)
    except ContractError as exc:
        r.outcome = BLOCKED
        r.reasons.append(
            f"the base version does not load, so it cannot be compared: {'; '.join(exc.problems)}"
        )
        return r
    r.old_version = old.version
    decide(r, diff_contracts(old, new), labelled, label)
    return r


# ---------------------------------------------------------------- report
def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


_ICON = {PASS: "✅ pass", APPROVED: "⚠️ approved", BLOCKED: "❌ blocked"}


def markdown(result: GateResult) -> str:
    """The report posted as the pull-request comment and the job summary."""
    lines = [COMMENT_MARKER, "## Pactline contract gate"]
    head = "✅ **Passed**" if result.passed else "❌ **Blocked**"
    lines.append(
        f"{head}: {len(result.contracts)} changed contract(s) against `{result.base}` "
        f"(merge base `{result.merge_base[:12]}`). Override label `{result.override_label}`: "
        f"{'present' if result.labelled else 'absent'}."
    )
    if result.invalid:
        lines += ["", "### Invalid contracts at HEAD", ""]
        for path, problems in sorted(result.invalid.items()):
            lines.append(f"* `{path}`")
            lines += [f"  * {_cell(p)}" for p in problems]
    if not result.contracts:
        lines += ["", "No contract files changed."]
    for c in result.contracts:
        name = f"`{c.path}`" + (f" (renamed from `{c.old_path}`)" if c.old_path else "")
        version = f"{c.old_version or '—'} → {c.new_version or '—'}"
        what = c.verdict.upper() if c.status == CHANGED else c.status.upper()
        lines += [
            "",
            f"### {name}",
            "",
            f"**{_ICON[c.outcome]}** · {c.contract_id or '?'} · {version} · {what}",
        ]
        lines += [f"* {_cell(reason)}" for reason in c.reasons]
        if c.changes:
            lines += ["", "| Rule | Class | Path | Change |", "|---|---|---|---|"]
            lines += [
                f"| {ch.bc} | {ch.label} | `{_cell(ch.path)}` | {_cell(ch.message)} |" for ch in c.changes
            ]
    if result.breaking:
        lines += [
            "",
            "Breaking changes need a new major version **and** the "
            f"`{result.override_label}` label. Rules: docs/contracts.md#breaking-change-rules.",
        ]
    return "\n".join(lines) + "\n"


def text(result: GateResult) -> str:
    """A terminal-friendly report."""
    out = [f"contract gate against {result.base} (merge base {result.merge_base[:12]})"]
    for path, problems in sorted(result.invalid.items()):
        out.append(f"INVALID  {path}")
        out += [f"         {p}" for p in problems]
    if not result.contracts:
        out.append("no contract files changed")
    for c in result.contracts:
        out.append(
            f"{c.outcome.upper():<9}{c.path}  {c.status}  {c.old_version or '-'} -> {c.new_version or '-'}"
            + (f"  {c.verdict}" if c.verdict else "")
        )
        out += [f"  {ch.bc:<12} {ch.label:<23} {ch.path}: {ch.message}" for ch in c.changes]
        out += [f"  - {reason}" for reason in c.reasons]
    out.append(f"gate: {'PASSED' if result.passed else 'BLOCKED'}")
    return "\n".join(out)
