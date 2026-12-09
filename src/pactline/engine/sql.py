"""SQL building blocks with the safety rules of the compilation spec §6.

- Identifiers: only names matching `^[a-z_][a-z0-9_]{0,62}$` (plus engine-generated `_`-prefixed
  helpers), always double-quoted.
- Values: always bound as named parameters (`$p0`, `$p1`, ...), never formatted into SQL text.
  The only literals formatted into SQL are integers that went through `int()` (window sizes).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

_IDENT = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


class UnsafeIdentifierError(ValueError):
    pass


def q(name: str) -> str:
    """Quote an identifier after checking it is safe."""
    if not _IDENT.match(name):
        raise UnsafeIdentifierError(f"unsafe identifier {name!r}")
    return f'"{name}"'


def qcols(names: Iterable[str]) -> str:
    return ", ".join(q(n) for n in names)


def qualified(schema: str, table: str) -> str:
    return f"{q(schema)}.{q(table)}"


def literal_int(value: Any) -> str:
    """Format an integer for places where DuckDB does not accept parameters (window frames)."""
    return str(int(value))


@dataclass
class Params:
    """Collects bound values and hands out their placeholders."""

    values: dict[str, Any] = field(default_factory=dict)

    def add(self, value: Any) -> str:
        name = f"p{len(self.values)}"
        self.values[name] = value
        return f"${name}"
