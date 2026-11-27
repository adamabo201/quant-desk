# Cross-venue edge map (workstream A)

Built 2026-09-25T21:24:06+00:00 from four pre-registered studies, mainnet public data only, stressed costs (2 × (base-tier taker fee + half-spread) per fill; Kalshi: ceil(0.07·P·(1−P)) to the cent + 1c). Each study looked at its holdout once. Daily-return studies use the registry backtest bar unchanged (dev DSR ≥ 0.90 over all trials, holdout Sharpe ≥ 0.4, t ≥ 1, alpha t ≥ 1, max DD better than −35%, ≥ 250 days); event studies use the scanner/AGENTS go-live bar (holdout net > 0, ≥ 50 independent events or days, clustered t ≥ 2).

## Ranked

| # | idea | venues | net after stressed costs (holdout) | Sharpe | t | max DD | capacity | main risk | verdict |
|---:|---|---|---|---:|---:|---:|---|---|---|
| 1 | Perp funding carry: long spot, short perp (dev-selected: hyperliquid:L14/in0.00/long-only) | Hyperliquid perp + Binance spot | 7.5%/yr on capital (3.2% over T-bills) | 8.46 | 7.29 | -1.2% | $69,909,875 | Funding decay (2026 funding is a fraction of 2024) and venue/stablecoin default; spot and perp sit on two venues, so a withdrawal freeze or USDC/USDT depeg is the tail. Daily data cannot see intraday liquidation wicks at 2x. | **PASS** |
|  |   (diagnostic) same-venue carry, always on, binance | binance spot + perp | 3.8%/yr (-0.5% over T-bills) | 8.70 | 7.04 | -0.7% | $151,658,506 |  | **not gated** |
|  |   (diagnostic) same-venue carry, always on, okx | okx spot + perp | 3.9%/yr (-0.4% over T-bills) | 6.96 | 6.63 | -0.5% | $43,591,020 |  | **not gated** |
|  |   (diagnostic) same-venue carry, always on, bybit | bybit spot + perp | 4.0%/yr (-0.3% over T-bills) | 8.57 | 7.12 | -0.3% | $77,753,104 |  | **not gated** |
| 2 | Cross-exchange funding spread (L7/th0.15/cex3+hyperliquid) | Binance, OKX, Bybit, Hyperliquid perps | 1.8%/yr on capital | 2.45 | 2.65 | -1.2% | $43,574,140 | Switching costs eat the spread; cross-venue perp price noise; two-venue default risk. | **FAIL** |
| 3 | Kalshi hourly BTC/ETH vs production-vol fair value (θ=0.1) | Kalshi (production data); Coinbase, Binance perp, Deribit DVOL inputs | -3.21¢/contract over 638 trades | — | -1.95 | — | ~4,039 contracts/hour traded | The Kalshi book already prices spot vol; thin books and quote staleness; clustered hourly outcomes. | **FAIL** |
| 4 | Cross-exchange price dislocations, 1-min latency (spot/k1.0/h5) | Binance, OKX, Bybit, Coinbase spot / Binance, OKX, Bybit perps | no trade: no gap exceeded the stressed round trip in 120 days | — | — | — | — | Gaps that survive a one-minute delay are smaller than four taker fills; latency race lost to HFT. | **FAIL** |

## Reading

