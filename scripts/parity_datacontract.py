"""T-PAR-001: compare Pactline's verdicts with the Data Contract CLI on rule types both support.

Builds one ODCS v3.2.0 contract (required, unique, pattern, range, enum, rowCount) and seven
Parquet batches (clean + one fault each), runs both tools, and compares the pass/fail verdict of
every shared check. Data Contract CLI runs in an isolated `uvx` environment, so it never becomes a
project dependency. Needs network access the first time (PyPI).

Usage: uv run python scripts/parity_datacontract.py [--keep DIR]
Exit codes: 0 all verdicts agree, 1 a disagreement, 2 the comparison could not run.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path
from typing import Any

import duckdb
import yaml

from pactline.contracts.loader import validate_document
from pactline.engine.runner import Engine

# subprocess runs only this fixed argv (no shell, no user input).
DC_CLI = ["uvx", "--python", "3.12", "--from", "datacontract-cli[duckdb]==1.2.12", "datacontract"]
OBJ = "telemetry_sample"
BASE = (
    "SELECT 'ESN-FD001-' || lpad(CAST(i AS VARCHAR), 3, '0') AS engine_serial, CAST(i AS INTEGER) AS cycle, "
    "500.0 + i AS t24, 'sea_level' AS regime FROM range(1, 51) t(i)"
)
SERIAL = "'ESN-FD001-' || lpad(CAST(i AS VARCHAR), 3, '0')"
CASES = {
    "clean": BASE,
    "required": BASE.replace("500.0 + i AS t24", "CASE WHEN i = 7 THEN NULL ELSE 500.0 + i END AS t24"),
    "range": BASE.replace("500.0 + i AS t24", "CASE WHEN i = 7 THEN 900.0 ELSE 500.0 + i END AS t24"),
    "enum": BASE.replace(
        "'sea_level' AS regime", "CASE WHEN i = 7 THEN 'space' ELSE 'sea_level' END AS regime"
    ),
    "pattern": BASE.replace(SERIAL, f"CASE WHEN i = 7 THEN 'bad-007' ELSE {SERIAL} END"),
    "unique": BASE.replace(
        SERIAL, "'ESN-FD001-' || lpad(CAST(CASE WHEN i = 7 THEN 8 ELSE i END AS VARCHAR), 3, '0')"
    ),
    "rowcount": BASE.replace("range(1, 51)", "range(1, 6)"),
}

CONTRACT: dict[str, Any] = {
    "apiVersion": "v3.2.0",
    "kind": "DataContract",
    "id": "parity-telemetry",
    "name": "Parity telemetry sample",
    "version": "1.0.0",
    "status": "active",
    "schema": [
        {
            "name": OBJ,
            "physicalName": OBJ,
            "logicalType": "object",
            "physicalType": "table",
            "properties": [
                {"name": "engine_serial", "logicalType": "string", "physicalType": "VARCHAR", "required": True,
                 "unique": True, "logicalTypeOptions": {"pattern": "^ESN-FD00[1-4]-[0-9]{3}$"}},
                {"name": "cycle", "logicalType": "integer", "physicalType": "INTEGER", "required": True},
                {"name": "t24", "logicalType": "number", "physicalType": "DOUBLE", "required": True,
                 "logicalTypeOptions": {"minimum": 500, "maximum": 700}},
                {"name": "regime", "logicalType": "string", "physicalType": "VARCHAR",
                 "enum": [{"value": "sea_level"}, {"value": "alt_10k"}]},
            ],
            "quality": [{"id": "sample_volume", "type": "library", "metric": "rowCount",
                         "mustBeBetween": [10, 100], "severity": "error"}],
        }
    ],
}  # fmt: skip

# Data Contract CLI check type -> Pactline rule kind. Type checks are excluded: the CLI does not
# check Parquet types yet (it reports a warning), so there is nothing to compare.
DC_TO_PACTLINE = {
    "field_required": "required",
    "field_unique": "unique",
    "field_regex": "pattern",
    "field_enum": "enum",
    "field_minimum": "range",
    "field_maximum": "range",
}


def pactline_verdicts(contract_doc: dict[str, Any], parquet: Path) -> dict[str, bool]:
    report = validate_document(contract_doc)
    if report.contract is None:
        raise SystemExit(f"parity contract invalid: {report.problems}")
    with duckdb.connect() as con:
        con.execute("CREATE TABLE batch AS SELECT * FROM read_parquet($p)", {"p": str(parquet)})
        r = Engine(con).run(report.contract, "batch")
    verdicts = {f"{x.key.split('.', 1)[1]}": x.failed_rows == 0 for x in r.rule_results}
    verdicts.update({d.id: bool(d.passed) for d in r.dataset_results})
    return verdicts


def dc_verdicts(contract_path: Path, out: Path) -> dict[str, bool]:
    subprocess.run(  # noqa: S603  # nosec B603
        [*DC_CLI, "test", str(contract_path), "--output-format", "json", "--output", str(out)],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    if not out.exists():
        raise RuntimeError("Data Contract CLI produced no result file")
    verdicts: dict[str, bool] = {}
    for check in json.loads(out.read_text())["checks"]:
        if check["type"] == "row_count":
            verdicts[check["qualityId"]] = check["result"] == "passed"
        elif check["type"] in DC_TO_PACTLINE:
            key = f"{check['field']}:{DC_TO_PACTLINE[check['type']]}"
            verdicts[key] = verdicts.get(key, True) and check["result"] == "passed"
    return verdicts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=Path, help="Write cases and results here instead of a temp dir")
    args = ap.parse_args()
    if shutil.which("uvx") is None:
        print("uvx not found; install uv", file=sys.stderr)
        return 2
    work = args.keep or Path(tempfile.mkdtemp(prefix="pactline-parity-"))
    work.mkdir(parents=True, exist_ok=True)
    rows, disagreements = [], 0
    with duckdb.connect() as con:
        for name, sql in CASES.items():
            con.execute(f"COPY ({sql}) TO '{(work / f'{name}.parquet').as_posix()}' (FORMAT parquet)")
    for name in CASES:
        parquet = work / f"{name}.parquet"
        doc = json.loads(json.dumps(CONTRACT))
        doc["servers"] = [{"server": "local", "type": "local", "format": "parquet", "path": str(parquet)}]
        contract_path = work / f"{name}.odcs.yaml"
        contract_path.write_text(yaml.safe_dump(doc, sort_keys=False))
        try:
            theirs = dc_verdicts(contract_path, work / f"{name}.dc.json")
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"could not run Data Contract CLI: {exc}", file=sys.stderr)
            return 2
        ours = pactline_verdicts(doc, parquet)
        for key in sorted(theirs):
            same = ours.get(key) == theirs[key]
            disagreements += not same
            rows.append((name, key, ours.get(key), theirs[key], same))
    print(f"{'case':<9} {'check':<24} {'pactline':<9} {'datacontract':<13} agree")
    for name, key, ours_v, theirs_v, same in rows:
        fmt = {True: "pass", False: "FAIL", None: "missing"}
        print(f"{name:<9} {key:<24} {fmt[ours_v]:<9} {fmt[theirs_v]:<13} {'yes' if same else 'NO'}")
    print(f"\n{len(rows) - disagreements}/{len(rows)} verdicts agree")
    if not args.keep:
        shutil.rmtree(work, ignore_errors=True)
    return 1 if disagreements else 0


if __name__ == "__main__":
    sys.exit(main())
