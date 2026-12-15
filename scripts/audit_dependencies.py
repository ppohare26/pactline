"""Run pip-audit and fail on any vulnerability that is not a current, documented exception.

Exceptions live in security/accepted-vulnerabilities.toml. An exception stops applying (and the
audit fails again) when a fixed version is published, when its review date passes, or when the
installed version changes, so an accepted risk cannot be forgotten.

Usage: python scripts/audit_dependencies.py [--accepted PATH] [--today YYYY-MM-DD]
"""

from __future__ import annotations

import argparse
import json
import subprocess  # nosec B404
import sys
import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ACCEPTED = ROOT / "security" / "accepted-vulnerabilities.toml"


@dataclass(frozen=True)
class Finding:
    package: str
    version: str
    vuln_id: str
    aliases: tuple[str, ...]
    fix_versions: tuple[str, ...]


def load_accepted(path: Path) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = tomllib.loads(path.read_text()).get("accepted", [])
    for e in entries:
        missing = {"package", "version", "ids", "review_by", "reason"} - e.keys()
        if missing:
            raise SystemExit(f"{path}: entry for {e.get('package', '?')} is missing {sorted(missing)}")
        if not str(e["reason"]).strip():
            raise SystemExit(f"{path}: entry for {e['package']} needs a reason")
    return entries


def findings_from(report: dict[str, Any]) -> list[Finding]:
    return [
        Finding(
            dep["name"].lower(),
            dep["version"],
            v["id"],
            tuple(v.get("aliases", [])),
            tuple(v.get("fix_versions", [])),
        )
        for dep in report.get("dependencies", [])
        for v in dep.get("vulns", [])
    ]


def judge(finding: Finding, accepted: list[dict[str, Any]], today: date) -> str | None:
    """None when the finding is a current exception, else why it fails the audit."""
    ids = {finding.vuln_id, *finding.aliases}
    entry = next(
        (
            e
            for e in accepted
            if e["package"].lower() == finding.package and ids & set(e["ids"] + e.get("aliases", []))
        ),
        None,
    )
    if entry is None:
        return "not accepted"
    if finding.fix_versions:
        return f"fixed in {', '.join(finding.fix_versions)}: upgrade and remove the exception"
    if today > entry["review_by"]:
        return f"exception expired on {entry['review_by']}: review it"
    if finding.version != entry["version"]:
        return f"exception is for {entry['version']}, installed {finding.version}: review it"
    return None


def run_pip_audit() -> dict[str, Any]:
    cmd = [sys.executable, "-m", "pip_audit", "--skip-editable", "--progress-spinner", "off", "-f", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603  # nosec B603
    if proc.returncode not in (0, 1):  # 1 = vulnerabilities found
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"pip-audit failed to run (exit {proc.returncode})")
    try:
        report: dict[str, Any] = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:  # pip-audit exits 1 on errors too (e.g. the advisory service)
        sys.stderr.write(proc.stderr)
        raise SystemExit(f"pip-audit gave no report (exit {proc.returncode}); the audit cannot pass") from exc
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--accepted", type=Path, default=DEFAULT_ACCEPTED)
    parser.add_argument("--today", type=date.fromisoformat, default=date.today())
    args = parser.parse_args(argv)

    accepted = load_accepted(args.accepted)
    failures = 0
    for f in findings_from(run_pip_audit()):
        problem = judge(f, accepted, args.today)
        status = "ACCEPTED" if problem is None else f"FAIL ({problem})"
        failures += problem is not None
        print(f"{f.package} {f.version} {f.vuln_id}: {status}")
    print("No known vulnerabilities outside accepted exceptions" if not failures else f"{failures} failing")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
