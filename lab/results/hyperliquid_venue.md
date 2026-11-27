# Hyperliquid venue check (one-venue carry): measurements

Run 2026-10-14T17:03:18+00:00; median of 5 public l2Book snapshots a minute apart (20 levels a side as served). Sweep = average fill vs mid for a taker order, worse of buy and sell. A measurement for `docs/venues/hyperliquid-carry.md`, not a trial.

## mainnet

| leg | coin | pair | 24h volume (USD) | spread bp | sweep $5k bp | sweep $50k bp | shown depth (USD) |
|---|---|---|---:|---:|---:|---:|---:|
| spot | BTC | @142 | 48,506,985 | 0.12 | 0.07 | 0.50 | 1,090,751 |
| spot | ETH | @151 | 12,184,429 | 0.41 | 0.31 | 1.43 | 855,299 |
| spot | SOL | @156 | 3,795,552 | 0.95 | 1.70 | 4.42 | 537,272 |
| perp | BTC | BTC | 2,825,350,009 | 0.12 | 0.06 | 0.07 | 10,562,747 |
| perp | ETH | ETH | 1,126,705,991 | 0.41 | 0.20 | 0.37 | 22,125,911 |
| perp | SOL | SOL | 348,361,371 | 0.95 | 0.48 | 0.64 | 10,647,101 |

## testnet

| leg | coin | pair | 24h volume (USD) | spread bp | sweep $5k bp | sweep $50k bp | shown depth (USD) |
|---|---|---|---:|---:|---:|---:|---:|
| spot | ETH | @1137 | 92 | 3,764.34 | 5,558.44 | 51,323.05 | 408,681 |
| spot | SOL | @1165 | 0 | — | — | — | 0 |
| perp | SOL | SOL | 436,048 | 9.55 | 33.44 | — | 13,729 |
| perp | BTC | BTC | 2,831,394 | 0.12 | 1.64 | — | 58,228 |
| perp | ETH | ETH | 1,115,665 | 1.23 | 1.64 | — | 35,974 |

## Funding

Forward = mainnet hourly prints after the holdout ended (2026-09-24).

| coin | mainnet forward APR | hours | negative share | mainnet 30d APR | testnet 30d APR | testnet-mainnet corr (hourly) | overlap hours |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTC | 7.8% | 474 | 10% | 7.8% | 138.2% | 0.24 | 474 |
| ETH | 8.6% | 474 | 8% | 8.6% | -234.9% | 0.46 | 474 |
| SOL | 8.0% | 474 | 9% | 8.0% | 40.0% | -0.08 | 474 |
