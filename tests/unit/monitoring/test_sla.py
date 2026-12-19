"""SLA checks (FR-15): T-MON-001 freshness (DQ-09) and T-MON-002 volume (DQ-10)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import duckdb
import pytest

from pactline.contracts.models import Contract
from pactline.monitoring import sla
from tests.engine_helpers import T0, contract_doc, hours, make_contract, prop, run

COLS = {"k": "VARCHAR", "ts": "TIMESTAMP"}
VOLUME = {"id": "vol", "type": "library", "metric": "rowCount", "mustBeBetween": [2, 5], "severity": "error"}


def _contract(slas: list[dict[str, Any]], quality: list[dict[str, Any]] | None = None) -> Contract:
    return make_contract(
        contract_doc(
            [
                prop("k", "VARCHAR", required=True, primaryKey=True, primaryKeyPosition=1),
                prop("ts", "TIMESTAMP"),
            ],
            quality=quality,
            sla=slas,
        )
    )


FRESH = _contract([{"id": "fresh", "property": "latency", "value": 2, "unit": "h", "element": "t.ts"}])


def _fresh(con: duckdb.DuckDBPyConnection, as_of_hours: float, up_to: str | None = None) -> sla.SlaResult:
    [res] = sla.freshness(con, FRESH, FRESH.object("t"), T0 + timedelta(hours=as_of_hours), up_to)
    return res


def test_t_mon_001_fresh_within_the_latency_limit(con: duckdb.DuckDBPyConnection) -> None:
    run(con, FRESH, COLS, [("a", hours(0)), ("b", hours(1))], batch_id="B-01")
    res = _fresh(con, 3)
    assert res.passed is True and res.observed == 2.0 and res.unit == "h" and not res.breached
    assert "newest ts = 2026-01-01 01:00:00" in res.detail


def test_t_mon_001_stale_data_breaches(con: duckdb.DuckDBPyConnection) -> None:
    run(con, FRESH, COLS, [("a", hours(0))], batch_id="B-01")
    res = _fresh(con, 2.5)
    assert res.breached and res.observed == 2.5 and res.threshold == 2


def test_freshness_is_judged_on_the_partition_view(con: duckdb.DuckDBPyConnection) -> None:
    """A rerun of an old partition must not look fresh because of later batches."""
    run(con, FRESH, COLS, [("a", hours(0))], batch_id="B-01")
    run(con, FRESH, COLS, [("b", hours(10))], batch_id="B-02")
    assert _fresh(con, 5, up_to="B-01").breached
    assert not _fresh(con, 5).breached  # all batches: newest is hour 10, in the future of as-of


def test_no_published_rows_is_a_breach(con: duckdb.DuckDBPyConnection) -> None:
    run(con, FRESH, COLS, [], batch_id="B-01")
    res = _fresh(con, 1)
    assert res.breached and res.observed is None and res.detail == "no published rows yet"


@pytest.mark.parametrize(
    ("entry", "detail"),
    [
        ({"property": "frequency", "value": 1, "unit": "h"}, "not evaluated"),
        ({"property": "latency", "value": 1, "unit": "fortnight", "element": "t.ts"}, "time unit"),
        ({"property": "latency", "value": 1, "unit": "h", "element": "t.nope"}, "element column"),
    ],
)
def test_unsupported_slas_are_reported_not_evaluated(
    con: duckdb.DuckDBPyConnection, entry: dict[str, Any], detail: str
) -> None:
    c = _contract([entry])
    run(con, c, COLS, [("a", hours(0))], batch_id="B-01")
    [res] = sla.freshness(con, c, c.object("t"), T0)
    assert res.passed is None and not res.breached and detail in res.detail


def test_slas_of_other_objects_are_skipped(con: duckdb.DuckDBPyConnection) -> None:
    c = _contract([{"property": "latency", "value": 1, "unit": "h", "element": "other.ts"}])
    run(con, c, COLS, [("a", hours(0))], batch_id="B-01")
    assert sla.freshness(con, c, c.object("t"), T0) == []


def test_t_mon_002_volume_comes_from_row_count_rules(con: duckdb.DuckDBPyConnection) -> None:
    c = _contract([], quality=[VOLUME])
    low = run(con, c, COLS, [("a", hours(0))], batch_id="B-01")
    ok = run(con, c, COLS, [("a", hours(0)), ("b", hours(0)), ("c", hours(0))], batch_id="B-02")
    [v_low], [v_ok] = sla.volume(low.dataset_results), sla.volume(ok.dataset_results)
    assert v_low.breached and v_low.observed == 1 and v_low.kind == "rowCount" and v_low.unit == "rows"
    assert v_ok.passed is True and v_ok.observed == 3


def test_a_missing_delivery_fails_every_row_count_rule() -> None:
    c = _contract([], quality=[VOLUME])
    [d] = sla.missing_delivery(c.object("t"))
    assert d.passed is False and d.observed == 0 and d.detail == "no delivery"
    assert sla.missing_delivery(FRESH.object("t")) == []  # no rowCount rule, nothing to fail
