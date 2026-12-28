"""Grounding check for summary claims (FR-20, T-AI-002)."""

from __future__ import annotations

import pytest

from pactline.ai.grounding import check_claim, cite_path, list_items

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
    "blast_radius.assets[0]": "gold/fct_engine_cycle",
    "blast_radius.assets[1]": "gold/ml_rul_features",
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


def test_a_list_of_plain_values_may_be_cited_whole() -> None:
    c = check_claim(
        "Downstream: gold/fct_engine_cycle and gold/ml_rul_features.", ["blast_radius.assets"], FACTS
    )
    assert c.grounded, c.reason
    other = check_claim("Downstream: gold/dim_date.", ["blast_radius.assets"], FACTS)
    assert other.unsupported_names == ("gold/dim_date",)


def test_a_list_of_objects_is_not_a_citation_of_everything_in_it() -> None:
    assert list_items("checks", FACTS) == []
    c = check_claim("44 rows failed.", ["checks"], FACTS)
    assert c.missing_paths == ("checks",) and not c.grounded
    assert list_items("blast_radius", FACTS) == []


@pytest.mark.parametrize(
    "text",
    ["It failed for 0 of 1,250 rows.", "It failed for 1 row out of 1,250 rows.", "1250 in 1250 rows failed."],
)
def test_a_share_of_rows_needs_a_cited_failed_rows(text: str) -> None:
    """A check without failing rows (volume, freshness, anomaly) cannot be told as "N of M rows"."""
    c = check_claim(
        text, ["checks[0].run.rows_in", "incident.occurrences"], FACTS | {"incident.occurrences": 0}
    )
    assert not c.grounded and c.unsupported_shares and "failed_rows" in (c.reason or "")


def test_a_share_of_rows_with_failed_rows_cited_is_grounded() -> None:
    c = check_claim("44 of 1,250 rows failed.", ["checks[0].failed_rows", "checks[0].run.rows_in"], FACTS)
    assert c.grounded, c.reason
    other = check_claim("0 valid rows out of 1,250.", ["checks[0].run.rows_in", "incident.occurrences"],
                        FACTS | {"incident.occurrences": 0})  # fmt: skip
    assert other.unsupported_shares == ()  # "valid rows out of" is not a failure share


# Rule 6: direction words (T-AI-002). Three threshold shapes: a range, `{lower, upper}`, a number.
VOLUME = {"checks[0].observed": 649, "checks[0].threshold[0]": 20, "checks[0].threshold[1]": 250}
ANOMALY = {
    "checks[0].observed": 22,
    "checks[0].threshold.lower": 59.6763,
    "checks[0].threshold.upper": 132.3237,
}
FRESHNESS = {"checks[0].observed": 4.051, "checks[0].threshold": 2}


@pytest.mark.parametrize(
    ("facts", "text", "wrong"),
    [
        (VOLUME, "The batch had 649 rows, above the range of 20 to 250.", ()),
        (VOLUME, "The batch had 649 rows, below the range of 20 to 250.", ("below",)),
        (VOLUME, "The batch had 649 rows, fewer than expected.", ("fewer than",)),
        (ANOMALY, "22 distinct rows is below the expected 59.6763.", ()),
        (ANOMALY, "22 distinct rows exceeds the expected 132.3237.", ("exceeds",)),
        (FRESHNESS, "The newest event is 4.051 hours old, more than the limit of 2.", ()),
        (FRESHNESS, "The newest event is 4.051 hours old, under the limit of 2.", ("under",)),
    ],
)
def test_a_direction_must_agree_with_the_cited_check(facts: dict, text: str, wrong: tuple) -> None:  # type: ignore[type-arg]
    c = check_claim(text, list(facts), facts)
    assert c.wrong_directions == wrong
    assert c.grounded is (not wrong)
    if wrong:
        assert c.reason == f"a direction the cited check does not show: {wrong[0]}"


def test_a_value_inside_its_range_is_neither_above_nor_below() -> None:
    facts = {"checks[0].observed": 100, "checks[0].threshold[0]": 20, "checks[0].threshold[1]": 250}
    for text in ("100 rows, above the range 20 to 250.", "100 rows, below the range 20 to 250."):
        assert check_claim(text, list(facts), facts).wrong_directions != ()


def test_a_direction_is_judged_only_for_a_cited_check() -> None:
    facts = {**VOLUME, "checks[0].run.rows_in": 649}
    c = check_claim("The batch had 649 rows, below normal.", ["checks[0].run.rows_in"], facts)
    assert c.wrong_directions == ()  # no observed, threshold or detail cited: nothing to compare


def test_a_direction_cited_through_the_detail_is_judged() -> None:
    facts = {**VOLUME, "checks[0].detail": "649 rows, expected 20 to 250"}
    c = check_claim(
        "Volume was below the expected range: 649 rows, expected 20 to 250.", ["checks[0].detail"], facts
    )
    assert c.wrong_directions == ("below",)


@pytest.mark.parametrize(
    "text",
    [
        "649 rows: above the usual 20, below the 1,000 seen last week.",  # both directions
        "22 distinct rows, below the median of 96.",  # a comparison with the median
        "The check ran over the last 24 hours and saw 649 rows.",  # "over" is no comparison
    ],
)
def test_claims_the_rule_does_not_judge(text: str) -> None:
    facts = {**ANOMALY, "checks[0].observed": 649, "checks[0].threshold.median": 96}
    assert check_claim(text, list(facts), facts).wrong_directions == ()


def test_a_check_without_a_numeric_observed_value_is_skipped() -> None:
    facts = {"checks[0].observed": "n/a", "checks[0].threshold": 2}
    assert check_claim("It was above the limit of 2.", list(facts), facts).wrong_directions == ()
