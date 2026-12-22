"""The hosted demo's entry point (Streamlit Community Cloud, ADR-0015).

One process, read-only: the pinned snapshot (app/demo_snapshot.json) is downloaded once per
container start, refused unless its SHA-256 matches, and the UI calls the API in-process. Run it
locally with `make demo-app` (PACTLINE_DEMO_SNAPSHOT=<tarball> uses a local file instead).
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))  # Community Cloud installs requirements.txt, not the project

import streamlit as st  # noqa: E402

from pactline.demo import hosted  # noqa: E402
from pactline.ui.client import ApiClient  # noqa: E402
from pactline.ui.main import main  # noqa: E402


@st.cache_resource(show_spinner="Loading the demo snapshot...")
def _demo() -> tuple[hosted.Demo, ApiClient]:
    local = os.environ.get("PACTLINE_DEMO_SNAPSHOT")
    cache = Path(tempfile.gettempdir()) / "pactline-demo"
    demo = hosted.prepare(HERE / "demo_snapshot.json", cache, local=Path(local) if local else None)
    return demo, hosted.in_process_client(demo.settings)


try:
    demo, api = _demo()  # a failure is not cached: the next visit tries again
except Exception as exc:  # shown to the visitor instead of a traceback
    st.set_page_config(page_title="Pactline demo", page_icon="📜")
    st.error(
        "The demo snapshot could not be loaded, so the demo is not shown. "
        f"({type(exc).__name__}: {str(exc)[:300]})",
        icon="⚠️",
    )
    st.caption("The snapshot is pinned by SHA-256 in app/demo_snapshot.json; any other file is refused.")
    st.stop()
main(demo.settings, api=api, notice=demo.notice)
