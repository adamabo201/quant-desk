# Cross-exchange price dislocations (1-minute bars, one-minute latency): inconclusive

**Verdict: inconclusive.** The selected rule traded on only 0 holdout days (needs 50).

Experiment `cross-venue-dislocation`, run 2026-09-25T21:23:20+00:00. Window 2026-05-27..2026-09-24 (dev entries 2026-05-27..2026-08-06, holdout 2026-08-07..2026-09-23). 12 rules, 12 trials in total. Selected: **spot/k1.0/h5**. Round trip = four stressed taker fills (2 × (taker + half-spread) each).

| half | trades | trade days | pairs | gross bp/trade | cost bp/trade | net bp/trade | hit | t (date) | median hold (min) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| dev | 0 | 0 | 0 | None | None | None | None | None | None |
| holdout | 0 | 0 | 0 | None | None | None | None | None | None |

## Every rule on dev (holdout as a diagnostic, NOT used for selection)

| rule | dev trades | dev net bp | dev t | holdout trades | holdout net bp | holdout t |
|---|---:|---:|---:|---:|---:|---:|
| spot/k1.0/h5 | 0 | None | None | 0 | None | None |
| spot/k1.0/h60 | 0 | None | None | 0 | None | None |
| spot/k1.5/h5 | 0 | None | None | 0 | None | None |
| spot/k1.5/h60 | 0 | None | None | 0 | None | None |
| spot/k2.0/h5 | 0 | None | None | 0 | None | None |
| spot/k2.0/h60 | 0 | None | None | 0 | None | None |
| perp/k1.0/h5 | 0 | None | None | 4 | -49.04 | -104.95 |
| perp/k1.0/h60 | 0 | None | None | 4 | -49.04 | -104.95 |
| perp/k1.5/h5 | 0 | None | None | 2 | -49.97 | None |
| perp/k1.5/h60 | 0 | None | None | 2 | -49.97 | None |
| perp/k2.0/h5 | 0 | None | None | 1 | -52.56 | None |
| perp/k2.0/h60 | 0 | None | None | 1 | -52.56 | None |

## Gap census (share of minutes both venues printed; independent of any rule)

