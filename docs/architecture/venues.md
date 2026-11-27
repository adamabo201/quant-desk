# Venues
> Purpose: which brokers and exchanges the desk reads and trades, through which adapter, and when a venue is ready.
> Type: reference · Owner: backend-engineer · Audience: every agent and the owner · Last reviewed: 2026-11-12

The adapters are `lab/venues/` (orders) and `lab/marketdata/` (read-only mainnet data); the market-data plane and its
quality are the backend-engineer's. Per-venue checks: [Hyperliquid carry](venues/hyperliquid-carry.md),
[prediction markets](venues/prediction-markets.md); tokenized stocks: [tokenized venues](tokenized-venues.md).

## Owner audit (2026-09-27, dated: not re-checked since)

This review supersedes the older eligibility/API survey (in git history) and qualifies
`tokenized-venues.md`. **Account-specific product entitlements and live eligibility in the owner's jurisdiction remain unverified.**
A working demo, public endpoint, absent country in a list or Amsterdam server is not approval for the account
holder. No new account, keys, permission, deposit or order was created. Do not follow historical signup/spike
instructions as authority. The sequence is existing read-only evidence → contract/replay validation → suitable
paper/demo evidence → separately authorized live decision.

| Venue | Account/data capabilities in official docs | Execution / reconciliation / test environment | Cost, limits and funding | Eligibility and desk decision |
|---|---|---|---|---|
| Alpaca | REST account/positions/orders/activities; historical bars and streams. Basic equity real-time feed is IEX; SIP historical requests must end ≥15 min ago without entitlement. | Stocks/ETFs: market, limit, stop families with asset/TIF restrictions; options and crypto differ. Paper is simulated. Existing desk paper clients/ledger are implemented; no new account permission check here. | Basic data 200 historical calls/min; paid data plan listed $99/month. Crypto stress uses repo's 25 bp/side estimate plus spread; actual tier/fees and regulatory fees need reconciliation. Shorting needs locate/borrow/account rights; do not infer from paper fills. | Official country page directs users to support; the owner's country is **unconfirmed for live**. Keep existing paper research. [Data](https://docs.alpaca.markets/us/v1.1/docs/about-market-data-api), [feed limitations](https://docs.alpaca.markets/us/docs/market-data-faq), [orders](https://docs.alpaca.markets/us/docs/orders-at-alpaca), [country eligibility](https://alpaca.markets/support/countries-alpaca-is-available). |
| Bybit | V5 demo supports listed account wallet/positions, orders and executions; public market data uses mainnet. Demo API is a subset, not full production parity. | Separate demo endpoint/keys; REST order lifecycle and private WS are documented, WS order submission is not supported in demo. Order types/conditional behavior must be checked per product. Desk adapter exists; prior read-only demo evidence is not a fresh balance. | Demo default limits cannot be upgraded; order history retention is limited: demo orders are kept 7 days, and an order cancelled, rejected or deactivated with no fill is served for 24 hours only ([order history](https://bybit-exchange.github.io/docs/v5/order/order-list), read 2026-11-25; the order census, `lab/accounting/venue_census.py`, judges by it). Use endpoint-specific limits and backoff. Current fee tier, funding and borrow are account/product-specific and not verified here; older 2/5.5 bp figures are assumptions. | The owner's country is not named in the retrieved general restriction list or xStocks exclusion list; **not affirmative eligibility**. Keep alternate demo connection idle; no xStocks demo coverage claim. [Demo API](https://bybit-exchange.github.io/docs/v5/demo), [restrictions](https://www.bybit.com/en/help-center/article/Service-Restricted-Countries), [xStocks](https://www.bybit.com/en/help-center/article/FAQ-xStocks-on-Bybit). |
| OKX | V5 public data plus authenticated balance, positions, orders/fills; existing ccxt demo adapter used by perps job. | Demo header `x-simulated-trading: 1`; order queries/reconciliation, market/limit and conditional order APIs vary by instrument. Mainnet documentation does not prove demo token/X-Perp coverage. | Place-order limit documented as 60/2 seconds per user+instrument, with further account constraints. Fees/funding/borrow and contract size must be resolved per symbol/tier; the $5,000 desk demo budget is a user control, not account equity. | Current terms delegate product availability to jurisdiction-specific restrictions; retrieved list does not name the owner's country but does not certify access. Existing demo operation only; defer expansion. [API](https://www.okx.com/docs-v5/en/), [terms](https://www.okx.com/help/terms-of-service), [risk/regions](https://www.okx.com/help/risk-compliance-disclosure). |
| Robinhood | Official Crypto API reads accounts, holdings, orders/products/quotes and places crypto orders. | API documented for US Robinhood Crypto customers. No official general stock-execution API or suitable paper sandbox was established by this audit. Treat both as unsupported for this desk until documented. | Crypto fee-tier v2 differs from v1; no applicable account tier, limits or financing entitlement verified. | US Crypto API does not establish access from the owner's jurisdiction. EU stock tokens are a separate derivative product, not the API's stocks. No integration. [Crypto API](https://robinhood.com/us/en/support/articles/crypto-api/), [EU token launch geography](https://robinhood.com/us/en/newsroom/robinhood-launches-stock-tokens-reveals-layer-2-blockchain-and-expands-crypto-suite-in-eu-and-us-with-perpetual-futures-and-staking/). |
| Kalshi (existing scope) | Public production market data; authenticated demo balance/positions/orders/fills in current source. | Demo execution is separate from production-depth simulation. Production credentials remain market-data only. | Retain repo taker-fee ceiling formula and per-event/exposure limits; fee/product schedule must be revalidated before any new scope. | No new eligibility attestation or model work in this audit; existing shadow scorecards and AI demo forecasts only, per AGENTS. Older survey's live-eligibility claim is not refreshed here. |

**Token identity:** tokenized stocks (xStocks, Robinhood stock tokens, equity perpetuals) are different legal
instruments from a directly owned Alpaca share, and off-hours token prices are not executable arbitrage; the issuer,
custody and eligibility detail is in [`tokenized-venues.md`](tokenized-venues.md).

**Provider and accounting inventory (source inspection, not a license audit):**

| Current source | What the source supplies / normalization | Remaining evidence |
|---|---|---|
| Yahoo chart / Alpaca fallback (`lab/data/loaders.py`) | Split/dividend-adjusted equity OHLC; Alpaca daily bars use `adjustment=all` on the consolidated SIP feed, the request ending `SIP_DELAY` (15 min) back as the free plan requires, IEX only when Alpaca refuses SIP (#2465); `lab.data.loaders.DATA_VERSION` and cached normalized series. Since #371's first slice every `bars` load and `panel` call appends a receipt (`lab/data/receipts.py`): the route actually used (fallback explicit), per-page raw sha256 with bounded raw bodies, Yahoo adjclose inputs and reported dividends/splits, revisions against the replaced cache, cache age, and the cells `_clean` imputed | Session completeness before 2025 (`lab.calendars.nyse` starts 2025), point-in-time universe, account entitlement and usage/redistribution rights (receipts record them as unknown). Caches written before receipts stay provenance `unknown`. Retention: the log and raw-store bounds are `LOG_SEGMENTS_KEPT` and `RAW_MAX_BYTES` in `lab/data/receipts.py`, whose module doc holds the days they keep at production's hourly refetch (#390). A cache whose receipt has rotated out reports `receipt_rotated`. Receipts are not backed up. |
| Binance / Alpaca crypto | Binance USDT daily signal/backtest prices vs Alpaca USD execution; source fallback and quote-currency basis matter. Receipts (#371) record the feed used per load and flag USDT vs USD as an explicit mismatch with no conversion applied | Freeze actual feed/currency/event-time per run (receipts give it per load; trial rows do not reference them yet, #250). Funding (`data.funding`, #359): where Binance refuses the host (451/403, e.g. GitHub's US runners) and no Binance cache exists, OKX's keyless USDT-swap history is used instead, in its own cache file (a 5xx or network error is retried, then raised, never a switch of venue, #473); each perps trial row and results file names it (`funding_source`, `funding_from`). OKX's funding is a different venue's (2022-2026 BTC daily correlation 0.83, 5.6%/yr against Binance's 6.6%; archive gap Oct 2021 to 2022-01-15), so an OKX-priced trial is not comparable to a Binance-priced one. No automatic currency equivalence. |
| Mainnet public cross-venue REST | Quote/book/funding/bars; shared pacing, bounded cache and fail states in `lab/marketdata` | Per-request event/received/decision times, endpoint permissions/terms and comparable price units. Endpoint reachability grants no redistribution right. |
| Deribit implied vol (`lab/data/deribit.py`, #2468; tier 1, keyless, $0, CLI only) | Daily DVOL candles for BTC and ETH from 2021-03-24 (a candle is final only after its UTC day closes) and option mark price and mark IV snapshots; parquet cache, receipts, stale flag; only two public read methods can be called | No published public rate limit (paced at 5 requests a second); about 4% of DVOL days open away from the prior close, so use close to close; option snapshots build history only as they are taken. |
| Treasury / news / forecasts | Official yields as context; timestamped sourced analyst/forecast artifacts under playbooks | Publication vs receipt time, revisions and license; AI text is opinion/prospective output, not a price or execution instruction. |
| Broker records / ledger / fill NAV | Order/fill IDs, holdings, fees/fee-basis, capital flows and unavailable valuations | Current cash/position/fill/fee reconciliation not read in this audit; seeded epochs, estimated fees, shared-symbol attribution and stale marks remain explicit. External portfolio is unavailable until separately authorized and freshly read. |
| SEC XBRL company facts (`lab/data/companyfacts.py`, #2466; tier 1, keyless, $0, CLI only) | Point-in-time US fundamentals: every tagged value with the date it was `filed`; `as_of(company, concept, date)` sees only facts filed by then, so a restatement is invisible before its filing; per-company refresh or the nightly bulk zip; parquet cache, receipts, stale flag | Facts from 2009 (large filers) or 2011; values are as filed, not split-adjusted; a concept that changed tag (e.g. revenue after ASC 606) needs a caller-side map; tickers map to current CIKs only, so delisted names need their CIK; one shared SEC User-Agent (#2496). |
| FINRA, SEC and CFTC positioning (`lab/data/positioning.py`, #2467; tier 1, keyless, $0, CLI only) | FINRA daily short-sale volume (from 2018-08) and short interest (API from 2020-04-15), SEC fails-to-deliver (from 2004), CFTC Commitments of Traders; every row keyed by its publication time under each source's release rule (the module doc), never by its as-of date | Short-sale volume is off-exchange only, not the tape; SEC fails files can post weeks late, so their real posting time is used from 2021 and a conservative lag before; pre-2004 COT release dates are estimated. |

**Domain model:** retain `lab/venues/__init__.py` Instrument/Order/Fill and raw venue statuses; do not replace
the adapter framework. Proposed capability flags should declare supported kind, TIF/order/stop behavior,
fractional sizing, paper fidelity, history windows and account/product permission, with `unknown` distinct from
`false`. Resolve the canonical key as `(venue, environment, instrument kind, venue symbol)` plus underlying,
contract/expiry/multiplier/settlement currency. Unsupported behavior returns `Unsupported`, never an emulated
order silently. Current protocol mostly normalizes market/limit; richer flags are **proposed, not implemented**.

**Hedge economics:** source supports offsetting coin delta of Kalshi demo bets and mirroring crypto sleeve
weights. The crypto scanner (`crypto_fair`) stopped scanning on 2026-11-22 with `asset_fair`, `weather_fair` and
`news_drift` (their stored signals settle and their scorecards still read), so that hedge is a residual wind-down use case;
the sleeve mirror is the continuing role, without a claim about freshly observed positions. A mirror adds
venue exposure to the same signal. Assess hedge benefit against simply reducing the
underlying bet or holding cash. Basis/correlation can change; USDT/USD conversion, perp funding, spreads,
contract multipliers, rebalance band and exchange failure can dominate the reduction in delta. Preserve the
existing budget/band/kill rules. No new relative-value or hedge allocation is authorized by this matrix.

## Adapter design
A `Venue` protocol (`lab/venues/__init__.py`), with one class per venue (`alpaca.py`, `kalshi.py`) plus one ccxt class
for the crypto exchanges (`ccxt_venue.py`); `lab.venues.get` and `CREDENTIALS` list the venues and their test
environments. In use today: the crypto session's Alpaca-shaped broker over a demo spot account
(`broker_shape.py`, when `CRYPTO_VENUE` is not `alpaca`), the OKX and Bybit demo perps (`lab/trading/perps.py`) and the
read-only account and market-data reads; the Alpaca stock path and the Kalshi trader still call their own clients.

- **Protocol:** `env` is one of paper, demo, testnet or live, and the order methods refuse `live`. It
  provides equity, positions, idempotent `place` with a required client id, cancel, lookup by client id,
  fills, bars/quote/book, instrument metadata, the fee model with its as-of date, and funding history.
- **Experiments** declare `venue` and `instrument` (spot|perp|option|binary|tokenized|future).
  `cost_bps = "venue"` resolves at trial time to the fee schedule plus the measured half-spread, stressed
  2×. The resolved numbers are written into `trials.jsonl`.
- **ccxt** loads only the markets it needs and caches them on disk. Loading every market cost about 130 MB
  before.
- **Migration:** wrap first, then add golden tests, then move `live.py` one method at a time. A new venue
  first trades as its own demo sleeve.

## Market-data plane (`lab/marketdata`)
Signals, fair values, UI prices and cost estimates read **mainnet public data**. Demo accounts only execute
("production data, demo execution"). `lab/marketdata` is read-only and keyless, and never signs
anything.

- **Venues:** `lab.marketdata.VENUES` (Kraken perps are the `PF_` contracts on Kraken Futures; Alpaca crypto needs
  no key; Kalshi is its production public API).
- **Calls:** `quote` (bid, ask, last, top-of-book sizes in coins, venue time), `book`, `funding` (current rate,
  interval, next settlement), `funding_history` and `bars`.
- **Symbols** are ccxt-style: `BTC/USDT`, `BTC/USDT:USDT`, `BTC/USD:USD` (Kraken Futures) and `BTC/USDC:USDC`
  (Hyperliquid).
- **Transport:** plain REST (stdlib) by default, like the scanners' BRTI tickers. ccxt is opt-in
  (`LAB_MARKETDATA_TRANSPORT=ccxt`), keyless and lazily imported. It loads one market type and caches that
  metadata on disk. Measured on 2026-09-25: importing ccxt costs about 68 MB of RSS, and four perp clients with
  their markets about 89 MB. The REST snapshot adds nothing lasting on top of the running service, with a peak of
  about +17 MB during a run. The market-data plane therefore never imports ccxt by default; ccxt is in
  `requirements.txt` only because `lab/trading/perps.py` (OKX demo perps) pins it.
- **Bounds** (`lab/marketdata/__init__.py`): `TIMEOUT` per request and `HOST_GAP` between two requests to one host.
  A host that refuses by region (403/451) is skipped for `BLOCK_BACKOFF`, and one that answers 429 or 5xx for
  `ERROR_BACKOFF`. Results sit in a bounded in-process cache (`MAX_ENTRIES`). OKX contract values, Binance funding
  intervals and ccxt markets are cached under `data/cache/marketdata/` for `META_TTL`.
- **Cross-venue snapshot** (`lab.marketdata.cross`): for the coins in `COINS` (the API accepts `ALLOWED`), every
  venue's mid, spread, top-of-book size, funding scaled to 8 h, and basis against a spot index.
  - The index is the median USD mid of the fresh spot legs. USDT legs are converted at the Coinbase USDT/USD mid,
    with Kraken as the fallback.
  - The scheduler job `marketdata` builds the snapshot (cadence `CADENCE`, time limit `MARKETDATA_WAIT`, both in
    `terminal/scheduler.py`). A slow or failing leg shows its last values marked `stale`, with the error.
  - It is served at `/api/markets/cross?symbol=BTC` and as `cross_venue` in `/api/desk` (fields: `terminal/openapi.py`).
- **Option chains** are not in this keyless plane: `lab.data.options_chain` reads Alpaca market-data keys. SPY, QQQ and
  IWM chains from Alpaca's free `indicative` feed, recorded once per NYSE session five minutes before the close into
  the desk database (`option_quotes`); the module doc says which expiries and strikes, and the scheduler job `vol`
  runs it (`VOL_RECORDER=0` off; off on staging).
- **Liquidation feeds** (`lab/marketdata/liquidations.py`, #3365; tier 1, the exchanges' own feeds, no key): Bybit v5
  `allLiquidation.<COIN>USDT` (linear, the 11 coins of `perp-liquidation-reversion`) and OKX `liquidation-orders`
  (`SWAP`, the same coins' `-USDT-SWAP`, a cross-check only), over the stdlib websocket client `lab/marketdata/ws.py`.
  Recorded raw, append-only, into `<DESK_DATA_DIR>/liquidations/<venue>/<YYYY-MM-DD>.ndjson` with a heartbeat beside it
  (`beats/`); an hour counts as recorded only when one heartbeat interval spans it. Bybit `S = Buy` is a long
  liquidated (a forced sell). Production records in its own container, `desk-liq` (`terraform/prod_vm.cloud-init.yaml`
  `run-liq.sh`, #3374), so a release never breaks a session: the desk image current at its start, no secret or token passed in, no
  port, one variable, only `volume/liquidations` mounted, read-only with no capabilities; it restarts after an exit,
  a reboot, a restore or a new `desk-liq-nonce` (`docs/operations/gcp.md`). It holds the recorder's lock and the desk runs `LIQ_RECORD=status` (#3407), so the scheduler job
  `liq_record` there starts no thread and only reads the heartbeat; it serves the state, messages today and 24-hour coverage; a venue with no
  healthy heartbeat for 2 minutes fails the job (`RecorderDown`, with the reason). Elsewhere `LIQ_RECORD=1` (the
  default) runs the two recorder threads in the trader process; a lock file keeps one writer. `LIQ_RECORD=0` off, off
  on staging. Data for one study only: no desk page, model or order reads it, and nothing but counts and coverage is
  computed before the study's look.
- **Kalshi order books** (`lab/marketdata/kalshi_books.py`, #3498; tier 1, the exchange's own public REST API, no
  key): the data of `kalshi-maker-queue-forward` (#3500), the queue position every maker study so far replaced with a
  1c haircut. One sweep a minute reads the best 10 levels per side of every market in the universe through
  `/markets/orderbooks` (100 tickers a request, the same rate cost as one single-book read). Candidates, re-listed
  hourly in their own thread: open markets of series whose `/series` category is Economics or Financials closing within
  7 days (KXMVE excluded, as `kalshi_maker_forward`), every open Mentions market with no close filter (their close and
  expected expiry are backstops), and every open `KXFEDDECISION` market. The universe, frozen for the study's window
  (the module's constants block names the toml): every candidate with listed `volume_24h` >= 100 contracts and every
  Fed market, cut only above a 1,500 cap (by volume, soonest close, ticker). Each re-list line lists every candidate
  with its volume and `kept`, `low` or `cap`; a `first_seen` line per new ticker keeps its listing metadata and series
  fees; the `/series` map is written each time it is read. A book is written only when it changed, with its request
  and receive times; every sweep is a heartbeat line with each batch's times and range (every failed ticker in
  `fails/`), so an absent row means unchanged, never unpolled. A restart sweeps at once from the last saved universe. Files:
  `<DESK_DATA_DIR>/kalshi_books/{books,beats,universe,first_seen,fails}/<YYYY-MM-DD>.ndjson`, past days gzipped, and a
  small `status.json` the recorder rewrites each minute, the only file the desk reads. Read with `read_books`,
  `read_sweeps`, `read_fails`, `read_universe`, `read_first_seen` and `coverage` (module doc). Production records in its
  own container `desk-kbooks` (`terraform/prod_vm.cloud-init.yaml` `run-kbooks.sh`), shaped as `desk-liq`; the desk
  runs `KALSHI_BOOKS=status`, so the scheduler job `kbook_record` only reads the heartbeat. It fails (`RecorderDown`)
  after 3 minutes without a full sweep, when the universe is over 3 hours old (re-lists failing, #3511), or past a disk
  bound (`KALSHI_BOOKS_FREE_FLOOR_MB`, 1024: below it no book is written; `KALSHI_BOOKS_WARN_MB`, 6144: the folder's
  size); it is off elsewhere. Data for one study only: no desk page, model or order reads it.
- **Earnings calendar** (`lab/calendars/earnings.py`, #3074): Nasdaq's public earnings calendar (tier 2, no key), one
  request per New York date cached 6 h; a date Nasdaq fails is read from Yahoo Finance's earnings calendar (tier 2, no
  key, the `calendar-events` screener on `query1.finance.yahoo.com`, the host production already reads charts from),
  whole day in one request, a day cut short or missing is a failed date. Yahoo rows carry no market cap, so a Yahoo date
  keeps the big names only. Every row names its `source`; `/api/earnings` and `window` name the Yahoo dates and Nasdaq's
  error in `fallback`. `EARNINGS_YAHOO=0` turns Yahoo off. Production's VM gets 403 from `api.nasdaq.com` (2026-11-19).
- **IPO calendar** (`lab/calendars/ipos.py`, #3054): Nasdaq's public IPO calendar (`api.nasdaq.com/api/ipo/calendar`,
  EDGAR Online data, tier 2, no key), the current New York month and from the 20th the next, cached 6 h (a failed read
  retried after 3 h, the last good one served `stale` for 24 h). Deals of $1bn or more join `intel.calendar` as
  `kind: 'ipo'` rows and give `intel.new_listings` its offer price; `intel.ipo_calendar` serves the status.
  `IPO_CALENDAR=0` off; read only in the served process. Production's VM gets HTTP 403 from `api.nasdaq.com` (2026-11-19,
  #3074), so there the IPO rows are missing and `ipo_calendar.status` is `unavailable`.
- **First-day listings without Nasdaq** (`lab/desk/intel.py` `recent_listings`): every read of Alpaca's `/v2/assets`
  (hourly from 04:00 ET to the close, daily otherwise) keeps the symbols the stored list lacked, for 10 days. Each one
  that is now active, tradable and listed has its snapshot read (one request a cycle). With no previous daily bar, it is a
  `new_listings` row with `found_by: ['new to the asset list']`, measured against today's open.
- **CLI:** `python -m lab.marketdata cross BTC ETH`, `quote okx BTC/USDT:USDT`, and `readiness [venue] [--live]`.

## Markets boards (`lab/desk/markets`, 2026-10-30)
Display and context only (no sleeve, gate or order reads them). Built in background threads by the scheduler job
`markets` (each pass starts every board whose `lab.desk.markets.TTL` has passed; `MARKETS_BOARD=0` turns it off); a request reads the
last build with `board: {status ok|stale|error|pending, built_at, tried_at, error, age_s, ttl_s}`; a failed build
keeps the last value as `stale`, never an empty list. Served inside `/api/market_read` (`rates`, `sentiment`) and at
`/api/markets/board`, `/api/markets/movers` (fields: `terminal/openapi.py`, [`ui-contract.md`](../product/ui-contract.md)).

| Board | Source (tier) | Fields | Provider limits |
|---|---|---|---|
| Curve | FRED H.15 `DGS1MO..DGS30`, `DFII5/10/30`, `T5YIE`, `T10YIE`, `T5YIFR` (1) | curve now/1w/1m/1y, 2s10s/3m10y/5s30s 5y daily, inversions, regime, real yields, breakevens | keyless; H.15 lags one business day (`lag_days`) |
| Sentiment drivers | CBOE VIX, VIX3M, EQUITYPC (1); sector ETF bars (1); FRED `BAMLH0A0HYM2`, `DTWEXBGS` (1); Binance/OKX funding (2); OKX rubik OI (2); CoinGecko `/global` BTC dominance (2, history recorded by the desk) | value, 1y percentile, greed, 1d/1w change, bands, 90d spark | OKX and CoinGecko public rate limits |
| Mood: crypto positioning (`lab/desk/sentiment.py`, not a board) | CoinGlass aggregated BTC open interest and liquidations (2, paid, default) or Coinalyze per-market series summed over Binance, OKX, Bybit, Bitget, Gate and Hyperliquid perpetuals (2, free; `CRYPTO_POSITIONING_SOURCE=coinalyze`, `lab/data/paid_feeds.py`) | daily OI close (USD), long and short liquidations (USD), 7-day change and longs' share ranked in the past year; a venue missing a day drops the day (`gap_days`) | CoinGlass plan limit; Coinalyze 40 calls/min per key, 1 call per symbol, cached 3 h; each idle without its key |
| Crypto table | CoinGecko `/coins/markets` top 100 + `/global` (2) | rank, price, 1h/24h/7d %, mcap, volume, 7d spark, held | CoinGecko keyless limit (`lab/desk/markets/crypto.py`); 429 keeps the last table as stale |
| Movers | the desk's daily bars, `lab.data.loaders.bars` (1); FX and commodities via ETFs | last, change, 7d change, z vs 20d vol | no new provider |

Not served yet (named `not_served` in the payload): ETF flows (no free source), BTC quarterly basis, stablecoin supply
(DefiLlama), the Kalshi universe of the board, and intraday (1h) stock changes on the board (daily bars only).

## Production-readiness checklist (per venue)
Going live is one switch per venue: the same code path moves from `demo` to `live`, with keys managed properly.
It happens only after the user decides, per AGENTS.md. `python -m lab.marketdata readiness <venue>`
(`lab.marketdata.fills.readiness`, the venues in `READINESS_VENUES`) checks everything below except the user's
decision; the thresholds are that module's constants:

1. **Mainnet data:** the venue's mainnet market (or its stand-in) is readable (`--live` reads one quote now).
2. **Fill record:** at least `READY_FILLS` of the last demo fills are recorded by `record_fill(venue, env, symbol,
   side, price, qty, ts)` with the mainnet mid at fill time. Fills up to `FRESH_S` old use the live quote; older
   ones use the 1-minute bar. The record lives in `fill_quality.sqlite` in `LAB_LIVE_DIR`. A fill whose mid's time
   sits more than its cap from the fill (`MID_MAX_AGE_S`, `MID_MAX_AGE_S_VENUE`) is stale: it does not count here
   or in parity, and is reported as `stale_mid`. A Kalshi quote's time is when it was
   read (Kalshi's `updated_time` is metadata, never a quote time).
3. **Data parity:** the median slippage against the mainnet mid is within `PARITY_MAX_BP` (Kalshi: `PARITY_MAX_PRICE`
   per contract).
   Slippage is positive when the demo fill was worse than mainnet. The p90 and mean are reported next to it.
4. **Fees known:** the venue adapter's fee schedule was read within `FEES_MAX_AGE_DAYS`. The check names the day it
   goes stale; the refresh is to re-read the venue's published fee page (named next to `FEES_AS_OF` in
   `lab/venues/ccxt_venue.py`, `alpaca.py` and `kalshi.py`; Kalshi perps have their own `PERPS_FEES_AS_OF`) and move
   that date. `tests/test_marketdata.py` fails ahead of the day any of these schedules goes stale.
5. **Kill switch:** an environment variable stops the venue's order flow (`KILL_SWITCH`).
6. **Limits:** risk limits are enforced in the venue's order code and readable from it.
7. **Keys:** the demo keys are set. Live-money keys are never handled here; they are managed properly before any
   live account is connected.

**How fills reach the record (2026-09-26, #12).** No order path calls `record_fill` itself. Each confirmed fill is
handed to `lab.marketdata.fills.observe_fill`, which puts it on a bounded in-process queue and returns at once; one
background thread reads the mainnet mid and writes the row. A failing or slow read can therefore never block, delay,
retry or change an order. `LAB_FILL_RECORD=0` stops the recording; orders are unaffected either way.
- Alpaca (paper) and Kalshi (demo): the ledger sync (`lab/accounting/ledger.py`, the scheduler's `ledger` job) confirms every fill of every
  order on those accounts (sessions, stops, reconcile, probes, Kalshi entries and exits), so each new ledger fill is
  observed there. The fill is usually past `FRESH_S` by then, so its mid is the mainnet 1-minute bar.
- OKX and Bybit (demo perps): `lab.trading.perps.record_fills`, after the cycle's orders were sent. The fill is usually within
  `FRESH_S`, so its mid is the live mainnet quote. If the mainnet quote cannot be read (Bybit mainnet refused the old
  US region with HTTP 403 until 2026-09-26), the fill is recorded with `mid_source='unavailable'` and the error, never
  an invented mid.
- Each row also stores `alpha` (what placed the order), `order_ts` and `latency_ms`, and `fee_model` next to the
  reported `fee` (Alpaca reports no fee, so only its crypto fee model is stored).

**Stage (v2 trader room, `venues[].readiness` in `/api/desk`, `lab.marketdata.execution`).** The seven items above
are grouped into five checks (`fills.V2_CHECKS`): `data_parity` (items 1, 3 and 4: mainnet data, parity and a current
fee schedule), `fill_record` (2 and 7: the record and the demo keys), `kill_switch` (5), `limits` (6), and
`prod_keys`, which is always false: it is the user's decision. Each item is in exactly one group, so there is one
definition of ready: the stage is `ready` exactly when `python -m lab.marketdata readiness` says READY. The stage is:
- `ready`: every check except `prod_keys` passes (all seven items);
- `measured`: the fill record (item 2) is met but another item is not;
- `demo`: the venue executes on its demo/paper account (demo keys set and its kill switch on, or fills recorded);
- `data`: mainnet data only.
- `live` is never set by code.

Fees (item 4) and demo keys (7) are also reported on their own next to the checks.

Per venue (`READINESS_VENUES`); the live state of each item is `python -m lab.marketdata readiness <venue> --live`
and `venues[].readiness` in `/api/desk`. Fees: each adapter's `FeeModel` (ccxt venues: `EXCHANGES[...]['fees']` in
`lab/venues/ccxt_venue.py`, read on `FEES_AS_OF`; Kalshi: `kind='kalshi'`). Kill switches: `fills.KILL_SWITCH`.

| Venue (env) | Mainnet reference | Fill record / parity | Kill switch | Limits |
|---|---|---|---|---|
| OKX (demo) | OKX mainnet, same symbol | recorded from `lab.trading.perps` | `OKX_PERPS_TRADE` (with `LAB_LIVE_EXECUTE=1` and `PERPS_VENUE=okx`) | the perps job's band, minimum, settlement stop, budget and leverage (`lab/trading/perps.py`; `PERPS_BUDGET_USD` on the Settings page) |
| Bybit (demo) | Bybit mainnet, same symbol | recorded from `lab.trading.perps` when `PERPS_VENUE=bybit`; spot: the ledger account `bybit:demo` (`ledger.sync_bybit_spot`: the crypto session's fills when `CRYPTO_VENUE=bybit`, tag `strategy`, and the daily `bybit_spot` probe's, tag `probe`; see the notes under the table) | `BYBIT_PERPS_TRADE` (with `LAB_LIVE_EXECUTE=1` and `PERPS_VENUE=bybit`); `BYBIT_SPOT_TRADE` (the crypto session's spot orders, with `CRYPTO_VENUE=bybit`, and the daily `bybit_spot` probe's) | the perps job's (as OKX) |
| Binance (spot testnet) | Binance mainnet spot | none: no order path, so the desk serves the account reference-only (`lab.desk.book.REFERENCE_ONLY`, below) | **none** | **none** |
| Alpaca (paper) | Alpaca data (the same feed paper fills use) | recorded from the ledger sync | `LAB_LIVE_EXECUTE` (orders only when 1) | `live.ALLOCATION_CAPS`, `live.SLEEVE_KILLS` |
| Kalshi (demo) | Kalshi production, same ticker | recorded from the ledger sync | `KALSHI_DEMO_TRADING` (0 stops) | `KELLY`, `MAX_ORDER`, `MAX_EVENT`, `MAX_OPEN` in `lab/predmarkets/kalshi_trader.py` |
| Polymarket (data + shadow book) | Polymarket gamma and CLOB, the market the parity scanner priced | not recorded: no order path (ADR 0026); each parity signal's Polymarket leg is recorded and settled in `poly_shadow_orders` (`lab/predmarkets/poly_shadow.py`, #2619; read by the parity scorecard study, no route since #3630) | **none** (no order is sent) | **none** |
| Kalshi perps (demo) | Coinbase spot (no production perps; slippage includes the basis) | not recorded: retired, flattened only (no verified fills endpoint) | `KALSHI_PERPS_UNWIND` (0 stops the flatten; `KALSHI_HEDGE=0` does not; also needs `LAB_LIVE_EXECUTE`) | `lab/predmarkets/kalshi_perps.py` |

Bybit spot in the ledger (risk review of #1411, 2026-10-24):
- The ledger job reads the account on each of its runs whenever the demo keys are set, whatever `CRYPTO_VENUE` says (the
  probe's fills): one ccxt client and one `fetch_my_trades` per traded symbol, bounded; watch the venue's rate-limit
  log if symbols grow. It has no checkpoint: the venue serves its recent execution window, so a fill older than that
  window after a long outage is never written (acceptable on demo; the fill book, not the ledger, drives the sleeves).
- A buy fee taken in the coin is netted from the booked quantity (the net coins we hold); a fee in a third currency
  is booked at face value, in the ledger and in the venue broker alike.
- `/api/system` reads the account when `CRYPTO_VENUE` is not `alpaca`, and each read writes today's
  equity to `venue_own_equity.json`: the daily-loss breaker's prior close is the previous day's last status read, not the
  session's own (the same prior-close semantics as Alpaca's `last_equity`).
- The fill-record alert counts Alpaca and Kalshi fills only (`ops/jobs/alerts.py` `RECORDED_SOURCES`); Bybit fills are
  not observed by the fill record.
- The fill book (`lab.accounting.fill_nav`, from the venue broker's order rows) holds a buy's gross quantity, while the ledger
  and the venue balance are net of a coin fee: the coin fee of each buy shows as a difference between the two,
  under the restore check's `RESTORE_CRYPTO_TOLERANCE_USD` (`lab/trading/live.py`) for ordinary buy sizes.

Next: Binance needs an order path, a kill switch and limits before it trades from a job. Its and Bybit's mainnet
references are reachable from production since the region move below.

**Bybit demo credits coins nobody bought (2026-11-03).** The crypto planner sold them as positions no sleeve owned (a $68k
BTC sale, held back only by `MAX_ORDER_NOTIONAL_USD`). Positions, buys and sizing are unchanged; only the sale is: on
`SEEDED_CRYPTO_VENUES` a held coin with no sleeve target that the journal never held (fill books, exits, sleeves, past
orders) is not sold; it is logged once per session and reported as `seed_sales_skipped`. An unreadable journal waits too.
No owner step. A coin the journal ever held sells as always; a withheld or failed order does not count as held.
**Re-decide this rule before any live venue:** on a live account an unsold coin with no owner is a real holding.

**The Bybit demo spot account is read against a baseline (2026-11-18, #3009).** The credited coins (0.871 BTC, USDC and
others, about $106k) counted in the account's equity, so crypto-trend and crypto-trend-basket sized on about $168k
instead of the USDT equity of about $61k (2.74x the 0.10 allocation ADR 0010 intends), and the daily-loss breaker
judged on the same base. Bybit demo spot is now `seeded` (`lab/venues/ccxt_venue.py`), as the Binance testnet: positions
are the balances beyond the registered baseline, and equity is the USDT balance plus those positions. Without a
baseline the reads raise, so nothing sizes on the credited coins. No operator step (#3022): the executed crypto session
registers the missing baseline itself (`lab.trading.live._venue_baseline`), only when the desk is provably flat on Bybit:
no crypto sleeve target, no fill-book coin worth $10 or more, no pending crypto order, an open-order list that reads
empty, and today's `bybit_spot` probe recorded once its 08:00 New York guard has begun (`LAB_PROBES=0`: no probe can
be in flight). It then reads the account once, so the breaker's book holds today's equity (no prior close today,
armed tomorrow), and writes one `trader` activity row with the asset count and the equity. Anything unread or not
flat leaves it unregistered: the session raises `BaselineError` naming why and sends nothing, the equity sessions go
on (#3034) and the missed crypto session alerts. An existing baseline is never replaced automatically; for later drift
run `python -m lab.venues check bybit --kind spot --reset-baseline` in the desk container (`--register-baseline`
creates a missing one by hand). The breaker's prior close is kept in `venue_own_equity.json`; the old
`venue_equity.json` held the seeded sum and is not read.

**Binance is reference-only until then (2026-10-08, expert critique round 1, BB-01).** Nothing we run can order on the
spot testnet, so its balance changes since the registered baseline are the venue's seed drifting, not trades of ours.
The desk served them as 270 positions (199 "short"), a −$16.5k day and baseline P&L in the header, and 9 of the top 12
net-exposure lines. `accounts.binance_testnet` is now `{env, at, status: 'reference_only', positions: [], equity,
day_pl, open_pl and baseline_pl null, error: null, keys: true, seed_drift: {usd, coins, note}}`: `usd` is the balance
change since the baseline at today's prices (`CcxtVenue.equity_vs_baseline`), `coins` how many coins moved by at
least $10, `note` "testnet balance change since the registered baseline; no order path; not P&L". It adds no leg to
`book.exposure`, and a failed read keeps the failure shape (`error`, `failed_at`, `last_ok_at`) without putting Binance
in `book.missing` (no net depends on it). The `venue_accounts` job still reads it and records the change
in the equity history (`/api/equity?venue=binance`, series `baseline_pl`, which since the critic's review on #680 also
carries `status: 'reference_only'` and the same `note`, so the curve is never charted as P&L); the baseline is
registered as before. Since critique round 2
(R2-BB-15), `venues[]` serves it with `role: 'reference'` (`lab.marketdata.execution.venues` reads `REFERENCE_ONLY`);
`alphas[]` builds its own venue roles and does not read it. A venue leaves `REFERENCE_ONLY` only with the order path,
kill switch and limits above.

## Production region (2026-09-26, #74; kept by ADR 0031)

**Decision: production runs in europe-west4 (Netherlands), not a US region.** Binance (HTTP 451) and Bybit (HTTP 403
from CloudFront) block US regions; europe-west4 reaches every venue we trade or read and keeps Alpaca and Kalshi close.
The 2026-09-26 measurement (one probe per region calling public endpoints only) and the move are in this file's
history (#74). The GCP production VM (ADR 0031) stayed in the same region, so nothing about venue reach changed.

### Binance testnet baseline (#1)

The Binance testnet's seeded baseline (explicit registration, fail-closed reads) is in `lab/venues/ccxt_venue.py`;
the `--register-baseline` and `--reset-baseline` flags of `python -m lab.venues check binance` are in
`lab/venues/__main__.py`. A stored baseline never certifies complete valuation or economic P&L.
