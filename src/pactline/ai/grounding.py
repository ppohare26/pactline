"""Grounding check for summary claims (FR-20, T-AI-002).

A claim is grounded when

1. it cites at least one fact path, and every cited path exists in the incident's facts (a list
   of plain values, such as `blast_radius.assets`, may be cited whole);
2. every number in its text is one of the numbers in the cited values (a ratio may be written
   as a percentage: 0.8 -> 80%);
3. every identifier in its text (a token with `_`, `/` or `:`, such as a rule key, an asset or a
   batch id) appears in the cited values;
4. every state word (`resolved`, `acknowledged`, `blocked`, ...) appears in a cited value or path,
   so a claim cannot call an open incident resolved;
5. a share of rows ("44 of 90 rows") cites a `failed_rows` fact: only row-level rules count
   failing rows, so a volume, freshness, schema or anomaly check cannot be told as "0 of 107 rows".

A cite may be written as the whole fact line (`checks[0].failed_rows: 44`): only the path before
the colon counts, and the value is taken from the facts, never from the cite.

The check is deliberately literal: a small model that rounds 44 to "about 40" or names a rule the
facts do not contain is ungrounded, whatever the intent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]*[_/:][A-Za-z0-9_./:\-]*[A-Za-z0-9]")
TOLERANCE = 1e-6
STATE_WORDS = re.compile(
    r"\b(resolved|acknowledged|blocked|no[ _]delivery|succeeded|recurr(?:ed|ing)|passed again|fixed)\b", re.I
)
# "44 of 90 rows", "1 row out of 270 rows", "1 row in 95 rows": a share of rows that failed.
ROW_SHARE = re.compile(r"\b\d[\d,]*\s+(?:rows?\s+)?(?:of|out of|in)\s+\d[\d,]*\s+rows\b", re.I)


@dataclass(frozen=True)
class ClaimCheck:
    text: str
    cites: tuple[str, ...]
    missing_paths: tuple[str, ...] = ()
    unsupported_numbers: tuple[str, ...] = ()
    unsupported_names: tuple[str, ...] = ()
    unsupported_states: tuple[str, ...] = ()
    unsupported_shares: tuple[str, ...] = ()

    @property
    def grounded(self) -> bool:
        return bool(self.cites) and not (
            self.missing_paths
            or self.unsupported_numbers
            or self.unsupported_names
            or self.unsupported_states
            or self.unsupported_shares
        )

    @property
    def reason(self) -> str | None:
        if not self.cites:
            return "cites no fact"
        parts = []
        if self.missing_paths:
            parts.append(f"cites unknown fields {', '.join(self.missing_paths)}")
        if self.unsupported_numbers:
            parts.append(f"numbers not in the cited facts: {', '.join(self.unsupported_numbers)}")
        if self.unsupported_names:
            parts.append(f"names not in the cited facts: {', '.join(self.unsupported_names)}")
        if self.unsupported_states:
            parts.append(f"states not in the cited facts: {', '.join(self.unsupported_states)}")
        if self.unsupported_shares:
            parts.append(f"a share of rows without a cited failed_rows: {', '.join(self.unsupported_shares)}")
        return "; ".join(parts) or None


def _numbers(text: str) -> list[tuple[str, float]]:
    out = []
    for m in NUMBER.finditer(text):
        raw = m.group(0).rstrip(",")
        try:
            out.append((raw, float(raw.replace(",", ""))))
        except ValueError:  # pragma: no cover - the pattern only matches numbers
            continue
    return out


def _value_numbers(values: Iterable[Any]) -> set[float]:
    found: set[float] = set()
    for v in values:
        if isinstance(v, bool) or v is None:
            continue
        if isinstance(v, int | float):
            found.update({float(v), round(float(v) * 100, 6)})  # a ratio written as a percentage
            if isinstance(v, float):
                found.update({round(v, d) for d in range(1, 5)})  # 0.123456 as 0.12, never as a whole number
                found.update({round(v * 100, d) for d in range(0, 3)})
        else:
            found.update(n for _, n in _numbers(str(v)))
    return found


def _matches(n: float, pool: set[float]) -> bool:
    return any(abs(n - p) <= TOLERANCE * max(1.0, abs(p)) for p in pool)


def check_claim(text: str, cites: Sequence[str], facts: Mapping[str, Any]) -> ClaimCheck:
    cites = tuple(dict.fromkeys(path for c in cites if (path := cite_path(c))))
    values: list[Any] = []
    missing_list: list[str] = []
    for c in cites:
        if c in facts:
            values.append(facts[c])
        elif items := list_items(c, facts):
            values.extend(items)  # a list of plain values, cited whole
        else:
            missing_list.append(c)
    missing = tuple(missing_list)
    pool = _value_numbers(values)
    unsupported = tuple(raw for raw, n in _numbers(text) if not _matches(n, pool))
    haystack = " ".join(str(v) for v in values).lower()
    names = tuple(
        dict.fromkeys(
            t.rstrip(".:") for t in IDENTIFIER.findall(text) if t.rstrip(".:").lower() not in haystack
        )
    )
    words = (haystack + " " + " ".join(cites).lower()).replace("_", " ")
    states = tuple(
        dict.fromkeys(
            m.lower() for m in STATE_WORDS.findall(text) if m.lower().replace("_", " ") not in words
        )
    )
    shares: tuple[str, ...] = ()
    if not any(c.endswith(".failed_rows") for c in cites if c not in missing):
        shares = tuple(
            m.group(0) for m in ROW_SHARE.finditer(text)
        )  # rows_valid or rows_in misread as failures
    return ClaimCheck(text, cites, missing, unsupported, names, states, shares)


def list_items(path: str, facts: Mapping[str, Any]) -> list[Any]:
    """Values of `path[0]`, `path[1]`, ... when `path` is a flattened list of plain values.

    Citing `blast_radius.assets` stands for every asset. A list of objects (`checks`) is
    flattened to `checks[0].kind`, ..., never to `checks[0]`, so it is no citation at all.
    """
    out: list[Any] = []
    while (key := f"{path}[{len(out)}]") in facts:
        out.append(facts[key])
    return out


def cited_value(path: str, facts: Mapping[str, Any]) -> Any:
    """The value a cite stands for: the fact, or the whole list for a list cited whole."""
    return facts[path] if path in facts else list_items(path, facts) or None


def cite_path(cite: str) -> str:
    """`checks[0].key: "x"` -> `checks[0].key` (a cite copied with its value)."""
    return cite.strip().split(": ", 1)[0].strip().strip("`\"'")
