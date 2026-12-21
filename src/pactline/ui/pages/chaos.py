"""Chaos Lab (FR-24): inject a fault scenario, watch the job, follow it to the incident."""

from __future__ import annotations

from typing import Any

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame, write_note

POLL_S = 2


def _job_view(api: ApiClient, job: dict[str, Any]) -> None:
    st.markdown(
        f"**Job {job['id']}** · {job['dq']} `{job['scenario']}` from {job['start']} · "
        f"{labels.status(job['status'])}"
    )
    if job["status"] == "failed":
        st.error(f"The job failed: {job['error']}", icon="❌")
    if job["status"] != "succeeded":
        return
    st.success(
        f"Reloaded {len(job['days'])} day(s), {job['partitions']} partitions. "
        f"Rows quarantined: {job['rows_quarantined']}. "
        f"Batches blocked: {', '.join(job['blocked']) or 'none'}.",
        icon="✅",
    )
    st.markdown(
        "**Batches in the fault window:** " + (", ".join(f"`{b}`" for b in job["affected"]) or "none")
    )
    if job["incident_ids"]:
        st.markdown(
            "**Incidents opened or updated:** "
            + ", ".join(f"[#{i}](/incidents?id={i})" for i in job["incident_ids"])
        )
    else:
        st.markdown("**Incidents opened or updated:** none (this scenario is not an incident; see Expected).")


def render(api: ApiClient) -> None:
    st.title("Chaos Lab")
    info = fetch(lambda: api.get("/chaos/scenarios"))
    if info is None:
        return
    st.write(
        "Inject a scripted fault into the simulated sources and reload the days it covers, as "
        "`pactline pipeline run --fault` does. Reloading replaces those partitions, so a scenario can be repeated."
    )
    if not info["enabled"]:
        st.info("Chaos is disabled here (demo mode or `PACTLINE_CHAOS_ENABLED=false`).", icon="ℹ️")
    by_id = {s["id"]: s for s in info["scenarios"]}
    scenario = st.selectbox(
        "Scenario",
        list(by_id),
        key="c_scenario",
        format_func=lambda i: f"{by_id[i]['dq']} · {by_id[i]['summary']}",
    )
    s = by_id[scenario]
    st.markdown(f"**Source:** `{s['source']}` · **Window:** {s['window']}  \n**Expected:** {s['expected']}")
    hourly = s["window"].endswith(("hour", "hours"))
    default = info["default_start"] + ("T10" if hourly else "")
    start = st.text_input(
        "Start of the fault window",
        value=default,
        key=f"c_start_{scenario}",
        help=f"YYYY-MM-DD{'THH' if hourly else ''}, between {info['first_day']} and {info['last_day']}.",
    )
    write_note(api)
    if st.button(
        "Inject fault", key="c_go", type="primary", disabled=not (info["enabled"] and api.can_write)
    ):
        job = fetch(lambda: api.post(f"/chaos/{scenario}", {"start": start.strip() or None}))
        if job is not None:
            st.session_state["chaos_job"] = job["id"]

    job_id = st.session_state.get("chaos_job")
    if job_id:
        st.subheader("Current job")
        _follow(api, job_id)

    st.subheader("Recent jobs")
    jobs = fetch(lambda: api.get("/chaos/jobs")) or []
    frame(
        [
            {
                "Job": j["id"],
                "Scenario": f"{j['dq']} {j['scenario']}",
                "Start": j["start"],
                "Status": labels.status(j["status"]),
                "Quarantined": j["rows_quarantined"],
                "Incidents": ", ".join(f"#{i}" for i in j["incident_ids"]),
            }
            for j in jobs
        ]
    )
    st.subheader("Covered by automated tests instead")
    st.caption("Not injected live: killing processes, failing APIs and malicious SQL are tested in CI.")
    frame(
        [
            {"Scenario": c["dq"], "What": c["summary"], "Covered by": c["covered_by"]}
            for c in info["covered_by_tests"]
        ]
    )


@st.fragment(run_every=POLL_S)
def _follow(api: ApiClient, job_id: str) -> None:
    job = fetch(lambda: api.get(f"/chaos/jobs/{job_id}"))
    if job is None:
        return
    _job_view(api, job)
    if job["status"] in ("succeeded", "failed") and st.session_state.get("chaos_done") != job_id:
        st.session_state["chaos_done"] = job_id
        st.rerun()  # refresh "Recent jobs" once, then the fragment idles on a finished job
