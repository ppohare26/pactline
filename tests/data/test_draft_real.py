"""Contract drafting on the real NASA C-MAPSS FD001 file (FR-04, T-DRAFT-002).

The draft's constant/varying split must match the curated telemetry contract, whose
`varyingByDesign` declarations came from the Stage 3 profiling of the same data.
Marked `data`: needs `make data`. Runs in the CI `real-data` job.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb
import pytest

from pactline.ai.draft import draft_contract, profile
from pactline.contracts.loader import load_contracts, validate_document
from pactline.sources.cmapss import SENSOR_COLUMNS, raw_select_sql

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("PACTLINE_CMAPSS_DIR", ROOT / "data" / "landing" / "cmapss"))

pytestmark = [
    pytest.mark.data,
    pytest.mark.skipif(not (DATA / "train_FD001.txt").exists(), reason=f"C-MAPSS files not found in {DATA}"),
]


def test_fd001_draft_proposes_the_curated_constant_and_varying_channels(tmp_path: Path) -> None:
    sample = tmp_path / "fd001.parquet"
    duckdb.connect().execute(
        f"COPY ({raw_select_sql(DATA.resolve(), ('FD001',))}) TO '{sample}' (FORMAT parquet)"
    )
    doc = draft_contract(profile(sample), "engine_telemetry", sample.name)
    assert validate_document(doc, "draft").contract is not None
    drafted = {
        p["name"]: next(c["value"] for c in p["customProperties"] if c["property"] == "varyingByDesign")
        for p in doc["schema"][0]["properties"]
        if p["name"] in SENSOR_COLUMNS
    }
    curated = {
        p.name: p.varying_by_design
        for p in load_contracts(ROOT / "contracts")["engine_telemetry"].object("engine_telemetry").properties
        if p.name in SENSOR_COLUMNS
    }
    assert drafted == curated
    assert sum(not v for v in drafted.values()) == 7 and sum(drafted.values()) == 14
