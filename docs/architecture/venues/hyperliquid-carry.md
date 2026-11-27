# Hyperliquid for one-venue funding carry (venue check, 2026-10-14)
> Purpose: the fees, depth, testnet and risks of funding carry on Hyperliquid, as checked on 2026-10-14, and the shadow it led to.
> Type: reference · Owner: backend-engineer · Audience: quant-researcher and the owner · Last reviewed: 2026-11-12

**Verdict: don't build a testnet sleeve. Mechanically, one-venue carry on Hyperliquid works on mainnet.** The
spot books are deep enough and both legs fit on one venue. The trade only clearly beats cash if the spot coin
can margin the perp short, and that needs portfolio margin, which is gated and in alpha. The testnet cannot test
any of this: it has no UBTC spot market, and its funding is unrelated to mainnet's. The smallest useful next
step is a forward-only paper shadow computed from public mainnet data (no keys, no account), pre-registered
before it starts. Research queue item 2; issue #971. This is a check of facts, not advice. No account, key,
deposit or order was made.

**Three numbers.** (1) Spot fee is **7 bp taker** (perp 4.5 bp). (2) Sweeping **$50k of UBTC costs 0.5 bp**
(UETH 1.4, USOL 4.4). (3) Mainnet funding since the holdout ended has been **7.8-8.6% APR**. Testnet's was
-235% to +138%, with an hourly correlation to mainnet of -0.08 to 0.46.

## 1. Fees and margin
- **Fees.** At base tier (under $5M of 14-day volume): perps 4.5 bp taker, 1.5 bp maker; spot 7 bp taker,
  4 bp maker. Spot volume counts double toward tiers, and HYPE staking takes 5-40% off. A full round trip
  (enter and exit, both legs, taker) costs 23 bp, or about 47 bp under the study's 2x stress. The current
  cross-venue version pays 10 bp on Binance spot plus a chain transfer, so one venue is a little cheaper.
- **Unified account** (the default mode). Each asset has one balance shared by spot and cross-margin perps, but
  the USDC perps are margined in USDC. A UBTC balance does not collateralize a BTC short, so capital stays at
  1.5x notional (or 1.2x with the perp posted at 5x, which brings liquidation closer).
- **Portfolio margin.** Spot BTC nets against the perp. The docs list HYPE, BTC, USDC and USDT as eligible.
  ETH and SOL are not, so only the BTC leg would get the capital saving. It went pre-alpha on testnet in
  December 2025 and moved to alpha on mainnet around March 2026. Access is gated (reports cite $5M of volume
  or $10k of account value), with caps of 20 BTC per user (and HYPE collateral at a 0.5 LTV). This is the
  one lever that matters. At about 1.1x capital, BTC carry at 7.8% funding gives about 7% before costs, against
  about 5% at 1.5x.

## 2. Spot depth (measured 2026-10-14 17:03 UTC, median of 5 snapshots, `lab/results/hyperliquid_venue.md`)
| coin | spot 24h vol | spot spread | spot sweep $5k / $50k | perp sweep $50k |
|---|---:|---:|---:|---:|
| BTC (UBTC) | $48.5M | 0.12 bp | 0.07 / 0.50 bp | 0.07 bp |
| ETH (UETH) | $12.2M | 0.41 bp | 0.31 / 1.43 bp | 0.37 bp |
| SOL (USOL) | $3.8M | 0.95 bp | 1.70 / 4.42 bp | 0.64 bp |

This is enough for $5k-$50k in BTC and ETH. For SOL it is fine at $5k and costs 4 bp at $50k, inside the
study's 2 bp-per-fill stress at $5k but not at $50k. This is one afternoon's snapshot, not a history.

## 3. Testnet, SDK, ccxt
- The testnet API (`api.hyperliquid-testnet.xyz`) takes spot and perp orders and pays funding. But the faucet
  (1,000 mock USDC) needs the wallet to have deposited on mainnet first: at least 5 USDC from Arbitrum. A
  third-party faucet (QuickNode) says it waives this.
- On 2026-10-14 the testnet had **no UBTC/USDC pair**. UETH traded $92 a day across a 37% spread, USOL had
  no book, and the BTC perp showed $58k of depth. A testnet sleeve could not run the spot leg.
- There is a Python SDK, `hyperliquid-python-sdk` 0.24.0 (2026-06-04, by hyperliquid-dex), with a testnet
  URL constant. ccxt 4.5.84 supports spot, swap, `createOrder`, `fetchFundingRateHistory` and a sandbox that
  points at the testnet. Orders are signed with a wallet private key (an agent wallet works for trading), so
  even the testnet means holding a key, kept in Secret Manager and never in the repo.

## 4. Funding data, and why testnet is not evidence
- History: the public `fundingHistory` info call is hourly and keyless, back to 2023-05. This is what the
  2024-2026 holdout used: mainnet prints, the same funding a mainnet position earns.
