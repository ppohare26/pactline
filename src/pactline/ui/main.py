"""The Streamlit app: navigation over the seven pages (FR-23). Run with `make ui`."""

from __future__ import annotations

from collections.abc import Callable

import streamlit as st

from pactline import __version__
from pactline.config import Environment, Settings
from pactline.ui.client import ApiClient
from pactline.ui.pages import chaos, contracts, incidents, lineage, overview, quarantine, runs

PAGES: list[tuple[Callable[[ApiClient], None], str, str, str]] = [
    (overview.render, "Overview", "overview", "🏠"),
    (contracts.render, "Contracts", "contracts", "📜"),
    (runs.render, "Runs & Checks", "runs", "🏃"),
    (quarantine.render, "Quarantine", "quarantine", "🧪"),
    (incidents.render, "Incidents", "incidents", "🚨"),
    (lineage.render, "Lineage", "lineage", "🔗"),
    (chaos.render, "Chaos Lab", "chaos", "🌪️"),
]


def client(settings: Settings) -> ApiClient:
    key = settings.api_key.get_secret_value() if settings.api_key else None
    read_only = settings.env is Environment.DEMO
    return ApiClient(settings.api_url, None if read_only else key)


def _page(render: Callable[[ApiClient], None], api: ApiClient) -> Callable[[], None]:
    def run() -> None:
        render(api)

    run.__name__ = render.__module__.rsplit(".", 1)[-1]
    return run


def main(settings: Settings | None = None, api: ApiClient | None = None, notice: str | None = None) -> None:
    """`api` and `notice` come from the hosted demo (app/demo_app.py): an in-process client and the
    snapshot banner."""
    st.set_page_config(page_title="Pactline", page_icon="📜", layout="wide")
    settings = settings or Settings()
    api = api or client(settings)
    if notice:
        st.info(notice, icon="📸")
    pages = [
        st.Page(_page(fn, api), title=title, url_path=path, icon=icon, default=path == "overview")
        for fn, title, path, icon in PAGES
    ]
    nav = st.navigation(pages)
    with st.sidebar:
        where = "in-process demo" if settings.env is Environment.DEMO and notice else settings.api_url
        st.caption(f"Pactline {__version__} · API {where}")
        st.caption("Writes enabled" if api.can_write else "Read-only")
    nav.run()
