"""Validate Pactline contracts. Kept for Stage 1 links; the checks live in `pactline.contracts`.

Equivalent to `pactline validate [paths]`. Exit codes (FR-21): 0 valid, 1 violations, 2 usage/IO error.

Usage:  python scripts/validate_contracts.py [contracts_dir ...]
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    from pactline.cli_contracts import run_validate

    paths = [Path(a) for a in argv[1:]] or [ROOT / "contracts"]
    return run_validate(paths)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