- Mechanism: funding = average premium + clamp(0.01%/8h - premium, ±0.05%/8h). It is paid hourly at 1/8 of
  that, on the oracle price, capped at 4% an hour. When the book sits at the oracle, the rate is exactly
  1.25e-5 an hour, or 10.95% APR. All three coins printed that at the measurement. This interest term is why
  Hyperliquid paid more than the CEXs.
- Testnet funding comes from testnet's own thin books. Over 30 days it averaged +138% (BTC), -235% (ETH)
  and +40% (SOL) APR, with hourly correlations to mainnet of 0.24, 0.46 and -0.08. **A testnet sleeve would
  only check the mechanics.** Its P&L would be labelled "demo, not evidence", like the Kalshi demo perps.

## 5. Risks
- **Bridge.** USDC enters and leaves through the Arbitrum bridge. A withdrawal needs 2/3 of validator stake to
  sign, then a dispute period of about 200 s, and costs 1 USDC. Per L2BEAT, the set is a few validators
  with equal power. Zellic audited it, and Hyperliquid's own risk page names bridge bugs as a way to lose funds.
- **Custody of the spot leg.** UBTC, UETH and USOL are Unit tokens. Behind them is an MPC "Guardian"
  federation, reported as 2-of-3 (Unit, Hyperliquid Labs, Infinite Field). If Unit fails, the spot leg loses
  its peg while the perp short stays open, so the "hedge" becomes a naked short.
- **Oracle.** Each validator computes the oracle as a liquidity-weighted median of CEX spot prices, and both
  funding and liquidation use it. It is robust for BTC, ETH and SOL. The 2025 manipulation cases were thin
  coins.
- **Liquidation and HLP.** A liquidated position goes first to the order book, then to the HLP vault, then to
  auto-deleveraging. In March 2025 (JELLY), validators delisted a market and settled it at a chosen price.
  That governance power could also touch a large-coin position. A carry short can be force-closed (ADL) in a
  squeeze while the spot leg stays open.
- **Jurisdiction.** The terms (s.1.5) restrict the US, Ontario and sanctioned places. The owner's country is not on the
  lists retrieved, but that is not confirmation. Unit also geoblocks by IP. For the owner to check; this is
  not advice.

## 6. Recommendation and the smallest next step
**Done:** `lab/experiments/perp-funding-carry-hl1.toml` is registered; the recorder `lab/scanners/hl_carry.py` runs hourly; the
holdout ends 2027-06-22 and its one look is on or after 2027-06-23. The recommendation below is kept as written.

Do not build a testnet adapter or sleeve: the testnet has no spot leg and its funding is synthetic. Next,
pre-register `perp-funding-carry-hl1` (quant-researcher), using **forward data only** from its registration
date, since the 2024-2026 holdout has already been seen:
- **Rule:** the PASS rule as selected (L14, enter above 0, long-only), BTC/ETH/SOL.
- **Spot:** spot on Hyperliquid, at 7 bp taker plus the measured half-spread.
- **Perp:** at 4.5 bp taker, with the same 2x stress.
- **Capital:** two arms, 1.5x (unified) and 1.1x on BTC only (portfolio margin).
- **No transfer leg.**
- **Pass bar:** beats the 13-week T-bill by at least 2%/yr after 250 days. Review around 2027-06-22.

The input is a keyless read-only recorder: hourly funding plus a spot/perp book snapshot, in the same
calls as `lab/research/studies/hyperliquid_venue.py`, run by the scheduler. Revisit an actual account only if that
passes and the owner confirms eligibility.

## Sources (accessed 2026-10-14)
Hyperliquid docs (read through search excerpts; gitbook was not reachable from this container):
[fees](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees),
[account modes](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/account-abstraction-modes),
[portfolio margin](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/portfolio-margin),
[funding](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding),
[bridge](https://hyperliquid.gitbook.io/hyperliquid-docs/hypercore/bridge),
[risks](https://hyperliquid.gitbook.io/hyperliquid-docs/risks).
Portfolio margin timeline: [Cryptonomist, 2025-12-15](https://en.cryptonomist.ch/2025/12/15/hyperliquid-portfolio-margin/),
[KuCoin/MEXC, 2026-03](https://www.kucoin.com/news/insight/USDC/69aff5b5a5b0db0007df415c).
Other: [L2BEAT bridge](https://www.l2beat.com/bridges/projects/hyperliquid),
[Unit architecture](https://docs.hyperunit.xyz/architecture),
[PyPI SDK 0.24.0](https://pypi.org/project/hyperliquid-python-sdk/),
[QuickNode faucet](https://faucet.quicknode.com/hyperliquid),
[JELLY / HLP (4Pillars)](https://4pillars.io/en/issues/exploring-hyperliquid-hlp-residual-attack-vectors),
[restricted territories (Gainium)](https://gainium.io/hyperliquid).
ccxt was checked against the installed package. Depth and funding were measured by research runner run
[38603211487](https://github.com/example-owner/polymarket-research-desk/actions/runs/38603211487).
