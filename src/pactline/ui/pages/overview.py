"""Overview: reliability per data product, open incidents, recent runs and alerts."""

from __future__ import annotations

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame


def render(api: ApiClient) -> None:
    st.title("Overview")
    products = fetch(lambda: api.get("/data-products"))
    open_incidents = fetch(lambda: api.items("/incidents", status="open"))
    acked = fetch(lambda: api.items("/incidents", status="acknowledged"))
    runs = fetch(lambda: api.items("/runs", limit=50))
    alerts = fetch(lambda: api.items("/alerts", limit=10))
    if products is None or open_incidents is None or acked is None or runs is None or alerts is None:
        return
    active = open_incidents + acked
    bad_runs = [r for r in runs if r["status"] in ("blocked", "failed", "no_delivery")]
    a, b, c, d = st.columns(4)
    a.metric("Open incidents", len(open_incidents))
    b.metric("Critical, not resolved", sum(1 for i in active if i["severity"] == "critical"))
    c.metric(
        "Problem runs (last 50)",
        len(bad_runs),
        help="Runs that were blocked, failed or had no delivery.",
    )
    d.metric("Rows quarantined (last 50 runs)", sum(r["rows_quarantined"] for r in runs))

    st.subheader("Data products")
    frame(
        [
            {
                "Data product": p["name"],
                "Owner": p["owner"],
                "Contracts": ", ".join(p["contracts"]),
                "Reliability": labels.score(p["reliability_score"]),
                "Runs considered": p["runs_considered"],
            }
            for p in products
        ]
    )
    st.caption("Reliability: the share of recent load and gold-check runs with no error-severity failure.")

    st.subheader("Incidents needing attention")
    frame(
        [
            {
                "Incident": f"#{i['id']}",
                "Severity": labels.severity(i["severity"]),
                "Status": labels.status(i["status"]),
                "Title": i["title"],
                "Asset": i["asset_key"],
                "Occurrences": i["occurrences"],
                "Last seen": labels.when(i["last_seen_at"]),
            }
            for i in active
        ]
    )
    for i in active[:10]:
        st.markdown(f"- [Incident #{i['id']}: {i['title']}](/incidents?id={i['id']})")

    left, right = st.columns(2)
    with left:
        st.subheader("Recent runs")
        frame(
            [
                {
                    "Run": r["id"],
                    "Kind": r["kind"],
                    "Asset": r["asset_key"],
                    "Partition": r["partition_key"],
                    "Status": labels.status(r["status"]),
                    "Quarantined": r["rows_quarantined"],
                }
                for r in runs[:15]
            ]
        )
    with right:
        st.subheader("Recent alerts")
        frame(
            [
                {
                    "Alert": a["id"],
                    "Incident": f"#{a['incident_id']}",
                    "Status": labels.status(a["status"]),
                    "Channel": a["channel"],
                    "Event": a["event_type"],
                    "When": labels.when(a["created_at"]),
                }
                for a in alerts
            ]
        )
