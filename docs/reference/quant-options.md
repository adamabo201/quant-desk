# Options models: assumptions and where they break
> Purpose: know what each model in `lab/quant/` assumes, which test proves it, and when its numbers stop being true.
> Type: reference · Owner: quant-researcher · Audience: researchers and reviewers of options work · Last reviewed: 2026-11-25

The code is [`lab/quant/`](../../lab/quant/README.md); the proofs are tests in [`tests/quant/`](../../tests/quant/).
A number here is a convention, never a result; results live in `lab/results/leaderboard.json`.

## Black-Scholes-Merton (`lab/quant/bsm.py`)
Prices a European call or put on an asset with a continuous dividend yield `q`, in the forward form
`e^{-rT} w (F N(w d1) - K N(w d2))` with `F = S e^{(r-q)T}` and `w = +1` for a call, `-1` for a put.

| Piece | What the test proves (`tests/quant/test_bsm.py`) |
|---|---|
| `price` | Hull's printed values (`TextbookValues`); never outside its no-arbitrage bounds; at expiry or zero vol it is the discounted intrinsic value on the forward, and tends there continuously (`Limits`) |
| `greeks` | each of delta, gamma, vega, theta, rho, vanna, volga equals a Richardson-extrapolated finite difference over a grid of strikes, expiries, vols, rates and yields (`GreeksMatchFiniteDifferences`); deep in/out of the money deltas go to `±e^{-qT}` and 0 |
| `implied_vol` | round-trips every grid price with time value left; returns None outside the bounds (`ImpliedVol`) |
| `parity_gap`, `implied_forward`, `dividend_yield` | parity holds; the forward and yield come back from a call/put pair (`PutCallParity`) |
| shape | monotone in spot and vol, in time without carry, convex in strike and spot, as generated properties (`Properties`) |

Units: vega and volga per 1.00 of volatility, rho per 1.00 of rate, theta per year of calendar time passing.

## Assumptions and where they break
- **Lognormal prices, constant volatility.** Real index returns have fat tails and a volatility that moves, so one
  vol does not fit every strike: the implied-vol smile and skew. Read `implied_vol` per strike as a quoting
  convention, not a forecast; a skew signal is the difference between strikes' implied vols, not a model error.
- **No jumps.** A gap (an earnings date, a crash open) moves the price past any hedge; short-gamma P&L is worst
  exactly there. A delta-hedged test must measure the hedging error, not assume it away.
- **Continuous, costless hedging.** The model's replication needs trading at every instant with no spread. Daily
  rebalancing leaves a hedging error that grows with gamma and the gap between realized and implied vol, and every
  rebalance pays the bid/ask; both go into an experiment's costs.
- **European exercise.** SPY and QQQ options are American and physically settled. A call on a dividend payer can be
  worth exercising before the ex-date, a deep in-the-money put before expiry, so a European price is a lower bound
  and `parity_gap` on American quotes is negative by the early-exercise premium. Use index options (SPX, European)
  or a tree / approximation before trusting an American number deep in the money.
- **Known rate and dividend.** `q` is a continuous yield; for a stock with known cash dividends use
  `escrowed_spot` with `q = 0`, or read the yield the market implies with `implied_forward` and `dividend_yield`.
- **Mid quotes are not fills.** An implied vol from a mid assumes a trade at the mid; our fills cross the spread,
  which is wide on illiquid strikes, and some strikes have no quote at all.

## Realized volatility (`lab/quant/realized.py`)
Five estimators of the volatility that actually happened, from daily open, high, low and close, annualised by
`realized.YEAR` sessions. Proofs in `tests/quant/test_realized.py` run on simulated paths with a known volatility.

| Method | Measures | Breaks when | Test |
|---|---|---|---|
| `close` | close-to-close, gaps included | never biased, but the noisiest | `Unbiased`, `Efficiency` |
| `parkinson` | open-to-close from the high-low range | overnight gaps (missed), drift (inflates it) | `GapsAndDrift` |
| `garman_klass` | range plus open-to-close | gaps (missed); assumes no drift | `GapsAndDrift` |
| `rogers_satchell` | range, drift-independent | gaps (missed) | `GapsAndDrift` |
| `yang_zhang` | overnight + open-to-close + Rogers-Satchell | drift-independent and gap-aware: the default | all three |

