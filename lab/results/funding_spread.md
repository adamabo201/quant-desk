# Cross-exchange funding spread (long low-funding perp, short high-funding perp): no edge

**Verdict: no edge** (FAIL on the registry bar). dev DSR 0.00 vs 0.9 (8 trials).

Experiment `cross-venue-funding-spread`, run 2026-09-25T20:42:01+00:00. Dev 2022-01-01..2023-12-31, holdout 2024-01-01..2026-09-24. 8 configurations, 8 trials in total (DSR uses all). Selected on dev Sharpe: **L7/th0.15/cex3+hyperliquid**. Capital = notional (each leg posts 50%). Cash averaged 4.3% over the holdout.

| window | ann. return | Sharpe | HAC t | max DD | funding/yr | price/yr | costs/yr | in market | switches/yr | pairs held |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| dev | -4.1% | -0.65 | -0.64 | -14.5% | 4.8% | -5.4% | 3.5% | 29% | 7.67 | {'okx>hyperliquid': 0.268, 'hyperliquid>bybit': 0.199, 'binance>hyperliquid': 0.162, 'okx>bybit': 0.116, 'okx>binance': 0.071, 'hyperliquid>binance': 0.06} |
| holdout | 1.8% | 2.45 | 2.65 | -1.2% | 3.8% | 0.2% | 2.2% | 22% | 4.63 | {'binance>hyperliquid': 0.552, 'okx>hyperliquid': 0.24, 'bybit>hyperliquid': 0.153, 'hyperliquid>bybit': 0.024, 'okx>bybit': 0.019, 'hyperliquid>okx': 0.01} |

## Every configuration (dev; holdout as a diagnostic, NOT used for selection)

| config | dev ann. return | dev Sharpe | holdout ann. return | holdout Sharpe | holdout t | holdout max DD |
|---|---:|---:|---:|---:|---:|---:|
| L1/th0.05/cex3 | -61.3% | -9.16 | -40.9% | -21.37 | -25.56 | -67.3% |
| L1/th0.05/cex3+hyperliquid | -47.9% | -7.08 | -33.3% | -15.61 | -18.07 | -60.0% |
| L1/th0.15/cex3 | -23.9% | -3.65 | -4.6% | -5.95 | -6.08 | -11.6% |
| L1/th0.15/cex3+hyperliquid | -20.7% | -3.14 | -8.7% | -7.22 | -9.66 | -21.7% |
| L7/th0.05/cex3 | -11.3% | -1.76 | -4.0% | -5.61 | -7.43 | -10.4% |
| L7/th0.05/cex3+hyperliquid | -5.8% | -0.90 | 0.4% | 0.40 | 0.50 | -4.5% |
| L7/th0.15/cex3 | -7.5% | -1.19 | -0.3% | -1.65 | -2.69 | -0.9% |
| L7/th0.15/cex3+hyperliquid | -4.1% | -0.65 | 1.8% | 2.45 | 2.65 | -1.2% |

Capacity (selected venue set, one public snapshot): {'per_coin_usd': {'BTC': 23860626, 'ETH': 15941326, 'SOL': 3772188}, 'capacity_usd': 43574140}.

## Caveats

- Daily 00:00 UTC closes cannot see intraday wicks: each leg is posted at 2x, so a ~50% move within a day before margin is moved between venues would liquidate the losing leg (the other leg would then be naked).
- Moving margin between venues takes minutes to an hour (withdrawal, chain, deposit); it is charged 1 bp and assumed to complete before the next close.
- Decisions use published prints only (trailing mean). The funding interval differs by venue (Hyperliquid hourly, the CEXs 8h or 4h); daily sums put them on one clock.
- Hyperliquid margin is USDC, the CEX legs USDT: the USDC/USDT rate is treated as 1.
- Venue default/withdrawal-freeze risk is the dominant unmodelled risk of any two-venue book (FTX, Nov 2022).
- Capacity uses one public snapshot at 2026-09-25T20:41:48+00:00.
