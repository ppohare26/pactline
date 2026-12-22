# Runbook

How to operate Pactline: what to do when something fails, and the routine tasks. Commands assume
the repository root, `make setup` done, and the metadata store reachable (`make up`, or a
`PACTLINE_METADATA_URL` such as the demo's SQLite file). Exit codes everywhere: 0 clean,
1 found problems (rows quarantined, a check failed, a breaking change), 2 could not run.

## 1. Triage an incident

An incident is one `(asset, rule)` failure. It opens on the first failure, recurs on the next ones,
and resolves when the rule passes again after a replay. Alerts go to the webhook if one is set (`PACTLINE_ALERT_WEBHOOK_URL`),
otherwise they are logged and shown in the UI; at most one per incident every 30 minutes
(`PACTLINE_ALERT_COOLDOWN_MINUTES`).

1. **See what is open:**
   ```bash
   uv run pactline incidents list            # newest first: id, status, severity, occurrences, asset, rule
   ```
   or the **Incidents** page in the UI (`make api`, then `make ui`).
2. **Read it:** the incident page shows the rule, the failing batch, rows failed against rows in,
   the timeline and the **blast radius** (downstream assets). The summary cites the fields it is
   built from. A model summary is optional:
   ```bash
   uv run pactline incidents summarize 4     # needs Ollama running; otherwise the template is shown
   ```
3. **Acknowledge** so others know someone is on it:
   ```bash
   uv run pactline incidents ack 4
   ```
4. **Decide what is wrong:** the data or the contract.
   | The failure means | Do |
   |---|---|
   | The producer sent bad data (a unit switch, a stuck sensor, a missing engine) | Fix it at the source, then reload the affected partitions (§4). Rows still in quarantine can be discarded (§3) |
   | The world changed and the contract is out of date (a new work-order type) | Change the contract (§5), then replay (§2) |
   | An anomaly (medium severity, rule `anomaly:…`) | It never quarantines rows. Check the observed value against its band on the incident; resolve it with a root cause if it is explained |
5. **Close it:** a replay that clears the rule resolves the incident automatically. Otherwise:
   ```bash
   uv run pactline incidents resolve 4 --root-cause "Gateway sent T50 in Celsius for one hour; producer fixed"
   ```

**Severity:** critical (batch blocked by a schema change, or a reconciliation mismatch), high (rows
quarantined by an error rule, a failed error dataset check such as volume, an SLA breach), medium
(an anomaly). Warning rules are reported but never open incidents. A blocked batch loads nothing;
fix the source and reload.

## 2. Replay quarantined rows after a contract fix

```bash
uv run pactline quarantine                      # open batches, open rows and the rules they fail
uv run pactline replay work_orders              # rows that now pass move to silver, once
uv run pactline replay work_orders --gold       # same, then rebuild gold and check the gold contracts
uv run pactline replay work_orders --batch WOX-20260103            # one batch only
uv run pactline replay work_orders --contract fixed.odcs.yaml      # try a contract before publishing it
```

A replay evaluates each row in its original batch and scope, publishes rows that now pass exactly
once, and reconciles in one transaction: if reconciliation fails, nothing changes. Replaying
again has nothing to do. Exit 1 means rows are still quarantined (the output lists the rules).

## 3. Discard quarantined rows

When the rows are wrong and will never be fixed, discard the batch: the rows are kept for audit
but never published. There is no CLI command for this on purpose. Use the **Quarantine** page
(tick "I want to discard these rows", then **Discard batch**), or the API with the key from `.env`:

```bash
curl -X POST -H "X-API-Key: $PACTLINE_API_KEY" http://127.0.0.1:8000/api/v1/quarantine/9/discard
```

## 4. Rerun or backfill partitions

Partitions are replaced atomically, so a rerun or a backfill gives the same tables as the original
hour-by-hour runs.

```bash
uv run pactline pipeline run --start 2026-01-04 --days 2      # reload two days (then gold)
uv run pactline pipeline run --start 2026-01-04 --no-gold     # one day, gold later
uv run pactline pipeline gold                                 # dbt build + gold consumer contracts
uv run pactline pipeline fingerprint                          # content hash per table: compare before/after
make dagster                                                  # or backfill a range from the Dagster UI
```

The Dagster UI shows two schedules (daily sources at 00:30, hourly telemetry at :10). They are
stopped by default and nothing in Pactline turns them on: every run starts by hand.

## 5. Change or roll back a contract

Every change goes through a pull request; the **Contract gate** check comments the diff.

* **Any change needs a newer version.** A registered version can never change content
  (`pactline contracts publish` refuses it).
* **Non-breaking** (loosening: a new optional column, a wider range, a new enum value): bump the
  minor or patch version.
* **Breaking** (narrowing: a removed column or value, a tighter range, optional → required): bump
  the major version and add the `breaking-change-approved` label to the pull request.

```bash
uv run pactline validate                                     # every contract
uv run pactline diff old.odcs.yaml contracts/work_orders.odcs.yaml   # exit 1 if breaking
make gate                                                    # the CI gate on your edits vs origin/main
uv run pactline contracts publish contracts/work_orders.odcs.yaml    # after merge
```

**Rolling back** a bad contract change is a new change, not a rewrite of history: revert the file
in a pull request with a **newer** version (e.g. 2.1.0 → 2.1.1 with 2.0.0's rules). If the
rollback narrows the contract (removing the value 2.1.0 allowed), the gate classifies it as
breaking: bump the major version and add the label. Then publish it, and replay (§2) if rows were
quarantined meanwhile.

## 6. Freshness and volume breaches

A freshness breach means the newest data is older than the contract's SLA (a gateway outage); a
volume breach means a batch's row count fell outside its range. Neither quarantines rows. Check the source;
when the backlog arrives, the next hour loads it and the checks pass again. The incident then
resolves on its own or with `incidents resolve`.

## 7. The hosted demo

* **Refresh the snapshot:** Actions → **Demo snapshot** → **Run workflow**. Copy the JSON from the
  run summary into `app/demo_snapshot.json` and merge that one-line pull request. The live demo
  keeps its current snapshot until then (each build is a new release asset).
* **After merging a code change:** on share.streamlit.io, **Manage app → ⋮ → Reboot app**. The app
  pulls new code on every push, but modules it has already imported stay as they were until it
  restarts.
* **"The demo snapshot could not be loaded":** the pinned asset is missing or its SHA-256 does not
  match. Check that the URL in `app/demo_snapshot.json` is on the `demo-snapshot` release, or run
  the workflow and merge its pin. Locally: `uv run pactline demo verify`.
* **It is asleep:** after 12 hours without visitors; the next visitor wakes it with one click and
  it downloads and verifies the same snapshot again.

## 8. Health checks

```bash
uv run pactline doctor               # settings, database, warehouse, contracts
uv run pactline db current           # schema revision vs the newest this code knows
make security                        # secrets, static analysis, workflow audit, dependency audit
```

## 9. Troubleshooting

* **`make up` fails with `password authentication failed for user "pactline"`:** the Docker volume
  `pactline_pg_data` was created with the passwords of another `.env` (a regenerated `.env`, or a
  second clone, since every clone uses the Compose project name `pactline`). Use the `.env` that
  created the volume; for a second clone, set `COMPOSE_PROJECT_NAME=pactline2` so it gets its own
  volume; or, if the metadata does not matter, erase it with `docker compose down -v` and run
  `make up` again.
* **The hosted demo shows old behaviour after a merge:** reboot it (§7).
* **`make data` is slow or times out:** NASA's server is sometimes slow; run it again. Files are
  checked against their SHA-256, so a partial download is never used.
