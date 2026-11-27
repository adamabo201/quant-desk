# Replication: etf-sma-trend (Astra 6, gpt-6-astra)

**MATCH** on the development window 2006-06-01 to 2017-12-31 (never the holdout). Astra wrote the backtest from the experiment's hypothesis and parameters and the price data cut at the development window's end; our strategy code and results were not in its workspace (a convention, not a read barrier: docs/ASTRA.md). `ops/astra.sh` then re-ran Astra's script in a macOS sandbox (no network, no home directory) and computed every number below from its daily returns with the desk's `lab/metrics.py`. `ops/astra.sh replicate etf-sma-trend`, effort high.

Config: {"band":0.02,"rebalance":21,"window":150,"execution":"next_open","stress_cost_bps":8}

| stat | ours | Astra's script (re-run) | Astra's claim |
|---|---|---|---|
| sharpe | 0.7185 | 0.6615 | 0.6615 |
| cagr | 0.0555 | 0.0461 | 0.0461 |
| vol | 0.0795 | 0.0721 | 0.0721 |
| max_dd | -0.1134 | -0.0935 | -0.0935 |
| turnover_per_year | 1.7854 | 2.4045 | 2.4045 |
| days | 2,917 | 2,917 | 2,917 |

Created replication/etf-sma-trend.py and its returns CSV covering all 2,917 development trading days. Validation passed for execution accounting, costs, signal timing, absence of lookahead, and independently recomputed statistics.

## Assumptions
- Each eligible ETF receives one-sixth weight when its close exceeds 1.02 times its 150-day SMA; inactive allocations earn zero in cash.
- Decisions occur every 21 trading days starting 2006-06-01 and execute at the next open.
- Pre-development prices warm indicators; trading starts from cash. Insufficient SMA history means no position.
- Overnight and intraday portfolio returns compound; turnover costs are subtracted at 8 bps per side.
- Exposure measures holdings after the open. No terminal liquidation; statistics annualize using 252 trading days and sample standard deviation.

## Caveats
- The spec does not define band semantics or rebalance anchoring; these interpretations may differ from the desk implementation.
- Cached prices are used as supplied without additional dividend adjustments.
- No holdout or desk implementation/results were accessed; agreement with the desk remains unverified.

<sub>2m 55s, 123,583 input tokens (93,568 cached), 4,916 output (1,050 reasoning).</sub>

<details><summary>Astra's script (the file that was re-run)</summary>

