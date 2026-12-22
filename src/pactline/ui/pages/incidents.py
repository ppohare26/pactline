"""Incidents: list, detail with summary, timeline, blast radius and alerts; acknowledge and resolve."""

from __future__ import annotations

from typing import Any

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame, query_int, write_note

STATUSES = ["open", "acknowledged", "resolved", ""]
SEVERITIES = ["", "critical", "high", "medium", "low"]


def render(api: ApiClient) -> None:
    st.title("Incidents")
    wanted = query_int("id")
    a, b = st.columns(2)
    status = a.selectbox(
        "Status",
        STATUSES,
        index=3 if wanted else 0,
        key="i_status",
        format_func=lambda s: labels.status(s) if s else "All statuses",
    )
    severity = b.selectbox(
        "Severity",
        SEVERITIES,
        key="i_severity",
        format_func=lambda s: labels.severity(s) if s else "All severities",
    )
    rows = fetch(lambda: api.items("/incidents", status=status, severity=severity))
    if rows is None:
        return
    frame(
        [
            {
                "Incident": i["id"],
                "Severity": labels.severity(i["severity"]),
                "Status": labels.status(i["status"]),
                "Title": i["title"],
                "Asset": i["asset_key"],
                "Occurrences": i["occurrences"],
                "Opened": labels.when(i["opened_at"]),
                "Last seen": labels.when(i["last_seen_at"]),
            }
            for i in rows
        ]
    )
    ids = [i["id"] for i in rows]
    if wanted and wanted not in ids:
        ids.insert(0, wanted)
    if not ids:
        return
    incident_id = st.selectbox(
        "Incident",
        ids,
        index=ids.index(wanted) if wanted in ids else 0,
        key="i_id",
        format_func=lambda i: f"#{i}",
    )
    detail = fetch(lambda: api.get(f"/incidents/{incident_id}"))
    timeline = fetch(lambda: api.get(f"/incidents/{incident_id}/timeline"))
    if detail is None or timeline is None:
        return
    st.header(f"#{detail['id']} {detail['title']}")
    st.markdown(
        f"{labels.severity(detail['severity'])} · {labels.status(detail['status'])} · "
        f"asset `{detail['asset_key']}` · rule `{detail['rule_key']}` · seen {detail['occurrences']} times"
    )
    st.markdown(
        f"Opened {labels.when(detail['opened_at'])} · last seen {labels.when(detail['last_seen_at'])}"
        + (f" · resolved {labels.when(detail['resolved_at'])}" if detail["resolved_at"] else "")
    )
    if detail["root_cause"]:
        st.markdown(f"**Root cause:** {detail['root_cause']}")
    _summary(api, incident_id, detail.get("summary"))
    st.subheader("Blast radius")
    if detail["blast_radius"]:
        st.markdown("Downstream of this asset: " + ", ".join(f"`{a}`" for a in detail["blast_radius"]))
    else:
        st.caption("Nothing downstream (or lineage not refreshed yet).")
    st.subheader("Timeline")
    frame(
        [
            {
                "When": labels.when(e["at"]),
                "Event": e["event_type"].replace("_", " "),
                "By": e["actor"] or "pipeline",  # automatic events have no person
                "Run": e["run_id"],
                "Detail": (e["detail"] or {}).get("detail") or "",
            }
            for e in timeline
        ]
    )
    st.subheader("Alerts")
    frame(
        [
            {
                "When": labels.when(x["created_at"]),
                "Status": labels.status(x["status"]),
                "Channel": x["channel"],
                "Event": x["event_type"],
                "Note": x["error"] or "",
            }
            for x in detail["alerts"]
        ]
    )

    if detail["status"] == "resolved":
        return
    st.subheader("Actions")
    write_note(api)
    cause = st.text_area("Root cause (optional)", key=f"i_cause_{incident_id}", max_chars=2000)
    left, right = st.columns(2)
    ack = detail["status"] == "open" and left.button("Acknowledge", key="i_ack", disabled=not api.can_write)
    if ack and fetch(lambda: api.patch(f"/incidents/{incident_id}", {"status": "acknowledged"})) is not None:
        _keep(incident_id)
    if right.button("Resolve", key="i_resolve", type="primary", disabled=not api.can_write):
        body: dict[str, str] = {"status": "resolved"}
        if cause.strip():
            body["root_cause"] = cause.strip()
        if fetch(lambda: api.patch(f"/incidents/{incident_id}", body)) is not None:
            _keep(incident_id)


SUMMARY_TIMEOUT_S = 300.0  # a small model on a laptop: usually 10-40 s


def _shown(value: object) -> str:
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def _summary(api: ApiClient, incident_id: int, summary: dict[str, Any] | None) -> None:
    """The summary (FR-20): each claim with the facts it is grounded in."""
    st.subheader("Summary")
    if summary:
        if summary["source"] == "model":
            st.caption(f"Written by the local model `{summary['model']}` from incident metadata only; "
                       f"every claim below is checked against the facts it cites.")  # fmt: skip
        else:
            st.caption("Template summary (no model summary yet). Built from incident metadata only.")
        if summary.get("stale"):
            st.warning("The incident changed after this summary was written: summarise again for the latest.")
        for claim in summary["claims"]:
            st.markdown(f"- {claim['text']}")
            cited = " · ".join(f"`{c['field']}` = {_shown(c['value'])}" for c in claim["cites"])
            st.caption(f"Grounded in: {cited}")
        if summary.get("dropped_claims"):
            st.caption(f"{summary['dropped_claims']} model claim(s) were dropped: not grounded in the facts.")
    pressed = st.button(
        "Summarise with the local model", key="i_summarise", disabled=not api.can_write,
        help="Runs a small model on this machine (Ollama); takes a few seconds to a minute.",
    )  # fmt: skip
    if pressed:
        with st.spinner("The local model is writing a summary..."):
            out = fetch(lambda: api.post(f"/incidents/{incident_id}/summary", timeout_s=SUMMARY_TIMEOUT_S))
        if out is not None and out["source"] == "model":
            _keep(incident_id)
        elif out is not None:
            st.info(f"The model could not be used ({out['fallback_reason']}); the template summary is shown.")


def _keep(incident_id: int) -> None:
    """Rerun with the incident still shown, even if it no longer matches the status filter."""
    st.query_params["id"] = str(incident_id)
    st.rerun()
