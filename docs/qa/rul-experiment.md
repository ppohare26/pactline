# RUL experiment: does contract enforcement help a downstream model? (FR-25, T-EXP-001)

**Result, as measured:** with these faults, a gradient-boosting RUL model trained on data that skipped enforcement had a test RMSE **0.21 cycles higher (about 1.1%)** than one trained on enforced data. The difference was in the same direction for 5 of 5 seeds (paired t = 3.45, df = 4, p = 0.026), but one seed differed by only 0.002. The effect is real but small. The reasons are given under "Why the difference is small".

Run on 2026-12-21, MacBook M2 8 GB, real NASA C-MAPSS files (FD001–FD004 through the gateway simulator). Reproduce with `make experiment` (about 9 minutes); the numbers below come from `data/experiment/rul-result.json` of that run.

## Design

| | |
|---|---|
| Data | 60 simulated days from 2026-01-01, simulation seed 7: asset registry, work orders and hourly gateway telemetry (weather is not a feature, so it is not loaded) |
| Faults | The same schedule in both faulted arms, drawn from seed 7, none on day 1: **71** DQ-06 unit-switch windows (5% of the hours), **40** DQ-18 single-cycle T50 spikes, **3** DQ-07 stuck-sensor windows (144 h each) |
| Arm *clean* | No faults. Bronze → silver → gold, dbt build with tests |
| Arm *with Pactline* | Faults; contracts enforced: 3,720 telemetry rows quarantined (T50 range 3,277, `tel_t50_spike` 1,500, `tel_stuck_sensor` 17; a row can fail several rules); gold built with tests (passed) |
| Arm *without Pactline* | A copy of the faulted warehouse with every quarantined row inserted into silver as it arrived, then gold rebuilt with `dbt run` (no tests): what the gold layer would hold if nothing enforced the contract |
| Label | `rul_cycles` from `gold.ml_rul_features` (cycles until the engine's next removal), capped at 125; rows of engines with no removal in the window are unlabelled and not used |
| Features | `mean_10` and `slope_20` of T24, T30, T50, P30, Ps30, phi, BPR and htBleed (16 features), as gold computes them |
| Model | scikit-learn `HistGradientBoostingRegressor` (`max_iter=200`, `learning_rate=0.1`), one per arm and seed |
| Split | By engine: a seeded hash puts about 30% of engines in the test set (107–114 engines, 11,642–13,305 rows per seed). **Every arm is tested on the same clean rows of those engines**, so only the training data differs |
| Seeds | 5 model seeds (0–4); each changes the split and the model's random state |

## Results

| Arm | Labelled rows | Test RMSE, mean ± sd (cycles) | Test MAE, mean ± sd | RMSE per seed 0–4 |
|---|---|---|---|---|
| clean | 42,393 | 19.099 ± 0.719 | 13.884 ± 0.436 | 19.521, 19.067, 18.560, 18.145, 20.198 |
| with Pactline | 40,380 | 19.228 ± 0.817 | 13.953 ± 0.545 | 19.627, 18.990, 19.007, 18.018, 20.497 |
| without Pactline | 42,393 | 19.441 ± 0.851 | 14.125 ± 0.510 | 19.816, 19.361, 19.009, 18.230, 20.791 |

(sd is over the 5 seeds.)

| Paired by seed | Mean | Per seed |
|---|---|---|
| without − with Pactline | **+0.214** | +0.189, +0.371, +0.002, +0.212, +0.294 |
| with Pactline − clean | +0.130 | +0.106, −0.077, +0.447, −0.127, +0.299 |
| without Pactline − clean | +0.343 | +0.295, +0.294, +0.449, +0.085, +0.593 |

Enforcement recovered about 60% of the error the faults caused (0.214 of 0.343), while training on 5% fewer labelled rows (the quarantined ones).

## Why the difference is small

* **The features average the faults away.** A unit-switched hour or a one-cycle spike moves a 10-cycle mean and a 20-cycle slope only a little, and gradient boosting splits on thresholds, so a few extreme values change few splits.
* **Faulted rows are a small share.** 3,720 of 78,486 telemetry rows (4.7%); the feed covers 706 engines.
* **The test set is clean in every arm.** This measures what bad *training* data costs. The same faults arriving at prediction time would hit an unenforced model directly, and that cost is not measured here.

## Limits

* One fault schedule (seed 7). The 5 seeds vary the split and the model, not the faults, so the p-value says the difference is consistent across splits of this data, not across other fault schedules.
* The RUL label is the time to the next removal in the synthetic work orders, not a true end of life. RMSE values are comparable between the arms, not with published C-MAPSS results.
* The no-enforcement arm also skips dbt tests. Running them afterwards on that arm, **all 34 dbt tests pass**, so skipping them changed nothing in this run. It also shows that the gold layer's own tests (keys, relationships, reconciliation) do not see unit switches, spikes or stuck sensors; only the contract rules do.

## Reproduce

```bash
make data          # once: the C-MAPSS files
make experiment    # EXP_DAYS=60 SEEDS=5 by default; writes data/experiment/rul-report.md and rul-result.json
```

`pactline experiment rul --days 8 --seeds 1` is a quick check (about 2 minutes). The CI `real-data` job runs that reduced version as `tests/data/test_rul_real.py`. It checks that the three arms build, that the unenforced arm holds exactly the quarantined rows and that every arm is scored. It does not check the size of the difference.
