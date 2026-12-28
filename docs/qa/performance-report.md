# Performance report (Stage 10)

Machine: MacBook Air (M2, 8 GB), macOS 27.2, Python 3.12.16, DuckDB 2.0.1. Measured 2026-12-22.
Every number below is a measurement from this machine, taken during an ordinary working session
(a video call, VS Code and a browser open). Nothing is extrapolated.

## 1. NFR-03: 5M telemetry rows in < 120 s (T-NFR-001)

`make bench`: 5,000,000 rows scaled from the real C-MAPSS files, the full telemetry contract (78
rules), DuckDB capped at 1.5 GB. Four runs of the current engine, one after another:

| Run | Engine seconds | Evaluate phase | Peak RSS | Machine state |
|---|---|---|---|---|
| 1 | 156.6 | 130.0 | 1.69 GiB | 4.2 GB in swap, load 4–6, video call running |
| 2 | 87.6 | 65.9 | 1.87 GiB | same session, a few minutes later |
| 3 | 98.0 | 74.1 | 1.75 GiB | 4.8 GB in swap |
| 4 | 92.4 | 68.9 | 1.90 GiB | 4.4 GB in swap |

**Median 95.2 s; 3 of 4 runs under 120 s. Verdict: Pass, with a variance caveat.** Stage 3
measured 86.7 s on a quiet machine. Run 1 shows that the same code can take 157 s when the 8 GB
machine is swapping (see §2 for why).

**No regression since Stage 3.** The Stage 3 engine (commit `a3def99`) was run from a worktree
against the current one, interleaved, on the same machine state:

| | 1M rows, run A | 1M rows, run B | 5M rows |
|---|---|---|---|
| Stage 3 engine | 5.65 s | 5.42 s | 102.2 s |
| Current engine | 5.37 s | 5.59 s | 87.6–98.0 s (runs 2–4) |

Both evaluate the same 78 rules. The engine changes since Stage 3 (batch scoping, profiles,
replay) add no measurable cost.

## 2. Engine profile

Every statement of one engine run at 2M rows was timed, and DuckDB's JSON profile was saved per
statement (a proxy around the connection; script in the Stage 10 QA report §4).

| Statement | Seconds | Share |
|---|---|---|
| Evaluate (one `CREATE TEMP TABLE … AS WITH …` with all row rules) | 7.73 | 67% |
| Stage (casts, row hash, duplicate rank) | 2.35 | 20% |
| Route to silver (`INSERT … BY NAME`) | 1.04 | 9% |
| Everything else (dedup, dataset checks, counts, clean-up) | 0.4 | 4% |

Inside the evaluate statement (61 s of CPU across threads), **window operators take 85%**:

| Window (rule) | Share of evaluate CPU |
|---|---|
| Run length for `stuckValue` (`max(CASE …) OVER (PARTITION BY engine ORDER BY event_time)`) | 28% |
| Rolling median for the T50 spike rule (`median(…) OVER (PARTITION BY engine, regime …)`) | 19% |
| `lag` for the rate-of-change rule | 15% |
| `lag(cycle)` for the monotonic-cycle rule | 12% |
| Duplicate-key windows (`PARTITION BY engine, cycle`) | 11% |

**The cause of the variance:** at 2M rows that statement wrote **18 GB of spill files** (peak 3.8
GB on disk) while holding the 1.5 GB cap for its whole run. At 5M rows the run is bound by SSD
and memory bandwidth, which it shares with the operating system's own swap on an 8 GB machine.
When the machine is swapping (run 1), both compete for the same SSD.

**Not changed in Stage 10**, because NFR-03 passes and each option has a cost:
- Raising the DuckDB cap to 2.5 GB would cut spill, but NFR-03 fixes the cap at 1.5 GB.
- The sequence rules could share one sort (one `PARTITION BY engine_serial ORDER BY event_time`
  window for stuck values, `lag` and monotonic cycles), since DuckDB sorts once per distinct
  window specification. The spike rule partitions by regime as well, so it cannot share. This is
  the first thing to try if NFR-03 ever fails on a quiet machine. Recorded in
  [future.md](../future.md). *Done after v1.0, differently: see §6.*

## 3. NFR-04: peak memory (T-NFR-002)

