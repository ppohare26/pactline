"""UI pages (FR-23) rendered in-process with Streamlit's AppTest against the real API app
(no browser; the browser journeys are tests/ui). Also: read-only mode and an unreachable API."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from pactline.api.app import create_app
from pactline.config import Settings
from pactline.pipelines.chaos import ChaosLab
from pactline.store.db import session
from pactline.store.lineage import Edge, replace_edges
from pactline.ui.client import ApiClient
from tests.unit.api.conftest import KEY, WRITE, as_yaml, readings
from tests.unit.api.conftest import settings as settings
from tests.unit.api.test_api import _check_batch
from tests.unit.api.test_chaos_api import FakePipe

V1 = "/api/v1"
PAGES = ["overview", "contracts", "runs", "quarantine", "incidents", "lineage", "chaos"]


def _script(page, api):  # type: ignore[no-untyped-def]  # runs alone inside AppTest: no outer names
    import importlib

    importlib.import_module(f"pactline.ui.pages.{page}").render(api)


@pytest.fixture
def http(settings: Settings) -> Iterator[TestClient]:
    app = create_app(settings)
    app.state.chaos = ChaosLab(settings, lambda s, faults: FakePipe(faults, None, False))  # type: ignore[arg-type,return-value]
    with TestClient(app, raise_server_exceptions=False) as c:
        c.post(f"{V1}/contracts", json={"yaml": as_yaml(readings())}, headers=WRITE)
        c.post(f"{V1}/contracts", json={"yaml": as_yaml(readings("1.1.0", maximum=100))}, headers=WRITE)
        _check_batch(settings, "B1", "(1, 1.0), (2, 99.0), (3, 500.0)")
        with session(settings) as s:
            replace_edges(s, [Edge("bronze/readings", "silver/readings", "dagster"),
                              Edge("silver/readings", "gold/readings_daily", "dbt")])  # fmt: skip
        yield c


def _api(http: TestClient, key: str | None = KEY) -> ApiClient:
    api = ApiClient("http://testserver", key)
    api._http = http  # the API app in-process
    return api


def _run(page: str, api: ApiClient, query: dict[str, str] | None = None) -> AppTest:
    at = AppTest.from_function(_script, args=(page, api), default_timeout=30)
    if query:
        at.query_params.update(query)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [m.value for m in at.success] + [m.value for m in at.info]
    parts += [m.value for m in at.warning] + [m.value for m in at.error] + [m.value for m in at.caption]
    parts += [h.value for h in at.header] + [h.value for h in at.subheader]
    return "\n".join(str(p) for p in parts)


@pytest.mark.parametrize("page", PAGES)
def test_every_page_renders_without_errors(http: TestClient, page: str) -> None:
    at = _run(page, _api(http))
    assert at.title and not at.error, [e.value for e in at.error]


def test_overview_counts(http: TestClient) -> None:
    at = _run("overview", _api(http))
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Open incidents"] == "1"
    assert "Incident #1" in _text(at)


def test_incident_detail_and_acknowledge(http: TestClient) -> None:
    at = _run("incidents", _api(http))
    assert any("failed on silver/readings" in h.value for h in at.header)
    assert "gold/readings_daily" in _text(at)  # blast radius
    at.button(key="i_ack").click().run()
    assert http.get(f"{V1}/incidents/1").json()["status"] == "acknowledged"
    assert any("failed on silver/readings" in h.value for h in at.header)  # still shown (D-029)
    at.text_area(key="i_cause_1").input("sensor unit change").run()
    at.button(key="i_resolve").click().run()
    detail = http.get(f"{V1}/incidents/1").json()
    assert (detail["status"], detail["root_cause"]) == ("resolved", "sensor unit change")


def test_incident_link_selects_it(http: TestClient) -> None:
    at = _run("incidents", _api(http), {"id": "1"})
    assert at.selectbox(key="i_id").value == 1


def test_quarantine_replay_and_discard(http: TestClient) -> None:
    at = _run("quarantine", _api(http))
    assert "Sample of quarantined rows" in _text(at)
    at.button(key="q_replay").click().run()
    assert "rows replayed" in _text(at)  # 1.1.0 allows 99, so one row replays and one stays
    at = _run("quarantine", _api(http))
    assert at.button(key="q_discard").disabled  # needs the confirmation first
    at.checkbox(key="q_sure").check().run()
    at.button(key="q_discard").click().run()
    assert "Discarded 1 rows." in _text(at)


def test_compare_versions_and_a_draft(http: TestClient) -> None:
    at = _run("contracts", _api(http))
    at.button(key="compare_versions").click().run()
    assert "Non-breaking" in _text(at) and "1.0.0 → 1.1.0" in _text(at)
    at.text_area(key="draft_yaml").input(as_yaml(readings("1.2.0", maximum=5))).run()
    at.button(key="compare_draft").click().run()
    assert "Breaking" in _text(at)


def test_runs_and_checks(http: TestClient) -> None:
    at = _run("runs", _api(http))
    assert any("Checks of run" in h.value for h in at.subheader)
    at.selectbox(key="run_kind").select("replay").run()
    assert "Nothing to show yet." in _text(at)


def test_chaos_lab_starts_and_follows_a_job(http: TestClient) -> None:
    at = _run("chaos", _api(http))
    at.selectbox(key="c_scenario").select("dq08-duplicate-batch").run()
    at.button(key="c_go").click().run()
    job = at.session_state["chaos_job"]
    for _ in range(50):
        if http.get(f"{V1}/chaos/jobs/{job}").json()["status"] == "succeeded":
            break
    at.run()
    assert f"Job {job}" in _text(at)


def test_lineage_graph(http: TestClient) -> None:
    at = _run("lineage", _api(http))
    at.selectbox(key="l_asset").select("silver/readings").run()
    assert "Downstream (blast radius)" in _text(at)


def test_read_only_disables_actions(http: TestClient) -> None:
    at = _run("quarantine", _api(http, key=None))
    assert at.button(key="q_replay").disabled and "Read-only" in _text(at)
    at = _run("chaos", _api(http, key=None))
    assert at.button(key="c_go").disabled


@pytest.mark.parametrize("page", PAGES)
def test_an_unreachable_api_is_an_error_box_not_a_crash(page: str) -> None:
    at = _run(page, ApiClient("http://127.0.0.1:9"))
    assert at.error and "not reachable" in at.error[0].value


def test_chaos_disabled_is_explained(settings: Settings) -> None:
    off = settings.model_copy(update={"chaos_enabled": False})
    with TestClient(create_app(off)) as c:
        at = _run("chaos", _api(c))
        assert "Chaos is disabled here" in _text(at) and at.button(key="c_go").disabled


def test_incident_summary_shows_its_grounding_and_can_be_regenerated(
    http: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-20 in the UI: the template by default, each claim with the facts it cites; the button asks
    the model (unreachable in tests: the template stays, with the reason), then a fake model."""
    import json

    from pactline.ai import ollama

    at = _run("incidents", _api(http))
    text = _text(at)
    assert "Template summary (no model summary yet)" in text
    assert "Grounded in: `incident.title` = " in text
    at.button(key="i_summarise").click().run()
    assert "The model could not be used (model unavailable" in _text(at)

    reply = {"claims": [{"text": "1 incident is open.", "cites": ["incident.id", "incident.status"]}]}
    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: lambda m, schema: json.dumps(reply))
    at.button(key="i_summarise").click().run()
    at = _run("incidents", _api(http))
    text = _text(at)
    assert "Written by the local model" in text and "1 incident is open." in text
    assert "Grounded in: `incident.id` = 1 · `incident.status` = open" in text


