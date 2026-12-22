#!/usr/bin/env bash
# Regenerate app/requirements.txt: what the API and UI import (no Dagster, dbt or scikit-learn),
# pinned to the versions in uv.lock. Streamlit Community Cloud installs this file (ADR-0015).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
uv export --project "$ROOT" --format requirements-txt --no-hashes --no-dev --no-emit-project -q > "$TMP/lock.txt"
printf '%s\n' alembic duckdb fastapi fsspec httpx jsonschema pydantic pydantic-settings pyyaml \
  sqlalchemy streamlit tenacity > "$TMP/demo.in"
{
  echo "# The hosted demo's dependencies (Streamlit Community Cloud reads this file next to app/demo_app.py"
  echo "# before the repository root). Only what the API and UI import: no Dagster, dbt or scikit-learn."
  echo "# Pinned to uv.lock; regenerate with \`make demo-requirements\`."
  uv pip compile "$TMP/demo.in" -c "$TMP/lock.txt" --python-version 3.12 --no-header --no-annotate -q
} > "$ROOT/app/requirements.txt"
