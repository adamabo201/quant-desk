# Decision architecture: how the desk turns data into decisions
> Purpose: follow any number on the desk from its data source through research, verdict, sizing and order to the books, and see which process decides what.
> Type: explanation · Owner: devops-engineer · Audience: the owner and every agent · Last reviewed: 2026-11-14

This is the model view of the desk: what each process does, what it consumes, what it hands to the next one and
where a decision is made. The machines, ports and deploys are the [architecture overview](overview.md); the binding
rules are [`AGENTS.md`](../../AGENTS.md). Numbers, thresholds, caps and verdicts are not repeated here: each line
names the file that owns them. What the results say today, and where they do not add up, is a dated record:
results review 2026-11-14.

## 1. The six layers
Every decision passes down these layers. A layer only reads what the layer above wrote to disk, so each hand-over
is a file or a table that can be inspected.

| Layer | Question it answers | Decided by | Hand-over |
|---|---|---|---|
| 1 Data | What happened in the market? | loaders, no judgement | parquet cache, receipts |
| 2 Research | Is this idea real? | the research gate, on a window it has not seen | one results file per experiment |
| 3 Allocation | How much does each proven idea get? | the live trader's allocation rules | target weights per sleeve |
| 4 Risk | May this order go? | kills, pauses, fences and per-order checks | orders, each with a receipt |
| 5 Books | What did it really cost and earn? | the ledger, fill NAV and reconciliation | fills, valuations, daily reconcile verdict |
| 6 Evidence | Was the research right? | forward records and scorecards | forward benchmark, shadow scores |

A sleeve is one strategy's share of an account. Model NAV is what a sleeve would be worth had every target filled at
the close; fill NAV is what it is worth on the broker's actual fills, after fees.

```mermaid
flowchart TB
  subgraph L1["1 Data"]
    src["Yahoo, Binance, Cboe, FRED, SEC, Alpaca, Kalshi, Polymarket"] --> load["lab/data/loaders.py (DATA_VERSION)"]
    load --> cache[("data/cache parquet + receipts")]
  end
  subgraph L2["2 Research (the owner's PC)"]
    ideas["idea loop: lab/research/local_ideas.py (local model)"] --> queue["lab/experiments/QUEUE.md"]
    queue --> toml["lab/experiments/name.toml: hypothesis, windows, costs, grid"]
    toml --> dev["develop: every configuration is a trial"]
    dev --> trials[("lab/results/trials.jsonl, append-only")]
    trials --> dsr["Deflated Sharpe: lab/research/metrics.py"]
    dsr --> hold["holdout: one look, stressed costs"]
    hold --> verdict["registry.verdict(): PASS / INCUBATE / FAIL"]
    verdict --> state[("lab/results/name.json")]
    state --> board["lab/results/leaderboard.json -> /api/research"]
  end
  subgraph L3["3 Allocation (trader process)"]
    state --> passing["live.passing(): live, spot, PASS or INCUBATE, not stale"]
    passing --> weights["promoted_weights + apply_caps"]
  end
  subgraph L4["4 Risk"]
    weights --> overlays["pauses, kills, daily-loss fence, short limits"]
    overlays --> send["_send: _ceiling_check, order receipt"]
  end
  subgraph L5["5 Books"]
    send --> venue["Alpaca paper, demo venues"]
    venue --> ledger[("ledger.sqlite fills + fees")]
    ledger --> fillnav["fill NAV: lab/accounting/fill_nav.py"]
    ledger --> recon["lab/accounting/reconcile.py"]
    fillnav --> vals[("valuations.jsonl")]
  end
  subgraph L6["6 Evidence"]
    vals --> fwd["forward_benchmark, drift, nav-divergence alert"]
    state --> explore["explore tier: lab/explore/roster.py"]
  end
  cache --> dev
  cache --> hold
  cache --> passing
  fwd -.->|"a person reads it; nothing feeds back by code"| toml
```

