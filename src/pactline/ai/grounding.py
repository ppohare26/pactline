"""Grounding check for summary claims (FR-20, T-AI-002).

A claim is grounded when

1. it cites at least one fact path, and every cited path exists in the incident's facts;
2. every number in its text is one of the numbers in the cited values (a ratio may be written
   as a percentage: 0.8 -> 80%);
3. every identifier in its text (a token with `_`, `/` or `:`, such as a rule key, an asset or a
   batch id) appears in the cited values;
4. every state word (`resolved`, `acknowledged`, `blocked`, ...) appears in a cited value or path,
   so a claim cannot call an open incident resolved.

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


@dataclass(frozen=True)
class ClaimCheck:
    text: str
    cites: tuple[str, ...]
    missing_paths: tuple[str, ...] = ()
    unsupported_numbers: tuple[str, ...] = ()
    unsupported_names: tuple[str, ...] = ()
    unsupported_states: tuple[str, ...] = ()

    @property
    def grounded(self) -> bool:
        return bool(self.cites) and not (
            self.missing_paths
            or self.unsupported_numbers
            or self.unsupported_names
            or self.unsupported_states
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
    missing = tuple(c for c in cites if c not in facts)
    values = [facts[c] for c in cites if c in facts]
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
    return ClaimCheck(text, cites, missing, unsupported, names, states)


def cite_path(cite: str) -> str:
    """`checks[0].key: "x"` -> `checks[0].key` (a cite copied with its value)."""
    return cite.strip().split(": ", 1)[0].strip().strip("`\"'")
