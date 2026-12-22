"""Contract drafting from profiled data (FR-04; T-DRAFT-001, T-DRAFT-002, T-CLI-005)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest
import yaml
from typer.testing import CliRunner

from pactline.ai import draft as drafting
from pactline.ai import ollama
from pactline.ai.draft import DraftError, describe_columns, draft_contract, profile
from pactline.ai.summary import ModelError
from pactline.cli import app
from pactline.contracts.loader import load_contract, validate_document
from pactline.contracts.registry import RegistryError
from pactline.store import registry
from pactline.store.db import session


def _sample(path: Path, rows: int = 200) -> Path:
    con = duckdb.connect()
    con.execute(
        f"""COPY (SELECT
              'ESN-' || lpad(CAST(i AS VARCHAR), 3, '0') AS serial,
              i AS cycle,
              518.67 AS t2_constant,
              CASE WHEN i % 2 = 0 THEN 21.61 ELSE 21.60 END AS two_values,
              642.0 + (i % 37) * 0.05 AS t24_varying,
              CASE i % 3 WHEN 0 THEN 'sea_level' WHEN 1 THEN 'alt_10k' ELSE 'alt_20k' END AS regime,
              CASE WHEN i % 10 = 0 THEN NULL ELSE i * 1.5 END AS sometimes_null,
              TIMESTAMP '2026-01-01 00:00:00' + to_hours(i) AS event_time,
              i % 2 = 0 AS flag
            FROM range(1, {rows + 1}) t(i)) TO '{path}' (FORMAT parquet)"""
    )
    return path


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    return _sample(tmp_path / "sample.parquet")


def _props(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {p["name"]: p for p in doc["schema"][0]["properties"]}


def _varying(p: dict[str, Any]) -> bool | None:
    return next(
        (c["value"] for c in p.get("customProperties", []) if c["property"] == "varyingByDesign"), None
    )


def test_a_draft_is_valid_odcs_with_status_draft(sample: Path) -> None:
    """T-DRAFT-001."""
    doc = draft_contract(profile(sample), "readings", sample.name, now=datetime(2026, 1, 1, tzinfo=UTC))
    report = validate_document(doc, "draft")
    assert report.contract is not None, report.problems
    assert doc["status"] == "draft" and doc["version"] == "0.1.0" and doc["id"] == "draft-readings"
    assert doc["contractCreatedTs"] == "2026-01-01T00:00:00Z"
    assert "Nothing here is enforced until a person activates it." in doc["description"]["limitations"]


def test_profiled_properties(sample: Path) -> None:
    p = _props(draft_contract(profile(sample), "readings", sample.name))
    assert (p["serial"]["physicalType"], p["serial"]["required"], p["serial"]["unique"]) == (
        "VARCHAR",
        True,
        True,
    )
    assert p["serial"]["logicalTypeOptions"] == {"maxLength": 7}
    assert p["cycle"]["logicalType"] == "integer" and p["cycle"]["logicalTypeOptions"] == {
        "minimum": -19,
        "maximum": 220,
    }
    assert p["regime"]["enum"] == [{"value": "alt_10k"}, {"value": "alt_20k"}, {"value": "sea_level"}]
    assert p["sometimes_null"]["required"] is False and "10.0% null" in p["sometimes_null"]["description"]
    assert p["event_time"]["logicalType"] == "timestamp" and p["flag"]["logicalType"] == "boolean"
    rng = p["t24_varying"]["logicalTypeOptions"]
    assert rng["minimum"] < 642.0 and rng["maximum"] > 643.8
    assert p["t2_constant"]["logicalTypeOptions"] == {
        "minimum": 466.8,
        "maximum": 570.54,
    }  # +-10% of the value
    assert p["t24_varying"]["description"].startswith(
        "Profiled over 200 rows: 0.0% null, 37 distinct, min 642.0"
    )


def test_constant_and_varying_channels(sample: Path) -> None:
    """T-DRAFT-002 (shape): constant, two-valued and varying float channels."""
    p = _props(draft_contract(profile(sample), "readings", sample.name))
    assert _varying(p["t2_constant"]) is False and _varying(p["two_values"]) is False
    assert _varying(p["t24_varying"]) is True
    assert _varying(p["cycle"]) is None  # integers are counters, not sensor channels
    assert "constant in the sample" in p["two_values"]["description"]


def test_other_formats_and_errors(tmp_path: Path) -> None:
    csv = tmp_path / "x.csv"
    csv.write_text("a,b\n1,x\n2,y\n")
    assert [c.name for c in profile(csv)] == ["a", "b"]
    js = tmp_path / "x.json"
    js.write_text(json.dumps([{"a": 1.5}, {"a": 2.5}]))
    assert profile(js)[0].physical == "DOUBLE"
    with pytest.raises(DraftError, match=r"use a \.parquet, \.csv or \.json file"):
        profile(tmp_path / "x.xlsx")
    with pytest.raises(DraftError, match="does not exist"):
        profile(tmp_path / "missing.parquet")
    lists = tmp_path / "lists.parquet"
    duckdb.connect().execute(f"COPY (SELECT [1, 2] AS l) TO '{lists}' (FORMAT parquet)")
    with pytest.raises(DraftError, match="which Pactline cannot enforce"):
        draft_contract(profile(lists), "x", "lists.parquet")
    with pytest.raises(DraftError, match="no columns"):
        draft_contract([], "x", "none")


def test_the_registry_refuses_a_draft(sample: Path, tmp_path: Path) -> None:
    """T-DRAFT-001: never activated automatically; not even registered while it is a draft."""
    out = tmp_path / "readings.odcs.yaml"
    out.write_text(drafting.to_yaml(draft_contract(profile(sample), "readings", sample.name)))
    contract = load_contract(out)
    with session() as s, pytest.raises(RegistryError, match="has status draft"):
        registry.publish(s, contract, out.read_text())


def test_describe_adds_model_suggestions_for_known_columns_only(sample: Path) -> None:
    doc = draft_contract(profile(sample), "readings", sample.name)
    seen: list[str] = []

    def chat(messages: list[dict[str, str]], schema: dict[str, Any]) -> str:
        seen.append(messages[1]["content"])
        return json.dumps({"columns": [{"name": "serial", "description": "Engine serial number."},
                                       {"name": "invented", "description": "Not a column."}]})  # fmt: skip

    assert describe_columns(doc, chat) == 1
    p = _props(doc)
    assert p["serial"]["description"].startswith("Suggested by a model: Engine serial number. Profiled over")
    assert "serial (VARCHAR): Profiled over 200 rows" in seen[0]  # profile only, never rows
    assert "ESN-001" not in seen[0]
    with pytest.raises(ModelError, match="invalid model output"):
        describe_columns(doc, lambda m, s: "not json")


def test_cli_draft(sample: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """T-CLI-005: writes to drafts/ by default; the file validates; --describe degrades gracefully."""
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(app, ["draft", str(sample), "--object", "readings"])
    assert res.exit_code == 0, res.output
    target = tmp_path / "drafts" / "readings.odcs.yaml"
    assert target.read_text().startswith("# DRAFT generated by `pactline draft`")
    assert yaml.safe_load(target.read_text())["status"] == "draft"
    assert "9 properties, status draft" in res.output

    res = CliRunner().invoke(
        app, ["draft", str(sample), "--object", "readings", "--out", "x.yaml", "--describe"]
    )
    assert (
        res.exit_code == 0 and "warning: no model descriptions" in res.output
    )  # Ollama unreachable in tests

    monkeypatch.setattr(
        ollama,
        "from_settings",
        lambda s, model=None: (
            lambda m, schema: json.dumps({"columns": [{"name": "cycle", "description": "Flight cycle."}]})
        ),
    )
    res = CliRunner().invoke(app, ["draft", str(sample), "--object", "readings", "--describe"])
    assert "1 column descriptions suggested by" in res.output

    monkeypatch.setattr(ollama, "from_settings", lambda s, model=None: None)
    res = CliRunner().invoke(app, ["draft", str(sample), "--object", "readings", "--describe"])
    assert "AI is turned off" in res.output and res.exit_code == 0


def test_cli_draft_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert CliRunner().invoke(app, ["draft", "x.parquet", "--object", "Bad-Name"]).exit_code == 2
    res = CliRunner().invoke(app, ["draft", "missing.parquet", "--object", "ok"])
    assert res.exit_code == 2 and "does not exist" in res.output
    monkeypatch.setattr(drafting, "draft_contract", lambda *a: {"schema": [{"properties": []}]})
    monkeypatch.setattr(drafting, "profile", lambda p: [])
    res = CliRunner().invoke(app, ["draft", "any.parquet", "--object", "ok"])
    assert res.exit_code == 1 and "the draft does not validate" in res.output
