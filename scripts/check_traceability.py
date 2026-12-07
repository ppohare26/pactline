"""Check that every requirement is traced to tests that exist (Stage 1 design check).

- Every FR-xx / NFR-xx defined in docs/requirements.md appears in the traceability matrix.
- Every test ID cited in the matrix and in the DQ scenario table exists in the master test plan.
- Every DQ scenario lists at least one test.

Exit codes: 0 ok, 1 gaps found, 2 file missing.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQS = ROOT / "docs" / "requirements.md"
MATRIX = ROOT / "docs" / "qa" / "traceability-matrix.md"
PLAN = ROOT / "docs" / "qa" / "master-test-plan.md"

REQ_DEF = re.compile(r"^\|\s*((?:N)?FR-\d{2})\s*\|", re.M)
TEST_ID = re.compile(r"T-[A-Z]+-\d{3}(?:…\d{3})?")


def expand(tid: str) -> list[str]:
    """T-DIFF-001…016 -> T-DIFF-001 … T-DIFF-016."""
    if "…" not in tid:
        return [tid]
    prefix, rng = tid.rsplit("-", 1)
    lo, hi = rng.split("…")
    return [f"{prefix}-{n:03d}" for n in range(int(lo), int(hi) + 1)]


def main() -> int:
    for f in (REQS, MATRIX, PLAN):
        if not f.exists():
            print(f"error: missing {f}")
            return 2
    reqs = set(REQ_DEF.findall(REQS.read_text()))
    plan_text = PLAN.read_text()

    # Tests defined in the plan = first-column IDs of test tables.
    defined: set[str] = set()
    for m in re.finditer(r"^\|\s*(T-[A-Z]+-\d{3}(?:…\d{3})?)\s*\|", plan_text, re.M):
        defined.update(expand(m.group(1)))

    problems: list[str] = []
    traced: dict[str, list[str]] = {}
    for line in MATRIX.read_text().splitlines():
        row = re.match(r"^\|\s*((?:N)?FR-\d{2})\s*\|\s*([^|]*)\|", line)
        if row:
            ids = [x for t in TEST_ID.findall(row.group(2)) for x in expand(t)]
            traced[row.group(1)] = ids

    for r in sorted(reqs):
        if r not in traced:
            problems.append(f"{r}: not in traceability matrix")
        elif not traced[r]:
            problems.append(f"{r}: no tests listed")
    for r, ids in traced.items():
        if r not in reqs:
            problems.append(f"{r}: in matrix but not defined in requirements.md")
        for t in ids:
            if t not in defined:
                problems.append(f"{r}: test {t} is not defined in the master test plan")

    dq_rows = re.findall(r"^\|\s*(DQ-\d{2})\s*\|[^|]*\|[^|]*\|([^|]*)\|", plan_text, re.M)
    for dq, tests in dq_rows:
        ids = [x for t in TEST_ID.findall(tests) for x in expand(t)]
        if not ids:
            problems.append(f"{dq}: no tests listed")
        for t in ids:
            if t not in defined:
                problems.append(f"{dq}: test {t} is not defined in the master test plan")

    n_fr = sum(1 for r in reqs if r.startswith("FR"))
    n_nfr = len(reqs) - n_fr
    print(
        f"requirements: {n_fr} FR + {n_nfr} NFR; tests defined: {len(defined)}; DQ scenarios: {len(dq_rows)}"
    )
    if problems:
        for p in problems:
            print(f"GAP  {p}")
        print(f"\n{len(problems)} gap(s)")
        return 1
    print("OK   every requirement and DQ scenario maps to at least one defined test")
    return 0


if __name__ == "__main__":
    sys.exit(main())
