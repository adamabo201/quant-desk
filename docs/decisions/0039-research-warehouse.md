# 0039: A DuckDB research warehouse on the owner's PC; Postgres still waits for ADR 0028's triggers
Date: 2026-11-14 · Status: Accepted (owner, 2026-11-14: "If you think that it will advance our project, build it after
planning and submit the PR") · Amends nothing; extends ADR 0028 and ADR 0034

## Context
- The owner (2026-11-14) wants to "start saving data and be more reliable of it and do SQL queries into research", and
  asked whether the desk needs Postgres (#2752).
- The desk's records are about 90 MB of SQLite on the VM (`desk.sqlite`, `ledger.sqlite`, `scanners.sqlite`; ADR 0028),
  backed up hourly and nightly to GCS (`lab/core/backup.py`). The PC's copy is empty; the only reader outside the
  service is `/api/records`.
- Research evidence is JSON in git (`lab/results/`, 10 MB, public by ADR 0002) and the bars are 551 MB of parquet on the
  PC (`lab/data/loaders.py` cache). No tool joins records, evidence and bars.
- Heavy research runs on the PC (ADR 0034).

## Decision
1. **One analytics file on the PC**, `data/warehouse.duckdb` (git-ignored), rebuilt from scratch by
   `python -m lab.warehouse build` from: the newest verified backup (`--pull`, through `lab.core.backup restore`), the
   parquet cache (a view, never copied), `lab/results/*.json` and `trials.jsonl`. Saved queries are SQL files in
   `lab/warehouse/views/`, each tested against fixtures made by the desk's own schema code.
2. **The VM keeps SQLite.** The warehouse only reads restored copies; it writes nothing the service, the trader or the
   gate reads.
3. **Not Postgres.** It would add a server to run, pay for and back up, and a row store is slower than DuckDB for these
   scans. Postgres replaces SQLite on the VM only when one of ADR 0028's triggers holds (records over 2 GB, a second
   service writing them, live outside queries); the warehouse stays either way.
4. **Research rule:** the warehouse is for analysis and evidence. A strategy uses desk data only through a pre-registered
   experiment (`lab/experiments/AGENTS.md`).

## Expected outcome (how we will know)
- By the review, the owner or an agent answered at least five questions with `python -m lab.warehouse q`, and the
  nightly build ran on the PC for two weeks without a failed restore.

## Review date
2026-12-14

## Outcome (filled at review)
