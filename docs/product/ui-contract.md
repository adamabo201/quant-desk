# UI payload contract
> Purpose: the payload field lists and evidence words the UI relies on and tests read; routes are in `terminal/openapi.py`.
> Type: reference · Owner: backend-engineer · Audience: backend and frontend agents · Last reviewed: 2026-11-23

The tests that read this page are `tests/terminal/test_service.py`, `tests/desk/test_book_classes.py` and
`tests/test_liveness.py`. Everything else about a route is in `terminal/openapi.py` and its payload tests; the page
rules are the [Terminal UI spec](ui-spec.md).

## Liveness

  - `liveness` (also `/api/pulse` `liveness`, `/api/desk` `bot.liveness`) is `{status, reason, basis}`. `status` is
    `stalled` as soon as either job's last run failed, or its last good run (or a run still in flight, #536) is older
    than `FRESH_CADENCES` times its cadence (`terminal/service.py`); otherwise `live`. `reason` names each stalled job and why, with no error text (null while
    live). `basis[]` is `{job, status, last_ok_at, age_s, window_s, running_since?, error?}`, where `status` is that
    job's System status. `error` is present only while the job's latest run failed: `{class, kind}`, the error class
    and category from a fixed vocabulary, never error text (#538: none on the public endpoint). `class` is the first
    known exception class name in the error (`URLError`, `TimeoutError`, `HTTPError`, ...; `terminal/service.py`
    `KNOWN_ERROR_CLASSES`, so a class-shaped word such as `PEPEError` is never published) or `unknown`; `kind` is one of
    `tls_handshake_timeout`, `http_<status>`, `timeout`, `connection_refused`, `connection_reset`, `dns`, `other`.
    That job's part of `reason` ends with `(error class <class>, kind <kind>)`; the whole error stays on System. The
    UI can show `reason` where the heartbeat says STALLED.

## Book

  `book.pending[]` lists the venues with no read yet: the hedge venue (`okx`) before the hedge job's first run, the
  `venue_accounts` job's venues before its first value (a failed first run included; their `accounts.<key>` stay null),
  `kalshi` before the Kalshi job's first run (a not-configured or failed Kalshi job is in `book.missing`). Their legs
  are missing too: Net exposure says "not read yet" for them. A `venue_accounts` job that has failed every run so far
  leaves its venues here, its failure in that job's own status. A reference-only venue (`binance`) is in neither list.

## Wiki (#2053)

- `GET /api/wiki` (the dashboard login, like every `/api` read) lists the project wiki, the repo's own `docs/wiki/*.md`
  (one source, shipped in the image): `{at, pages: [{name, title, path, updated}]}`, `Home` first, then by name.
  `name` has no extension (`Sessions/2026-11-09`), `title` is the page's first `# ` heading, `path` is the repo path
  and `updated` is the file's modified time (UTC; the build time in the image).
- `GET /api/wiki?page=<name>` returns `{name, title, path, updated, markdown}`. Only a plain name of letters,
  digits and `_ . -` in at most four `/` parts, with a file of that name plus `.md` under `docs/wiki`, is served. `..`,
  absolute paths, other extensions and symlinks that leave the folder are 404 `not_found`; an unknown query key is 400
  `bad_query`. The terminal renders the markdown itself and escapes all HTML (`terminal/static/markdown.js`).

## Served once (#2030)

The server computes these once; a page reads the field and never recomputes it. The registry of the figures that
two views show is `terminal/figures.json` (`computed_in`, `served_at`, `shown_by`, `frozen_copies`; #2360): a page
formats a registered figure and does no arithmetic on it, a frozen copy (the analyst's brief) is shown with its own
time, and no two figures share a label. `tests/test_figures.py` and `terminal/static/figures-test.mjs` hold it. A total
also names its `window` and `count` (served beside it) and a second route serving the same value its `also_at`
(#3010); `ops/figures_audit.py` reads the served routes and fails when copies disagree, a total is served without its
window or count, equity is not cash plus positions, or the sleeves' exposure is not the positions'. Words:
[`docs/wiki/Glossary.md`](../wiki/Glossary.md) "Books" (a trade is a round trip, one execution a fill).

  - `alphas[].name` and `alphas[].short` come from one table, `lab/desk/alphas.py` `LABELS` (`short` is the one-line label;
    a row without one serves its `name`). `lab/desk/regime.py` reads the same table for its order drivers and answer line.
  - Sleeve state (#3011): `alphas[].sleeve_state` (`state` stays the verdict) and `accounts.sleeves.<name>.state` are where
    the trader stands on the name (`trading`, `paused`, `killed`, `retired`, `explore`, `shadow`, `stopped`, `research`,
    `non_sleeve`, `unknown`, or `unavailable` when the list was not read), from the one sleeve list `lab/desk/sleeves.py`;
    `accounts.sleeves.<name>.state_reason` is its source's reason (the owner's pause for tokenized-gap), null while it
    trades.
  - The AI paper sleeves (#3008) are rows with state `AI` and `family` `ai`, the same keys as any sleeve. `ai-ideas`: `forward.unit`
    `return` (net P&L over `forward.usd.budget`, the trader's budget today), `forward.noun` `closed ideas` (`n` counts ideas, not
    sessions), `forward.usd` `{gross, costs, realized, open, net, budget}` (gross − costs = realized, realized + open = net, null
    `open`/`net` when the mark is not whole), `risk.drawdown` the loss against the budget the kill reads, floored at 0 (never positive).
    `ai-ratings`: `forward`/`forward_fill` the fill NAV (`basis` `fills`), `risk.drawdown` its fall from peak, `ai` `{kind, budget, book, holdings}`;
    it comes from the journal through `terminal/service.py` `ai_ratings_view` (an input, not served). `ai_ideas` (top level, the one key the UI reads)
    serves `closed` (`CLOSED_IDEA_FIELDS`, every closed idea), `closed_total` and `realized_before`; `analyst.runs.runs[].job` includes `desk_ideas`.
  - `sleeve_dollars` (#3009, `lab/accounting/sleeve_dollars.py` `view`): the Alpaca strategy sleeves' dollar lines,
    `{as_of, sleeves: {<id>: line}, nav_usd_sum, equity, not_in_sleeves, basis}` or `{as_of, error}`. A line is
    `{allocation, realized, unrealized, fees, nav_usd, identity_gap, fills, held, status, unmarked}` in USD: allocation +
    realized + unrealized − fees = `nav_usd`; `identity_gap` is `nav_usd` less capital × fill NAV (served, never
    smoothed); `status` `partial` with `unmarked` symbols has a null `nav_usd`. `not_in_sleeves` is equity less the
    sleeves' sum: cash and positions no sleeve holds, named, never spread. Crypto sleeves trade on their own venue and are
    not in this sum.
  - `alphas[].vs_tbills` is `{fill_return, cash_return, excess, days, as_of, source, basis, reason}` or null without a
    drift record. `fill_return` is the sleeve's fill NAV return after fees, `cash_return` what 3-month T-bills paid
    over the same days, `excess` the difference (fractions). They come from the drift job (`lab/research/drift.py`): FRED DTB3,
    simple interest actual/365, each day at that day's rate. `as_of` is the fill record's latest valuation. Without
    an accrual the numbers are null and `reason` says why. The research gate's cash hurdle stays `^IRX`
    (`lab/research/cash_hurdle.py`, ADR 0027); this field is the live record's. Example:
    `{"fill_return": 0.0123, "cash_return": 0.004512, "excess": 0.007788, "days": 41.0,
    "as_of": "2026-10-08T14:00:00+00:00", "source": "FRED DTB3 (3-month T-bill, secondary market)", "basis":
    "simple interest, actual/365, ...", "reason": null}`.
  - `alphas[].vs_benchmark` (#3612) is `{benchmark, declared_in, fill_return, benchmark_return, start, end, sessions, state,
    as_of, source, basis, label, note, reason}` or null without a forward benchmark job summary. `benchmark` is the sleeve's
    toml `benchmark` (`forward_benchmark.declaration`); the two returns (fractions) cover the same sessions, the first and last
    valuation dates with both a fill NAV and a benchmark close (`lab/accounting/forward_benchmark.py` `compare`, projected by
    `lab/desk/alphas.py` `vs_benchmark`); `note` carries the job's caveats. Null with `reason` when the job failed or is stale,
    the toml names no series the job reads (`EW`, a sentence) or under two sessions match. No difference is served (the
    job's `basis_check`). Its window can differ from `vs_tbills`'s: each carries its own.
  - The strategy sheet (#3686, the opened Research row: `v2-research.js` `strategySheet`, `desk-model.js` `sheetReading`) reads only `alphas[]` and `sleeve_dollars`, never sums or re-windows: actual value `forward_fill.{pnl, series, fill_nav, available_n, since, status, reason, estimated, meta}` (as of `pnl_at`); planned value `forward_fill.model_nav`, `divergence.series`; place in the backtest range `backtest.range` `{days, windows, percentile, p5, p50, verdict}` (`alphas.pace_range`, after the backtest's costs, before T-bills, null until reconciled); loss limit `risk.{kill, kill_level, kill_basis, drawdown, used, as_of, live}` (it reads planned value, not actual value); `vs_benchmark`, `vs_tbills`; `cost`; `allocation`, `cap`, `paused`, `sleeve_state`. Not served, so a dash or absent: `backtest.envelope`, `forward_fill.drawdown`, `risk.kill_series`, `risk.latched`, benchmark and T-bill series, ADR 0041's return band and behaviour checks.
  - `accounts.alpaca_strategy.invested` (#3612, `lab/desk/book.py` `invested`): `{gross_usd, gross_pct, ex_cash_usd, ex_cash_pct,
    cash_equivalent_usd, cash_equivalents, equity_usd, as_of, source, basis, reason}` from one account read; ex cash leaves
    out the treasury buffer (`live.TREASURY_SYMBOL`); `_pct` are fractions of equity. Null with `reason` when the read is not
    current, a position has no market value or equity is not positive; a current read with no positions is 0.
  - `intel.news[]` (and `/api/list?kind=intel_news`) is ordered by its served `score`, `lab.desk.regime.news_score` on the
    names the strategy account holds, best first and newest first within a score; `why` names the points.
  - `intel.sentiment` (the tape: `Risk-on`, `Risk-off`, `Mixed` or `Unknown`) is the regime label's word
    (`lab.desk.regime.tape`): risk-on, risk-off, neutral. It has no rule of its own.
  - `accounts.positions_index` (every position, with stops and mark facts) is canonical for P&L and mark.
    `accounts.alpaca_positions` is the largest by open P&L, either sign (`top_positions`, `terminal/service.py`;
    `alpaca_positions_total` counts every row), the same rows; for a symbol in both, `qty`,
    `current_price`, `market_value`, `cost_basis`, `unrealized_pl` and `unrealized_intraday_pl` agree.
  - `accounts.options` (ADR 0037) holds the strategy account's option contracts, which never appear in the rows above:
    `{label, greeks_source, positions[], structures[], totals}` (`lab/quant/options_book.py`), or `{label, error}`.
    Show `label` ("options sleeve (exploration, not evidence)") with it. `structures[]` is one underlying and expiry:
    `{underlying, expiry, legs[], max_loss, defined_risk, market_value, unrealized_pl}`; `max_loss` (USD, positive) is
    the worst P&L at expiry against the entry prices, null when unbounded (`defined_risk: false`) or unknown.
    `positions[].greeks` is `{delta, gamma, vega, theta}` in position units (shares, shares per $1, $ per vol point, $
    per day) as of `greeks_basis.day` (the newest recorded chain, never the request time), else null with
    `greeks_reason`. A total is null when any part is.

## Served-data endpoints

- **Cross-venue market data** (mainnet public data from `lab/marketdata`, read-only; docs/architecture/venues.md). These field
  names are stable: new fields may be added, but none are renamed.
  - Units:
    - Prices are USD or the leg's quote currency (see `mid` and `mid_usd` below).
    - `*_bp` fields are basis points (2-3 decimals) and `funding_apr` is a fraction.
    - Times are ISO UTC and `age_s` is seconds.
    - Any number may be null.
  - `/api/desk` → `cross_venue` is null before the first run of the `marketdata` job (never read inside the request:
    in dev, where no loop runs, a read starts the job on a daemon thread, `scheduler.on_demand`, #3667). Otherwise it is
    `{at, stale_after_s, coins: {BTC|ETH|SOL: coin}}`:
    - `coin` is `{index, usdt_usd, spot_range_bp, funding_range_8h_bp, funding_high, funding_low, age_s, stale,
      rows}`.
    - `index` is the median USD mid of the fresh spot legs.
    - `spot_range_bp` is the max minus the min spot mid, over the index.
    - `funding_range_8h_bp` is the max minus the min perp funding, with the venues `funding_high` and `funding_low`.
    - Each row is `{venue, kind, mid, spread_bp, funding_8h_bp, basis_bp, age_s, stale, error}`.
    - `kind` is `spot` or `perp`. `funding_8h_bp` is null for spot.
    - `basis_bp` is the leg's USD mid against `index`. For a perp that is its basis; for a spot leg, its
      dislocation.
    - Each `events` row (a matched Kalshi question) carries `freshness` {`state` (`live`, `delayed`, `updating`,
      `unavailable`), `as_of`, `age_min`, `limit_min`} (#3350, `view_desk.row_freshness`): `live` within
      `live.STALE_QUOTE` of the row's own `at`; past it `updating` while the `marketdata` job runs, else `delayed`;
      `unavailable` with no readable `at`. The Markets events board shows `live` rows only and words the rest from
      the served age and limit; the page computes no age.
  - `/api/markets/cross?symbol=BTC` (also ETH, SOL, XRP, DOGE, LTC, LINK, AVAX, ADA; anything else is 400
    `bad_symbol`) returns one coin in full: `{symbol, at, age_s, stale, stale_after_s, index, index_n,
    index_venues, usdt_usd, spot_range_bp, funding_range_8h_bp, funding_high, funding_low, rows}`.
    - Each row is `{venue, kind, symbol, quote_ccy, bid, ask, mid, mid_usd, spread_bp, bid_size, ask_size, last,
      mark, funding_rate, funding_interval_h, funding_8h_bp, funding_apr, next_funding, basis_bp, ts, age_s, stale,
      error}`.
    - `mid` is in `quote_ccy` (USD, USDT or USDC). `mid_usd` converts USDT at `usdt_usd` and counts USDC as 1.
    - Sizes are in coins. `funding_rate` is per `funding_interval_h` (1 h on Hyperliquid and Kraken, 8 h on the
      others).
    - The endpoint reuses the job's snapshot while it is at most `CROSS_TTL` seconds old
      (`terminal/service.py`), and otherwise builds a fresh one within `cross.DEADLINE`.
  - Rows come in a fixed order: spot legs on coinbase, kraken, binance, okx, bybit and alpaca, then perp legs on okx,
    binance, bybit, kraken and hyperliquid.
  - `stale` is true when the leg failed, has no quote, or its quote is older than `stale_after_s` (`cross.STALE_S`). Ages
    are measured when the payload is served.
    - A failed leg keeps its last good numbers with `stale: true` and `error` set. Show "stale" and never present
      it as live.
    - An `error` that starts with `funding ` means only the funding read failed: the quote is still live.
- **Evidence contract** (`GET /api/evidence?kind=position|sleeve|order|verdict|market|decision|veto|retro&id=<id>`, lab/desk/evidence.py; #160,
  Astra's amended contract on #122, ids in SYNC-20260926-C11). This route is read-only and dashboard-login only: the analyst
  token gets 401 in production. Public staging (`STAGING=1 STAGING_PUBLIC=1`, `service.staging_public()`)
  drops the dashboard login on this route, the same as every other dashboard route (#183). It answers from bounded reads of
  the jobs' in-memory values, the journal (the runs the trader keeps, re-parsed only when the file changes) and the results files.
  It makes no venue, provider or model call, runs no backtest and writes nothing.
  - **Query.** `kind` and `id` once each and nothing else, or 400 `bad_kind`, `bad_id` or `bad_query`. The ids are:
    - `position`: the venue's own symbol as served (`SPY`, `BTCUSD`, a Kalshi ticker). It's looked up in the Alpaca
      paper account, then the Kalshi demo account.
    - `sleeve`: an `alphas[].id` of the strategy account (a journal sleeve, a live sleeve, or `ai-ideas`).
    - `order`: `alpaca_orders[].ref`. This is the Alpaca `client_order_id` when it matches `[A-Za-z0-9][A-Za-z0-9._-]{0,79}`,
      else `o-` plus 16 hex characters of its SHA-256. It covers the account job's latest orders (`lab/desk/evidence.py`).
    - `verdict`: the leaderboard's `experiment` name.
    - `market`: a coin of the cross-venue snapshot (`BTC`, `ETH`, `SOL`).
    - `decision`: a decision trace's `trace_id` (`dt-<run id or day>-<10 hex>`, `dt-[A-Za-z0-9._-]{1,90}`), from an
      order's `trace.decisions` or `related[]`.
    - `veto`: `summary` (the veto record's aggregates) or a `veto_id` (`vt-<YYYYMMDD>-<10 hex>`).
    - `retro`: `latest` or a `retro_id` (`rt-<subject>-<YYYY>-W<ww>`, e.g. `rt-analyst_veto-2026-W40`).
  - **Answer.** `{kind, id, status, claim, route, facts: [{label, value, meta}], records: [{type, id, at, link}],
    related: [{kind, id, label, route}]}`, plus `reason`, `searched`, `failed_at` and `last_ok_at` when they apply.
    Verdicts and sleeves with a research row add `provenance`.
  - **Top-level `status`.**
    - `ok` or `stale`: the facts, and a `claim` built only from them.
    - `empty`: the sources were read but hold no rows of this kind.
    - `missing`: an unknown id, the source not read yet, or not a sleeve; `reason` says which.
    - `failed`: a source this answer depends on failed its latest read. The answer carries `failed_at` and `last_ok_at`
      and no claim, and never serves the last good figures as current.
    
    A failed or missing answer always has a `reason`. Reasons come from a fixed vocabulary, never an upstream error's text.
  - **Fact `meta`.** `{as_of, source, status: ok|stale|failed|missing, env, basis, reason?, failed_at?, last_ok_at?,
    hypothetical?}`. `hypothetical: true` (always with `basis: modelled`) marks a figure of a trade that was never made,
    such as a scored veto. It is never part of a P&L, a NAV or an account balance.
    - `env` is the account environment: `paper`, `demo`, `testnet` or `production-data`.
    - `basis` is the evidence basis: `observed`, `broker-confirmed`, `modelled` (e.g. the forward model NAV, owner
      attribution) or `simulated` (backtest and holdout statistics).
    - A broker-confirmed demo fill is still `env: demo`: it is not evidence of an edge.
    - Only the broker's own records are `broker-confirmed`. A Kalshi demo position's contracts, side and average price
      are. Its mark is the production market's mid, so it is `observed`. Its value and open P&L are calculated from that
      mark, so they are `modelled`. Every one of these figures stays `env: demo`.
    - `as_of` and `status` come from the record's own timestamp. A sleeve's model NAV is stale once its `updated` time is older than
      `SLEEVE_MAX_AGE_DAYS` (`lab/desk/evidence.py`), however fresh the journal file is. A record with no
      timestamp of its own is `stale` with `as_of: null`.
    - A value absent in its source is left out. A source that failed or holds nothing yet appears as one fact with
      `value: null` and the reason in `meta`. An order the decision trace does not carry has such a `Rationale` fact
      (`not recorded`): it was sent before the trace shipped, or by a path the trace does not cover yet. An order sent
      after the trace shipped but older than the oldest trace still kept, once the trace has rotated or the index is
      cut at `MAX_TRACES`, carries `aged out` instead. Nothing is reconstructed for either.
    - The UI renders freshness and failure from `meta` and never infers them.
  - **Research provenance.** `provenance` is `{status: 'pinned', revision, source}` only when the results file records
    `holdout.evaluated_at_commit`; otherwise `{status: 'unpinned', revision: null, reason}`. The running commit is never used.

## Tokenized-gap sleeve risk (#2405, #2680)

  - `/api/desk` → `tokenized_gap` (`terminal/service.py` `tokenized_gap_view`, read from the trader's journal) is
    `{book, kill, stops, short_limit}`, or `{error}` when the journal is unreadable (never an empty book).
  - `book`: `status`, `reason`, `nav`, `peak`, `drawdown`, `realized_usd`, `unrealized_usd`, `capital`, `inception`,
    `unavailable_streak`, `as_of` (the open-session valuation, `lab/trading/live_sleeves.py` `value_tokenized_gap_book`). Never
    valued: `status` `unavailable` with every figure null; `unavailable` or `no_book` NAVs are dashes, never 0.
  - `kill`: `state` (`armed`, `killed`, `paused`, `book_unavailable`), `reason`, `rule` `{kill, decided, by}` (the
    `SLEEVE_KILLS` entry), `latched` (the `state.json` record: `at`, `nav`, `peak`, `drawdown`; only the owner clears
    it), `as_of` (the latch, else the book's).
  - `stops{symbol}`: `side`, `qty`, `stop`, `stop_basis` (`entry_fill` or `plan_mark`), `basis_price`, `status`
    (`armed`, `exiting`), `set_at`, `last_trade`, `last_trade_at`, `trigger_price`, `triggered_at`, `as_of` (the last
    reconcile check, else when set).
  - `short_limit`: `session` and `reconcile`, each `{run, as_of, withheld{symbol: {limit, reason, ...}}}` or null: the
    ADR 0019 withholds (account-wide) of the newest Alpaca session report and the newest stored reconcile report (kept
    only when that pass sent an order).

## Journal: closed positions, closed trades, costs (#2213)

Pattern: a trade journal (Tradervue, Edgewonk) with a Bloomberg TCA line; ours puts live cost beside the research gate's stressed cost.
  First line (`answer`): "<month>: <n> positions closed, <net> after fees and <costs> of costs. Costs ran <bp> per side below what the
  backtests assume." with its `as of`. Then the calendar (one cell per Israel day, positions closed), then one list with a view switch:
  **Closed positions** (a round trip: entry and exit price, holding time, net and gross P&L, costs in $ and bp against the assumed bp, the
  sleeve that opened it, why it closed: `reason` settled, kill (latched), stop, ai_exit (with the idea's reason), loss_limit, signal,
  rebalance, reconcile, session (signal or rebalance, recorded before 2026-11-14) or unknown, from the closing order's split record and
  the `fill splits` source row; a perps position: hedge, mirror, hedge_mirror, unwind, kill or gross_cut from its closing quote;
  filters sleeve, account, why it closed),
  **Fills** (one execution each, not a trade: fee, slippage against the decision price else the market mid, and whether it opened or closed a position) and
  **Costs** (paid = fees + slippage or spread; live bp per side against the assumed bp, per market and per sleeve; the gap is live less
  assumed, positive is worse; each per-sleeve row, like each `/api/desk` `costs.strategies[]` row, carries `state` and `kind`
  from the one sleeve list `lab/desk/sleeves.py`, `unavailable` when it could not be read, #3011). Assumed = the sleeve's `stress_cost_bps`, a Kalshi position's modelled fee, else `CRYPTO_BP` for Alpaca crypto
  (`lab/desk/journal_positions.py`);
  positions with no modelled cost are paid but left out of the comparison. A perps position shows `funding` (paid or received, positive
  received, already in its net) when the venue's funding was read over its whole holding (`PERPS_FUNDING_READ=1`), else "funding not
  read"; the `<venue> funding` source row says why. Not measured and said so: perps positions whose funding was not read (with the
  reason), positions with no decision price or mid (fee only). A tapped
  day narrows the list to it and opens the day panel (totals, pack, decisions); the day's own trade lists moved into the list (one home).
  Phone first screen: the answer and the calendar. Layout: 375 px rows stack (what and prices, then net, gross, costs), 1024 and 1440 px put
  the costs at the right edge; filters wrap. Fields: `/api/journal` month view `journal` block (`lab/desk/journal_positions.py`, as_of `at`).
  Cut: per-position MAE and MFE (the month strip keeps the median), the separate fills fold.

## Strategy orders and fills (#3007)

One rule names a fill's strategy everywhere: `lab/accounting/ledger.py` `fill_sleeve`, the owner with the largest share of the fill's
`fill_alloc` rows (a Bybit demo spot fill, which the ledger does not attribute: its order's split record; a perps fill: its `alpha`,
else its `owners`). It serves `sleeve` (a strategy id, or null), `attribution` (`split`,
`inferred` or `direct` for a strategy; `reconcile`, `probe` or `unattributed` when no strategy owns the fill) and `share` (below 1 when
the order served several strategies). Trades (`/api/list?kind=fills`, the desk's `recent_fills`), the Journal's positions and closed trades
and Research read these fields; a null `sleeve` shows its label (`v2-model.js` `sleeveText`), never a tag such as `strategy`. A position's
strategy is its opening fill's, else its closing fill's. Each Journal row also carries its order ids (`entry_order`, `exit_order`; a
fill's `order_id`).

Research's sleeve row has the fold **Orders and fills**, read from `GET /api/journal?sleeve=<id>[&month=YYYY-MM][&tz=…]` when it opens
(`pnl_calendar.sleeve_view`; not with `day`; a label such as `unattributed` is `bad_query`). It is the Journal's own rows filtered: closed
positions (closed, position, entry and exit price, opened, fees, realized, why it closed, closing order id) and, in a nested fold, the
fills (time, side, size and price, fee, opened or closed, order id). `totals` (`positions`, `realized`, `fees`, `wins`, `losses`, `fills`,
`fill_fees`) cover every row in cents as served, so the realized total is the sum of the rows; the newest `SLEEVE_ROWS` (100) of each are
sent and a cap line says so. As of `at`; a source not read is named under the totals. A fill no strategy owns is in no strategy's list.

## System page (2026-11-11)

Sources: `/api/system` (`sources[]` with `job`, `errorClass.kind`, `seconds`, `critical`; `marketdata.health[]`; `resources`; `venues`; `reconciliation_day`), the desk read
(`venues[]`, `bot.heartbeat`), the activity list (error log) and `/healthz` (`source` commit, `env`, `process`). `JOB_INFO` in `v2-model.js` holds only a job's plain name and what it is for. Every job row also carries `critical` (boolean, `terminal/scheduler.py`
`JOB_CLASS`, #3670): true for the jobs whose failure stops, mis-sizes or blinds trading (trader, account, probes, hedge, scanners,
ledger), false for recorders, research, AI, backup and display jobs; a row without `job` has no `critical`. The page splits the job table on
it (Trading-critical, Recorders and support) and never computes it; a job row without it is "Not classified". A failure kind maps to a plain sentence and only `http_401`, `keys: false` or
`connected: false` says "Needs you". Venue rows read `/api/system.venues[<id>]` (`lab/venues/stats.py`, `M.venueReads`): "Timeouts, 24 h" and "Other errors" from
`timeouts_24h` and `errors_24h`, "Read time, 1 h" from `p50_ms` and `p95_ms`, the caption names `basis` (`request`: one call on the venue's wire, for OKX, Bybit and Kalshi; `job`: one venue job run, for Alpaca) and `as_of`;
not served is a dash, never 0. "Running since" is
now minus `resources.uptime_hours`. "Process mode" is `resources.process` (`mode`: `split`, `single`, `web` or `trader`; in split mode
`restarts`, `last_exit_code`, `last_restart_at`, `next_wait_s` from the supervisor's record, null with `error` when unread; `as_of`), else
`/healthz` `process` (the mode only). "Trader memory" is `resources.process.trader` (`rss_mb`, `peak_rss_mb`, `as_of`), shown only in split
mode once the trader published it. The full `/api/system` body is rebuilt at most once per `SYSTEM_CACHE_S` (`terminal/service.py`) while the service serves (`at` is its build).
Every job the scheduler declares has one `sources[]` row, its `name` from `terminal/scheduler.py` `JOB_LABEL` (#3673; the
backtest drift check `drift` and the Markets boards `markets` included), judged by the alerts `jobs` class as any other job.

## Research: Quant Desk ratings (`#research/ratings`, #2478)
Source `GET /api/ratings` (fields: `docs/product/analyst-playbook.md`), read with the page, refreshed every five minutes.
The fold "Quant Desk ratings" holds: the answer line (counts by rating, agreement with the banks); "Model view, not advice;
paper only." (also in each rating's tooltip and drawer); a record strip (our and the banks' hit rate at the longest horizon
with a scored call, Overweight minus Underweight, agreement; amber above 90% as "copying"); a table (symbol, our rating,
conviction 0-100, 12-month target, bank counts, newest bank change, agrees or differs) with filters for rating and for stocks
or crypto; a row drawer (thesis, bear case, catalysts, the banks, numbered fact ids, model, prompt version and time). Pending
record: dashes and one line, never zeros. Not served yet: company name, sector, return since the rating (filter and column
wait for the API). A rating older than 8 days says `stale`.

## Stock lookup: Rate this now (#2941 step D)
`GET /api/lookup` (fields: `docs/product/analyst-playbook.md`) adds `on_demand` `{label, rating, eligible, reason, cap,
used, left, day, source, as_of}`: `rating` is the newest on-demand rating (the checked document with `age_days`, `stale`)
or null; `eligible` is false with a `reason` for a book name, a pair or coin, the switch off or today's cap used. It is
never `rating` (the book's) and never feeds `action`. `POST /api/lookup/rate` `{"symbol"}` answers 200 `{stored,
rating, label, cost_usd, cap, used, left, day}` or an error `{error, reason}` the drawer shows verbatim: 400
`bad_symbol`, 409 `in_book`|`busy`, 422 `no_bars`|`refused`, 429 `daily_cap`|`budget`, 502 `llm_error`, 503
`off`|`no_llm`|`staging`, and the auth codes of `terminal/auth.py` (401 `authentication_required`, 403 `owner_required`,
`same_origin_required`, `invalid_session`; 400 `invalid_body`). The button shows only for `/auth/session` `role` `owner`.

## `/api/equity` ranges (#2982)

`?period=1D|1W|1M|3M|ALL` and `&venue=okx|bybit|kalshi|total` (Alpaca without `venue`). 1M, 3M and ALL add `first_at` (the first recorded day), `markers: [{at, kind: cashflow|step, amount}]`, `change` (last minus first, without the marked amounts) and `basis`; Alpaca `ALL` is its portfolio history for 1A (`cashflow_types=ALL`, deposits and journals `JNLC`, `CSD`, `CSW` marked, fees and dividends not), the demo accounts keep their daily bars for good in `HISTORY_DIR/daily` (`lab.desk.book.daily`). `venue=total` (`book.total_view`, daily only: 1W, 1M, 3M, ALL) adds `accounts: [{venue, name, first_at, at}]`, `excluded: [{venue, reason}]`, `label` and `unavailable` (set, with no points, when an account read failed).

Every daily range of Alpaca (1M, 3M, 1A, ALL) and of `venue=total` also serves (#3612, `lab/desk/book.py`
`range_benchmarks`, wired by `terminal/service.py` `with_range_benchmarks`): `change_return` (`change` over the first
point's value, a fraction; null with `change_return_reason`), so Alpaca `ALL`'s is the account's return since its first
funded day; and `benchmarks` `{start, end, spy: {return, start, end, source, basis, reason}, tbills: {return, days, source,
basis, reason}}` over the range's first and last days. SPY is the forward benchmark job's published closes (SIP, IEX
fallback, split-adjusted price return; the last close on or before each end, at most 5 days back), T-bills the drift job's
DTB3 rows (simple interest, actual/365). Both are in-memory reads, never a fetch; a missing input is null with its `reason`.

## `/api/research` `whats_next` (#3612)

The dated research calendar (`lab/desk/research_dates.py`, cached 10 minutes and per UTC day): `{as_of, rows, count,
decided, unreadable, source}` or `{as_of: null, rows: null, count: null, error}` when the read failed. A row is `{experiment,
window: {start, end} | null, look_after, must_look_by, next: {date, event}, phase}` for each experiment toml whose `holdout`
window or `[fixed] look_after` is today or later; `event` is `window opens`, `window closes` or `one look`, `phase` `before
window`, `in window` or `awaiting look`; soonest `next.date` first. Dates only: no verdict, bar or threshold. An experiment
with a results file carrying a `verdict` is left out and counted in `decided`; a toml that does not parse is named in
`unreadable`.

## Overnight move on a plan row (#2916 step 1)

Display only; the field is served, the cell is the frontend's. Each planned stock or ETF order in `/api/desk`
`plan.value.orders[]` carries `overnight` `{gap_bp, bp, venue, token, close_date, as_of, stale}`: the 24/7 tokenized
mark against the prior regular close (`terminal/service.py` `overnight_move`, from the desk's `tokenized` block). `bp`
is signed for the order, positive in the plan's favour. Shown beside the order as "24/7 +85 bp vs the 19 Nov close
(Bybit, 07:55)", muted and marked stale when `stale`; `bp: null` shows its `reason` ("not tokenized", "no 24/7 mark",
"24/7 marks not read yet: ...", the reference skip), never 0. Nothing sizes or sends on it. The `tokenized` block is
read on a background thread of the serving process, never inside the request (`tokenized_view`, #3507): it is the
last good read with its own `as_of` (plus `refresh_error` `{error, at}` when the latest refresh failed), or, before
any good read, `{symbols: {}, as_of: null}` with `error` and `error_at`, or `pending` (why there is no read yet).

`GET /api/market_read` serves the market read job's latest read and never reads a source inside the request (#3667).
Before the job's first read it is `{at: null, session_summary: null}` with `error` and `error_at` (the job's last run
failed) or `pending` (why there is no read yet); the Markets page shows the reason and re-reads every 15 s while
pending. In dev, where no loop runs, the request starts the job's run on a daemon thread (`scheduler.on_demand`).
A body with no `at` is no read: `ops/jobs/desk_brief.py` cites it as no source.

## Public record (`GET /api/public/record`, #3153)
No sign-in, no query, `Cache-Control: public, max-age=60` (10 s when `unavailable`; `service.public_record_cached`). The only keys, tested key by key in `PublicIntroTests`:
`status` (`ok`, `early` under 20 sessions, `unavailable`), `at`, `label` ("paper"), `basis` (the combining rule in words),
`sessions`, `funnel` {`tested` (fail + incubate + pass), `fail`, `incubate`, `pass`, `developed`, `not_run`: leaderboard
rows by verdict}; and, for `ok` only, `total_return_pct`, `max_drawdown_pct`, `up_days`, `down_days`, `best_day_pct`,
`worst_day_pct`, `as_of` (last trade date), `months` ([YYYY-MM, compounded %, sessions], every month) and, for the newest
750 sessions (`PUBLIC_RECORD_POINTS`), `series` ([date, daily return %]), `curve` ([date, cumulative % since the first
session]), `drawdown` ([date, % below the running peak, ≤ 0]) and `cash` ([date, cumulative 3-month T-bill %, simple
interest since the first session], FRED DTB3 as the drift job last read it; null before that read or when the rates do
not cover every date, never a partial line), `per10k` and `cash_per10k` ([date, what $10,000 of paper became: the
`curve` and `cash` rows as whole dollars; `cash_per10k` null when `cash` is; the account's own size is never in it)
for the hover (#3245, owner 2026-11-22); `drawdowns` (the five deepest, deepest first: {`peak`, `trough`, `recovery`
(null while open: "not yet"), `depth_pct`, `sessions` from the peak to the recovery or the newest session}),
`rolling_sharpe` {`status` (`ok`, `early` under 126 sessions), `window` (126), `sessions`, `per_year` (252 or 365 by
`lab.research.metrics.periods_per_year`), `latest`, `series` ([date, ratio], newest 750); `latest` and `series` null
when early; no risk-free rate} and `vs_stocks` {`status` (`ok`, `early` under 20 paired sessions, `unavailable` when
the forward benchmark job has no closes), `label` ("US stocks", never the symbol), `basis`, `sessions`, `beta`,
`correlation` (null unless ok), `as_of` (last stock session paired)}: each close-to-close return of the US large-cap
index fund (`service.PUBLIC_STOCKS`; the split-adjusted SIP closes the `forward_benchmark` job publishes beside the
sleeves that declare it, never read in the request) pairs with the paper days since the close before it, compounded
(#3265); `reconciliation` {`status` (`ok`, `none` before any clean day, `unavailable` when the kept verdicts cannot be
read), `last_clean_day` (the newest settled day whose kept verdict is clean, `lab.accounting.reconcile.last_clean_day`
over `<LAB_LIVE_DIR>/reconciliation/`; null unless ok), `basis` (what the check covers, in words)}: never a residual,
amount, symbol or reason (#3263); `live_from` (the day the last of the live sleeves, `lab.trading.live.passing`, started
its current fill series; a live sleeve with none is not in the curve, so not in the band; null when none has one), `cone` ([date, lo2, lo1, hi1, hi2], cumulative % on
the `curve`'s scale, newest 750: a point on the curve at `live_from`, then each later record date compounded by the
equal-weighted mix of those sleeves' holdout daily returns at base cost, from each results file's `sr_per_period`,
`vol` and `sharpe` read through `lab.research.registry`, with the sleeves that had a fill return that day, mean less half
the variance ± 1 and 2 sd; a pair's correlation is its weekly holdout returns' over the weeks both have, at least 26,
else 1, a negative day variance counted as 0; a sleeve `passing` does not list is in the line, never in the band; a live
sleeve whose kill has latched (`state.json` `killed`) has no return in the band after its kill's date (#3339); null
when a holdout cannot be read whole, and on any failure of the band, which never fails the record) and `cone_basis`
(the band in one sentence, saying so); no sleeve name (#3262). `freshness` {figure: {`state` (`live`, `delayed`,
`updating`, `unavailable`), `as_of` (date, null when unavailable), `age_h` (hours since then, one decimal, null when
unavailable), `limit_h`}} (#3349, `service._public_freshness`, limits and jobs in `service.PUBLIC_FRESHNESS` only):
`funnel`, `forecasts` and `ideas` always (the leaderboard's `generated_at`; the calibration blocks' `as_of`), and for `ok` `record` (`as_of`), `reconciliation`
(`last_clean_day`), `vs_stocks` (its `as_of` when ok) and `cash` (the newest DTB3 row the drift job read). A date counts
from the end of that New York day; `live` at or under the limit, `updating` past it while the refreshing job runs,
`delayed` past it otherwise, `unavailable` with no data. The page shows the state and, past the limit, the age; it never
computes one. A date later than the end of today, or out of range, is `unavailable`.
`calibration` (#3355, `service._public_calibration`, any status but `unavailable`) {`min` (`PUBLIC_CALIBRATION_MIN`,
30), `forecasts` {`status` (`ok` from `min` settled forecasts, `early` under it, `unavailable` when the record cannot
be read: then the block is `{status}` alone), `basis`, `n` (settled AI forecasts with a probability and a 0/1 outcome,
from the copy the bot serves, `lab.predmarkets.forecast_feed.serving`), `calls` (those not exactly 50%), `hits` (a call
above 50% that settled yes or below 50% that settled no), `hit_pct`, `brier` (over all `n`), `bins` ([lo %, hi %, n,
mean stated %, settled-yes %], five equal bins, empty ones left out, both percents null under 5 forecasts
(`PUBLIC_CALIBRATION_BIN_MIN`: never one call's probability and outcome), `lab.predmarkets.calibration.reliability_table`),
`as_of` (the newest settlement date)}, `ideas` {`status`, `basis`, `n` (the AI's approved shadow ideas that are scored,
`lab.analyst.shadow_ideas.read`; vetoed ideas are not calls), `hits` (a positive return after stressed costs),
`hit_pct`, `as_of` (the newest scoring date)}}. `calls`, `hits`, `hit_pct`, `brier` and `bins` are null unless `ok`.
Aggregates only: never a market, ticker, question, symbol, side, thesis or return.
The return is the equal-weighted mean of every sleeve's daily fill returns (retired or killed ones and earlier epochs included), compounded:
percent only, computed server-side (`service._record_rows`); the page never sums. A failure is `{status: "unavailable", at}`,
never an error text, symbol, sleeve name, order or balance; no number in the payload is a NAV or a dollar amount (the
test feeds dollar-sized NAVs and fails on any other value of 1,000 or more; `per10k` and `cash_per10k` are tested equal to
10,000 × (1 + the percent row)).

