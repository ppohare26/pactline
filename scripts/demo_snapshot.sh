#!/usr/bin/env bash
# Build the hosted demo's snapshot (ADR-0015): the scripted demo (scripts/demo.sh: an incident
# opened, fixed by a contract change and resolved by replay), then two more seeded days with faults
# that stay open, so the read-only demo has open incidents, quarantine and a timeline to show.
# Summaries are not generated: the demo shows the template built from each incident's facts.
#
# Used by the manual-only workflow .github/workflows/demo-snapshot.yml; runs locally the same way:
#   make demo-snapshot    (needs `make data`; writes dist/pactline-demo-snapshot-<built>.tar.gz)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEMO="${DEMO_DIR:-$ROOT/data/demo}"
OUT="${OUT_DIR:-$ROOT/dist}"
SOURCE="${SNAPSHOT_SOURCE:-local build}"
UV="${UV:-uv}"
pactline() { "$UV" run --project "$ROOT" pactline "$@"; }

DEMO_DIR="$DEMO" "$ROOT/scripts/demo.sh"

export PACTLINE_WAREHOUSE_PATH="$DEMO/warehouse/pactline.duckdb"
export PACTLINE_LANDING_URL="$DEMO/landing"
export PACTLINE_CONTRACTS_DIR="$DEMO/contracts"
export PACTLINE_METADATA_URL="sqlite:///$DEMO/metadata.sqlite"
export PACTLINE_LOG_LEVEL="${PACTLINE_LOG_LEVEL:-WARNING}"
export PACTLINE_AI_ENABLED=false

printf '\n\033[1m== %s\033[0m\n' "Days 4-5: faults left open for the demo (unit switch, missing engine)"
# Exit 1 is expected: the faults are caught and quarantined.
set +e
pactline pipeline run --start 2026-01-04 --days 2 \
  --fault dq06-unit-switch@2026-01-04T10 --fault dq11-missing-engine@2026-01-05
got=$?
set -e
[[ "$got" == 1 ]] || { echo "snapshot failed: expected the faulted days to exit 1, got $got" >&2; exit 1; }
pactline incidents list

printf '\n\033[1m== %s\033[0m\n' "Pack and audit the snapshot"
pactline demo snapshot --workspace "$DEMO" --out "$OUT" --source "$SOURCE" --pin "$OUT/demo_snapshot.json"
