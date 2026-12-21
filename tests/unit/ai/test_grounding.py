"""Grounding check for summary claims (FR-20, T-AI-002)."""

from __future__ import annotations

import pytest

from pactline.ai.grounding import check_claim, cite_path

FACTS = {
    "incident.rule": "engine_telemetry.t50:range",
    "incident.asset": "silver/engine_telemetry",
    "incident.status": "open",
    "incident.occurrences": 3,
    "incident.opened_at": "2026-01-02 11:00 UTC",
    "checks[0].failed_rows": 44,
    "checks[0].run.rows_in": 1250,
    "checks[0].run.batch_id": "GW-20260102T10",
    "checks[0].observed": 0.2,
    "checks[0].threshold.lower": 59.8654,
    "blast_radius.count": 4,
}


def test_a_claim_with_its_numbers_and_names_cited_is_grounded() -> None:
    c = check_claim(
        "engine_telemetry.t50:range failed on silver/engine_telemetry for 44 of 1,250 rows in batch GW-20260102T10.",
        [
            "incident.rule",
            "incident.asset",
            "checks[0].failed_rows",
            "checks[0].run.rows_in",
            "checks[0].run.batch_id",
        ],
        FACTS,
    )
    assert c.grounded and c.reason is None


def test_a_claim_without_cites_is_not_grounded() -> None:
    c = check_claim("Something failed.", [], FACTS)
    assert not c.grounded and c.reason == "cites no fact"


def test_an_unknown_path_is_not_grounded() -> None:
    c = check_claim("44 rows failed.", ["checks[0].failed_rows", "checks[9].failed_rows"], FACTS)
    assert c.missing_paths == ("checks[9].failed_rows",) and "unknown fields" in str(c.reason)


@pytest.mark.parametrize("text", ["About 40 rows failed.", "45 rows failed.", "44 rows failed 5 times."])
def test_a_number_not_in_the_cited_facts_is_not_grounded(text: str) -> None:
    c = check_claim(text, ["checks[0].failed_rows"], FACTS)
    assert not c.grounded and c.unsupported_numbers


def test_a_number_from_an_uncited_fact_is_not_grounded() -> None:
    assert not check_claim("44 rows of 1250 failed.", ["checks[0].failed_rows"], FACTS).grounded


def test_ratios_may_be_written_as_percentages_and_floats_rounded() -> None:
    assert check_claim("Only 20% of the expected rows arrived.", ["checks[0].observed"], FACTS).grounded
    assert check_claim("The lower bound was 59.87.", ["checks[0].threshold.lower"], FACTS).grounded
    assert not check_claim("The lower bound was 60.", ["checks[0].threshold.lower"], FACTS).grounded


def test_dates_and_times_come_from_the_cited_timestamp() -> None:
    assert check_claim("Opened at 2026-01-02 11:00 UTC.", ["incident.opened_at"], FACTS).grounded
    c = check_claim("Opened at 2026-01-03 11:00 UTC.", ["incident.opened_at"], FACTS)
    assert c.unsupported_numbers == ("03",)


def test_a_name_not_in_the_cited_facts_is_not_grounded() -> None:
    c = check_claim("The fault reached gold/fct_flight_cycle.", ["blast_radius.count"], FACTS)
    assert c.unsupported_names == ("gold/fct_flight_cycle",)
    c = check_claim("silver/engine_telemetry failed.", ["incident.rule"], FACTS)  # named, not cited
    assert c.unsupported_names == ("silver/engine_telemetry",)


def test_a_state_must_be_cited() -> None:
    """An open incident must not be called resolved (seen with a real model in Stage 9)."""
    c = check_claim("The incident has been resolved.", ["incident.opened_at"], FACTS)
    assert c.unsupported_states == ("resolved",) and "states not in the cited facts" in str(c.reason)
    assert check_claim("The incident is open.", ["incident.status"], FACTS).grounded
    resolved = {**FACTS, "incident.status": "resolved", "incident.resolved_at": "2026-01-02 15:00 UTC"}
    assert check_claim("It was resolved.", ["incident.status"], resolved).grounded
    assert check_claim(
        "It was resolved at 2026-01-02 15:00 UTC.", ["incident.resolved_at"], resolved
    ).grounded


@pytest.mark.parametrize(
    ("cite", "path"),
    [("checks[0].failed_rows", "checks[0].failed_rows"), ("checks[0].failed_rows: 44", "checks[0].failed_rows"),
     ('incident.rule: "x"', "incident.rule"), ("  `incident.asset` ", "incident.asset"), ("", "")],
)  # fmt: skip
def test_cite_path(cite: str, path: str) -> None:
    assert cite_path(cite) == path


def test_a_cite_written_with_a_wrong_value_still_checks_the_real_value() -> None:
    c = check_claim("45 rows failed.", ["checks[0].failed_rows: 45"], FACTS)  # the model's value is ignored
    assert c.cites == ("checks[0].failed_rows",) and c.unsupported_numbers == ("45",)
