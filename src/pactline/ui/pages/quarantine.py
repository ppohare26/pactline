"""Quarantine: open batches, a sample of their rows, and Replay or Discard (DQ-14)."""

from __future__ import annotations

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame, write_note

SAMPLE = 20


def render(api: ApiClient) -> None:
    st.title("Quarantine")
    show_all = st.toggle("Include replayed, discarded and cleared batches", key="q_all")
    batches = fetch(lambda: api.items("/quarantine", all=str(show_all).lower()))
    if batches is None:
        return
    frame(
        [
            {
                "Batch": b["id"],
                "Table": b["table_ref"],
                "Partition": b["batch_id"],
                "Open rows": b["row_count"],
                "Status": labels.status(b["status"]),
                "Updated": labels.when(b["updated_at"]),
            }
            for b in batches
        ]
    )
    if not batches:
        return
    by_id = {b["id"]: b for b in batches}
    batch_id = st.selectbox(
        "Batch",
        list(by_id),
        key="q_batch",
        format_func=lambda i: (
            f"#{i} · {by_id[i]['table_ref']} · {by_id[i]['batch_id']} · {by_id[i]['row_count']} open rows"
        ),
    )
    batch = by_id[batch_id]
    rows = fetch(lambda: api.get(f"/quarantine/{batch_id}/rows", limit=SAMPLE))
    if rows is not None:
        st.subheader(f"Sample of quarantined rows (up to {SAMPLE})")
        frame(rows["rows"])
    if batch["status"] != "open":
        return
    st.subheader("Actions")
    write_note(api)
    left, right = st.columns(2)
    with left:
        st.write("Re-check the open rows against the current contract; rows that pass move to silver once.")
        if st.button("Replay batch", key="q_replay", disabled=not api.can_write, type="primary"):
            with st.spinner("Replaying…"):
                done = fetch(lambda: api.post(f"/quarantine/{batch_id}/replay"))
            if done is not None:
                st.success(
                    f"Replay {labels.status(done['status'])}: {done['rows_replayed']} rows replayed, "
                    f"{done['rows_still_quarantined']} still quarantined. "
                    "Incidents resolved: "
                    f"{', '.join(f'#{i}' for i in done['incidents_resolved']) or 'none'}."
                )
    with right:
        st.write("Discard the open rows: they are kept for audit but never published.")
        sure = st.checkbox("I want to discard these rows", key="q_sure", disabled=not api.can_write)
        if st.button("Discard batch", key="q_discard", disabled=not (api.can_write and sure)):
            done = fetch(lambda: api.post(f"/quarantine/{batch_id}/discard"))
            if done is not None:
                st.success(f"Discarded {done['rows_discarded']} rows.")