```python
"""Independent development-only replication of the supplied Faber GTAA spec.

Run without arguments from the workspace. Only numpy/pandas are used for
numerical work; pandas uses its installed parquet engine to read the cache.
No desk code, network, credentials, or external data files are used.

Explicit interpretations of unspecified details:
* Each ETF receives 1/6 when close > 1.02 * its 150-observation SMA.
  This is a one-sided threshold, not a two-sided hysteresis rule.
* Signals are sampled every 21 development trading sessions, starting with
  2006-06-01. Between these dates the target is unchanged.
* Pre-development history warms indicators only. Start in cash; the first
  decision executes at the following session's open. Missing SMA means cash.
* Cash has zero return. Prices are used as supplied; no added dividends.
* Overnight and intraday portfolio returns compound. Turnover costs are
  subtracted from the day's return at 8 bps per unit of absolute weight change.
* Exposure records gross weight after the day's open; no forced final sale.
"""

from pathlib import Path
import json

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parent.parent
SYMBOLS = ("SPY", "EFA", "IEF", "DBC", "VNQ", "GLD")
START = pd.Timestamp("2006-06-01")
END = pd.Timestamp("2017-12-31")
WINDOW = 150
REBALANCE = 21
BAND = 0.02
COST_RATE = 8.0 / 10_000
ANNUAL_DAYS = 252


def load_prices():
    frames = {}
    for symbol in SYMBOLS:
        frame = pd.read_parquet(ROOT / "cache" / f"{symbol}.parquet")
        if not isinstance(frame.index, pd.DatetimeIndex):
            raise ValueError(f"{symbol}: expected a datetime index")
        if frame.index.has_duplicates or not frame.index.is_monotonic_increasing:
            raise ValueError(f"{symbol}: dates must be unique and increasing")
        if frame.index.max() > END:
            raise ValueError(f"{symbol}: cache must be cut at development end")
        prices = frame.loc[:, ["open", "close"]].astype(float)
        if not np.isfinite(prices.to_numpy()).all() or (prices <= 0).any().any():
            raise ValueError(f"{symbol}: invalid prices")
        frames[symbol] = prices

    calendar = frames["SPY"].loc[START:END].index
    for symbol, frame in frames.items():
        if not frame.loc[START:END].index.equals(calendar):
            raise ValueError(f"{symbol}: incomplete development trading calendar")
    if len(calendar) == 0 or calendar[0] != START:
        raise ValueError("Development window is incomplete")
    # The outer join preserves each asset's own pre-development observations.
    # All development dates were required to match above; no prices are filled.
    opens = pd.concat({s: f["open"] for s, f in frames.items()}, axis=1)
    closes = pd.concat({s: f["close"] for s, f in frames.items()}, axis=1)
    return opens, closes, calendar


def make_targets(closes, calendar, window=WINDOW, rebalance=REBALANCE, band=BAND):
    # Dropping only pre-inception missing values gives each ETF its own SMA.
    averages = pd.concat(
        {s: closes[s].dropna().rolling(window, min_periods=window).mean()
         for s in closes.columns}, axis=1
    ).reindex(calendar)
    eligible = closes.reindex(calendar).gt(averages * (1.0 + band))
    sampled = eligible.astype(float).iloc[::rebalance] / len(closes.columns)
    return sampled.reindex(calendar).ffill()


def account(opens, closes, targets, cost_rate=COST_RATE):
    calendar = targets.index
    # Yesterday's close decision is today's open holding. The old holding
    # remains exposed to today's gap, including when a position is being sold.
    new_weights = targets.shift(1, fill_value=0.0)
    old_weights = new_weights.shift(1, fill_value=0.0)
    previous_close = closes.shift(1).reindex(calendar)
    gap = opens.reindex(calendar) / previous_close - 1.0
    intraday = closes.reindex(calendar) / opens.reindex(calendar) - 1.0
    if not np.isfinite(gap.to_numpy()).all():
        raise ValueError("Missing prior close for development-window accounting")
    overnight_return = (old_weights * gap).sum(axis=1)
    intraday_return = (new_weights * intraday).sum(axis=1)
    gross_return = (1.0 + overnight_return) * (1.0 + intraday_return) - 1.0
    turnover = (new_weights - old_weights).abs().sum(axis=1)
    cost = turnover * cost_rate
    result = pd.DataFrame({
        "ret": gross_return - cost,
        "turnover": turnover,
        "cost": cost,
        "exposure": new_weights.abs().sum(axis=1),
    }, index=calendar)
    result.index.name = "date"
    if not np.isfinite(result.to_numpy()).all():
        raise ValueError("Nonfinite output")
    if (result["ret"] <= -1.0).any():
        raise ValueError("Nonpositive portfolio equity")
    return result


def statistics(result):
    returns = result["ret"]
    days = len(returns)
    daily_vol = float(returns.std(ddof=1))
    wealth = (1.0 + returns).cumprod()
    # Include starting equity 1 in the high-water mark.
    peak = wealth.cummax().clip(lower=1.0)
    return {
        "sharpe": float(returns.mean() / daily_vol * np.sqrt(ANNUAL_DAYS))
        if daily_vol else None,
        "cagr": float(wealth.iloc[-1] ** (ANNUAL_DAYS / days) - 1.0),
        "vol": float(daily_vol * np.sqrt(ANNUAL_DAYS)),
        "max_dd": float((wealth / peak - 1.0).min()),
        "turnover_per_year": float(result["turnover"].sum() * ANNUAL_DAYS / days),
        "days": days,
    }


def main():
    opens, closes, calendar = load_prices()
    targets = make_targets(closes, calendar)
    result = account(opens, closes, targets)
    destination = ROOT / "replication" / "etf-sma-trend_returns.csv"
    result.to_csv(destination, date_format="%Y-%m-%d", float_format="%.17g")
    print(json.dumps(statistics(result), sort_keys=True))


if __name__ == "__main__":
    main()

```
</details>
