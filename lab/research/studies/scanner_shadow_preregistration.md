# Scanner shadow records vs settlement: measurement pre-registration v1

Status: **pre-registered 2026-11-11; collection, code and analysis NOT RUN.** Source basis `develop` 35f955aa,
`lab.data.loaders.DATA_VERSION` 2. Measurement only: no trial, no verdict, no order, no status change. Plan:
`.claude/plans/2026-11-11-own-data-studies.md` (study 3). The author did not read the scanner scorecards before fixing
the bar; the bar is the conventional multiple-testing one, not a value chosen from the record.

**Question.** Once the number of scanners and series tried is accounted for, does any scanner's record show skill over
the Kalshi price after stressed costs? Framing: data snooping across many rules (White 2000, "A Reality Check for Data
Snooping", Econometrica; Harvey, Liu & Zhu 2016, "...and the Cross-Section of Expected Returns", RFS). Expected
result: no survivor, as the closed "Kalshi taker scanners" family (QUEUE.md header) and `kalshi_assets` found.

## Population
`scanners.sqlite` `signals` with `resolved_at` in the window, every scanner and series, shadow or demo; one signal per
market (the scanners' `_once`); series = the market ticker's first segment. Unresolved and void signals are excluded
and counted.

## Metric
Per signal, net P&L per contract at a stressed price: the signal's `price` plus 1c on its side, minus the taker fee
`ceil(0.07·P·(1−P))` to the cent at that stressed price, against `outcome`. Per scanner-series: the mean, with t
clustered by event (the ticker less its last segment) and by the resolution's UTC date; the smaller t is the test
statistic, one-sided p with (clusters − 1) degrees of freedom. Brier skill: mean of `brier(market_p) − brier(model_p)`.

## Bar (fixed now)
Tested: every scanner-series with ≥ 50 settled events in the window. **Skill** where the Holm-adjusted p < 0.05 across
all tested scanner-series and the Brier skill over `market_p` is > 0. Fewer than 50 events: reported, not tested.
The result names the survivors (likely none) and, beside them, where the study and the `EARN_FIRST` rule (AGENTS.md:
≥ 50 settled, net > 0, t ≥ 2, `lab/predmarkets/paper_book.py`) disagree. It changes no `EARN_FIRST` status, scanner or gate.

## Window
Signals resolved 2026-11-16 through 2027-02-12; one look on or after 2027-02-16. Interim reads give counts only (signals,
events, scanner-series over 50). Everything before 2026-11-16 is development and is never used to move the bar. If this
file merges after 2026-11-15, the window starts the day after the merge and keeps 13 weeks,
and the look moves with it: on or after the window's last day plus 4 days.

## What each outcome changes
A survivor earns a new pre-registered experiment toml for that scanner-series through the gate, with a forward holdout;
never a status change from this study. No survivor: nothing changes; the record says the family stays closed.

## Data and feasibility (from the route code at 35f955aa, no live values read)
| field | route | served |
|---|---|---|
| `scanner`, `market`, `side`, `price`, `fee`, `model_p`, `market_p`, `resolved_at`, `outcome`, `pnl` | `/api/list?kind=signals` (`SELECT *`, newest first) | yes, paged: 200 per page, offset ≤ 5,000 |

Feasible when the window's signals fit one pull at the look (≤ 5,200 newest rows reach back to 2026-11-16); otherwise
**blocked: a signals export by `resolved_at`** (#2260), and no sample stands in. Pulls as in
`live_costs_preregistration.md`.

## Cannot conclude
Anything about maker-side quoting (ADR 0023's shadow owns it), about scanners that did not run in the window, or about
real money. Quotes are the scanner's recorded price, not a fill.
