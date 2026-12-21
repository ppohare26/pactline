"""Anomaly detection on per-run metrics (FR-16): median ± k·MAD over recent history.

For one `(asset, metric)` the baseline is the last `window` observations before this run. With
fewer than `min_history` observations nothing is judged (T-MON-004). Otherwise the value is an
anomaly when `|value - median| > k * scale`, where

    scale = max(1.4826 * MAD, floor)

1.4826 makes MAD estimate the standard deviation of normal data, and the floor keeps a metric
that never moves (MAD = 0, e.g. a null rate that is always 0) from flagging every tiny change:

* `rows_distinct` (rows received minus exact duplicates): 5% of the median (at least 1 row);
* `null_rate:*`: 0.02 (two percentage points);
* `mean:*`: 1% of |median| (at least 1e-6).

Anomalies are warnings: they open a `medium` incident and never move rows (ADR-0014).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

MAD_TO_SIGMA = 1.4826
WATCHED_PREFIXES = ("null_rate:", "mean:")
WATCHED = ("rows_distinct",)


def watched(metric: str) -> bool:
    return metric in WATCHED or metric.startswith(WATCHED_PREFIXES)


def floor_for(metric: str, median: float) -> float:
    if metric == "rows_distinct":
        return max(0.05 * abs(median), 1.0)
    if metric.startswith("null_rate:"):
        return 0.02
    return max(0.01 * abs(median), 1e-6)


@dataclass(frozen=True)
class Verdict:
    metric: str
    value: float
    history: int  # observations in the baseline
    median: float | None = None
    scale: float | None = None
    k: float = 0.0

    @property
    def judged(self) -> bool:
        return self.median is not None

    @property
    def lower(self) -> float | None:
        return None if self.median is None or self.scale is None else self.median - self.k * self.scale

    @property
    def upper(self) -> float | None:
        return None if self.median is None or self.scale is None else self.median + self.k * self.scale

    @property
    def anomalous(self) -> bool:
        lo, hi = self.lower, self.upper
        return lo is not None and hi is not None and not lo <= self.value <= hi

    @property
    def deviation(self) -> float | None:
        """Distance from the median in scales (a robust z-score)."""
        if self.median is None or not self.scale:
            return None
        return (self.value - self.median) / self.scale

    def describe(self) -> str:
        if not self.judged:
            return f"{self.metric} = {self.value:g}: {self.history} runs of history, not judged yet"
        return (
            f"{self.metric} = {self.value:g}, expected {self.lower:g} to {self.upper:g} "
            f"(median {self.median:g} of the last {self.history} runs, k = {self.k:g})"
        )


def judge(metric: str, value: float, history: Sequence[float], k: float, min_history: int) -> Verdict:
    if len(history) < min_history:
        return Verdict(metric, value, len(history))
    median = statistics.median(history)
    mad = statistics.median(abs(h - median) for h in history)
    scale = max(MAD_TO_SIGMA * mad, floor_for(metric, median))
    return Verdict(metric, value, len(history), median, scale, k)