| pair | minutes | median |gap| bp | p99 bp | >10 bp | >25 bp | >25 bp two minutes running | >50 bp | stressed round trip bp |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| spot/BTC/binance-okx | 172,800 | 0.48 | 2.05 | 0.0012% | 0.0006% | 0.0000% | 0.0006% | 84.0 |
| spot/BTC/binance-bybit | 172,800 | 0.44 | 1.9 | 0.0017% | 0.0006% | 0.0000% | 0.0000% | 84.0 |
| spot/BTC/binance-coinbase | 172,781 | 0.72 | 3.08 | 0.0110% | 0.0023% | 0.0000% | 0.0006% | 204.0 |
| spot/BTC/okx-bybit | 172,800 | 0.43 | 2.05 | 0.0006% | 0.0000% | 0.0000% | 0.0000% | 84.0 |
| spot/BTC/okx-coinbase | 172,781 | 0.7 | 3.23 | 0.0133% | 0.0017% | 0.0000% | 0.0006% | 204.0 |
| spot/BTC/bybit-coinbase | 172,781 | 0.67 | 3.05 | 0.0104% | 0.0017% | 0.0000% | 0.0012% | 204.0 |
| spot/ETH/binance-okx | 172,796 | 0.49 | 2.04 | 0.0012% | 0.0000% | 0.0000% | 0.0000% | 84.0 |
| spot/ETH/binance-bybit | 172,791 | 0.5 | 2.16 | 0.0012% | 0.0000% | 0.0000% | 0.0000% | 84.0 |
| spot/ETH/binance-coinbase | 172,778 | 0.73 | 3.27 | 0.0145% | 0.0023% | 0.0000% | 0.0006% | 204.0 |
| spot/ETH/okx-bybit | 172,787 | 0.52 | 2.31 | 0.0006% | 0.0000% | 0.0000% | 0.0000% | 84.0 |
| spot/ETH/okx-coinbase | 172,774 | 0.77 | 3.48 | 0.0179% | 0.0023% | 0.0000% | 0.0006% | 204.0 |
| spot/ETH/bybit-coinbase | 172,769 | 0.76 | 3.4 | 0.0156% | 0.0023% | 0.0000% | 0.0006% | 204.0 |
| spot/SOL/binance-okx | 172,798 | 1.03 | 3.17 | 0.0017% | 0.0006% | 0.0000% | 0.0000% | 88.0 |
| spot/SOL/binance-bybit | 172,781 | 1.22 | 3.98 | 0.0041% | 0.0006% | 0.0000% | 0.0000% | 88.0 |
| spot/SOL/binance-coinbase | 172,772 | 0.97 | 4.21 | 0.0370% | 0.0029% | 0.0000% | 0.0012% | 208.0 |
| spot/SOL/okx-bybit | 172,779 | 1.21 | 4.03 | 0.0035% | 0.0000% | 0.0000% | 0.0000% | 88.0 |
| spot/SOL/okx-coinbase | 172,770 | 1.01 | 4.51 | 0.0405% | 0.0029% | 0.0000% | 0.0012% | 208.0 |
| spot/SOL/bybit-coinbase | 172,753 | 1.08 | 4.78 | 0.0394% | 0.0029% | 0.0000% | 0.0006% | 208.0 |
| perp/BTC/binance-okx | 172,800 | 0.52 | 1.96 | 0.0012% | 0.0006% | 0.0000% | 0.0006% | 44.0 |
| perp/BTC/binance-bybit | 172,800 | 0.49 | 2.06 | 0.0012% | 0.0006% | 0.0000% | 0.0006% | 46.0 |
| perp/BTC/okx-bybit | 172,800 | 0.51 | 2.1 | 0.0012% | 0.0006% | 0.0000% | 0.0000% | 46.0 |
| perp/ETH/binance-okx | 172,800 | 0.56 | 2.01 | 0.0023% | 0.0006% | 0.0000% | 0.0000% | 44.0 |
| perp/ETH/binance-bybit | 172,800 | 0.5 | 2.12 | 0.0006% | 0.0006% | 0.0000% | 0.0006% | 46.0 |
| perp/ETH/okx-bybit | 172,800 | 0.6 | 2.39 | 0.0017% | 0.0000% | 0.0000% | 0.0000% | 46.0 |
| perp/SOL/binance-okx | 172,800 | 1.22 | 3.84 | 0.0012% | 0.0006% | 0.0000% | 0.0000% | 48.0 |
| perp/SOL/binance-bybit | 172,799 | 1.24 | 4.07 | 0.0098% | 0.0006% | 0.0000% | 0.0006% | 50.0 |
| perp/SOL/okx-bybit | 172,799 | 1.24 | 4.08 | 0.0191% | 0.0000% | 0.0000% | 0.0000% | 50.0 |

## Caveats

- Minute closes are last trades, not synchronized quotes: two venues' closes can be up to a minute apart, which inflates apparent gaps (so the census overstates what is tradable) while the one-minute fill delay removes most real ones.
- Fills are at the next minute's close with no book depth; the capacity column is 1% of the smaller venue's USD volume in the signal minute, a rough ceiling, not a measured fill.
- Coinbase is quoted in USD and converted with its USDT-USD close; holding USD there and USDT elsewhere adds a stablecoin leg that is not charged. Coinbase Advanced taker is taken at the $10k-50k tier (40 bp), which alone rules its pairs out.
- Hyperliquid is excluded: its public API serves only the latest ~5000 one-minute candles, not 120 days.
- VIP tiers or maker rebates (market makers pay ~0-2 bp) would change the cost side; this study assumes a taker with base-tier fees, which is what a new desk account gets.
- 1-5 s snapshots were not collected (no historical public source); a snapshot recorder would be needed to test sub-minute latency.