The dotted line is the important one: layer 6 does not yet change layers 2 or 3 by code. A forward record is read by
a person, and a lift or a retirement is a risk-reviewed PR (`AGENTS.md` "Research rules").

## 2. Research: from idea to verdict
The method is [`lab/experiments/README.md`](../../lab/experiments/README.md) and
[the research gate](../reference/research-gate.md); the code is `lab/research/registry.py`.

1. **Idea.** Nightly on the PC, a local model proposes experiments from the committed templates and its own past
   proposals; code refuses near-duplicates and caps the count (`lab/research/local_ideas.py`, ADR 0036). It runs
   `develop` only and adds a row to `QUEUE.md` when the develop bar is met. People and sessions add ideas too.
2. **Pre-registration.** One toml fixes the hypothesis, universe, benchmark, both windows, base and stressed costs and
   the grid before any result exists (`Experiment` in `registry.py`). A toml may tighten the bars, never loosen them.
3. **Develop.** The backtester (`lab/research/backtest.py`) runs every grid configuration on the development window at
   the stressed cost and keeps the best. Each run is one row in `trials.jsonl`; the Deflated Sharpe then asks how
   likely that best result is given how many were tried.
4. **Holdout.** Looked at once, after an independent `research-review`, at base and stressed cost. Sharpe, t and alpha
   are measured above T-bills (ADR 0027). A pinned future end date makes a forward holdout: the look is refused before it.
5. **Verdict.** `registry.verdict()` applies `DEFAULT_PROMOTION` and `INCUBATION`. PASS needs every bar and exactly
   one clean look; INCUBATE is a near miss on alpha only; everything else is FAIL.
6. **Studies** (`lab/research/studies/`) answer a data question with their own module and write one results file; the
   board shows them as edge or no edge. They never trade the strategy account.

The weekly research loop (`docs/routines/research.md`, `ops/pc/research_local.sh`) drives steps 3 to 5 and opens a PR
with the results. The gate is single-process; its cost is the owner's PC time, not cloud money.

## 3. Trading: from verdict to order
One function chain in `lab/trading/live.py`, run by the `trader` job every minute and acting once per session.

```mermaid
flowchart LR
  start["run: staging guard, restore fence, cancel stale, intraday stops"] --> plan["_plan"]
  plan --> gate["passing(): which sleeves may trade"]
  gate --> alloc["INCUBATE: fixed share each; PASS: the rest, split by holdout Sharpe"]
  alloc --> caps["apply_caps: ALLOCATION_CAPS; freed weight to named sleeves, else cash"]
  caps --> loss["_breaker: daily-loss fence (reductions only)"]
  loss --> sleeve["per sleeve: paused? stale data? killed? then targets in whole shares"]
  sleeve --> extra["AI-ideas sleeve, tokenized-gap sleeve, treasury buffer"]
  extra --> net["net_shares: one book across sleeves"]
  net --> shorts["check_shorts: strategy short limits"]
  shorts --> crypto["crypto only: fresh-price and mismatch guards on buys"]
  crypto --> send["_send: _ceiling_check, order, receipt, split record"]
  send --> trace["decision_trace.jsonl: inputs, constraints, order ids"]
```

Three things to know when reading it:
- **The trader reads each experiment's results file, not the leaderboard.** `leaderboard.json` is the published view of
  the same verdicts (`registry.leaderboard()`), rebuilt by `python -m lab board`.
- **Kills read the model NAV**, except the tokenized-gap and AI-ideas sleeves, which are killed on their fill-priced
  records. The `nav-divergence` alert (`ops/jobs/alerts.py`) fires when the two NAVs of a kill-ruled sleeve drift apart.
- **The checks only remove risk.** A fence, kill, pause or ceiling withholds or reduces; none of them sizes up.

Other order paths, each with its own rule and switch (`AGENTS.md` "Execution safety"):

