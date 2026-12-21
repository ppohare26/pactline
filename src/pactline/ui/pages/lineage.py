"""Lineage: upstream and downstream of an asset, as a graph and as lists (FR-18)."""

from __future__ import annotations

from typing import Any

import streamlit as st

from pactline.ui.client import ApiCallError, ApiClient
from pactline.ui.common import fetch, frame

DEFAULT = "silver/engine_telemetry"


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def dot(graph: dict[str, Any]) -> str:
    """A Graphviz DOT graph: the chosen asset is a double box; dbt edges are dashed."""
    lines = ["digraph lineage {", "rankdir=LR;", 'node [shape=box, fontname="Helvetica"];']
    lines.append(f"{_quote(graph['asset'])} [shape=box, peripheries=2];")
    for e in graph["edges"]:
        style = ' [style=dashed, label="dbt"]' if e["via"] == "dbt" else ""
        lines.append(f"{_quote(e['upstream'])} -> {_quote(e['downstream'])}{style};")
    lines.append("}")
    return "\n".join(lines)


def render(api: ApiClient) -> None:
    st.title("Lineage")
    runs = fetch(lambda: api.items("/runs", limit=200)) or []
    seen = sorted({r["asset_key"] for r in runs})
    known = seen or [DEFAULT]
    start = known.index(DEFAULT) if DEFAULT in known else 0
    asset = st.selectbox("Asset", known, index=start, key="l_asset", accept_new_options=True)
    try:
        graph = api.get("/lineage", asset=asset)
    except ApiCallError as exc:
        if exc.code != "not_found":
            st.error(f"**API error:** {exc}", icon="⚠️")
            return
        st.info(
            f"No lineage for `{asset}` yet. It is stored after every gold check and by "
            "`uv run pactline lineage refresh`.",
            icon="ℹ️",
        )
        return
    st.graphviz_chart(dot(graph), width="stretch")
    st.caption("Double box: the chosen asset. Dashed arrows: built by dbt; solid: Dagster pipeline steps.")
    left, right = st.columns(2)
    with left:
        st.subheader("Upstream")
        frame([{"Asset": n["asset"], "Steps away": n["depth"]} for n in graph["upstream"]])
    with right:
        st.subheader("Downstream (blast radius)")
        frame([{"Asset": n["asset"], "Steps away": n["depth"]} for n in graph["downstream"]])
