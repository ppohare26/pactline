"""Helpers shared by the pages."""

from __future__ import annotations

import json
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
    if api.hosted_demo:  # no key can turn writes on here (D-054)
        st.caption("Read-only demo: actions are turned off. Run Pactline locally to try them.")
    elif not api.can_write:
        st.caption("Read-only: set `PACTLINE_API_KEY` in `.env` (as the API has it) to enable actions.")


def _cell(value: Any) -> Any:
    """A JSON object or list as compact text: a column that mixes them with numbers (a check's
    observed value) cannot be one Arrow type (D-048)."""
    return (
        json.dumps(value, separators=(", ", ": "), default=str) if isinstance(value, dict | list) else value
    )


def one_type(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows whose columns each hold one Arrow type: JSON objects and lists become text, and a column
    that then mixes text with numbers or booleans becomes all text (D-048)."""
    rows = [{k: _cell(v) for k, v in r.items()} for r in rows]
    mixed = {
        k
        for k in {k for r in rows for k in r}
        if len({type(r.get(k)) for r in rows if r.get(k) is not None}) > 1
    }
    return [{k: (str(v) if k in mixed and v is not None else v) for k, v in r.items()} for r in rows]


def frame(rows: list[dict[str, Any]], **kw: Any) -> None:
    if rows:
        st.dataframe(one_type(rows), hide_index=True, width="stretch", **kw)
    else:
        st.info("Nothing to show yet.", icon="ℹ️")


def query_int(name: str) -> int | None:
    value = st.query_params.get(name)
    return int(value) if value is not None and value.isdigit() else None
