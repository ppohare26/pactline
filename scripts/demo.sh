#!/usr/bin/env bash
# The Pactline demo (`make demo`): a source change is quarantined and opens an incident, the
# contract is fixed and published, the rows are replayed (which resolves the incident), and gold is
# rebuilt and checked. Every step's exit code is asserted.
#
# Runs in an isolated workspace (data/demo: its own warehouse, landing zone, copy of the contracts
# and SQLite metadata store), so it never touches data/warehouse or PostgreSQL. Needs the C-MAPSS files (`make data`); weather
# comes from the free Open-Meteo archive unless it is already in data/landing.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEMO="${DEMO_DIR:-$ROOT/data/demo}"
UV="${UV:-uv}"
CONTRACT="$DEMO/contracts/work_orders.odcs.yaml"

bold() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
pactline() { "$UV" run --project "$ROOT" pactline "$@"; }

# expect CODE CMD...: run CMD, fail the demo unless it exits with CODE.
expect() {
  local want="$1"; shift
  set +e; "$@"; local got=$?; set -e
  if [[ "$got" != "$want" ]]; then
    printf '\033[31mdemo failed: expected exit %s, got %s: %s\033[0m\n' "$want" "$got" "$*" >&2
    exit 1
  fi
}

bold "Workspace: $DEMO"
rm -rf "$DEMO"
mkdir -p "$DEMO/landing" "$DEMO/warehouse"
cp -R "$ROOT/contracts" "$DEMO/contracts"
if [[ -d "$ROOT/data/landing/open-meteo" ]]; then
  cp -R "$ROOT/data/landing/open-meteo" "$DEMO/landing/"
fi
export PACTLINE_WAREHOUSE_PATH="$DEMO/warehouse/pactline.duckdb"
export PACTLINE_LANDING_URL="$DEMO/landing"
export PACTLINE_CONTRACTS_DIR="$DEMO/contracts"
export PACTLINE_METADATA_URL="sqlite:///$DEMO/metadata.sqlite"
export PACTLINE_LOG_LEVEL="${PACTLINE_LOG_LEVEL:-WARNING}"

# open_incidents RULE: how many open incidents there are for RULE.
open_incidents() {
  pactline incidents list --json | "$UV" run --project "$ROOT" python -c \
    "import json, sys; print(sum(i['rule'] == sys.argv[1] for i in json.load(sys.stdin)))" "$1"
}
ENUM_RULE="work_orders.work_order_type:enum"

bold "0. Register the contracts in the metadata store"
expect 0 pactline contracts publish

bold "1. Two clean days: every source passes its contract, gold builds and meets its contracts"
expect 0 pactline pipeline run --start 2026-01-01 --days 2
expect 0 pactline lineage show silver/work_orders

bold "2. Day 3: the CMMS starts sending a new work-order type ('oil_analysis')"
pactline pipeline faults | grep cmms-new-type
expect 1 pactline pipeline run --start 2026-01-03 --no-gold --fault cmms-new-type@2026-01-03

bold "3. The rows are in quarantine, with the rule they broke; nothing bad reached silver; an incident is open"
expect 0 pactline quarantine
expect 0 pactline incidents list
[[ "$(open_incidents "$ENUM_RULE")" == 1 ]] || { echo "demo failed: no open incident for $ENUM_RULE" >&2; exit 1; }

bold "4. Replaying against the unchanged contract changes nothing"
expect 1 pactline replay work_orders

bold "5. The owner accepts the new type: a non-breaking minor version (2.0.0 -> 2.1.0)"
cp "$CONTRACT" "$DEMO/work_orders.v2.0.0.odcs.yaml"
"$UV" run --project "$ROOT" python - "$CONTRACT" <<'PY'
import sys
from pathlib import Path

import yaml

path = Path(sys.argv[1])
doc = yaml.safe_load(path.read_text())
prop = next(p for p in doc["schema"][0]["properties"] if p["name"] == "work_order_type")
prop["enum"].append({"value": "oil_analysis"})
doc["version"] = "2.1.0"
path.write_text(yaml.safe_dump(doc, sort_keys=False))
PY
expect 0 pactline validate "$DEMO/contracts"
expect 0 pactline diff "$DEMO/work_orders.v2.0.0.odcs.yaml" "$CONTRACT"
expect 0 pactline contracts publish "$CONTRACT"

bold "6. Replay: the rows now pass and reach silver once; gold is rebuilt and checked; the incident resolves"
expect 0 pactline replay work_orders --gold
[[ "$(open_incidents "$ENUM_RULE")" == 0 ]] || { echo "demo failed: the incident did not resolve" >&2; exit 1; }
expect 0 pactline incidents list --all

bold "7. Replay is idempotent: a second run has nothing to do"
expect 0 pactline replay work_orders
expect 0 pactline quarantine --all

bold "Demo complete. Explore it with the API and the UI:"
echo "  PACTLINE_WAREHOUSE_PATH=$PACTLINE_WAREHOUSE_PATH PACTLINE_METADATA_URL=$PACTLINE_METADATA_URL uv run pactline serve"
echo "  then open http://127.0.0.1:8000/docs"
echo "  and, in a second terminal, the UI: make ui (http://127.0.0.1:8501)"