| Scenario | Peak | Limit | Verdict |
|---|---|---|---|
| Engine, 5M rows (§1, four runs) | 1.69–1.90 GiB | 4.5 GB | Pass |
| Whole stack: API + UI (all 7 pages loaded) + the snapshot pipeline (demo, 2 faulted days, dbt build), summed RSS of every process | 915 MB | 4.5 GB | Pass |
| Engine worst case + API + UI (sum of the two rows above) | < 2.9 GB | 4.5 GB | Pass |
| With `qwen3:4b` generating summaries (Stage 9, unchanged) | 3.28 GB | 6.5 GB | Pass |

## 4. Hosted demo memory (Community Cloud limit ~2.7 GB)

`app/demo_app.py` run locally the way Community Cloud runs it: one Streamlit process, the API
in-process, over the pinned snapshot.

| Load | Process RSS |
|---|---|
| Started, one session, all 7 pages visited | 155 MB |
| Five concurrent browser sessions, each through all 7 pages (Playwright) | **227 MB peak** |

About 8% of the limit. The same was run from a clean Python 3.12 virtual environment with only
`app/requirements.txt` installed (51 packages, 384 MB on disk, no Dagster, dbt or scikit-learn):
all seven pages rendered with no exception.

Snapshot: 3.2 MB download; built in 44 s by `scripts/demo_snapshot.sh` from real C-MAPSS data.

## 5. NFR-10: clone to first demo incident < 15 minutes (T-NFR-003)

A fresh `git clone` of the GitHub repository with an **empty uv cache** (1.3 GB downloaded,
183 packages), following the README:

| Step | Seconds |
|---|---|
| `git clone` | 1 |
| `make setup` | 10 |
| `make data` (NASA C-MAPSS download, SHA-256 verified) | 65 |
| `make demo` (incident opened, fixed, replayed, resolved) | 48 |
| **Total** | **124 s (2 min 4 s)** |

**Verdict: Pass.** Caveats: uv reused the Python 3.12 already installed on this machine (a first
install adds a few seconds), and the run depends on NASA's server. Stage 4 once saw the same
download take 17 minutes, which alone would miss the target. A `make demo-quick` on synthetic data
was planned only if the measurement failed, so it was not built. The hosted demo shows a demo
incident with no install at all.

## 6. After v1.0: cheaper stuck-value runs (2026-12-28)

The shared sort proposed in §2 was already in place: DuckDB sorts once per window operator, and
every sequence rule on `PARTITION BY engine_serial ORDER BY event_time` sits in the same operator
of each layer. A profile at 1M rows (telemetry contract with deterministic faults: stuck runs of
29, 30, 35 and 40 rows, NULLs inside runs, cycle reversals and gaps, temperature spikes) showed the
cost was the work done per row instead:

| Window operator | CPU before | CPU after |
|---|---|---|
| Stuck-value run lengths (28 expressions: 2 per sensor x 14) | 10.5 s | 4.6 s |
| `lag` layer (stuck-value run starts, monotonic and gap rules) | 6.6 s | 3.5 s |
| Spill written by the evaluate statement | 5.25 GB | 3.92 GB |

**Changes** (`engine/sequence.py`, rule semantics unchanged):
- Run boundaries use `last_value`/`first_value ... IGNORE NULLS` over the start positions instead
  of framed `max`/`min` (2.3x faster in isolation: 0.44 s against 1.02 s for the 14 sensors at
  1M rows).
- A run start reads `lag` once instead of twice (`coalesce(abs(x - lag(x)) > tol, TRUE)`).
- The monotonic, gap and rate-of-change rules share one `lag` expression when they need the same
  one.

**Same results:** the old and new engines were run on the same data and their silver and quarantine
rows compared (row hash, failed rules and warned rules of every row): identical at 200k rows
(2,741 quarantined) and in each of three runs at 2M rows (28,154 quarantined; 10 of 78 rules
failing). A new property test, `tests/property/test_stuck_value_reference.py`, checks the rule
against a plain-Python definition on random sequences (NULLs, tolerance edges, several partitions);
it passes on both engines and fails when the run length is off by one.

**Speed** (old and new alternated, same machine session, load 4–7):

| Rows | Old engine (s) | New engine (s) | Median change |
|---|---|---|---|
| 2M with faults | 16.51, 14.84, 16.51 | 13.75, 17.55, 13.54 | 16.5 → 13.8 s (−17%) |
| 5M (`make bench`) | 115.08, 106.30, 96.69 | 117.81, 88.96, 87.93 | 106.3 → 89.0 s (−16%) |

The machine was busy, so single runs vary by ±15%; the new engine was faster in 4 of 6 pairs and
in both medians. Peak RSS at 5M: 1.47–1.73 GiB before, 1.79–1.89 GiB after, far under NFR-04's
4.5 GB.

