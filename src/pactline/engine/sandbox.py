"""Read-only sandbox for ODCS `type: sql` rules (spec §6, NFR-07, DQ-15).

A contract's SQL never runs on the warehouse connection. Instead:

1. The batch is copied to a temporary Parquet file and loaded into a fresh in-memory DuckDB.
2. External access is then disabled and the configuration locked, so the query cannot read files,
   attach databases, install extensions or change settings.
3. The query must parse (with DuckDB's own parser) as exactly one `SELECT` statement.
4. It runs with a timeout and must return a single numeric value.

Nothing the query does can reach the warehouse: it only ever sees a throwaway copy of the batch.
"""

from __future__ import annotations

import json
import tempfile
import threading
from pathlib import Path

import duckdb

from pactline.engine.sql import q

PLACEHOLDER = "${object}"
BATCH_VIEW = "batch"


class SandboxError(RuntimeError):
    pass


def validate_select(con: duckdb.DuckDBPyConnection, query: str) -> None:
    row = con.execute("SELECT json_serialize_sql($q)", {"q": query}).fetchone()
    parsed = json.loads(row[0]) if row else {"error": True, "error_message": "no parse result"}
    if parsed.get("error"):
        raise SandboxError(f"rejected: {parsed.get('error_message', 'not a SELECT statement')}")
    statements = parsed.get("statements")
    if not isinstance(statements, list) or len(statements) != 1:
        count = len(statements) if isinstance(statements, list) else 0
        raise SandboxError(f"rejected: expected exactly one statement, found {count}")


def run_sql_rule(
    warehouse: duckdb.DuckDBPyConnection, rows_table: str, columns: list[str], query: str, timeout_s: float
) -> float:
    """Run a contract `sql` rule against a copy of `rows_table`; return its single numeric value."""
    sql = query.replace(PLACEHOLDER, BATCH_VIEW)
    with tempfile.TemporaryDirectory(prefix="pactline-sbx-") as tmp:
        path = Path(tmp) / "batch.parquet"
        cols = ", ".join(q(c) for c in columns)
        target = path.as_posix().replace("'", "''")  # COPY TO does not take a parameter
        warehouse.execute(f"COPY (SELECT {cols} FROM {q(rows_table)}) TO '{target}' (FORMAT parquet)")
        sandbox = duckdb.connect(":memory:")
        try:
            sandbox.execute(f"CREATE TABLE {BATCH_VIEW} AS SELECT * FROM read_parquet($p)", {"p": str(path)})
            sandbox.execute("SET enable_external_access = false")
            sandbox.execute("SET autoinstall_known_extensions = false")
            sandbox.execute("SET autoload_known_extensions = false")
            sandbox.execute("SET lock_configuration = true")
            validate_select(sandbox, sql)
            timer = threading.Timer(timeout_s, sandbox.interrupt)
            timer.start()
            try:
                result = sandbox.execute(sql).fetchall()
            except duckdb.InterruptException as exc:
                raise SandboxError(f"timed out after {timeout_s:g}s") from exc
            except duckdb.Error as exc:
                raise SandboxError(f"query failed: {str(exc).splitlines()[0]}") from exc
            finally:
                timer.cancel()
        finally:
            sandbox.close()
    if len(result) != 1 or len(result[0]) != 1:
        raise SandboxError("the query must return exactly one row with one column")
    value = result[0][0]
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise SandboxError(f"the query must return a number (got {value!r})") from exc