All range estimators read the recorded high and low, which are the extremes of a discretely traded path and so
understate the true range a little; on thin or halted sessions the understatement grows. Compare implied vol (a
forecast over the option's life, in calendar terms) with realized vol over the same horizon in trading sessions.

## Vol surface (`lab/quant/surface.py`)
Turns one session's recorded chain (`option_quotes`) into the metrics in `vol_metrics`; the module doc lists them and
the method step by step. Built on demand, not by the `vol` job, which records the chains only:
`python -m lab.quant.shadow [db]` fills the days still without metrics, then replays the shadow book below (who reads
them and why: [`lab/quant/README.md`](../../lab/quant/README.md) "Who reads vol_metrics and option_shadow", #3648). Proofs in `tests/quant/test_surface.py` run on chains priced by `bsm.price` with a known
forward, dividend yield, smile and term structure.

| Step | Assumption | Where it breaks |
|---|---|---|
| Mid of a two-sided quote | the mid is a fair price | wide or stale quotes: rows wider than `MAX_SPREAD` are dropped; `quote_at` says how old each one is |
| Forward from put-call parity | European parity near spot | American puts deep in the money; only strikes nearest spot are used, and their median |
| IV from out-of-the-money options only | early exercise is worth little out of the money | short-dated calls before an ex-dividend date |
| ATM and 25-delta by linear interpolation | the smile is smooth between listed strikes | a sparse chain; the test bounds the error by the curvature |
| Constant maturity in total variance | variance accrues linearly between expiries | an event (FOMC, CPI) between two expiries; tenors outside the expiries are None |
| Dealer gamma sign | customers net long puts, short calls | any day the flow is the other way: an estimate of positioning, never an observation |
| Dealer gamma inputs | every recorded contract's open interest, in and out of the money, at the smile IV of its strike | same-week expiries and strikes beyond ±15% are not recorded; open interest is the last published (two sessions behind on 13 Nov) |
| ATM IV against VIX | — | VIX is the S&P 500's model-free strip over all strikes; on 13 Nov SPY's ATM 30d was 14.9%, the same chain's strip 17.2% (17.5% with flat wings to ±40%), VIX 19.30: the ATM-to-strip gap is skew; the rest is SPX against SPY, the 16:15 VIX close against the 16:00 recording and the ±15% strike band (#2835) |
| Rate from the 13-week T-bill, realized vol Yang-Zhang 21 days | — | the rate is 0 when unreadable (a small IV error); an unreadable realized vol leaves `vrp_30d` empty |

## Options shadow book (`lab/quant/shadow.py`)
Replays the pre-registered rules in [`lab/quant/shadow_rules.toml`](../../lab/quant/shadow_rules.toml) over every
recorded session into `option_shadow` on demand (`python -m lab.quant.shadow`, which prints each rule's summary): a
simulation, not evidence, never a balance. Fills at the recorded bid or ask
plus a stressed fee per contract; each day's P&L split into delta, gamma, theta, vega, the residual the Greeks leave
unexplained, the delta hedge and costs. Proofs in `tests/quant/test_shadow.py`: the split always adds up; a daily
hedge cancels the delta; a short hedged straddle earns when realized vol is below implied and loses when above; a
fixed spread costs exactly its half-spread per leg; an iron condor never loses more than its width less the credit.

Where it breaks: marks are mids, so a leg with no quote is marked by the model and counted in `stale_marks`;
hedging is daily, so a gap between closes is hedging error the model would not show; one contract per leg ignores
the market impact of size; a rule edited after a session it scored is a new rule id, never a rewrite.

## See also
- [`lab/experiments/README.md`](../../lab/experiments/README.md): the gate every options experiment passes through.
- [`AGENTS.md`](../../AGENTS.md) "Execution safety": Alpaca trades stocks and ETFs only; options orders need an ADR.
