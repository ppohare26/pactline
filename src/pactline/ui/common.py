"""Helpers shared by the pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import streamlit as st

from pactline.ui.client import ApiCallError, ApiClient


def fetch[T](call: Callable[[], T]) -> T | None:
    """Run an API call; on failure show the problem as an error box and return None."""
    try:
        return call()
    except ApiCallError as exc:
        st.error(f"**{'API unreachable' if exc.status == 0 else 'API error'}:** {exc}", icon="⚠️")
        return None


def write_note(api: ApiClient) -> None:
    if not api.can_write:
        st.caption("Read-only: set `PACTLINE_API_KEY` in `.env` (as the API has it) to enable actions.")


def frame(rows: list[dict[str, Any]], **kw: Any) -> None:
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch", **kw)
    else:
        st.info("Nothing to show yet.", icon="ℹ️")


def query_int(name: str) -> int | None:
    value = st.query_params.get(name)
    return int(value) if value is not None and value.isdigit() else None