| Path | What sets the position | Code |
|---|---|---|
| AI-ideas paper sleeve | cleaned AI ideas, sized and stopped by code; a vetoed idea trades smaller | `live.refresh_ai_sleeve` |
| AI-ratings paper sleeve | the stored Overweight ratings, long only, by owner decision (ADR 0038) | `live.refresh_ratings_sleeve` |
| Tokenized-gap sleeve | the pre-open gap signal, with no gate verdict; the owner corrected its mandate on 2026-11-15 (#2915) | `live.refresh_tokenized_gap_sleeve` |
| Demo perps | a mirror of the crypto sleeves, less the Kalshi bet exposure; never its own view | `lab/trading/perps.py` |
| Kalshi demo | scanner signals with edge after fees, fractional Kelly, gated by `paper_book.allowed` | `lab/predmarkets/kalshi_trader.py` |
| Explore tier | equal-risk sizes for FAIL or unrun strategies; the session sends no order yet (#2341) | `lab/explore/trader.py` |

## 4. The AI lane
AI output is text until deterministic code has checked it. Every job makes at most one capped call per run, under one
daily budget, and leaves a `job_runs` row (`ops/jobs/common.py`; slots in `ops/jobs/schedule.py`).

```mermaid
flowchart LR
  intel["lab/desk/intel.py: movers, ranked news, macro calendar"] --> brief["desk_brief"]
  regime["market read: lab/desk/regime.py, sentiment tiers"] --> brief
  brief -->|"schema, cited source, every figure found in the inputs"| pages["Desk and Markets pages"]
  brief --> ideasj["desk_ideas"]
  ideasj -->|"same guards + reward to risk floor"| shadow[("shadow_ideas.jsonl")]
  shadow --> score["scored after the horizon vs SPY, by prompt version"]
  ideasj -->|"AI_IDEAS_TRADE on: price and borrow checks"| doc["analyst ideas document"]
  doc --> sleeve["AI-ideas paper sleeve (live.py sizes and stops it)"]
  kalshi["Kalshi markets"] --> fc["forecaster: settles first, then bounded updates"]
  fc --> posts[("forecast_posts")]
  posts --> scan["ai_forecast scanner: edge after fees, outside the band"]
  scan --> ktrade["Kalshi demo order"]
  posts --> brier["Brier and calibration vs the market"]
  pc["PC local model"] --> ratings[("ratings table")]
  ratings --> card["ratings scorecard vs SPY and the banks"]
  ratings -->|"AI_RATINGS_TRADE on: the Overweights"| rsleeve["ai-ratings paper sleeve (live.py sizes and kills it)"]
```

The other two jobs watch rather than propose: `desk_analyst` runs data checks and calls a model only for a new
anomaly; `coordination` flags money-path PRs, an owed back-merge and new #1522 comments. Both write to the Control Tower issue. How to audit all of
them: the `job-review` skill.

## 5. The processes: what each one consumes and produces
Where a figure is recorded, the file is named; `?` means nothing committed records it.

| Process | Runs | Consumes | Produces | Cost recorded in |
|---|---|---|---|---|
| Trader process (`terminal/scheduler.py` jobs) | production VM, always | venue and data APIs, `state.json`, results files | orders, `state.json`, the `*.jsonl` records, `desk.sqlite` | hourly "job times" log line; per-job memory at runtime only (`scheduler.py` `MEMORY`) |
| Web process (`terminal/service.py`) | production VM, always | the trader's job records (pickles in `/dev/shm`), `desk.sqlite` | `/api/*`, the UI, `/healthz` | split-process memory |
| In-service AI jobs (`ops/jobs/`) | trader process, weekday slots | intel, market read, shadow record, Kalshi | brief, ideas, forecasts, anomalies, `job_runs` | `job_runs` tokens and latency; costs |
| Research gate | owner's PC, weekly and on demand | the parquet cache, tomls | trials, results files, the leaderboard | `runtime_seconds` in some study results; develop and holdout `?` |
| Idea loop | owner's PC, nightly | templates, past proposals, a local model | tomls, develop trials, `QUEUE.md` rows | `?` |
| CI and delivery | GitHub Actions, GCP runners, the PC | every PR | merge and deploy decisions | cost reviews |

The heaviest consumers, by what the records show: money goes to CI runners, not production
(cost review of 2026-11-09); memory on the VM is the binding limit, which
is why production runs split; model spend is bounded by the daily budget; research compute is free but serial.

## 6. Jobs in the trader process and what they wait for
`CADENCE` in `terminal/scheduler.py` is the list; trader, probes and account run first.

```mermaid
flowchart LR
  results[("results files")] --> trader
  routines["routines: the AI jobs"] -->|"ideas document"| trader
  trader -->|"state.json"| hedge["hedge: demo perps"]
  trader -->|"state.json"| vetoes["vetoes: scores AI ideas, ratings"]
  trader -->|"fill_splits.jsonl"| ledgerj["ledger"]
  trader -->|"valuations.jsonl"| drift["drift, forward_benchmark"]
  ledgerj -->|"ledger.sqlite"| account["account: status, daily reconcile"]
  account --> intelj["intel"]
  account --> riskj["risk (display)"]
  preview["preview: the next plan"] --> mread["market_read"]
  preview --> riskj
  mread --> intelj
  intelj --> briefj["brief"]
  scanners["scanners"] -->|"scanners.sqlite"| kalshij["kalshi"]
  scanners --> briefj
  hedge --> va["venue_accounts"]
  kalshij --> va
  alljsonl["every *.jsonl"] --> deskdb["desk_db: desk.sqlite records"]
  api["/api over loopback"] --> alerts["alerts: GitHub issues"]
  trader -.->|"job records, pickles"| web["web process"]
```

## 7. Where each decision is made
| Decision | Made by | Rule lives in | A model's part |
|---|---|---|---|
| Which idea gets tested | the queue, the weekly routine, the owner | `lab/experiments/QUEUE.md`, `lab/experiments/AGENTS.md` | proposes; code refuses duplicates |
| Which configuration | highest stressed develop Sharpe | `registry.develop` | none |
| Is the idea real | one holdout look against fixed bars | `registry.verdict`, `DEFAULT_PROMOTION` | a review before the look, no vote |
| Does it trade, how big | verdict, holdout Sharpe, caps | `live.passing`, `promoted_weights`, `ALLOCATION_CAPS` | none |
| When it stops | drawdown kills, pauses, the daily-loss fence | `live.SLEEVE_KILLS`, `SLEEVE_PAUSES`, `_breaker` | none |
| May this order go | short limits, ceiling, crypto price guards | `lab/trading/pretrade.py`, `live._ceiling_check` | none |
| Does an AI idea trade | guards, vetoes, then sleeve sizing in code | `ops/jobs/desk_ideas.py`, `lab/analyst/`, `live.py` | writes the idea only |
| Does a scanner leave shadow | settled count, net and t-stat by event | `lab/scanners/engine.py` `_status` | none |
| Does a change ship | `ci`, `review-gates`, a risk verdict on money paths | `ops/review_gates.py` | reviews, never merges |
| Real money, credentials, removing a rule | the owner | `LEDGER.md` | none |

## 8. Where the design and the code differ today
Checked on 2026-11-14; each is tracked, and the reasoning is in the results review.
- A sleeve can trade on an owner decision instead of a gate verdict. Which ones, with the authority, kill, pause and
  evidence class behind every sleeve and order path, is generated from the code by
  [`python -m lab.research.what_trades`](../../lab/research/what_trades.py) (E7, #2800); its test fails when a sleeve
  trades without a row or a named authority, or a bet without a gate verdict has no dated look or no kill (#2917; the
  paths that have neither today are printed as owner questions). The Research-page table waits on the `service.py` split (#2491).
- Kills read model NAV while the books are kept on fill NAV, and the two diverge on at least one sleeve (#1561).
- The explore tier, the desk's only planned measure of how backtests decay in forward trading, sends no orders (#2341).
- Layer 6 is thin: there is no per-sleeve forward scorecard, no combined-book backtest and no sleeve correlation, so
  the allocation layer weights sleeves by holdout Sharpe alone. The plan:
  evidence program.
