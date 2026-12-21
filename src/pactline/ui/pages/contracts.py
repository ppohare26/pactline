"""Contracts: every registered contract, its versions and rules, and a version comparison."""

from __future__ import annotations

from typing import Any

import streamlit as st

from pactline.ui import labels
from pactline.ui.client import ApiClient
from pactline.ui.common import fetch, frame


def _show_diff(result: dict[str, Any]) -> None:
    st.markdown(
        f"**Verdict:** {labels.verdict(result['verdict'])} · "
        f"{result['old_version']} → {result['new_version']}"
    )
    if result.get("version_problem"):
        st.warning(f"Version: {result['version_problem']}", icon="⚠️")
    frame(
        [
            {"Rule": c["bc"], "Class": c["label"], "Path": c["path"], "Change": c["message"]}
            for c in result["changes"]
        ]
    )


def render(api: ApiClient) -> None:
    st.title("Contracts")
    contracts = fetch(lambda: api.get("/contracts"))
    if contracts is None:
        return
    if not contracts:
        st.info("No contract is registered. Run `uv run pactline contracts publish`.", icon="ℹ️")
        return
    frame(
        [
            {
                "Contract": c["odcs_id"],
                "Newest version": c["version"],
                "Status": c["status"],
                "Registered": labels.when(c["created_at"]),
            }
            for c in contracts
        ]
    )
    odcs_id = st.selectbox("Contract", [c["odcs_id"] for c in contracts], key="contract")
    detail = fetch(lambda: api.get(f"/contracts/{odcs_id}"))
    history = fetch(lambda: api.get(f"/contracts/{odcs_id}/versions"))
    if detail is None or history is None:
        return
    st.markdown(
        f"**Version** {detail['version']} · **Status** {detail['status']} · "
        f"**Data product** {detail['data_product'] or '—'} · **Checksum** `{detail['checksum'][:12]}`"
    )
    with st.expander(f"Rules ({len(detail['rules'])})"):
        frame(
            [
                {
                    "Rule": r["rule_key"],
                    "Type": r["rule_type"],
                    "Column": r["column_name"],
                    "Severity": labels.severity(r["severity"]),
                    "Dimension": r["dimension"],
                }
                for r in detail["rules"]
            ]
        )
    with st.expander("YAML"):
        st.code(detail["yaml"], language="yaml")

    st.subheader("Versions")
    versions = [v["version"] for v in history["versions"]]
    frame(
        [
            {
                "Version": v["version"],
                "Status": v["status"],
                "Registered": labels.when(v["created_at"]),
                "By": v["created_by"],
            }
            for v in history["versions"]
        ]
    )

    st.subheader("Compare versions")
    if len(versions) >= 2:
        left, right = st.columns(2)
        old = left.selectbox("Old version", versions, index=1, key="old_version")
        new = right.selectbox("New version", versions, index=0, key="new_version")
        if st.button("Compare", key="compare_versions"):
            a = fetch(lambda: api.get(f"/contracts/{odcs_id}", version=old))
            b = fetch(lambda: api.get(f"/contracts/{odcs_id}", version=new))
            if a is not None and b is not None:
                result = fetch(lambda: api.post_read("/contracts/diff", {"old": a["yaml"], "new": b["yaml"]}))
                if result is not None:
                    _show_diff(result)
    else:
        st.caption("Only one version is registered.")
    with st.expander("Compare the newest version with a draft"):
        draft = st.text_area("Draft contract YAML", height=200, key="draft_yaml")
        if st.button("Check the draft", key="compare_draft") and draft.strip():
            result = fetch(lambda: api.post_read("/contracts/diff", {"old": detail["yaml"], "new": draft}))
            if result is not None:
                _show_diff(result)
