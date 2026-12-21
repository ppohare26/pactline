"""False-positive study (FR-16, T-MON-005): verdicts replayed over clean history."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pactline import cli_ai
from pactline.cli import app
from pactline.monitoring.study import StudyResult, replay_series, report_markdown
from pactline.store.anomalies import AnomalyConfig

STEADY = [{"rows_distinct": 100.0 + (i % 7) - 3, "mean:t50": 1400.0 + (i % 5) - 2} for i in range(60)]


def test_clean_steady_history_has_no_false_positives() -> None:
    r = replay_series(STEADY, AnomalyConfig(3.5, 168, 14))
    assert (r.batches, r.judged_batches, r.flags, r.flagged_batches) == (60, 46, 0, 0)
    assert r.judgements == 46 * 2 and r.metric_fp_rate == 0.0 and r.batch_fp_rate == 0.0


def test_a_single_outlier_counts_once_per_metric_and_batch() -> None:
    series = [*STEADY[:30], {"rows_distinct": 20.0, "mean:t50": 600.0}, *STEADY[30:]]
    r = replay_series(series, AnomalyConfig(3.5, 168, 14))
    assert r.flags == 2 and r.flagged_batches == 1 and r.by_metric == {"rows_distinct": 1, "mean:t50": 1}
    assert r.metric_fp_rate == pytest.approx(2 / r.judgements)
    assert r.batch_fp_rate == pytest.approx(1 / r.judged_batches)


def test_the_window_bounds_the_baseline() -> None:
    # A level shift: with a short window the new level becomes normal quickly.
    shifted = [{"rows_distinct": 100.0 + i % 3} for i in range(30)] + [
        {"rows_distinct": 200.0 + i % 3} for i in range(30)
    ]
    short = replay_series(shifted, AnomalyConfig(3.5, 5, 3))
    long = replay_series(shifted, AnomalyConfig(3.5, 168, 3))
    assert short.flags < long.flags


def test_empty_series() -> None:
    r = replay_series([], AnomalyConfig())
    assert r.metric_fp_rate == 0.0 and r.batch_fp_rate == 0.0
    assert "| (none) | 0 |" in report_markdown(r, 1, 7)


def test_report_lists_metrics_by_count() -> None:
    r = StudyResult(10, 8, 80, 3, 2, {"mean:a": 1, "rows_distinct": 2}, AnomalyConfig(4.0, 24, 5))
    text = report_markdown(r, 182, 7)
    assert "182 days (seed 7), 10 hourly batches, k = 4.0, window = 24, minimum history = 5" in text
    assert text.index("`rows_distinct` | 2") < text.index("`mean:a` | 1")
    assert "| Batches with at least one false positive | 2 (25.00%) |" in text


def test_cli_study_prints_and_writes_the_report(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(cli_ai, "clean_series", lambda *a, **k: STEADY)
    out = tmp_path / "fp.md"
    res = CliRunner().invoke(app, ["anomalies", "study", "--days", "3", "--k", "4", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert "k = 4.0, window = 168" in res.output and out.read_text() in res.output
    res = CliRunner().invoke(app, ["anomalies", "study", "--json", "--window", "10", "--min-history", "5"])
    data = json.loads(res.output)
    assert (data["window"], data["min_history"], data["flags"]) == (10, 5, 0)


def test_cli_study_without_data_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PACTLINE_CMAPSS_DIR", str(tmp_path / "nothing"))
    from pactline.config import get_settings

    get_settings.cache_clear()
    try:
        res = CliRunner().invoke(app, ["anomalies", "study", "--days", "2"])
    finally:
        get_settings.cache_clear()
    assert res.exit_code == 2 and "make data" in res.output
