# Decision records

One short file per decision that matters: context, decision, expected outcome, review date, status. The owner's
dated words are in `LEDGER.md` (the service's decision journal, `lab/desk/journal.py`, reads that file) and the rule in
force is one line in `AGENTS.md`; the ADR holds the why and the outcome. New decisions get the next number. Status
moves Proposed → Accepted → Worked / Didn't / Superseded by the owner at the review date; the monthly
hand-run sitting (`docs/process/autonomy.md` "Improve") judges the ADRs due for review.

**A new ledger line** (decided 2026-11-22 or later) ends, after the owner's verbatim words, with three short fields
in the same paragraph: `Reading:` the decision restated in one sentence and confirmed by the owner, `Expected:` the
result it should produce, and `Review: YYYY-MM-DD`. A line that creates or changes an order path is built only after
the owner confirms that reading. Older lines stay as written (#2919; `ops/tests/test_ledger_fields.py`).
The Control Tower (#1220) lists a line whose review date has passed under "Waiting on you" until its `Review:` is
re-dated (`ops/jobs/control_tower.py` `ledger_reviews`).

**Each ADR file's own `Status:` header is the source.** The table below copies it in short; when they differ, the
file wins and the table is fixed in the same PR that changes the header.

**Read these first** (what governs the desk today, 2026-11-01): 0001 paper only, 0002 and 0027 the research gate,
0025 the April 2027 money decision, 0026 venues, 0028 the desk database, 0031 production on GCP, 0032 CI on GCP,
0003 the release flow. Rows marked Superseded are history: skip them unless you need the why.

| # | Decision | Status | Review |
|---|---|---|---|
| [0001](0001-paper-demo-only.md) | Paper and demo only; no live money by default | Accepted | at first gate-cleared strategy |
| [0002](0002-research-gate.md) | Pre-registration, append-only trials, one holdout look | Accepted | 2027-01 |
| [0003](0003-release-flow.md) | develop → release PR → main; only a green main deploys | Accepted; deploy target (Railway) superseded by 0031 | 2026-12 |
| [0004](0004-less-bureaucracy.md) | Risk verdict only on the order core; QA on demand; no release window | Accepted | 2026-12 |
| [0005](0005-sleeve-caps-and-kills.md) | etf-tsmom-ls capped at 10%; etf-sma-trend −20% kill | Accepted | 2027-03 (126 live days) |
| [0006](0006-kalshi-keep-scoring-stop-building.md) | Kalshi scanners shadow-only until a scorecard is promising | Superseded by 0026 | — |
| [0007](0007-explore-tier.md) | Explore tier forward-trades unproven strategies; never evidence | Parked (2026-11-22) | 2027-01-15 |
| [0008](0008-ai-ideas-sleeve.md) | AI ideas sleeve 5% with stops and kill; same-day ideas | Accepted; amended by 0033, 0035 | 2026-12 |
| [0009](0009-alerts-as-github-issues.md) | Production alerts are GitHub issues, no new service | Accepted | 2026-12 |
| [0010](0010-crypto-off-alpaca.md) | Alpaca trades stocks/ETFs only; crypto sleeves move to demo venues | Accepted | at the switch |
| [0011](0011-one-orchestrator-no-second-model.md) | One orchestrator; Astra retired; review once on request | Didn't on comment noise and entry context; Worked on no second model | reviewed 2026-11-09 |
| [0012](0012-routines-as-code.md) | Routine prompts, schedules and models live in the repo; analyst diet | Worked on "as code"; run counts not measured | reviewed 2026-11-09 |
| [0013](0013-ci-diet.md) | CI is lint, tests and build only, zero AI; claude.yml removed | Worked | reviewed 2026-11-09 |
| [0014](0014-accountability-ledger.md) | Deterministic weekly digest; provenance on machine text | Didn't | reviewed 2026-11-09 |
| [0015](0015-docs-cleanup.md) | Generated output out of the tree; one page per purpose | Worked on size; volume is still the cost | reviewed 2026-11-09 |
| [0016](0016-agent-allocation.md) | Builder ≠ reviewer; parallel by disjoint files; smallest model | Didn't | reviewed 2026-11-09 |
| [0017](0017-project-is-the-orchestrator.md) | The claude.ai Project is the orchestrator; routines report into it; prompts stay in git | Superseded (orchestrator shut down 2026-10-29) | — |
| [0018](0018-ai-and-billing-engineers-work-as-code.md) | AI engineer and billing engineer roles; threads are work as code | Didn't yet | reviewed 2026-11-09 |
| [0019](0019-strategy-program-gate-rules.md) | Gate rules for the 2026-10-07 strategy program (#611) | Accepted | 2026-12-14 |
| [0020](0020-top-tier-roles-and-learning-loop.md) | Roles for the top-tier bar; a learning loop in every role | Didn't | reviewed 2026-11-09 |
| [0021](0021-actions-budget.md) | GitHub Actions on a budget: fewer runs, a CI runner on Railway | Accepted; runner part superseded by 0032 | 2026-11-20 |
| [0022](0022-retire-etf-tsmom-ls-unless-it-beats-cash.md) | etf-tsmom-ls retired at its review unless it beats T-bills | Accepted | 2027-03 (with 0005) |
| [0023](0023-kalshi-maker-forward-shadow.md) | Forward shadow of the Kalshi maker side in Mentions, Economics, Financials; no orders | Accepted | 2027-02-01 (the look) |
| [0024](0024-architecture-stay-on-railway-split-hot-files.md) | One service, no Kubernetes or platform move; the hot UI file split by page | Accepted; platform part superseded by 0031 | 2026-11-20 |
| [0025](0025-april-2027-real-money-decision.md) | April 2027 decides the money goal (ETF trend fill NAV > 0 over 126 sessions and 4 clean reconciliation weeks, else drop it); crypto sleeves paused; open source deferred | Accepted | 2027-04-15 |
| [0026](0026-venue-expansion-prediction-markets-first.md) | More venues, prediction markets first; supersedes 0006; Polymarket data only until the owner confirms | Accepted | 2026-11-30 |
| [0027](0027-gate-scores-returns-above-t-bills.md) | The research gate scores returns above T-bills | Accepted | — |
| [0028](0028-one-desk-database.md) | One desk database (SQLite on the volume, migrations, append-only records); trader records leave files and git in steps; Postgres when a second writer appears | Accepted | 2026-11-25 |
| [0029](0029-ai-calls-earn-size-from-their-record.md) | AI calls earn size from their forward record (ai-ideas 5% to 10%, Kalshi AI forecasts to the real-money list); call volume first | Accepted | 2027-01-31 |
| [0030](0030-gcp-free-trial-evaluation.md) | Evaluate GCP on the free-trial credit | Superseded by 0031 | — |
| [0031](0031-production-on-gcp.md) | Production moves from Railway to one GCP VM with a disk | Accepted | 2027-01-27 |
| [0032](0032-ci-on-gcp-runner-pools.md) | CI on two GCP runner pools | Accepted | 2027-01-20 |
| [0033](0033-shadow-ai-ideas.md) | AI ideas restart in shadow, scored and never traded | Accepted; amended by 0035 | 2027-01-15 |
| [0034](0034-research-on-the-owner-pc.md) | Research runs on the owner PC; the weekly research loop runs there without a prompt; the local model does volume only | Accepted | 2026-12-08 |
| [0035](0035-ai-ideas-trade-on-paper.md) | The model's own ideas trade the AI-ideas paper sleeve (`AI_IDEAS_TRADE=1`), shown their own scored record; one look on the later of 2027-03-01 and 40 closed ideas | Accepted | 2027-03-01 |
| [0036](0036-local-model-idea-loop.md) | The local model (Ollama) proposes up to 6 experiments nightly; code refuses rule-breakers, `develop` runs the rest, a bar-meeting idea becomes a QUEUE row; never a holdout | Accepted | 2026-12-09 |
| [0037](0037-options-on-alpaca-paper.md) | Defined-risk options (spreads, cash-secured puts, covered calls) on the Alpaca paper account in their own sleeve, with max loss, Greek and quote limits; starts small (2% cap, labelled exploration) | Parked (2026-11-22) | 2027-01-15 |
| [0038](0038-ai-ratings-sleeve.md) | The desk's own Overweights trade a long-only paper sleeve (`AI_RATINGS_TRADE=1`): top 20 by conviction, 10% of equity, -20% stops, latched -15% kill; one look on the later of 2027-06-01 and 126 sessions | Parked (2026-11-22) | 2027-01-15 |
| [0039](0039-research-warehouse.md) | A DuckDB research warehouse on the owner PC, rebuilt from verified backups, the bar cache and the results; the VM keeps SQLite, Postgres waits for ADR 0028's triggers | Accepted | 2026-12-14 |
| [0040](0040-spent-holdout-windows-take-forward-holdouts.md) | A holdout window with more looks than the luck-at-the-gate-bar limit is spent; new backtests on it take forward holdouts only (`spent_windows`, on from 2026-11-24, #2933); window and desk-wide luck hurdles on the board, report-only | Accepted | 2027-05-15 |
| [0041](0041-april-2027-decision-table.md) | How to read ADR 0025's April test: a go / wait / stop table by fill-NAV return band with its probability with and without an edge, plus behaviour checks against the backtest (tracking, drawdown limits that loosen with time, volatility); every default taken, so a failed behaviour check turns a go into a wait (amends 0025) | Accepted | 2027-04-15 (with 0025) |
| [0042](0042-gate-proposals-and-the-april-2027-rule.md) | Four gate proposals and the April 2027 rule, each for the owner to accept or reject: develop DSR on returns over T-bills, the registry enforces a toml's own develop bar, desk-wide trial count report-only with the small-grid gap closed, accept ADR 0040; April reads stop / wait / go to the preconditions, and nothing is called confirmed; C rejected as a bar, A, B, C's small-grid rule and F enforced only as their PRs land; A implemented (#3599), F (#3600) | Accepted | 2027-04-15 (with 0025, 0041) |

Template:

```
# NNNN: <title>
Date: YYYY-MM-DD · Status: Proposed | Accepted | Worked | Didn't | Superseded by NNNN
## Context
## Decision
## Expected outcome (how we will know)
## Review date
## Outcome (filled at review)
```
