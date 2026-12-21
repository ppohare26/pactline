"""Runs & Checks: run history with filters, and every check of a run."""

from __future__ import annotations

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame, query_int

KINDS = ["", "load", "replay", "gold_check", "check"]
STATUSES = ["", "succeeded", "blocked", "no_delivery", "nothing_to_replay", "failed"]


def render(api: ApiClient) -> None:
    st.title("Runs & Checks")
    a, b, c = st.columns(3)
    kind = a.selectbox("Kind", KINDS, format_func=lambda k: k or "All kinds", key="run_kind")
    status = b.selectbox(
        "Status", STATUSES, format_func=lambda s: labels.status(s) if s else "All statuses", key="run_status"
    )
    asset = c.text_input("Asset", placeholder="e.g. silver/engine_telemetry", key="run_asset")
    runs = fetch(lambda: api.items("/runs", kind=kind, status=status, asset=asset.strip()))
    if runs is None:
        return
    frame(
        [
            {
                "Run": r["id"],
                "Kind": r["kind"],
                "Asset": r["asset_key"],
                "Partition": r["partition_key"],
                "Status": labels.status(r["status"]),
                "Rows in": r["rows_in"],
                "Valid": r["rows_valid"],
                "Quarantined": r["rows_quarantined"],
                "Deduplicated": r["rows_deduplicated"],
                "Ended": labels.when(r["ended_at"]),
                "Seconds": round(r["duration_s"], 2),
            }
            for r in runs
        ]
    )
    if not runs:
        return
    ids = [r["id"] for r in runs]
    wanted = query_int("run")
    run_id = st.selectbox("Run", ids, index=ids.index(wanted) if wanted in ids else 0, key="run_id")
    checks = fetch(lambda: api.items(f"/runs/{run_id}/checks"))
    if checks is None:
        return
    st.subheader(f"Checks of run {run_id}")
    frame(
        [
            {
                "Kind": ch["check_kind"],
                "Check": ch["check_key"],
                "Severity": labels.severity(ch["severity"]),
                "Result": labels.check(ch["passed"]),
                "Failed rows": ch["failed_rows"],
                "Observed": ch["observed"],
                "Threshold": ch["threshold"],
                "Detail": ch["detail"],
            }
            for ch in checks
        ]
    )
