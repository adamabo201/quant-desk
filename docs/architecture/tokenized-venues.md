# Tokenized assets and 24/7 venues (research, 2026-09-27)
> Purpose: what trades on tokenized stocks today, and the dated survey of tokenized venues, fees and eligibility behind it.
> Type: explanation · Owner: backend-engineer · Audience: every agent and the owner · Last reviewed: 2026-11-14

## What runs today

The owner paused the tokenized-gap sleeve on 2026-11-15 (`live.SLEEVE_PAUSES`, #2915): the 24/7 price is to inform
the day's decisions (#2916), not to be traded as a gap. What the sleeve does when it runs: `lab/scanners/tokenized.py` reads the overnight gaps for the 24 names of `DEFAULT_SYMBOLS` from
Hyperliquid trade.xyz equity perps (the deepest overnight market; a perp is measured against its own price at the
reference close) and the OKX and Bybit tokens (`gap_signals`; `plan_overnight_orders` lists the execution
candidates, largest gap first, only where two venues agree within `MAX_VENUE_SPREAD_BP`). The 10:00 ET open
session trades the gap read the minute before the 09:30 bell (`pre_open`, #2353) and skips a gap against
the held position, which would otherwise open at the close auction, and `lab/trading/live.py` `refresh_tokenized_gap_sleeve` trades
them in the tokenized-gap sleeve within `TOKENIZED_GAP_ALLOCATION`, `TOKENIZED_GAP_MAX_SYMBOL_ALLOCATION` and the
order ceiling. The sleeve keeps its own fill-NAV book with a latched kill (`value_tokenized_gap_book`, level in
`SLEEVE_KILLS`); each position's stop (`TOKENIZED_GAP_STOP`, from the sleeve's entry fill) is checked on the last trade
every reconcile pass (`check_tokenized_gap_stops`), and a stop through is sold at market (#2405). It does not cover the
overnight gap: between sessions only the per-name cap and the kill bound the loss. How often the overnight move called
the open gap's sign is measured in `lab/results/overnight_perp_lead.md` (the scanner shows that, or "unmeasured"); the
same study found trading at the open on it loses after costs. Its Hyperliquid testnet mirror (#2620) was retired
with the sleeve's pause (#3024). The survey below (2026-09-27) is unchanged history.

## Eligibility and demo listings (2026-11-14)

The owner confirmed eligibility ("tokenized stocks are also eigible.", `docs/decisions/LEDGER.md`), and the public
instruments endpoints (no key, read 2026-11-14T13:48Z) list the tokens. Bybit demo spot
(`api-demo.bybit.com/v5/market/instruments-info?category=spot`): AAPLX, AMZNX, COINX, CRCLX, GOOGLX, HOODX, METAX,
NVDAX and TSLAX against USDT, all `Trading`. OKX demo spot (`www.okx.com/api/v5/public/instruments?instType=SPOT`,
header `x-simulated-trading: 1`): AAPLX-USDT, AMZNX-USDT and TSLAX-USDT, all `live`. Both AGENTS.md preconditions are
met. That alone starts no trading: each order path still needs the gate or an owner decision, plus a risk review.

The survey below answers the owner's 2026-09-27 direction, built nothing, and marks **unverified** what no venue confirms.

## Why this matters for us

Alpaca (our equity venue) is closed nights, weekends and most holidays. Kalshi and our crypto venues already run
24/7. Tokenized stocks and stock perpetuals are the only category that puts a *price on the same underlying
names* while Alpaca is shut — which is either (a) a source of overnight/weekend signal for the next Alpaca
session, or (b) a separate tradeable instrument (the wrapper itself), or (c) neither, if the wrapper is just a
noisy, oracle-frozen copy of Friday's close. This survey is about telling those apart before we spend engineering
time on an adapter.

## Candidates surveyed

| Venue / product | Type | 24/7? | Demo/testnet | Fee (maker/taker) | Geo for us |
|---|---|---|---|---|---|
| [Kraken xStocks](https://www.kraken.com/xstocks) (spot) | tokenized stock, spot | 24/5 today, 24/7 "in development" | none found (no public sandbox) | 0% with USD/USDG, else 1% instant-buy spread; Pro: −0.02% / 0.10% | excludes US/CA/UK/AU; the owner's country not listed as restricted (unverified) |
| [Kraken xStocks Perps](https://blog.kraken.com/product/xstocks/tokenized-equity-perpetual-futures) (Kraken Futures) | tokenized-equity perpetual | 24/7 | not confirmed (docs/architecture/venues.md already flags this gap) | not disclosed (unverified) | "eligible non-U.S. users in 110+ countries"; the owner's country unconfirmed |
| [Bybit xStocks](https://www.bybit.com/en/help-center/article/FAQ-xStocks-on-Bybit) (spot) | tokenized stock, spot | 24/7 | Bybit Demo Account (auto-funded 50k USDT/USDC); xStocks-on-testnet not separately confirmed | 0.20% / 0.20% (Adventure Zone tier — 2× normal spot) | excludes US, UK, CA, AU, JP, all EEA (Netherlands included); the owner's country not listed as excluded (unverified) |
| [OKX Unified Tokenized Stocks](https://www.okx.com/en-us/learn/unified-tokenized-stocks) (spot) | tokenized stock, spot | 24/7 (fair-value priced when US market shut) | OKX demo (`x-simulated-trading: 1`) supports spot generally; tokenized-stock instrument coverage in demo not confirmed | 0.08% / 0.10% (base spot tier) | explicitly excludes US and Europe; sold to SE Asia/NE Asia/CIS/MENA/Türkiye — **the status of the owner's country conflicts across secondary sources, unverified** |
| [OKX Stock Perpetuals ("X-Perps")](https://www.okx.com/en-us/help/stock-perpetuals) | equity/index perpetual | 24/7, index banded ±10% of last close off-hours | demo environment supports SWAP generally; whether X-Perp instruments are listed in demo not confirmed | not disclosed (unverified); EEA leverage capped at 10× | same restriction note as above; we already hold a working OKX demo account, so *general* OKX access is not in question, only this product's regional gate |
| [Backed Finance](https://backed.fi/) / [xStocks issuer](https://docs.xstocks.fi/docs/how-xstocks-work) | issuer, not a venue | — | — | — | cross-cutting custody notes below |

Robinhood's tokenized stocks (EU-only) and Hyperliquid's HIP-3 stock perps are already logged in `docs/architecture/venues.md`
and are not repeated here. Dinari (dShares) was checked and set aside: it is a US broker-dealer-chain structure
aimed at *bringing* tokenized equities to US retail, which is backwards for a desk that is already on Alpaca for
US equities and needs *non-US, 24/7* coverage — no further primary-source read was done on it.

## Instruments, hours, and mechanics

**Tokenized-stock spot (Kraken, Bybit, OKX).** Each token (e.g. `AAPLx`, `TSLAx`) is meant to track one US-listed
share or ETF 1:1. In the underlying's own market hours (roughly 24/5, in-kind mint/redeem via the issuer's own
KYC'd "xPort" flow) arbitrage is supposed to keep the token near NAV — Backed's own docs say "issuance and
redemption... occur 24/5, aligned with the underlying equity market" ([xStocks docs](https://docs.xstocks.fi/docs/how-xstocks-work)).
Outside those hours the *secondary* market (the exchange order book) can still trade 24/7, but nothing is
arbitraging it back to a live NAV, because there is no live NAV to arbitrage to.

**Stock/index perpetuals (OKX X-Perps, Kraken xStocks Perps).** These are synthetic derivatives, not 1:1-backed
tokens: OKX's own help pages describe an index price built from a Pyth feed, funding payments that pull the
perp's price toward that index, and, critically, an explicit closed-market rule: "Outside equity market hours...
OKX X-Perps retain the last available Pyth price and constrain the Index Price to within +/-10% of that last
TradFi closing price" ([Stock and Commodity X-Perps FAQ](https://www.okx.com/en-eu/help/how-do-stock-and-commodity-x-perps-work);
[Stock perpetuals](https://www.okx.com/en-us/help/stock-perpetuals)). OKX launched TSLA/USDT perps on 2026-02-25
and SPY/USDT and QQQ/USDT on 2026-03-04, and lists 17 US names in total ([BitPinas](https://bitpinas.com/cryptocurrency/okx-global-stocks/);
[OKX Magnificent 7 X-Perps](https://www.okx.com/en-us/learn/magnificent-7-x-perps-okx)). Kraken's equivalent
("the world's first regulated, tokenized-equity perpetual futures") launched 2026-02-24 on SPY, QQQ, GLD, NVDA,
AAPL, GOOGL, TSLA, HOOD, MSTR and CRCL, up to 20× leverage ([Kraken Blog](https://blog.kraken.com/product/xstocks/tokenized-equity-perpetual-futures)).
This is the same idea as the Kalshi crypto-perp hedge already in `lab/trading/perps.py`, applied to equities instead of
coins, and it is at least honest about the band it's pinned to when the reference market is shut — unlike a plain
spot token, which just quotes itself.

## Custody / tracking risk

All three exchanges' spot xStocks trace back to the same issuer, **Backed Assets (JE) Limited**, a Jersey SPV
registered with the Jersey Financial Services Commission and "dedicated solely to issuing and redeeming
xStocks." Reserves are "collateralized 1:1... held asset-by-asset in dedicated segregated sub-accounts at Maerki
Baumann (Zurich), InCore Bank (Schlieren), and **Alpaca Securities (USA)**," audited externally and published
via Chainlink Proof of Reserve on the [xStocks product page](https://backed.fi/news-updates/xstocks-are-going-live-tokenized-stocks-for-the-defi-era)
(via [Backed Finance](https://backed.fi/)). It is worth noting for the record that one of the three custodians
is Alpaca Securities — the same broker we already use for the real underlying — which does not change the
counterparty risk (Backed/Jersey is still the issuer we'd be exposed to, not Alpaca) but is a coincidence worth
flagging.

The weekend/overnight price-discovery problem is real and documented, not hypothetical: independent write-ups
describe oracle feeds that "freeze the equity price at Friday's close" for spot tokens, and cite an Apple-linked
token trading ~12% above its underlying share and an Amazon-linked product briefly trading at several multiples
of its reference price in thin weekend conditions (["The Weekend Price Problem in Tokenized Stocks"](https://paragraph.com/@themechanismnote/the-weekend-price-problem-in-tokenized-stocks);
background survey via [Messari/Blockworks on Hyperliquid weekend markets](https://messari.io/report/weekend-trading-evidence-of-price-discovery-in-hyperliquid-s-weekend-markets)).
That is exactly the AGENTS.md "IBS failed this" pattern from close-execution risk, generalized: a signal that
looks fine on paper can be an artifact of a market that isn't actually discovering anything. Anything built on
these venues needs the same 15-minutes-early-signal-style scrutiny before it's trusted (`lab/research/studies/ibs_timing.py`
is the template).

## Fees

Costs here are worse than Alpaca's $0 stock/ETF commissions by construction (these are crypto-exchange spot/perp
fee schedules layered on top of a wrapper), so any hypothesis has to clear a materially higher bar than an
Alpaca-native strategy, consistent with AGENTS.md's "costs are stressed by default" rule:

- **Kraken:** 0% trading fee if funding with USD/USDG, otherwise a 1% instant-buy/sell spread; Kraken Pro order
  book is −0.02% maker / 0.10% taker at the base tier ([Kraken fee schedule](https://www.kraken.com/features/fee-schedule)).
- **Bybit:** xStocks sit in Bybit's "Adventure Zone" pricing, 0.20%/0.20% at VIP 0 — double Bybit's normal 0.10%/0.10%
  spot rate ([Bybit xStocks FAQ](https://www.bybit.com/en/help-center/article/FAQ-xStocks-on-Bybit); fee detail via
  secondary sources, **not independently confirmed on Bybit's own fee-rate page** — mark unverified).
- **OKX tokenized-stock spot:** base tier 0.08% maker / 0.10% taker, the same schedule as OKX's normal spot market
  (no separate CFD/wrapper fee) — **fee-rate page itself was not reachable during this survey; number is from a
  secondary source, unverified.**
- **OKX X-Perps / Kraken xStocks Perps funding:** neither venue's own fee page disclosed a maker/taker rate or a
  funding-interval number in what we could fetch; both are **unverified** and would need a login-gated fee page or
  a live quote before any cost model could be trusted (`lab/marketdata` already has a pattern for reading funding
  from public endpoints, just not for these instruments yet).

## API and data

None of these need new infrastructure to *read*: `lab/marketdata` already talks to OKX, Bybit and Kraken over
plain REST/ccxt for crypto symbols. Tokenized-stock spot pairs are ordinary spot markets on the same exchanges, so
they should appear once each exchange's instrument list is loaded the normal way — this is a reasonable inference
from how ccxt and each exchange's V5/Pro APIs are structured, not something separately confirmed against a live
market list in this survey (no API calls were made, per scope). OKX's stock perpetuals are a new `instType`
(equity-underlying SWAP) that would need its own instrument-metadata entry in the adapter layer described in
`docs/architecture/venues.md`'s "Adapter design" section (`instrument=tokenized|perp`), plus a distinct fee/funding model.
Market data itself is free on all three (public REST, no key), matching our "free tools first" preference.

## Demo/testnet availability — the main gap

This is the weakest point for all three, and directly relevant since we are paper/demo-only:

- **Kraken:** no public sandbox for spot trading was found in Kraken's own docs (unlike Kraken Futures' demo
  environment, which is unrelated to spot xStocks). Kraken Futures does run a demo, but whether the new xStocks
  Perps are listed there is **unverified** — this matches the gap `docs/architecture/venues.md` already flagged for "Kraken
  Futures demo... xStock perps (not confirmed on demo)".
- **Bybit:** the Demo Account (auto-funded, same market list as mainnet in principle) has existed since before
  xStocks launched; xStocks trading via Bybit's trading bots went live "since summer 2025" on production
  ([Bybit xStocks trading-bot announcement](https://chainwire.org/2026/03/24/xstocks-now-live-on-bybit-trading-bots-expanding-automated-trading-to-tokenized-equities/)),
  but no Bybit page we could reach confirms xStocks are tradable specifically inside the Demo Account rather than
  only on production. `docs/architecture/venues.md` already asserts "Bybit xStocks reachable through its demo" from an earlier
  survey; this pass could not independently re-confirm that claim from Bybit's own docs and flags it unverified
  pending a login check.
- **OKX:** the demo environment (`x-simulated-trading: 1`) is documented to cover spot, futures, perpetuals and
  options broadly, with simulated funding on perps ([OKX demo trading guide](https://www.okx.com/en-us/help/how-to-use-demo-trading)),
  which is encouraging, but no OKX page enumerates *which specific instruments* (tokenized-stock spot pairs,
  X-Perps) are actually listed in the demo instrument set. We already have a working OKX demo account and keys
  in production for the existing perps hedge, so checking this needs no new sign-up — just a login and an
  instrument-list read, which is the first step of any spike, not something to do under a "no code, no accounts"
  research pass.

## Regulatory/geo for us

Per the reasoning already in `docs/architecture/venues.md`'s production-region section, eligibility runs on the **account
holder's domicile**, not on where the production server sits — Amsterdam is infrastructure only. That means the
open question is the owner's own eligibility on each venue for *this specific product*, which is narrower than each
venue's general terms:

- We already have a working OKX demo account (general OKX access is proven), but OKX's tokenized-stock/X-Perps
  product is only sold in "Southeast Asia, Northeast Asia, the CIS region, MENA and Türkiye," explicitly excluding
  the US and Europe ([OKX unified tokenized stocks](https://www.okx.com/en-us/learn/unified-tokenized-stocks)).
  Whether that coverage includes the owner's account is **unverified** — secondary sources disagree (one lists
  the owner's country as generally restricted on OKX, which would be surprising given our existing working demo account, so
  that source is probably stale or about a different product; treat as noise until checked in the account UI).
- Bybit excludes the entire EEA (including the Netherlands) from xStocks, plus US/UK/CA/AU/JP
  ([restricted-countries summaries](https://www.coinperps.com/learn/bybit-restricted-countries); Bybit's own
  xStocks Terms page exists but returned no fetchable detail in this pass). The owner's country is not listed as excluded in
  any source we found, but this is from secondary aggregators, not Bybit's own terms page — **unverified**.
- Kraken excludes US/CA/UK/AU explicitly and says xStocks are open in "110+ countries" otherwise; the owner's country is not
  named either way in what we could read — **unverified**.

None of this blocks the *research* — reading public market data needs no account anywhere — but it does mean any
future demo-account spike opens with a five-minute eligibility check (log into the existing OKX account, or open
a new demo-only account on Kraken/Bybit if OKX turns out ineligible) before writing any adapter code.

## Would this add real information or edge versus Alpaca?

Three distinct claims are tangled together in "trade tokenized stocks," and they don't all clear the same bar:

1. **"The token IS the edge" (arbitrage the wrapper vs. its own fair value).** This needs taking positions in the
   token itself, on a demo account, and is a bet on *microstructure of the wrapper*, not on the underlying company.
   It's a legitimate, narrow hypothesis (mean-reversion of the xStock/X-Perp price to its Pyth/NAV anchor after a
   dislocation), but it only ever pays off in the wrapper's own account — it tells us nothing about Alpaca
   positions and needs its own capital and venue risk.
2. **"Weekend/overnight token drift predicts Monday's Alpaca open."** This is the more interesting claim for a
   desk that already runs an ETF trend sleeve on Alpaca: if OKX X-Perps or Kraken/Bybit xStocks prices for names
   we already hold (or scan) move meaningfully over a weekend or overnight, does that move have information about
   the next NYSE session's gap, beyond what Friday's official close already told us? This is directly testable
   with **market data only** — no new execution venue needed, just a new read-only feed into `lab/marketdata`
   feeding a `lab/experiments/<name>.toml` hypothesis, run through `develop`/`holdout` exactly like any other
   idea. If it survives stressed costs and the holdout, it changes *when* the trend sleeve reacts on Alpaca, not
   where it trades.
3. **"It's just Alpaca with worse fees and a flakier price."** This is the base-rate risk: during US market hours,
   these tokens are arbing against a NAV we already see for free and more reliably on Alpaca; paying 8-20 bp per
   side (and, on OKX/Bybit, sitting outside our home jurisdiction's easiest legal footing) to look at the same
   information again adds cost, not edge.

Claim 2 is the one worth spending engineering time on, and it doesn't require picking a "winning" venue for
execution at all — just the cheapest, most reliable *read* of an overnight/weekend price for names we care about.

## Recommendation (superseded)

_Superseded by the owner's 2026-11-07 decision ("What runs today" above)._

**A demo integration spike on OKX — not a new venue, an extension of the one we already run — is the only
candidate worth the engineering time right now, and only for market data first.**

Reasons: (a) OKX is already an integrated counterparty with working demo keys in production, so this is "add an
instrument class" work, not "onboard a new venue" work, which fits the adapter design in `docs/architecture/venues.md`
("Migration: wrap first... A new venue first trades as its own demo sleeve" — here it's not even a new venue);
(b) OKX is the only one of the three that documents its closed-market pricing mechanism precisely enough
(Pyth index, ±10% band off last TradFi close, funding-driven convergence) to reason about honestly, instead of a
spot token that just freezes or free-floats; (c) it covers both the spot tokenized-stock and the X-Perps product
under the same account, so a single spike answers both. Kraken has the cleanest regulatory story ("first regulated
tokenized-equity perpetual") but is a brand-new counterparty with an unconfirmed demo, which is strictly more
setup for a hypothesis that OKX can already test. Bybit's Adventure Zone fee (20 bp/20 bp) and full EEA exclusion
make it the weakest of the three for us specifically.

**Scope of the recommended spike, in order:** (1) confirm, by logging into the existing OKX demo account (no new
sign-up), whether tokenized-stock spot pairs and X-Perps instruments are visible to this account and listed in the
demo environment — this alone may kill the idea if the region gate excludes us; (2) if visible, add a read-only
`lab/marketdata` feed for a handful of names already in the ETF/equity trend universe, logging price through
weekends/overnight, no orders; (3) only after weeks of that data exists, write the
`lab/experiments/<name>.toml` hypothesis from claim 2 above and run it through `develop`/`holdout` like any other
idea.

**The one hypothesis it would let us test:** *overnight and weekend price moves in OKX's tokenized-stock or
X-Perp quote for a name in our ETF/equity trend universe contain information about that name's next-session
open/return at Alpaca, beyond what Friday's official close already contains* — the same "does the signal survive
being known early" question AGENTS.md already asks of close-executed strategies, just displaced from 15 minutes
to a weekend.

**Nothing here trades.** This is a written survey; it recommends a read-only data spike, not an order path. Any
execution — even on a demo account — needs its own PR behind the venue adapter, its own experiment file, and
the owner's explicit go-ahead, exactly as AGENTS.md requires for every other venue.

## Open items for a follow-up (not this PR)

- Confirm OKX tokenized-stock/X-Perps region eligibility for the owner's account (login check, no new sign-up).
- Get an OKX and Bybit fee-rate page reachable directly (both fee numbers above for perps/X-Perps are unverified;
  the ones we do have came from secondary sources or partial fetches, not a fully loaded fee-schedule page).
- Ask Kraken/Bybit support (or read a fuller terms page) whether the owner's country specifically is excluded from xStocks —
  none of their public pages settled it either way.
- If OKX's region gate excludes us, re-evaluate Kraken next: it has the more defensible regulatory framing, at
  the cost of being a brand-new counterparty.
