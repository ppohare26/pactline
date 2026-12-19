"""Accepted-vulnerability exceptions expire on their own (scripts/audit_dependencies.py)."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "audit_dependencies", ROOT / "scripts" / "audit_dependencies.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look their module up while it executes
    spec.loader.exec_module(mod)
    return mod


audit = _load()
ENTRY = {
    "package": "orjson",
    "version": "3.13.0",
    "ids": ["PYSEC-2026-4404"],
    "aliases": ["GHSA-gxwc-9pfr-x84p"],
    "review_by": date(2027, 1, 11),
    "reason": "not exposed",
}
TODAY = date(2026, 12, 11)


def finding(
    vuln_id: str = "PYSEC-2026-4404",
    version: str = "3.13.0",
    fixes: tuple[str, ...] = (),
    package: str = "orjson",
) -> object:
    return audit.Finding(package, version, vuln_id, (), fixes)


def test_listed_unfixed_vulnerability_is_accepted() -> None:
    assert audit.judge(finding(), [ENTRY], TODAY) is None


def test_matching_by_alias() -> None:
    assert audit.judge(finding("GHSA-gxwc-9pfr-x84p"), [ENTRY], TODAY) is None


@pytest.mark.parametrize(
    ("kwargs", "today", "reason"),
    [
        ({"vuln_id": "PYSEC-2026-9999"}, TODAY, "not accepted"),
        ({"package": "httpx"}, TODAY, "not accepted"),
        ({"fixes": ("3.13.1",)}, TODAY, "fixed in 3.13.1"),
        ({}, date(2027, 1, 12), "expired on 2027-01-11"),
        ({"version": "3.13.1"}, TODAY, "installed 3.13.1"),
    ],
)
def test_exception_stops_applying(kwargs: dict[str, object], today: date, reason: str) -> None:
    problem = audit.judge(finding(**kwargs), [ENTRY], today)
    assert problem is not None and reason in problem


def test_report_parsing() -> None:
    report = {
        "dependencies": [
            {
                "name": "orjson",
                "version": "3.13.0",
                "vulns": [{"id": "X-1", "aliases": ["A"], "fix_versions": []}],
            },
            {"name": "httpx", "version": "0.29.0", "vulns": []},
        ]
    }
    assert audit.findings_from(report) == [audit.Finding("orjson", "3.13.0", "X-1", ("A",), ())]


def test_shipped_exceptions_are_complete(tmp_path: Path) -> None:
    entries = audit.load_accepted(ROOT / "security" / "accepted-vulnerabilities.toml")
    assert entries and all(e["reason"].strip() and e["review_by"] >= e["added"] for e in entries)
    bad = tmp_path / "bad.toml"
    bad.write_text(
        '[[accepted]]\npackage = "x"\nversion = "1"\nids = ["Y"]\nreview_by = 2027-01-01\nreason = " "\n'
    )
    with pytest.raises(SystemExit, match="needs a reason"):
        audit.load_accepted(bad)


@pytest.mark.parametrize(("code", "stdout"), [(1, ""), (0, "not json"), (2, "{}")])
def test_an_audit_without_a_report_fails_closed(
    monkeypatch: pytest.MonkeyPatch, code: int, stdout: str
) -> None:
    """pip-audit can exit 1 with no report (e.g. the advisory service is unreachable)."""
    import subprocess

    def fake_run(*_: object, **__: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], code, stdout=stdout, stderr="boom")

    monkeypatch.setattr(audit.subprocess, "run", fake_run)
    with pytest.raises(SystemExit) as exc:
        audit.run_pip_audit()
    assert "pip-audit" in str(exc.value)