def test_summarise_needs_a_key(http: TestClient) -> None:
    assert _run("incidents", _api(http, key=None)).button(key="i_summarise").disabled


def test_a_list_cited_whole_is_shown_as_its_items() -> None:
    from pactline.ui.pages.incidents import _shown

    assert _shown(["gold/a", "gold/b"]) == "gold/a, gold/b"
    assert _shown(44) == "44" and _shown("open") == "open"


def _main_script(api, notice):  # type: ignore[no-untyped-def]  # runs alone inside AppTest
    from pactline.config import Environment, Settings
    from pactline.ui.main import main

    main(Settings(env=Environment.DEMO), api=api, notice=notice)


def test_hosted_demo_shows_the_snapshot_banner_and_is_read_only(http: TestClient) -> None:
    api = ApiClient("http://testserver", api_key=None, http=http)
    at = AppTest.from_function(_main_script, args=(api, "Demo snapshot built on 2026-12-22 10:00:00 UTC"))
    at.run(timeout=30)
    assert not at.exception
    assert any("Demo snapshot built on" in i.value for i in at.info)
    captions = " ".join(c.value for c in at.sidebar.caption)
    assert "in-process demo" in captions and "Read-only" in captions


def test_hosted_demo_explains_a_snapshot_it_cannot_load(
    tmp_path: Path, repo_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing or unpinned snapshot is a message, not a traceback."""
    monkeypatch.setenv("PACTLINE_DEMO_SNAPSHOT", str(tmp_path / "missing.tar.gz"))
    at = AppTest.from_file(str(repo_root / "app" / "demo_app.py"), default_timeout=30)
    at.run()
    assert not at.exception
    assert any("could not be loaded" in e.value for e in at.error)


def test_hosted_demo_note_does_not_offer_a_key(http: TestClient) -> None:
    """D-054: on the hosted demo no key can enable actions, so the note must not suggest one."""
    api = ApiClient("http://testserver", api_key=None, http=http, hosted_demo=True)
    at = _run("chaos", api)
    captions = " ".join(c.value for c in at.caption)
    assert "Read-only demo" in captions and "PACTLINE_API_KEY" not in captions
