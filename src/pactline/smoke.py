"""Smoke check of the full Compose profile (T-NFR-007): `pactline doctor` against the store and
the API, then the UI's health endpoint and its first page. Exit 0 when all are up.

    python -m pactline.smoke --api-url http://api:8000 --ui-url http://ui:8501
"""

from __future__ import annotations

import argparse
import subprocess  # nosec B404 - runs this project's own CLI
import sys
import urllib.request

TIMEOUT_S = 10


def ui_ok(ui_url: str) -> str | None:
    """None when the UI answers, else what is wrong."""
    base = ui_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/_stcore/health", timeout=TIMEOUT_S) as r:  # noqa: S310  # nosec B310
            if r.status != 200:
                return f"health returned {r.status}"
        with urllib.request.urlopen(f"{base}/", timeout=TIMEOUT_S) as r:  # noqa: S310  # nosec B310
            if b"<html" not in r.read().lower():
                return "the first page is not HTML"
    except OSError as exc:
        return f"not reachable: {exc}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True)
    parser.add_argument("--ui-url", required=True)
    args = parser.parse_args(argv)
    if not args.ui_url.startswith(("http://", "https://")):
        parser.error("--ui-url must be http(s)")
    doctor = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
        [sys.executable, "-m", "pactline", "doctor", "--api-url", args.api_url], check=False
    )
    problem = ui_ok(args.ui_url)
    print(f"ui: {'ok' if problem is None else problem}")
    return 1 if doctor.returncode != 0 or problem is not None else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
