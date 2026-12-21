"""T-UI-001…006: the five UI journeys of the test plan and the accessibility checks, in a real
browser against the real API. Streamlit draws tables on a canvas, so the journeys assert on
headings, text and messages rather than table cells."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.ui.conftest import Stack

pytestmark = pytest.mark.ui
TIMEOUT = 30_000


def _open(page: Page, stack: Stack, path: str) -> None:
    page.goto(f"{stack.ui}/{path}")
    page.get_by_test_id("stApp").wait_for(timeout=TIMEOUT)
    expect(page.get_by_test_id("stStatusWidget")).to_have_count(0, timeout=TIMEOUT)  # finished running


def _choose(page: Page, label: str, option: str | re.Pattern[str]) -> None:
    box = page.get_by_test_id("stSelectbox").filter(has_text=label)
    box.click()
    page.get_by_role("option", name=option).first.click()
    _settle(page)


def _settle(page: Page) -> None:
    """Wait until Streamlit has finished the rerun an interaction started. Acting during a rerun
    can hit a widget that is about to be replaced, and the action is lost (seen on CI runners)."""
    page.wait_for_timeout(300)  # the status widget appears only once the rerun is under way
    expect(page.get_by_test_id("stStatusWidget")).to_have_count(0, timeout=TIMEOUT)


def _no_errors(page: Page) -> None:
    expect(page.get_by_test_id("stException")).to_have_count(0)
    expect(page.get_by_text("API error")).to_have_count(0)
    expect(page.get_by_text("API unreachable")).to_have_count(0)


def test_ui_001_overview(page: Page, stack: Stack) -> None:
    _open(page, stack, "")
    expect(page.get_by_role("heading", name="Overview", level=1)).to_be_visible()
    for text in (
        "Open incidents",
        "Data products",
        "Incidents needing attention",
        "Recent runs",
        "Recent alerts",
    ):
        expect(page.get_by_text(text, exact=True).first).to_be_visible()
    expect(page.get_by_role("link", name=re.compile(r"Incident #\d+"))).not_to_have_count(0)
    for title in ("Contracts", "Runs & Checks", "Quarantine", "Incidents", "Lineage", "Chaos Lab"):
        expect(page.get_by_test_id("stSidebarNav").get_by_text(title, exact=True)).to_be_visible()
    _no_errors(page)


def test_ui_002_inspect_and_acknowledge_an_incident(page: Page, stack: Stack) -> None:
    _open(page, stack, "incidents")

    expect(page.get_by_role("heading", name="Incidents", level=1)).to_be_visible()
    expect(page.get_by_role("heading", name=re.compile(r"#\d+ .+ failed on silver"))).to_be_visible(
        timeout=TIMEOUT
    )
    for section in ("Blast radius", "Timeline", "Alerts"):
        expect(page.get_by_role("heading", name=section)).to_be_visible()
    expect(page.get_by_text("gold/fct_flight_cycle").first).to_be_visible()  # downstream of silver telemetry
    page.get_by_role("button", name="Acknowledge").click()
    expect(page.get_by_text("🟡 Acknowledged").first).to_be_visible(timeout=TIMEOUT)
    _no_errors(page)


def test_ui_002b_an_incident_link_opens_it(page: Page, stack: Stack) -> None:
    _open(page, stack, "incidents?id=1")
    expect(page.get_by_role("heading", name=re.compile(r"#1 "))).to_be_visible()


def test_ui_003_replay_a_quarantined_batch(page: Page, stack: Stack) -> None:
    _open(page, stack, "quarantine")
    expect(page.get_by_role("heading", name="Quarantine", level=1)).to_be_visible()
    expect(page.get_by_role("heading", name=re.compile("Sample of quarantined rows"))).to_be_visible()
    page.get_by_role("button", name="Replay batch").click()
    # The unit switch is still in the data, so the rows stay quarantined: the replay reports it.
    expect(page.get_by_text(re.compile(r"Replay .+ rows replayed, \d+ still quarantined"))).to_be_visible(
        timeout=TIMEOUT
    )
    _no_errors(page)


def test_ui_004_run_a_chaos_scenario(page: Page, stack: Stack) -> None:
    _open(page, stack, "chaos")
    expect(page.get_by_role("heading", name="Chaos Lab", level=1)).to_be_visible()
    _choose(page, "Scenario", re.compile("DQ-06"))
    # The start field is re-created per scenario: wait for DQ-06's before typing into it.
    expect(page.get_by_text("Every row of the window quarantined by the T50 range rule")).to_be_visible()
    start = page.get_by_role("textbox", name="Start of the fault window")
    start.fill("2026-01-04T10")
    start.press("Enter")
    _settle(page)
    expect(start).to_have_value("2026-01-04T10")
    page.get_by_role("button", name="Inject fault").click()
    expect(page.get_by_text(re.compile(r"Job [0-9a-f]{12} .* ✅ Succeeded"))).to_be_visible(timeout=120_000)
    expect(page.get_by_text("Incidents opened or updated:")).to_be_visible()
    expect(page.get_by_role("link", name=re.compile(r"#\d+"))).not_to_have_count(0)
    expect(page.get_by_role("heading", name="Covered by automated tests instead")).to_be_visible()
    _no_errors(page)


def test_ui_005_compare_contract_versions(page: Page, stack: Stack) -> None:
    _open(page, stack, "contracts")
    expect(page.get_by_role("heading", name="Contracts", level=1)).to_be_visible()
    _choose(page, "Contract", "pactline-work-orders")
    expect(
        page.get_by_text("**Version** 2.1.0").or_(page.get_by_text(re.compile("Version 2.1.0")))
    ).to_be_visible()
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text(re.compile(r"Verdict: .*Non-breaking.* 2\.0\.0 → 2\.1\.0"))).to_be_visible(
        timeout=TIMEOUT
    )
    _no_errors(page)


def test_ui_006_accessibility(page: Page, stack: Stack) -> None:
    """NFR-11: page language, headings on every page, labelled controls, and status shown as text.
    (Colour-only status is ruled out in code: tests/unit/ui/test_labels.py.)"""
    for path in ("", "contracts", "runs", "quarantine", "incidents", "lineage", "chaos"):
        _open(page, stack, path)
        expect(page.locator("h1")).to_have_count(1)
        assert page.locator("html").get_attribute("lang"), path
        for box in page.get_by_test_id("stSelectbox").all():
            assert box.get_by_test_id("stWidgetLabel").inner_text().strip(), f"{path}: unlabelled selectbox"
        for field in page.locator("input[type=text], textarea").all():
            assert field.get_attribute("aria-label"), f"{path}: unlabelled text field"
        _no_errors(page)


def test_lineage_page_draws_the_graph(page: Page, stack: Stack) -> None:
    _open(page, stack, "lineage")
    expect(page.get_by_role("heading", name="Lineage", level=1)).to_be_visible()
    expect(page.get_by_test_id("stGraphVizChart")).to_be_visible(timeout=TIMEOUT)
    expect(page.get_by_role("heading", name=re.compile("Downstream"))).to_be_visible()
    _no_errors(page)


def test_runs_page_shows_checks(page: Page, stack: Stack) -> None:
    _open(page, stack, "runs")
    expect(page.get_by_role("heading", name="Runs & Checks", level=1)).to_be_visible()
    expect(page.get_by_role("heading", name=re.compile(r"Checks of run \d+"))).to_be_visible()
    _no_errors(page)
