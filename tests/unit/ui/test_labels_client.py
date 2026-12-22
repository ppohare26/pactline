"""UI building blocks: status labels (NFR-11, T-UI-006), the API client, the lineage graph."""

from __future__ import annotations

import re

import httpx
import pytest

from pactline.config import Environment, Settings
from pactline.store.models import (
    ALERT_STATUSES,
    BATCH_STATUSES,
    INCIDENT_SEVERITIES,
    INCIDENT_STATUSES,
    RUN_STATUSES,
)
from pactline.ui import labels
from pactline.ui.client import ApiCallError, ApiClient
from pactline.ui.main import PAGES, client
from pactline.ui.pages.lineage import dot

WORD = re.compile(r"[A-Za-z]{3,}")


@pytest.mark.parametrize(
    "value", [*RUN_STATUSES, *INCIDENT_STATUSES, *BATCH_STATUSES, *ALERT_STATUSES, "queued", "running"]
)
def test_every_status_has_a_word_not_only_a_colour(value: str) -> None:
    label = labels.status(value)
    assert WORD.search(label) and label != value.upper(), label


@pytest.mark.parametrize("value", [*INCIDENT_SEVERITIES, "error", "warning", "info"])
def test_every_severity_has_a_word(value: str) -> None:
    assert WORD.search(labels.severity(value))


def test_checks_verdicts_and_formats() -> None:
    assert [labels.check(v) for v in (True, False, None)] == ["✅ Passed", "❌ Failed", "➖ Not evaluated"]
    assert labels.verdict("breaking") == "⛔ Breaking" and labels.verdict("odd") == "odd"
    assert labels.status(None) == labels.severity(None) == "—" and labels.status("new_thing") == "New thing"
    assert labels.when("2026-01-02T03:04:05Z") == "2026-01-02 03:04 UTC" and labels.when(None) == "—"
    assert labels.when("not a date") == "not a date"
    assert labels.score(0.875) == "88%" and labels.score(None) == "—"
    assert labels.table([{"a": 1, "b": 2}], {"b": "B"}) == [{"B": 2}]


def _api(handler: httpx.MockTransport, key: str | None = "k") -> ApiClient:
    return ApiClient("http://api.test/", key, transport=handler)


def test_client_sends_the_key_only_on_writes() -> None:
    seen: list[tuple[str, str | None]] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.headers.get("X-API-Key")))
        return httpx.Response(200, json={"items": [{"id": 1}], "next_cursor": None})

    api = _api(httpx.MockTransport(handle))
    assert api.items("/runs", kind="", status=None) == [{"id": 1}]
    api.post("/x")
    api.patch("/y", {})
    api.post_read("/contracts/diff", {})
    assert seen == [("GET", None), ("POST", "k"), ("PATCH", "k"), ("POST", None)]
    assert api.can_write and not _api(httpx.MockTransport(handle), key="").can_write


def test_client_errors() -> None:
    def envelope(req: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": {"code": "busy", "message": "still running"}})

    with pytest.raises(ApiCallError) as exc:
        _api(httpx.MockTransport(envelope)).get("/chaos")
    assert (exc.value.status, exc.value.code) == (409, "busy") and "HTTP 409" in str(exc.value)

    def plain(req: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    with pytest.raises(ApiCallError) as exc:
        _api(httpx.MockTransport(plain)).get("/x")
    assert exc.value.code == "http_error" and exc.value.message == "bad gateway"

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    with pytest.raises(ApiCallError) as exc:
        _api(httpx.MockTransport(down)).get("/x")
    assert exc.value.status == 0 and "make api" in str(exc.value)


def test_lineage_dot_escapes_names() -> None:
    graph = {"asset": 'a"b', "edges": [{"upstream": 'a"b', "downstream": "c\\d", "via": "dbt"}]}
    out = dot(graph)
    assert '"a\\"b" [shape=box, peripheries=2];' in out and '"c\\\\d" [style=dashed' in out


def test_demo_mode_ui_is_read_only() -> None:
    assert client(Settings(api_key="k")).can_write  # type: ignore[arg-type]
    assert not client(Settings(api_key="k", env=Environment.DEMO)).can_write  # type: ignore[arg-type]
    assert [p[2] for p in PAGES] == [
        "overview",
        "contracts",
        "runs",
        "quarantine",
        "incidents",
        "lineage",
        "chaos",
    ]


def test_frame_cells_are_one_arrow_type() -> None:
    """D-048: a check's observed value is a number or a JSON object; tables show objects as text."""
    from pactline.ui.common import _cell

    assert _cell({"min": 1, "max": 2}) == '{"min": 1, "max": 2}'
    assert _cell([1, 2]) == "[1, 2]"
    assert _cell(3.5) == 3.5 and _cell(None) is None and _cell("x") == "x"


def test_a_column_mixing_objects_and_numbers_becomes_one_type() -> None:
    """D-048 (reopened): objects became text but numbers stayed numbers, so the column still mixed."""
    import pyarrow as pa

    from pactline.ui.common import one_type

    rows = one_type(
        [{"Observed": {"mean": 1.5}, "N": 1}, {"Observed": 3, "N": 2}, {"Observed": None, "N": 3}]
    )
    assert [r["Observed"] for r in rows] == ['{"mean": 1.5}', "3", None]
    assert [r["N"] for r in rows] == [1, 2, 3]  # a one-type column is left alone
    pa.Table.from_pylist(rows)  # converts without error
