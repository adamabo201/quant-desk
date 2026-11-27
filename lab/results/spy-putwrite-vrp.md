# Put-write variance risk premium (CBOE PUT vs SPY): FAIL

**Verdict: FAIL** on the registry bar: holdout alpha t −1.28 vs 1.0 (beta 0.64). Every other check clears: dev DSR
0.92 vs 0.90 (1 trial), holdout Sharpe 0.56 vs 0.4, holdout t 1.97 vs 1.0, holdout max DD −29.1% vs −35%, 2,195
holdout days. The hypothesis's own claim, a higher Sharpe than SPY after stressed costs, fails in both windows.

This is **index evidence, not a tradeable result**. CBOE PUT is a rules-based index with no trading costs. This
index-proxy study gives no deployment evidence for SPY options: even a PASS would not have shown that a put-write on
Alpaca survives execution, and the spec is `live = false`. The FAIL is specific to this proxy, this cost model and
these windows. It does not show that the variance risk premium does not exist.

Experiment `spy-putwrite-vrp` (issue #236). It was pre-registered in ec229dd before any run. Trial: line 612 of
`trials.jsonl` (`"at": "2026-09-26T20:29:07+00:00"`, config `{}`). The holdout was looked at once, at the pinned
commit 88ff25e. Stress net returns are in `baselines/2b71cdea….json`.

## What was tested

- **Rule:** hold 1.0x the CBOE S&P 500 PutWrite index. The index sells a one-month ATM SPX put each month and holds
  the collateral in T-bills. The weight is decided once, so there is no signal and nothing to look ahead with.
  Execution is next open on close-only data, which delays the entry by one day.
- **Roll cost:** each monthly expiration (the third Friday, or the day before when that Friday is a holiday) charges
  one unit of turnover on the notional, without moving the position. That is 12.1 rolls a year. (The roll-calendar
  bug found after the holdout is described in its own section below; it did not change any recorded roll date.)
- **Costs (bp of notional per roll):**
  - Base: **3 bp**, which is 3% of a ~1% premium.
  - Stress, used for the verdict: **10 bp**. That is 3% of a ~2% premium (a typical one-month ATM SPY put), plus
    ~4 bp for wide markets, early buy-back or assignment handling.
  - The stress drag is 1.2% a year, on top of the index's own VWAP sale. A typical SPY ATM monthly half-spread is
    about 0.3–0.8 bp of notional.
- **Benchmark:** SPY total return (Yahoo adjusted). BXM (the buy-write index) is shown for reference only.
- **Windows:** dev 2007-01-03..2017-12-31, starting on the first day of PUT's continuous daily record. Holdout
  2018-01-01 onward, which is the ETF convention.

## Data feasibility (pre-registered, run before develop)

The source was CBOE's free `PUT_History.csv` and `BXM_History.csv`, with no key and no purchase. The loader
(`lab/data.py`, `cboe:` symbols) drops PUT's sparse 1991–2004 prints. PUT's continuous record starts on 2007-01-03
(the rule was by 2007-01-31). It covers 100% of SPY days in both windows, with no gaps. The one dev day with a move
above 10% (2008-10-13) has the same sign as SPY. **Usable** (`spy-putwrite-vrp-data.json`). Holdout returns were
not looked at before the one look.

## Results (stress costs)

| window | series | CAGR | vol | Sharpe | HAC t | max DD | beta | alpha/yr (t) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| dev 2007–2017 | PUT, 10 bp/roll | 5.2% | 14.0% | 0.43 | 1.70 | −37.7% | | |
| dev 2007–2017 | SPY | 8.2% | 20.0% | 0.49 | 1.94 | −55.2% | | |
| holdout 2018–2026-09 | PUT, 10 bp/roll | 6.9% | 13.6% | 0.56 | 1.97 | −29.1% | 0.64 | −2.3% (−1.28) |
| holdout 2018–2026-09 | PUT, 3 bp/roll (base) | 7.8% | 13.6% | 0.62 | 2.19 | −29.0% | 0.64 | −1.4% (−0.80) |
| holdout 2018–2026-09 | SPY | 14.7% | 19.0% | 0.82 | 2.69 | −33.7% | | |
| holdout 2018–2026-09 | BXM (reference) | 7.4% | 13.9% | 0.58 | 2.02 | −30.3% | | |

Against BXM, the stressed PUT has beta 0.96, correlation 0.99 and alpha −0.2% a year (t −0.34). PUT and BXM are
closely correlated option-selling exposures, not the same trade: BXM holds the index and sells calls.

## Break-even cost (first-order approximation; no extra trials; `spy-putwrite-vrp-breakeven.json`)

These thresholds are **first-order approximations**. They shift the mean by the cost change and hold the recorded
volatility and beta fixed. A monthly cost also changes the series' variance and its covariance with SPY slightly, so
the exact break-even differs. Treat the thresholds as orders of magnitude, not as bounds.

| window | Sharpe = SPY's at | alpha = 0 at |
|---|---:|---:|
| dev | ≤ 3.3 bp per roll | (not recorded for dev) |
| holdout | none (−18.9 bp: even a costless index trails SPY) | none (−8.8 bp: alpha is negative at zero cost) |

To this approximation, the costless index beat SPY's Sharpe in dev by only about 0.03, and in the holdout it had no
Sharpe edge over SPY at any cost. These numbers say nothing about whether option execution at 3.3 bp or any other
level is realistic. Execution cost on SPY options was not measured here.

## Why it fails, and why it is not tradeable here

- Whatever premium the index earned was small next to its equity beta. Most of PUT's return is beta 0.64 to SPY,
  with lower volatility. In a decade of strong equity returns (holdout SPY Sharpe 0.82), 0.64 of the beta plus a thin premium
  lags SPY on Sharpe and has negative alpha.
- The lower volatility does not buy crash protection. The dev drawdown of −37.7% in 2008 is worse than the gate's
  −35% holdout bar. The holdout max drawdown (−29.1%) came close to SPY's (−33.7%).
- **The index is not the trade.**
  - PUT sells European, cash-settled SPX puts at a VWAP (11:30–12:00 ET) and earns T-bill collateral yield.
  - A SPY put-write on Alpaca would use American, physically settled puts, in contracts of 100 shares. A put
    that goes deep in the money can be assigned early, which leaves the account holding SPY shares.
  - Strikes are discrete, so the sold put is not exactly ATM.
  - The collateral would earn whatever the account pays on cash, or BIL minus its fee.
  - None of these SPX-to-SPY differences (settlement, strikes, collateral, fills) was measured here. They are not
    all adverse; for example, a slightly out-of-the-money strike or an early assignment can help or hurt. Their net
    effect is unknown.
- **The holdout was not fully blind.** The researcher knows the published PUT record in broad terms. The
  `vol-carry` holdout had already covered the 2018+ volatility-premium regime.

## Roll-calendar bug found after the holdout look (2026-09-26 review, Astra)

After the one holdout look, review found that `monthly_expirations` took the roll date from the price rows that
existed. If the data ended between an expiration and the nominal third Friday, the roll was skipped. For example,
data ending 2008-03-20 skipped March 2008, whose Good Friday expiration is 03-20. A missing Friday row was also
treated as a holiday.

The fix computes the date from an explicit exchange calendar, independent of the price rows. That is the third
Friday, or the Thursday before when it is an NYSE holiday (Good Friday, or Juneteenth from 2022). It is tested,
including the truncated Good Friday case.

**Could it have affected the recorded runs?** Only when a nominal roll date lies past the last row, or when a Friday
row is missing without a real holiday. Neither happened here:

- The dev run ends 2017-12-29, after December's expiration.
- The holdout run ends 2026-09-25, after September's expiration.
- The only Friday rows missing from the SPY calendar are real holidays.
- A read-only comparison of the old and new rules on the SPY trading calendar gave identical roll dates: 132 in the
  dev run and 237 in the full run.

Per AGENTS.md, nothing was re-run. The trial, the holdout, the baseline and the leaderboard row stand as recorded,
and so does the **FAIL**.

## Decision

FAIL, and the put-write is not traded. The existing bars are unchanged; the spec is `live = false`, and this
experiment would not have gone live even on a PASS.

Going live needs three things:

1. An options execution path on the Alpaca paper account.
2. A realisable backtest on SPY option quotes, with its own pre-registration.
3. A risk review and the user's decision.

A new hypothesis could revisit the idea, for example variance-premium timing or a put-write as a bond substitute
rather than an equity substitute. It would need its own experiment file; this one is not re-labelled.
