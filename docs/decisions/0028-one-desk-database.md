# 0028: One desk database: the trader's records move from files and git into SQLite, in steps
Date: 2026-10-25 · Status: Accepted (the owner, 2026-10-25: "the most efficient and least costly, as you recommend")

## Context
The owner (2026-10-25): data will grow, it needs integrity and room to grow for years, and because the repository will go
public, the source of truth about this trader must be a database, not files committed to git.

Where the trader's records live today (production `/api/system`, 2026-10-25; Railway volume metrics, 7 days):
- **Four SQLite files** on the volume: `scanners.sqlite` 65 MB (calibration 174k rows, signals, demo orders),
  `cross_history.sqlite` 10 MB, `ledger.sqlite` 1.5 MB (682 fills; versioned in-place migrations v1-v6, primary keys,
  dedup by fill id), `fill_quality.sqlite` 0.2 MB. Each opens and migrates itself in its own way.
- **About 15 append-only JSON-lines logs**, each with its own hand-written writer: `activity.jsonl` 5.2 MB,
  `decision_trace.jsonl` 3.5 MB, `fill_splits.jsonl`, `valuations.jsonl`, `probes.jsonl`, `vetoes.jsonl`,
  `veto_scores.jsonl`, `retros.jsonl`, `restore-fence.jsonl`, `analyst/history.jsonl`, `options/daily.jsonl`,
  `hl_carry/*.jsonl`, `okx_perps_*.jsonl`, `notifications/events.jsonl`. No shared constraint, no uniqueness, a torn
  last line is possible, and `activity.jsonl` is rewritten to its newest 5,000 lines once it passes 4 MB, so older
  activity is lost.
- **JSON state** (`state.json` 0.7 MB, `switches.json`, `backup.json`, `warm/`), rewritten in place.
- **Read from git at runtime:** the forecasts the Kalshi `ai_forecast` scanner trades (`lab/forecasts/forecasts.json`,
  committed by the forecaster routine to the `data` branch), the owner's decisions (the "User decision" lines of
  `AGENTS.md`, which the decision journal shows), and the release log (`docs/releases/*.md`, also in the journal).
- The volume is 0.72 GB of 5 GB, growing about 16 MB a day, almost all of it the market-data cache (`lab-cache/`,
  rebuilt on demand and not backed up). The records above are about 90 MB in all.

Research results (`lab/results/`, `trials.jsonl`) are not this trader's records: they are the research gate's
pre-registered, append-only evidence (ADR 0002) and stay in git, public by design.

## Decision
1. **One desk database, SQLite, on the volume**: `<LAB_LIVE_DIR>/desk.sqlite` (`lab/desk_db.py`). Rules for every
   table in it:
   - Schema changes are numbered SQL files in `lab/migrations/`, applied in order in one transaction each, with a
     checksum in `schema_migrations`. An applied migration is never edited (the code refuses a changed one, and a
     database newer than the code); a change is a new file.
   - `STRICT` tables, `CHECK` constraints (valid JSON, non-empty keys), foreign keys on, WAL, a 10 s lock wait.
   - Records are append-only: triggers refuse `UPDATE` and `DELETE`; a correction is a new row that names the old one.
   - Plain SQL, so a move to Postgres is a dump and a load (only `STRICT` and the trigger syntax are SQLite's own).
   - The nightly backup already copies every `*.sqlite` with SQLite's backup API and checks its integrity (OPS.md).
2. **Not Postgres now.** Postgres on Railway would add a second service (about $5 to $10 a month on usage), a driver
   in a stdlib-only service, a network hop on the trading path, and its own dump-based backups (Railway volume
   backups are not available on this workspace). It gives nothing SQLite does not at this size, with one process
   writing (ADR 0024). **Move to Postgres when any of these is true:** a second process or service must write the
   same records (the order engine split from the web service before real money, ADR 0024 and 0025); the records pass
   2 GB; something outside the service must query them live.
3. **In steps, each one reversible, none on the order path until its own step:**
   1. *(this change)* Every `*.jsonl` under `LAB_LIVE_DIR` is imported into `records` every 5 minutes, from a byte
      cursor per file, whole lines only, one row per line (`UNIQUE(stream, digest)`), bad lines kept in
      `import_rejects`. Writers and readers are untouched. Rollback: remove the job; delete the file.
   2. Readers move to the database: the activity feed (`activity.recent`) and decision journal (`journal.read_kills`)
      query `desk.sqlite` with live-file tail fallback, and a read-only `/api/records` (stream, since, limit; behind
      the read token) serves records, so analysts and routines query the API, not files or git.
      `activity.jsonl` stops losing history once the feed reads the database.
   3. Forecasts: `forecast_posts` (append-only) and `POST /api/inbox?kind=forecasts` (the analyst token routines
      already hold), `GET /api/forecasts` for the copy serving; the forecaster posts instead of committing to the
      `data` branch, and the feed applies a post at a scanner cycle boundary under the same rules. The GitHub read
      (and `FORECAST_FEED_TOKEN`) stays as a fallback until two clean weeks of posts, then goes, and
      `lab/forecasts/forecasts.json` leaves git.
   4. Owner decisions and the release log: tables the journal reads; `AGENTS.md` keeps the rules, not the record.
   5. Typed tables for split records and valuations (the money evidence), with foreign keys to the ledger's fills;
      the writers write the database first, the JSON-lines files are then retired one by one.
   6. The ledger, fill record and scanner tables are attached (`ATTACH`) or moved in, one file at a time, each with
      a backup taken and verified first: the nightly restore drill (`/api/system` `backup.last_drill.ok`, PR #1472)
      true for a daily dated after the change.
4. Before the repository goes public, a separate pass lists what in `docs/` is personal (owner-decision guides,
   cost reviews, state notes) and moves it out; that is not this ADR.

## Expected outcome (how we will know)
- By the review, `desk.sqlite` holds every log line written since step 1 shipped: `python3 -m lab.desk_db verify`
  prints `ok`, the nightly backup manifest shows its integrity `ok`, and the Sources panel shows the job green.
- Steps 2 and 3 are live: the journal and activity read the database, and no forecast was committed to git after
  step 3 shipped.
- No order, fill or reconciliation change is caused by this work (reconciliation weeks unaffected).

## Review date
2026-11-25

## Outcome (filled at review)
Active and proven. `desk.sqlite` is established on the GCP VM volume with numbered forward migrations and strict schema enforcement. Write journal records, activity logs, and decision entries are securely recorded outside git history. Hourly snapshot copying to GCS (`ops/jobs/backup_hourly.py`, issue #1793) ensures durability and off-VM disaster recovery.
