# Live execution costs vs the stressed cost model: measurement pre-registration v1

Status: **pre-registered 2026-11-11; collection, code and analysis NOT RUN.** Source basis `develop` 35f955aa,
`lab.data.loaders.DATA_VERSION` 2. A measurement of an existing cost assumption, not an alpha hypothesis: no trial, no holdout
in the registry sense, no verdict, no order, no size. Plan: `.claude/plans/2026-11-11-own-data-studies.md` (study 1).
The author did not read the production cost view (`/api/desk` `costs`, the Journal costs block) before fixing the bar;
the bar follows from each experiment's own `stress_cost_bps`, a number set before this file existed.

**Question.** Is each live strategy's realised cost per side at or below the `stress_cost_bps` its holdout was run with?
Framing: implementation shortfall (Perold 1988, "The implementation shortfall: paper versus reality", JPM); realised
institutional trading costs run below model estimates (Frazzini, Israel & Moskowitz 2018, "Trading Costs", SSRN 3229719).

## Population
- Alpaca strategy-account fills owned by a live sleeve (the `fill_alloc` split of `lab.accounting.costs`; a fill's share per owner),
  each sleeve judged on its own share. `unattributed`, probe, AI-ideas and reconcile fills are excluded and counted.
- Kalshi demo fills of the traded scanners, each against its modelled cost per contract: the taker fee
  `ceil(0.07·C·P·(1−P))` to the cent plus the 1c spread stress the scanner scorecards use.
- Excluded: the crypto basket (paused, ADR 0025; QUEUE row 10's `shortfall_preregistration.md` owns it), Bybit and OKX
  demo fills (no attribution source), the explore account.

## Metric
Cost per side as `lab.accounting.costs` defines it at the source commit (`cost_bp`): fee plus impact against the mainnet mid for
a sleeve the backtest trades at the next open; fee plus shortfall against the order's decision price for a
close-executed sleeve and for Kalshi. Fee is the venue-reported fee where joined, else the ledger estimate, basis shown.
A fill with neither impact nor shortfall is excluded and counted, never scored as zero. Mean per sleeve weighted by
fill notional (Kalshi: per contract), standard error clustered by trading session (ET date; Kalshi by UTC date).

## Window
Fills dated 2026-11-16 through 2027-02-12 (13 weeks); one look on or after 2027-02-16. Interim reads give counts only
(fills, sessions per sleeve), never a cost. Every fill before 2026-11-16 is development: it may be described, never used
to move the bar. If this file merges after 2026-11-15, the window starts the day after the merge and keeps 13 weeks,
and the look moves with it: on or after the window's last day plus 4 days.

## Bar (per sleeve, fixed now)
- Insufficient: fewer than 30 scored fills or fewer than 14 sessions with a fill in the window.
- **Within**: the one-sided 95% upper bound (mean + t(0.95, G−1)·SE, G sessions) is ≤ the sleeve's `stress_cost_bps`.
- **Above**: the one-sided 95% lower bound is > `stress_cost_bps`.
- Otherwise inconclusive. Each sleeve is its own question against its own assumption; no pooling across sleeves.
- The floors are not powered from current fill counts: reading them would show the author the seen record. A thin
  sleeve ends insufficient, which is a result, not a reason to widen the window.

## What each outcome changes
- Within: nothing; the record says the holdout's cost assumption held on paper for that sleeve.
- Above: a new pre-registered experiment re-runs that sleeve's rule at the measured cost on an era it has not seen;
  the seen holdout is never re-run. Any cap or size change is a separate risk-reviewed PR.
- Insufficient or inconclusive: nothing; the result says so.

## Data and feasibility (from the route code at 35f955aa, no live values read)
| field | route | served |
|---|---|---|
| per-strategy `cost_bp`, `assumed_bp`, fill count | `/api/desk` (full view) `costs.strategies` | yes |
| per-fill fee, impact, shortfall, owners | `/api/desk` (full view) `costs.recent` | last 50 fills only |
| fills (price, qty, time) | `/api/export?kind=fills` (≤5,000 rows) | yes, no cost fields |

**Blocked: per-fill cost rows for a window** (the window will exceed 50 fills). The study waits on an export of
`lab.accounting.costs.fill_costs` rows (#2260); without it the result is "blocked", and no estimate stands in. Pulls go
through the served API on the owner's PC with `DESK_ANALYST_TOKEN` (never printed), saved under the git-ignored
`data/own/<date>/` with a sha256 per file recorded in the results.

## Cannot conclude
Anything about real-money execution: Alpaca paper and Kalshi demo fills are simulated by the venue. Nothing about the
strategy's alpha, and nothing about sleeves with too few fills.
