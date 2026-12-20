"""CI breaking-change gate: T-GATE-001 … T-GATE-016 (O1, FR-03, Stage 7).

Each test builds a throwaway git repository with a `main` branch, makes a change on a branch and
runs the gate against `main`, exactly as the workflow does.
"""

from __future__ import annotations

import copy
import shutil
import subprocess  # nosec B404
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from pactline.cli import app
from pactline.contracts.gate import (
    APPROVED,
    BLOCKED,
    CHANGED,
    COMMENT_MARKER,
    NEW,
    OVERRIDE_LABEL,
    PASS,
    REMOVED,
    GateError,
    markdown,
    run_gate,
    text,
)
from tests.unit.contracts.test_diff import CASES, base

REPO_CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
GIT = shutil.which("git") or "git"
Doc = dict[str, Any]


def git(repo: Path, *args: str) -> str:
    cmd = [GIT, "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    cmd += ["-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout  # nosec B603


def write(repo: Path, rel: str, doc: Doc) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def commit(repo: Path, msg: str = "change") -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", msg)


def bump(doc: Doc, version: str) -> Doc:
    doc["version"] = version
    return doc


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose `main` holds one contract at version 1.0.0, checked out on `pr`."""
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    write(r, "contracts/t.odcs.yaml", base())
    commit(r, "base")
    git(r, "checkout", "-q", "-b", "pr")
    return r


def change(repo: Path, mutate: Callable[[Doc], Any], version: str) -> None:
    doc = copy.deepcopy(base())
    mutate(doc)
    write(repo, "contracts/t.odcs.yaml", bump(doc, version))
    commit(repo)


BREAKING = [c for c in CASES if c[2]]
SAFE = [c for c in CASES if not c[2]]


# T-GATE-001: every seeded breaking scenario (BC-01 … BC-09, BC-17) is blocked (O1: 100%).
@pytest.mark.parametrize(("test_id", "bc", "breaking", "mutate"), BREAKING, ids=[c[0] for c in BREAKING])
@pytest.mark.parametrize("version", ["1.1.0", "2.0.0"])
def test_every_seeded_breaking_change_is_blocked_without_the_label(
    repo: Path, test_id: str, bc: str, breaking: bool, mutate: Callable[[Doc], Any], version: str
) -> None:
    change(repo, mutate, version)
    result = run_gate(repo, "main")
    assert not result.passed
    [c] = result.contracts
    assert (c.status, c.verdict, c.outcome) == (CHANGED, "breaking", BLOCKED)
    assert bc in {ch.bc for ch in c.changes if ch.breaking}
    assert any(OVERRIDE_LABEL in r for r in c.reasons)


# T-GATE-002: the label alone does not pass a breaking change without a major bump.
@pytest.mark.parametrize(("test_id", "bc", "breaking", "mutate"), BREAKING, ids=[c[0] for c in BREAKING])
def test_label_without_major_bump_is_blocked(
    repo: Path, test_id: str, bc: str, breaking: bool, mutate: Callable[[Doc], Any]
) -> None:
    change(repo, mutate, "1.1.0")
    result = run_gate(repo, "main", [OVERRIDE_LABEL])
    assert not result.passed
    assert any("major version bump" in r for r in result.contracts[0].reasons)


# T-GATE-003: a major bump and the label together approve every breaking scenario.
@pytest.mark.parametrize(("test_id", "bc", "breaking", "mutate"), BREAKING, ids=[c[0] for c in BREAKING])
def test_major_bump_and_label_approve(
    repo: Path, test_id: str, bc: str, breaking: bool, mutate: Callable[[Doc], Any]
) -> None:
    change(repo, mutate, "2.0.0")
    result = run_gate(repo, "main", ["documentation", OVERRIDE_LABEL])
    assert result.passed and result.breaking
    assert result.contracts[0].outcome == APPROVED


# T-GATE-004: every non-breaking scenario (BC-10 … BC-16) passes with a newer version, no label.
@pytest.mark.parametrize(("test_id", "bc", "breaking", "mutate"), SAFE, ids=[c[0] for c in SAFE])
def test_non_breaking_change_with_newer_version_passes(
    repo: Path, test_id: str, bc: str, breaking: bool, mutate: Callable[[Doc], Any]
) -> None:
    change(repo, mutate, "1.0.1")
    result = run_gate(repo, "main")
    assert result.passed and not result.breaking
    [c] = result.contracts
    assert (c.verdict, c.outcome) == ("non-breaking", PASS)


# T-GATE-005: a non-breaking change without a newer version is blocked (decision D3).
def test_non_breaking_change_without_version_bump_is_blocked(repo: Path) -> None:
    change(repo, lambda d: d.update(tags=["new"]), "1.0.0")
    result = run_gate(repo, "main", [OVERRIDE_LABEL])
    assert not result.passed
    assert "newer version" in result.contracts[0].reasons[0]


# T-GATE-006: an invalid contract anywhere at HEAD blocks, even an unchanged one.
def test_invalid_contract_blocks(repo: Path) -> None:
    (repo / "contracts" / "broken.odcs.yaml").write_text("apiVersion: v3.2.0\nkind: DataContract\n")
    commit(repo)
    result = run_gate(repo, "main", [OVERRIDE_LABEL])
    assert not result.passed
    assert list(result.invalid) == ["contracts/broken.odcs.yaml"]
    [c] = result.contracts
    assert (c.status, c.outcome) == (NEW, BLOCKED)
    assert "Invalid contracts at HEAD" in markdown(result)


# T-GATE-007: no contract change passes and says so; other files are ignored.
def test_no_contract_changes(repo: Path) -> None:
    (repo / "README.md").write_text("docs\n")
    (repo / "contracts" / "notes.yaml").write_text("not: a contract\n")
    commit(repo)
    result = run_gate(repo, "main")
    assert result.passed and result.contracts == [] and not result.breaking
    assert "No contract files changed." in markdown(result)
    assert "no contract files changed" in text(result)


# T-GATE-008: a new valid contract passes.
def test_new_contract_passes(repo: Path) -> None:
    write(repo, "contracts/u.odcs.yaml", base() | {"id": "test-u"})
    commit(repo)
    [c] = run_gate(repo, "main").contracts
    assert (c.status, c.outcome, c.new_version, c.old_version) == (NEW, PASS, "1.0.0", None)


# T-GATE-009: removing a contract is breaking; only the label approves it (decision D2).
def test_removed_contract_needs_the_label(repo: Path) -> None:
    (repo / "contracts" / "t.odcs.yaml").unlink()
    commit(repo)
    blocked = run_gate(repo, "main")
    [c] = blocked.contracts
    assert (c.status, c.outcome, c.old_version, c.contract_id) == (REMOVED, BLOCKED, "1.0.0", "test-t")
    assert blocked.breaking and not blocked.passed
    approved = run_gate(repo, "main", [OVERRIDE_LABEL])
    assert approved.passed and approved.contracts[0].outcome == APPROVED


# T-GATE-010: a renamed file is compared with its old content, not treated as remove + add.
def test_rename_is_followed(repo: Path) -> None:
    git(repo, "mv", "contracts/t.odcs.yaml", "contracts/renamed.odcs.yaml")
    commit(repo)
    [c] = run_gate(repo, "main").contracts
    assert (c.status, c.old_path, c.path, c.verdict, c.outcome) == (
        CHANGED,
        "contracts/t.odcs.yaml",
        "contracts/renamed.odcs.yaml",
        "no changes",
        PASS,
    )
    assert "renamed from" in markdown(run_gate(repo, "main"))


# T-GATE-011: gold (consumer) contracts are gated too.
def test_gold_contract_is_gated(repo: Path) -> None:
    write(repo, "contracts/gold/g.odcs.yaml", base() | {"id": "test-g"})
    commit(repo)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "pr")
    git(repo, "checkout", "-q", "-b", "pr2")
    doc = base() | {"id": "test-g"}
    doc["schema"][0]["properties"].pop()
    write(repo, "contracts/gold/g.odcs.yaml", doc)
    commit(repo)
    [c] = run_gate(repo, "main").contracts
    assert (c.path, c.verdict, c.outcome) == ("contracts/gold/g.odcs.yaml", "breaking", BLOCKED)


# T-GATE-012: the diff is against the merge base, so later commits on main are not blamed.
def test_compares_with_the_merge_base(repo: Path) -> None:
    git(repo, "checkout", "-q", "main")
    doc = base()
    doc["schema"][0]["properties"].pop()  # a breaking change already merged on main
    write(repo, "contracts/t.odcs.yaml", bump(doc, "2.0.0"))
    commit(repo)
    git(repo, "checkout", "-q", "pr")
    (repo / "README.md").write_text("unrelated\n")
    commit(repo)
    assert run_gate(repo, "main").contracts == []


# T-GATE-013: uncommitted and untracked edits count, so the gate can be run before pushing.
def test_working_tree_changes_count(repo: Path) -> None:
    doc = base()
    doc["schema"][0]["properties"][1]["required"] = True  # n: optional -> required (BC-04)
    write(repo, "contracts/t.odcs.yaml", doc)  # not committed
    write(repo, "contracts/new.odcs.yaml", base() | {"id": "test-new"})  # untracked
    result = run_gate(repo, "main")
    by_path = {c.path: c for c in result.contracts}
    assert by_path["contracts/t.odcs.yaml"].outcome == BLOCKED
    assert by_path["contracts/new.odcs.yaml"].status == NEW


def test_formatting_only_change_passes(repo: Path) -> None:
    path = repo / "contracts" / "t.odcs.yaml"
    path.write_text("# a comment\n" + path.read_text())
    commit(repo)
    [c] = run_gate(repo, "main").contracts
    assert (c.verdict, c.outcome) == ("no changes", PASS)


def test_unparseable_version_is_blocked(repo: Path) -> None:
    change(repo, lambda d: d.update(tags=["x"]), "2.0")
    result = run_gate(repo, "main", [OVERRIDE_LABEL])
    assert not result.passed


def test_base_version_that_does_not_load_is_blocked(tmp_path: Path) -> None:
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "contracts").mkdir()
    (r / "contracts" / "t.odcs.yaml").write_text("apiVersion: v3.2.0\n")  # invalid on main
    commit(r)
    git(r, "checkout", "-q", "-b", "pr")
    write(r, "contracts/t.odcs.yaml", base())
    commit(r)
    [c] = run_gate(r, "main", [OVERRIDE_LABEL]).contracts
    assert c.outcome == BLOCKED and "base version does not load" in c.reasons[0]


# T-GATE-014: relationships resolve on both sides (old version against the old tree, D-010).
def test_real_contracts_with_relationships(tmp_path: Path) -> None:
    r = tmp_path / "r"
    shutil.copytree(REPO_CONTRACTS, r / "contracts")
    git(r, "init", "-q", "-b", "main")
    commit(r)
    git(r, "checkout", "-q", "-b", "pr")
    path = r / "contracts" / "work_orders.odcs.yaml"
    doc = yaml.safe_load(path.read_text())
    old_version = doc["version"]
    major = int(old_version.split(".")[0]) + 1
    doc["version"] = f"{major}.0.0"
    prop = next(
        p for p in doc["schema"][0]["properties"] if not p.get("required") and not p.get("primaryKey")
    )
    prop["required"] = True
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    commit(r)
    result = run_gate(r, "main")
    assert not result.invalid
    [c] = result.contracts
    assert (c.contract_id, c.old_version, c.verdict, c.outcome) == (
        "pactline-work-orders",
        old_version,
        "breaking",
        BLOCKED,
    )
    assert run_gate(r, "main", [OVERRIDE_LABEL]).passed


# T-GATE-015: the Markdown report carries the marker, the verdict and every change.
def test_markdown_report(repo: Path) -> None:
    change(repo, lambda d: d["schema"][0]["properties"].pop(), "1.1.0")
    md = markdown(run_gate(repo, "main"))
    assert md.startswith(COMMENT_MARKER)
    assert "❌ **Blocked**" in md and "| BC-01 | breaking |" in md and "1.0.0 → 1.1.0" in md
    assert f"`{OVERRIDE_LABEL}`: absent" in md


def test_markdown_escapes_table_cells(repo: Path) -> None:
    change(repo, lambda d: d["schema"][0]["quality"].append(
        {"id": "a|b", "type": "sql", "query": "SELECT 0", "mustBe": 0, "severity": "error"}), "2.0.0")  # fmt: skip
    md = markdown(run_gate(repo, "main"))
    row = next(line for line in md.splitlines() if line.startswith("| BC-08"))
    assert "a\\|b" in row


def test_unknown_base_ref_is_an_error(repo: Path) -> None:
    with pytest.raises(GateError, match="rev-parse"):
        run_gate(repo, "no-such-branch")


def test_not_a_repository_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(GateError):
        run_gate(tmp_path, "main")


def test_git_missing_is_an_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pactline.contracts.gate.shutil.which", lambda _: None)
    with pytest.raises(GateError, match="git is not installed"):
        run_gate(repo, "main")


# T-GATE-016: the CLI exit codes are 0 pass, 1 blocked, 2 error (FR-21), and --report writes the file.
def test_cli_exit_codes_and_report(repo: Path, tmp_path: Path) -> None:
    runner = CliRunner()
    out = tmp_path / "report.md"
    ok = runner.invoke(app, ["gate", "--repo", str(repo), "--base", "main", "--report", str(out)])
    assert ok.exit_code == 0, ok.output
    assert "gate: PASSED" in ok.output and out.read_text().startswith(COMMENT_MARKER)

    change(repo, lambda d: d["schema"][0]["properties"].pop(), "2.0.0")
    blocked = runner.invoke(app, ["gate", "--repo", str(repo), "--base", "main"])
    assert blocked.exit_code == 1 and "gate: BLOCKED" in blocked.output
    approved = runner.invoke(app, ["gate", "--repo", str(repo), "--base", "main", "--label", OVERRIDE_LABEL])
    assert approved.exit_code == 0 and "APPROVED" in approved.output
    custom = runner.invoke(
        app, ["gate", "--repo", str(repo), "--base", "main", "--label", "ok", "--override-label", "ok"]
    )
    assert custom.exit_code == 0

    error = runner.invoke(app, ["gate", "--repo", str(repo), "--base", "nope"])
    assert error.exit_code == 2 and "error:" in error.output


def test_moving_a_contract_out_of_the_folder_is_a_removal(repo: Path) -> None:
    (repo / "archive").mkdir()
    (repo / "contracts" / "notes.txt").write_text("not a contract\n")
    git(repo, "mv", "contracts/t.odcs.yaml", "archive/t.odcs.yaml")
    commit(repo)
    [c] = run_gate(repo, "main").contracts
    assert (c.status, c.path, c.outcome) == (REMOVED, "contracts/t.odcs.yaml", BLOCKED)
    git(repo, "mv", "archive/t.odcs.yaml", "contracts/back.odcs.yaml")
    commit(repo)
    [c] = run_gate(repo, "main").contracts  # back in, under a new name: a rename again
    assert c.status == CHANGED and c.outcome == PASS


def test_moving_a_file_into_the_folder_is_new(tmp_path: Path) -> None:
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    write(r, "contracts/t.odcs.yaml", base())
    write(r, "drafts/u.odcs.yaml", base() | {"id": "test-u"})
    (r / "contracts" / "readme.txt").write_text("x\n")  # non-contract files at the base are skipped
    commit(r)
    git(r, "checkout", "-q", "-b", "pr")
    git(r, "mv", "drafts/u.odcs.yaml", "contracts/u.odcs.yaml")
    commit(r)
    [c] = run_gate(r, "main").contracts
    assert (c.status, c.path, c.outcome) == (NEW, "contracts/u.odcs.yaml", PASS)


def test_removing_an_invalid_contract_and_text_report(tmp_path: Path) -> None:
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    write(r, "contracts/t.odcs.yaml", base())
    (r / "contracts" / "bad.odcs.yaml").write_text("apiVersion: [\n")  # unparseable neighbour
    commit(r)
    git(r, "checkout", "-q", "-b", "pr")
    (r / "contracts" / "bad.odcs.yaml").unlink()
    (r / "contracts" / "worse.odcs.yaml").write_text("kind: DataContract\n")
    write(r, "contracts/t.odcs.yaml", bump(base() | {"tags": ["x"]}, "1.0.1"))  # old t loads past bad
    commit(r)
    result = run_gate(r, "main")
    assert {c.path: c.outcome for c in result.contracts}["contracts/t.odcs.yaml"] == PASS
    by_status = {c.status: c for c in result.contracts}
    assert by_status[REMOVED].contract_id == "" and by_status[REMOVED].outcome == BLOCKED
    report = text(result)
    assert "INVALID  contracts/worse.odcs.yaml" in report and "gate: BLOCKED" in report