- **The only gate PASS is the carry, and it is decaying.** The selected Hyperliquid carry made 2024: 17.4%, 2025: 3.9%, 2026: 0.9% (annualized, net, on capital) against a 4.3% T-bill rate: the holdout average is carried by 2024. The same-venue CEX carries (Binance, OKX, Bybit) earned less than cash over the holdout. The bar is not changed here; the PASS stands, but it is a structural premium that has shrunk with funding rates, not a timing edge.
- **It cannot trade under the current rules as is.** PASS strategies trade on the Alpaca strategy paper account, which has no perps; a carry sleeve needs a Hyperliquid (or OKX) adapter, a risk review and a forward record. Testnet funding is synthetic, so the forward record should be a labelled simulation on mainnet funding prints (like `lab/paper_book.py`), with demo orders only to measure fills.
- **Cross-venue arbitrage is not there for a non-HFT taker.** Minute-close gaps between Binance, OKX, Bybit and Coinbase have a 99th percentile of 2-5 bp against 44-208 bp of stressed round trip; no rule traded once. The funding spread fails the dev DSR; its holdout diagnostic (short Hyperliquid, long a CEX) is the carry again.
- **Kalshi crypto brackets vs production vol: no edge.** The Kalshi mid beats the lognormal model on Brier at 15 and 30 minutes in both halves, and every θ loses after stressed costs; the scanner rule (θ = 0.03) lost 4.1¢ per contract on the holdout (event t −6.3, a diagnostic). This matches the paper book's losses on `crypto_fair`.

Why each verdict:

- **Perp funding carry: long spot, short perp (dev-selected: hyperliquid:L14/in0.00/long-only)**: dev DSR 0.94 vs 0.9 (36 trials); holdout Sharpe 8.46 vs 0.4; holdout t 7.29 vs 1.0; holdout max DD -1.2% vs -35%; holdout days 998 vs 250; holdout alpha t 7.28 vs 1.0 (beta -0.00)
- **Cross-exchange funding spread (L7/th0.15/cex3+hyperliquid)**: dev DSR 0.00 vs 0.9 (8 trials)
- **Kalshi hourly BTC/ETH vs production-vol fair value (θ=0.1)**: The discovery-selected rule loses money on the holdout after stressed fees and a 1c spread.
- **Cross-exchange price dislocations, 1-min latency (spot/k1.0/h5)**: The selected rule traded on only 0 holdout days (needs 50).

## Carry by holdout year (annualized net return on capital; same configurations, same code)

| configuration | 2024 | 2025 | 2026 |
|---|---:|---:|---:|
| selected hyperliquid:L14/in0.00/long-only | 17.4% | 3.9% | 0.9% |
| binance:always | 8.6% | 1.8% | 0.4% |
| okx:always | 8.8% | 1.5% | 1.0% |
| bybit:always | 8.7% | 2.1% | 0.7% |
| hyperliquid:always | 17.7% | 5.1% | 2.0% |

Cash (13-week T-bill) averaged 4.3% over the holdout.

## What executing each on demo would need

| idea | venues and keys |
|---|---|
| Perp funding carry: long spot, short perp (dev-selected: hyperliquid:L14/in0.00/long-only) | Hyperliquid testnet (perp short; wallet/agent key, e.g. `HYPERLIQUID_TESTNET_PRIVATE_KEY`, not built yet: VENUES.md phase 2; the faucet needs a mainnet deposit) + Binance spot testnet (spot long; `BINANCE_TESTNET_KEY`, `BINANCE_TESTNET_PRIVATE_KEY`, exists). Same-venue variant: OKX demo spot + swap (`OKX_DEMO_KEY/SECRET/PASSPHRASE`, exists; account level 2). |
| Cross-exchange funding spread (L7/th0.15/cex3+hyperliquid) | Two perp venues at once: OKX demo (exists) + Bybit demo (`BYBIT_DEMO_KEY/SECRET`, pending) or Hyperliquid testnet (not built); Binance USD-M testnet is public-only in our ccxt adapter. |
| Kalshi hourly BTC/ETH vs production-vol fair value (θ=0.1) | Kalshi demo (`KALSHI_DEMO_CREDENTIALS_JSON`, in use) + Coinbase/Binance/Deribit public data (no keys). |
| Cross-exchange price dislocations, 1-min latency (spot/k1.0/h5) | Pre-funded inventory on 2-4 venues at once; demo books are synthetic, so a demo run measures nothing about this edge (needs mainnet fills to test). |

Details: `results/funding_carry.md`, `results/funding_spread.md`, `results/xvenue_dislocation.md`, `results/kalshi_crypto_vol.md`.
