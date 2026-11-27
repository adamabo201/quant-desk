# Terminal UI spec
> Purpose: the binding rules for every page of the terminal; payload fields in [UI payload contract](ui-contract.md), routes in `terminal/openapi.py`.
> Type: reference · Owner: frontend-engineer · Audience: frontend agents, the design review, the owner · Last reviewed: 2026-11-25

## Owner direction 2026-11-09 (binding, supersedes older rules where they conflict)

Owner (2026-11-09): "rework our UI, our interfaces, interaction, buttons, summaries and everything from the terminal
perspective to be more premium, more tldr, more context friendly, and more quant/desk manager/finance analyst friendly,
with the mix of the perplexity design and feeling along the bloomberg terminal design and feeling".

The direction: **a Perplexity answer on top, a Bloomberg terminal under it.** Reading zones (the answer block, prose) are
soft, calm and generous; data zones (stat strips, panels, tables) are true black, dense, hairline-ruled and tabular.
Phase 1 (#2006) shipped the design system and the Desk; phase 2 brought Markets, Trades, System and Research onto it.

What changes against the 2026-11-02 "Tidy rules" below, and what does not:

1. **Monospace and tabular figures are allowed for data** (supersedes rule 3's "monospace only for code"): numbers in
   stat strips, table number cells, mnemonics, as-of times and key hints use `--num` (JetBrains Mono, tabular). Words stay
   in Inter. `--mono` remains an alias of the sans so older sheets keep their text; new rules use `--num`.
2. **Small labels are allowed at 12 px or above** (supersedes rule 3's 13 px floor): the scale is 12 (label, `--t-0`),
   13 (data and small text, `--t-1`), 15 (body, `--t-2`), 22 (figures and page titles, `--t-3`). Nothing under 12 px, no
   all-caps labels (a function code such as `POS` is a code, not a label).
3. **Every page opens with an answer block** (rule 2 becomes: one headline sentence carrying the key number, at most three
   takeaways, numbered source chips, an as-of, at most three follow-up pills). The older "one title and one plain sentence"
   is the headline of that block. Takeaways are computed from served fields; a number the payload lacks is a dash with its
   reason in the tooltip, never an invented figure. **AI lens** (#2603, owner 2026-11-13: "how the AI helps us navigate our bias"): the block may end with one `AI` line (`answer({lens})`, rules in `ai-lens.js`): the analyst's call with model and age, and a bias check from the served method agreement (`/api/desk` `agreement`); served fields only, no model call. Desk: held names; Research: tracked names. Markets (#2606): the AI's sentiment word beside the rules' regime, amber when opposed; Trades: what the AI proposed and what the risk check did. A missing outcome or comparison stays in the headline's hover, never its words. The call's byline gives when it was written and that its text is frozen (orders and figures may be out of date), as on Markets (#3063).
4. **The budgets stay** (Page budgets, Tidy rule 4). The answer block, stat strip and header strips do not count as
   blocks: the answer block replaces the sentence line, the stat strip the four cards, a header strip is part of its panel.
5. **Chrome stays at two layers**: the top bar (brand, five tabs with their key numerals, command bar, notifications,
   Paper/Demo badge, status dot) and the page. A panel header strip is part of the panel, not a layer.
6. **Colour** (rule 3 stays): green and red for direction only, amber for the single "needs attention" state (a kill at or
   over half used, a stale read, a needs-you item), blue for links, focus and source chips; a danger button is the one
   other use of red.
7. **Every number shows unit, basis, source and as-of**: a stat cell's hover holds `as of <time>` and `source: <name>`
   (`stat-cells-test.mjs`), a change against the prior close and, where the data exists, the benchmark (T-bills from
   `/api/market_read`; SPY and T-bills over the equity range, and each strategy's own benchmark, are served, #3612). One click takes a number to its home: a stat's value is a link.

## Tidy rules (binding, 2026-11-02; superseded where the 2026-11-09 direction above differs)

Owner (2026-11-02): "I feel like we are very messy and not organized. Look at how Perplexity Finance is tidy. I'm not
saying copy paste, but the design is TL;DR, easy to understand, tidy, relevant, and not overloaded."

These rules supersede every section below where they disagree and apply to every page (#1684, #1685).

1. **Two layers of chrome at most.** One top bar: brand, the five tabs, search, notifications with a count, a small
   Paper · Demo badge, and one status dot that speaks only when something is wrong (words and amber: a stalled bot, a
   missing heartbeat, failed reads). No ticker strip, no mood chip, no account values in the chrome; the clocks and the last
   bot action live in the dot's tooltip. Tabs share the bar from 768 px; a phone keeps the bottom tab bar.
2. **A page answers its question in its first line** (the answer block, 2026-11-09 item 3). No method link or "Account" /
   "Sources & times" buttons in the heading; a "Sign out" button (`#sign-out`, `session-access.js` `signOut`: CSRF read from `/auth/session`, POST `/auth/logout`, then `/login`, a toast on failure) is in the header from 640 px and in the brand menu at every width, for owner, viewer and guest; the account link lives in the brand menu, read times in the footer, and the
   "how to read this page" guide opens from Keys.
3. **One card, one sans.** Same radius, hairline, padding and heading style everywhere; sizes and tabular numbers are
   items 1 and 2 above, colour is item 6.
4. **The first screen at 1440x900 stays inside its page's budget** (Page budgets below); the rest is collapsed ("Show more") or lives
   on its own page. A panel added must replace one; a budget is never raised, a cut moves content to its home. `desk-budget-test.mjs`
   and `qa/staging/render.spec.js` read the table, so the spec and the tests cannot drift.

### Page budgets
Blocks and visible words on the first screen, full state, before any expansion (2026-11-12; was 4/300, 6/480, 2/270, 2/240, 4/260). 2026-11-25 (#3612 batch 3), the one raise, each word counted on the full-state fixture: Desk 330 to 370 (Invested's buffer and gross, the strategies' Return column, the equity range's return line: +40), Research 250 to 330 and 2 to 3 blocks (What's next's header, six rows and fold line +65, the benchmark in each row's Record +9, the account's return +4). At 1440 x 900 What's next sits below the strategies, so the first screen still holds two blocks.

| Page | Blocks | Words | The first screen must show |
|---|---|---|---|
| Desk | 6 | 370 | Equity, the day, what needs the owner, the April test, the strategies, the positions |
| Markets | 5 | 400 | The analyst's call, the index tiles, regime, drivers, calendar, sectors |
| Trades | 2 | 220 | Last session's outcome, the five figures, the blotter's first rows |
| Research | 3 | 330 | Live count against T-bills, the strategies table with one-line theses; below it What's next |
| System | 3 | 200 | Health sentence, five figures, what is watched, errors |

5. **Motion.** Short, purposeful transitions on tabs, drawers and folds, respecting page budgets; `prefers-reduced-motion` stops all animations and transitions.

Signed-out pages (`/`, Record, Strategies, Method, About): Public site spec.

### Desk: "How is the book, and does anything need me?"

Pattern: a Perplexity answer block (headline, takeaways, source chips, follow-up pills) over a Bloomberg PORT-style stat
strip; what ours does better is that every number is the bot's own book, carries its as-of and links to its home. Fields
come from `/api/desk`, `/api/pulse`, `/api/equity` and `/api/market_read`; the time is the account read's `asOf`, shown once
beside the headline and in each stat's hover.

- **First block (the answer):** headline "$98,563, down $156 today. Nothing needs you. 2 to watch." with "Alpaca paper · as of 12:00 IL" (the one place the account's as-of shows; `EQ` and `POS` carry none)
  (never "nothing needs you" before the orders, activity and job records have loaded), then at most three takeaways with
  source chips: the day against the prior close (and a T-bill day when `/api/market_read` rates are served), the book
  (only a loss limit already passed; headroom is the drawdown stat's line), and the first thing that needs the owner, else the first watched. Pills:
  Strategies (`#research/strategies`), Orders (`#trades`), System health (`#system/health`).
- **Stat strip (5):** Equity (delta against the prior close, sparkline), Day P&L (to `#trades/journal`), Invested (to the
  positions), Cash, and the closest sleeve's drawdown against its kill with a meter (paused sleeves left out and counted, `killRanking`, the same on Research; amber from half the kill used; links to
  that sleeve on Research). That cell is named for the strategy ("Credit filter drawdown") and says "not the account"; Invested (#3612) is the served risk exposure without the treasury buffer fund (`accounts.alpaca_strategy.invested`, never summed from the positions): "$59,852" at risk with "$16,488 in T-bills (BIL) · $76,340 gross" beside it, a dash with the served reason when unread; Alpaca paper only (#3063). Every cell shows basis and as-of in its hover; an unserved field is a dash with its reason.
- **Two columns:** the equity panel (`EQ`, below) beside one card. **"Needs you" is only an owner action** (owner, 2026-11-11; AGENTS.md "Owner decisions"):
  a credential or paid-plan error, said with its action; hidden when none. What the bot handles (stops, loss limits, gaps, stale prices,
  failing jobs, held news) is **"Watching · N"**, the one status word on every page (System's table is "Watching" too) and each item's one home on the Desk (no takeaway repeats it): one plain sentence each, 3 lines then "N more", no ATR or "trader pass" (`plainEntry`). Under it one chip, "Next Mon 16:30 IL · 2 orders →", to the plan on Trades, then two panels (2026-11-24 audit, batch 2, #3612). **April test** (`D.aprilTest`, ADR 0025; `aprilTestBody`, the one component Research's road to real money shows too): a plain sentence (`D.aprilReading`: "on track", "not yet" (fill NAV not above zero), "cannot finish in time", "met" or "unread" and why) over four stat cells from etf-sma-trend's served `forward_fill` (actual value since its first day, with `vs_tbills.excess`), sessions of 126 and clean weeks of the served `reconciliation.target` (each with a meter; `/api/system?view=sources`), and days to 2027-04-01; no served input is a dash with its reason, never a guess; it links to the strategy. ADR 0041's return band is not served yet, so the foot line says so (the band's cuts are not stored in code the service reads, #3612); no threshold is copied into the page. **Strategies** (`D.strategyRows`): one row per trading strategy from `alphas`: name (opens its Research drawer), value (`sleeve_dollars` NAV), day (`today_pl`), return beside its declared benchmark and the T-bills over the same sessions (`D.returnBeside`, `besideHtml`: "+2.1% SPY +3.4% · T-bills +0.9%", served, no difference), drawdown against its loss limit (the stat strip's `killReading`, a meter, amber from half used) and one state (trading, on trial, paused on a venue, stopped); a missing cell is a dash with its reason; on a phone a card;
  the Desk never lists planned orders. **News:** its home is Markets (held stories marked; the service's score orders them). A served held-name alert
  (`intel.alerts`) is a Watching item, linking to `#markets/market-news`; with none, one chip "N stories on holdings →". An error kind of the last 24 h with no review is a Watching item too ("Unreviewed error (×2): …"), and System's sentence counts it; an open alert issue is not served (#3064).
- **Positions (`POS`):** one compact table: Position (logo or grey monogram, ticker, name; only a short carries a "Short" tag, a long-only desk says no "Long"), Size (value, quantity), P&L ($, %),
  Strategy (a bought-but-vetoed AI idea says "vetoed · 25% size", ADR 0035; a Kalshi demo row has a demo chip), exit plan; top 8 by value, "Show all 12" (the `button` helper, `sm`). A row opens the shared drawer (`subject.js`). "All details" keeps
  the full table. "Show more" keeps net exposure, the exposure table, venues, accounts and the "Export CSV" line: the strategies table covers strategies, not asset classes or other accounts.
- **Widths:** 1440 and 1024: the layout above, strip five across. Below 1024 one column (answer, stats, Needs you and Next, chart,
  positions); at 375 two-across stats, a row is position left, P&L over size right, exit plan under, 44 px controls, the first screen answers the question. "All details" has no pixel widths: low-priority columns
  give way by panel width (1520, 1180 px), below 900 px each position is a card of labelled pairs.
- **Equity ranges (`EQ`, #2982; owner 2026-11-17):** TradingView's range buttons 1D 1W 1M 3M All over one chart, and the broker selector (Alpaca paper, OKX, Bybit, Kalshi demo, or a labelled Total); the default is 1M (All for the total; the desk rebalances daily, so a day is one flat line) and the choice is `?eq=<account>.<range>` in the address, the default leaving no mark. 1M, 3M and All draw one bar per UTC day (the last recorded read of the day, then the latest read) from the account's first recorded day: nothing is back-filled or interpolated, and a day with no read is a gap. Under the chart one line names the account (paper or demo money), its first recorded day and the change without the marked flows; Alpaca's deposits and journals (`cashflow`) and any daily step of 20% or more (a reset or deposit; the server cannot tell which) are circles on the chart and left out of the change. Total adds the accounts that have bars, on the days all have one, and names each with its first day and any it leaves out and why (no history yet, or its read failed: then no total); it never adds the Kalshi paper book (a simulation) or the Binance testnet; it has no 1D. An account with no stored history says so and why; the desk records its reads from the first day it has one. First phone screen: the chart and its buttons stay on the Desk's second screen; the answer line is unchanged. Cut: no second chart, no second page; Trades' Journal links here. **Return line (#3612):** between the buttons and the chart, the range's served `change_return` beside SPY and T-bills over the same days ("Return +2.1% · SPY +3.4% · T-bills +0.4%"; all time adds "since 3 Oct", the first funded day); a part the API could not give is a dash, its reason in the hover; 1D, 1W and the demo accounts serve none and show none.
- **States:** an unread account says "Account figures unavailable" with dashes in the strip; empty says "No open positions"
  and "Nothing planned"; a stale or failed read turns the as-of amber; a failed list says so on the side card.
- **Cut list (moved, nothing deleted):** strategies and the AI analyst view to Research (`#research/strategies`,
  `#research/ai-analyst`); the plan, orders, fills and bot activity to the Trades blotter (`#trades`); closed trades to the Journal
  (`#trades/journal`); the briefing's risk inputs and account detail to System (`#system/briefing`); mood to Markets. Old `#desk/...` links
  redirect. The drawer reads the row's position object (`M.allPositions`), so a position shows one P&L everywhere.

### Markets: "What changed and what does it mean for us?"

Pattern: Perplexity Finance's index row and Market Summary; ours is better because each headline is the desk's own analyst and
says what it means for the book. Fields: `/api/market_read` (`mood`, `regime`, `gauges.vix`, `today.leanings`,
`today.catalysts`, `session_summary.analyst.points`), `/api/desk` (`intel.calendar`, `cross_venue.rows`), `/api/bars` (daily closes).

- **First line (analyst-first, owner 2026-11-11, #2217):** the page opens with the analyst's call, not tiles: who and when
  (amber when older), its headline and summary, one grey line that its figures are as of that time with the regime score then
  and now and the served move (`today.analyst_regime`; never "has not moved" without both numbers), then "Why": one step per served point with the sources it cites (https link, outlet,
  time, "old story" past 72 h, or "No source is cited"; numbered 1, 2, 3 in the order shown, never the brief's own numbers with gaps) and the desk actions naming the same ticker (plan changes in words,
  "Added to / Dropped from the plan", never bare +/−; the mood's for-our-book line). Unlinked actions follow once. No brief:
  the rules read stands in and says so. Match: Perplexity's cited answer; ours links each reason to its trade. Cut: the old
  answer block, the Today panel (MKT) and its "Since this analyst read" line. Frame (#2606): the call sits in the answer card, text at 80 characters, the summary two lines until tapped, each reason one row (title, first line, source count, "desk acted") that opens for its text, sources and actions.
- **Index strip (statStrip, five cells like every other page):** SPY, QQQ, BTC, VIX and the risk regime: price and change from one basis, dated (`today_price`, `today_session`: "11 Nov session", "vs prior close", 24h),
  the price source and as-of, a sparkline. The change is the read's own `today_pct` (a `stale` basis is not shown as today);
  else Coinbase 24h for BTC; else the last two daily bars. A rise in VIX is red. The regime cell's basis is "N pts from" the nearest line, or "N pts past the risk-off line" once beyond it. The value links to the position on Desk. The fifth cell is
  the regime (round 2, 2026-11-09): its score, its label, the change against the prior read and the points to the nearest flip
  (`regime.score`, `label`, `score_prev`, `threshold_distance`); it links to the regime panel (`RGM`). The answer block's
  first takeaway names the shape of the tape ("Split tape: SPY and QQQ down while BTC up"); the strip holds the numbers.
- **First screen (first view, #1783), each zone a panel with a mnemonic:**
  - **RGM Risk regime:** its sentence, "Mood agrees." (amber "Mood disagrees: <stance>.") and a chart 132 units tall. **DRV Market state:** the one panel for what the market is doing:
    every input once (VIX, VIX term, credit, breadth, small caps, rates, dollar, gold, oil, bitcoin, put/call, CNN and crypto fear
    and greed, funding, open interest), each with its value, direction (risk-on, risk-off, neutral), points in the regime score
    or "not scored", past-year bar and as-of. The scored inputs lead and the table's total row prints the sum of their printed points (the
    one verdict: score and label); the inputs only watched sit under one line. The mood's one-line gloss sits above the table
    (not with no brief: the call is that headline); "Trades on" (`/api/macro` drivers), our book, conviction and VIX fold below.
  - **CAL Release calendar:** the next three releases with held exposure and schedule provenance; the rest of the 7 days under one line.
  - **SECT Sectors:** one table, 1D / 1W / 1M / RS side by side, sortable, a figure only when its metric is ok; an amber line when the sectors' latest session is behind SPY's observed session (DA-BAR-LAG, #2219). Dates read "11 Nov", never the raw ISO day.
  - **MOV Regular-session movers** (under Show more): top verified moves with price, 1D and after hours. **New listings** (#3059, `intel.new_listings`, after MOV; no rows, no panel): symbol, name, price, the first-day move in words against its basis ("+42.4% vs $83.00 offer" or "+6.0% vs today's open", percent as served, never a daily change), dollar volume, headline when found.
  - **Cut (2026-11-24, trader-lens audit, #3612):** VOL Volatility (options are parked, ADR 0037, and the panel called itself "simulation, not evidence"), Polymarket legs, tracked (Polymarket is data only) and the Venue comparison's Tokenized Overnight tab (the tokenized-gap sleeve is not owner-mandated, #2915). Only Markets read them; no route is deleted here (the cleanup is an issue).
- **Figures and text (2026-11-24, #3612):** the regime score prints through one formatter (strip, headline, chart and the table's
  total: "−100", never "−99.9" beside it; the total's hover keeps the exact sum). The VIX move is "+0.60 pts" with its basis
  ("13 Nov close vs prior", "vs prior close" intraday); while the VIX quote source (`cboe_quotes`) has failed it is the last close,
  uncoloured and amber, "quote failed". No score change reads "unchanged since the 12 Nov session", a move "−4 pts since ...".
  Sectors read "Technology · XLK", never the fund's long name. One spelling of a window per sentence ("20-day", not also "20d").
  No heading above the strip.
- **For our book (2026-11-24):** under the call one grey line from served `mood.for_us`: the symbols sharing a sentence, each with
  the strategies that hold it now, else "traded by"; nothing served, no line. The fold "For our book, and how to read these
  numbers" under Market state opens with the page (it sits below the first screen). RGM chart: the last 90 days of the served
  score history with the two zones shaded; a shorter history says "History since 03 Nov" (a daily 90-day series: batch 3, #3612).
  Implied odds: a question whose day has passed (its own date; a month alone is never guessed) and a Fed meeting whose market
  has closed are hidden and counted in one muted line; each row shows when its forecast was written.
- **Show more (one disclosure, no fold inside it):** implied odds, movers, then lazily the yield curve, news, prices, venues. Cut
  (2026-11-13): the second answer block, which repeated the call, strip, regime and calendar. Sources stay one chip at the end. No hard-coded "method notes" or "proofs" fold: a note states only what a
  served field says.
- **Widths:** 1440 and 1024 (each fact once, 2026-11-13): the call, the strip, then RGM beside DRV (2:3) and CAL beside SECT;
  one column under 1024 px. 375: one column, the strip two by two, Market state in two-line rows; the answer and the strip are the first screen (#2142 c).
- **States:** empty shows dashes on the strip (the reason in the hover), "No market read is served yet" and "No scheduled release in the next seven days".
- **Number rules (#2835):** one close per symbol and session, the consolidated tape's
  (the chart's bar); the tile names its feed from the payload and an IEX price only when it is intraday. "Conviction" means only the regime's lean strength. An empty, all-zero or out-of-window result (a reading past its window) is one muted line saying what is missing and since when, never a table or a column of dashes. A forecast 30 points or more from both venues is labelled "far from the market" with its age.
- **Cut list (consolidation, 2026-11-09; every move is listed in the PR):** the "Next" panel (now the answer's third takeaway and
  CAL); the sector period selector (all four horizons show); the Market mood panel (stance badge, "turned from") and the "Readings
  behind the mood" panel (both into Market state; the mood's headline is the gloss); "What drives the regime" (Market state); the
  Show-more Analyst read fold (Today); the "Pulling it down / Holding it up" clause of the regime sentence (the table's points);
  the Market Structure audit proofs (they named Nelson-Siegel and BAA10Y weights the code does not have). The release calendar
  joins the market read's catalysts to the desk calendar by minute and normalised label, so near-duplicate rows are one row.
  The instrument table's "Held → planned" column is one link to Trades (the plan's home).
  `tape.js` is deleted: #1684 removed its only caller.

### Trades: "Did the broker do what we expected?"

Pattern: Bloomberg's blotter, without its density of columns. Fields: `/api/desk` (plan, orders), `/api/list?kind=fills`, `kind=activity`,
`kind=trades`.

- **First screen (v3, phase 2):** an `answer` (headline: the last session's outcome and what is next, "Last US session 16:30 IL: 2 of 2
  filled; next 03 Nov 16:30 IL: 2 planned."; a crypto plan `waiting_baseline` is one clause ("Crypto is waiting for its Bybit baseline; …"), never a failed Alpaca read; takeaways: the fill cost against the market mid and any unfilled Kalshi bid, each with its
  source chip; pills Costs, Journal), then a `statStrip` of five figures: Orders working (with the planned count: one count of planned rows; the headline says how many are in the next session and how many later), Fills today,
  Fill rate (last session, filled of attempted), Slippage vs mid (the Alpaca venue's served median over its latest recorded fills, `venues[].quality`, the answer line's number; positive is cost) and
  Fees today. A figure with no source is a dash with the reason in plain text under it (`showWhy`) and in its hover. Fill rate is the latest session that sent orders. Every figure names its base and start day (fill cost since a day, slippage "Alpaca median since a day, n=N of the latest M fills"). The plan carries no price, so slippage "against plan"
  is not shown; price vs mid is the served measure.
- **Blotter (`TRD`, "Orders and fills"):** the plan, working orders, fills (partials folded) and refused or cancelled orders in one table
  with one status filter (All, Working, Filled, Rejected, each counted). Still to happen first, soonest on top; then what happened, newest
  first. First 6 rows, "Show N more"; "Plan context" and "How fills are measured" (with the venues link) are folds. The status filter's "Pending" is planned plus working; the header names the filled count ("25 latest of 77") and a realized line the ledger's realized P&L (`ledger.realized_pnl`, FIFO round trips) with its start day and count, never a sum of the rows loaded. A plan row that flips a position (long to short) says what happens: sell N at the open to go flat, the short opens at the close auction, each strategy's target and the net. Israel time with ET beneath; a filled row has
  its strategy (the one rule the Journal and Research use, `ui-contract.md` "Strategy orders and fills"; a fill no sleeve owns reads "Unattributed" or "Reconcile, no strategy", never a strategy name), price against the mid, realized P&L and a tap to the decision. Columns are fluid (no pixel widths); on a phone each row is two lines (symbol, side, size, price; then time, strategy, vs mid, P&L, status) and every control is 44 px. Activity is these rows (errors are System's); closed
  trades are the Journal's (`JRN`, by day). `COST` is the Costs segment: its own first line (median fill vs the mid, measured fills, test orders vs the assumed bp; never the Today headline) and a strip of those figures, no P10 to P99; unknown is a dash with its reason, never "$0.00 realized, n=0" or "0% of volume" with no fill. No hard-coded method notes. Budget: Page budgets. Journal (#2213, "What did we close, what did it cost, worse than the backtests assumed?"): first line the month's positions, net and costs vs the assumed bp; then the calendar and one list: closed positions, fills, Costs; detail in `docs/product/ui-contract.md`. A one-line link under its answer ("Account equity since the first recorded day, by broker") opens `EQ` on the total, all time: the chart lives only on the Desk.

### Research: "Is the strategy holding up?"

Pattern: TradingView's strategy list with one row per strategy; everything else is one tap away in the shared drawer
(`subject.js`). Fields: `/api/desk` (`alphas`), `/api/market_read` (`rates`, the T-bill), `/api/research`.

- **First line (v3 `answer`):** what trades and how it sits against its backtest (for example "Live: <n> PASS, <n> INCUBATE (<n> more paused, not counted); all inside backtest range (…)."), its as-of beside it. At most three takeaways: the best and worst live sleeve against T-bills (pp), the sleeve closest to its kill ("X of Y, N% used", amber from 50%), and owner decisions waiting (amber). Then the AI lens's bias check across tracked names. One follow-up: Saved experiments (the strategies table and its real-money line sit right under the block; `SLV` carries no as-of of its own).
- **Stat strip (RSC figures), quant first (2026-11-24 audit, #3612):** live sleeves (PASS / on trial; the verdict reads "on trial", the Glossary's INCUBATE, which `terms.js` keeps out of visible copy), the April-test return (etf-sma-trend's fill-NAV result, `D.candidateRecord`, with sessions of 126 and Δ vs T-bills in pp from the served `alphas[].vs_tbills`; never an equal-weighted mean of sleeves), the account (served Alpaca paper equity and its day change, and its return since the first funded day from `/api/equity` all time; the Desk is its home), worst drawdown vs kill with a meter, decisions waiting. No trial count or dev DSR in the strip (they stay on the experiments). Served fields only; an unserved cell is a dash with its reason. Panel mnemonics: `SLV` sleeves (the one sleeve monitor), `GATE` experiments and owner decisions, `AI` AI record.
- **Sleeves:** one detailed table showing what each sleeve trades, why, its record, and its next action without hidden or cut text at 375, 768, 1024, 1440 or 1920 px (#1780). From 768 to 1099 px "What it trades" sits under the name; on a phone a sleeve is a card (name and verdict; record and drawdown with its meter; next action; a reason clamped to three lines with "Show more") (#2142 c). Seven columns: Name, Verdict, What it trades, Why, Record (the return beside its declared benchmark and T-bills over the same sessions, `besideHtml`, with the forward-curve sparkline when one is served), Drawdown / kill (with a meter, amber from 50% of the kill; the Desk's `killReading`: the served `used`, or the live estimate when higher), Next action. This is the only sleeve list on the page: a row's name opens the drawer, and the row opens as the strategy sheet (below; venues, structure, backtest, forward record, "Orders and fills", gate and the road to real money under its "More"). The road to real money stands once under the table: the April test panel (the Desk's component, `aprilTestBody`), then the seven-precondition checklist. The dollar line (#3009, Alpaca strategy sleeves; `/api/desk` `sleeve_dollars`, fields in [UI payload contract](ui-contract.md#served-once-2030)) reads "allocation $34,154.58 + realized $120.40 + unrealized $310.22 − fees $1.10 = NAV $34,584.10", its fill count and `as_of` beside it; a non-null `identity_gap` shows as "differs from the fill NAV by $x" in amber, a `partial` line names its unmarked symbols and shows no NAV, and an `{error}` is a dash with its reason.
- **AI sleeves are strategies (#3008):** `ai-ideas` (ADR 0035) and `ai-ratings` (ADR 0038) are rows like any sleeve (state `AI`, badge "AI PAPER"; Record is a return, drawdown negative-is-down against its kill, each fact with its `as_of`, #2766). **`ai-ratings` is parked** (owner 2026-11-22, `AI_RATINGS_TRADE` 0): it plans no target and holds nothing; with no ratings served its row says "no ratings received"; the asset drawer's "What the sleeve does" says it is off and keeps the would-be sentence; its detail keeps the stops and the newest weekly rebalance (exits, held-back names), "model view, not advice; paper only". `ai-ideas` counts "closed" ideas, not sessions, and its return is net P&L over today's budget, its dollars as one identity in the detail. Their trades sit only under the row (`ai-strategy.js`: ideas with a total equal to `forward.usd.realized`; holdings and fill NAV); the scorecard (closed ideas from `ai_ideas.scorecard.all`, hit rate, alpha vs SPY, vs T-bills) is the analyst's quality, in its fold. One filter menu ("Show": all, a verdict or a venue, one at a time) replaces the chips; the `v` key still cycles venues. Shadow and research edges collapse under one line. "Why" is a one-line thesis (first clause, no citations, 72 characters), the whole hypothesis opens under it; "Real money: N of 7 met" is one fold; its Record is etf-sma-trend's available fill sessions, the one rule of the April test (`D.candidateRecord`, #3535).
- **Strategy sheet (#3686, `#research/sleeve:<id>`; no new page):** "Is this strategy doing what its backtest said, and how close is it to its loss limit?" The opened row of a strategy with a fill record (not a scanner or AI row): one sentence (`D.sheetSentence`: actual value, sessions, the served `backtest.range.verdict`, share of the loss limit used; a paused or stopped strategy leads with that), four cells (actual value; place in the backtest range; loss limit used; benchmark with T-bills), two charts side by side from 1100 px: *Against its backtest* (`rangeChart`: actual value since its record began, dots at the last day for the served 5th percentile and median; the band over time waits for a served `backtest.envelope`) and *Against its loss limit* (planned value, the current loss limit, planned minus actual; "The limit reads planned value, not actual value"), then *What it costs and holds* (dollar line, real cost against assumed, allocation, pause); the rest folds under "More". An unserved figure is a dash with its reason; ADR 0041's band is not served, not drawn, and no threshold is stated. Fields: [ui-contract](ui-contract.md#served-once-2030).
- **Paused rows (#3473):** a sleeve with a served `paused` (`M.isPaused`: an owner pause, per venue) shows a `PAUSED` badge (its verdict in the note) and the next action "Paused by the owner <date>: <reason>", ahead of "N orders planned"; the first line counts it as paused, never live. A pause limited to a venue (`plan.value.limits.sleeve_pauses[id].venue`) while `settings.env.CRYPTO_VENUE` moves the sleeve to a demo spot venue reads "Paused on Alpaca · trading on Bybit demo" on a trading row, with no PAUSED tag and counted live (`M.pauseWhere`, one rule with Settings). **T-bill comparison (#3535):** Record's "vs T-bills" is the served `alphas[].vs_tbills` (fill return, cash accrued over the same days, excess in pp, days, as-of) or its reason; the browser never multiplies the latest yield by elapsed time. **Benchmark (#3612):** `alphas[].vs_benchmark` is the strategy's own return beside its declared benchmark's (SPY, a fund) over the same matched sessions; `EW` or a sentence is null with the served reason (the drawer's "Against its benchmark" row says it); no difference is shown, none is served. `backtest.expected` is a cumulative return on the model's dates, not the fill record's, so no chart draws it. **What's next (#3612, under the table):** `/api/research` `whats_next`, soonest first as served: date, experiment, event (window opens, window closes, one look), phase; the first six rows show, the rest fold under "N more"; dates only, never a result; an unserved calendar is a dash with its reason.
- **Collapsed, one line each:** Quant Desk ratings (`#research/ratings`, `RTG`; its note is the name count and replaces the
  experiments' verdict count to keep the budget; fields in `ui-contract.md`), Owner decisions (the `/api/research` `owner_decisions` projection, "N waiting" in amber, shown only while a record waits: none today, the superseded #321 record is filtered out; retiring it is #2595),
  Rejected ideas (#3093: the funnel from registered to trading, then every FAIL with the gate that stopped it and its first served reason; no date, none is served; a record, never a balance or a promise), Saved experiments (stage menu; each opens on one plain verdict line from the served verdict and reasons), AI analyst (its work, scorecard included; no trades). `#research/sleeve:<id>` opens that sleeve row; the old `#research/strategies` lands on it.
- **Cut list (consolidation, 2026-11-09):** "Full sleeve records" and "Strategies and the road to real money" (both into the sleeve
  monitor's row detail), the AI analyst's "Today's brief" (Markets, Today), the page's own distance-to-kill calculator
  (`sleeveRisk`; the Desk's `killReading`), the AI record's second count of ideas, and the "How the numbers are tested" proofs
  (formulas the code does not compute).

### System: "Is everything healthy?"

Pattern: a status page. Fields: `/api/system`, `/api/pulse`, `/api/list?kind=activity`.
- **First screen (2026-11-11):** "Is the desk healthy, trading, and is anything wrong?" One plain `answer` sentence ("Healthy and trading. All 23
  jobs are on time and nothing needs you."); "Needs you" only for a credential (the owner acts only on real money, credentials, paid plans, a
  safety rule); "trading" needs a bot beat under 5 min. Takeaways say what is wrong and what the desk does. `statStrip`: Jobs on time, Errors
  24 h, Venues connected (its basis names each venue not connected: "Bybit not read", `connected_why`), Books match broker, Bot last seen. `JOB` Watching (2026-11-25, #3612): the one job table, split by the served `critical` flag into Trading-critical, then Recorders and support (a row without the flag is "Not classified", never critical, never dropped); each group's header says `ok` or "N need attention"; late or failing rows (job, last run, state, why, a "Needs you" badge) are tinted and barred in their state colour, worst first, and the on-time rows sit behind one "N on time" disclosure (runs, next run); sources and price feeds not on time follow under "Data sources and price feeds" (each item once, the headline only counts them) beside `SYS`
  Errors; `VEN` Venues is one fold with "N of M connected" (open when one is down: read time p50/p95 over 1 h, timeouts and errors over 24 h from `/api/system.venues`). A stale source is amber until it is 1.5 times past its limit, then red.
- **Folded:** Data sources (`#system/mainnet`), Processes and deploy (`#system/machine`: live commit,
  running since, memory, disk; process mode and, split, the web restarts from `resources.process`, else "unknown"), Reconciliation (`REC`), Orders, fills and fees by venue, Decision
  log. Fields: `docs/product/ui-contract.md` "System page".
- **Risk and account detail (#2025):** `statStrip` cells (`accountFigures`), as-of and source in each hover: Account equity, Cash,
  Invested, Day P&L; in the open detail Closest loss limit, Next orders, Risk (paper). Detail lines are bases; breakdowns stay folded.
- **Wiki (#2053):** third System segment (`#system/wiki`, code `WIKI`; no sixth tab): "Where is it explained?" as a Perplexity-style
  answer page. First line "N wiki pages, read straight from the repo's docs/wiki." + newest edit, then prose at `--lh-prose`. Source
  `GET /api/wiki` (the repo's own files); list left from 768 px (a fluid 12-16rem column), wrapped 44 px chips on a phone; tables wrap their cells, and stack as labelled cards when the doc column is under 44rem (never sideways); prose holds 80ch, tables use the column; wiki links stay in the terminal. Cut: in-page search.

### Guest access (owner only, in the desk, #3256; the `/login` account page keeps identity, Sign out and the pointer "Guest links are in the desk: Settings → Guest access."): "Who can read the desk, and until when?"
A dialog owned by the shell (`guests.js`, `#guests`), so a new password survives page refreshes. Opens in one tap from the brand menu ("Guest access", beside Sign out, phone and desktop) and from a Settings panel of the same name; both exist only when `GET /auth/session` says `role: owner`: viewers and guests never see them and the backend refuses them anyway. Answer line "N guest logins active of 20. As of <time> UTC." (`GET /auth/guests`); "Who is it for?" and "Create 24-hour guest login"; the new username and password once, with Copy, "Copy invite link" (`<origin>/login#guest=user:password`) and "Shown once" (Done clears them; never stored); active guests (label, username, expires in, sessions, Revoke with an in-page confirm, never `confirm()`); the last 10 audit rows (no client address); a cap shows its wait. Mechanics: `docs/operations/auth.md` "Guest logins". Cut: per-guest page limits, other lifetimes, sending credentials (the link is copied, never sent from here). The invite-link sign-in stays on `/login` (`login-invite.js`): the fragment is cleared on load and signs the guest in once.

## Rules for every page
- **One home per fact.** Positions and P&L live on Desk, the edges' records on Research, prices and the market read
  on Markets, the plan, orders and fills on Trades. Other pages may link to it with a one-line chip, never
  repeat it.
- **Length.** Titles are at most 3 words. Table cells hold at most about 60 characters, truncated with an ellipsis and the full text in `title`/tooltip. Prose
  longer than 2 lines appears only in an opened row (for example Markets' "Full read") and in the chart drawer. No sentences in chips.
- **No overlap, no overflow.** Every text container sets `min-width: 0` and `overflow-wrap: anywhere` or
  ellipsis. Check 375, 1024, 1440 and 1920 px: no page scroll, no block scrolling sideways, no overlap.
- **Widths.** Fluid `clamp()` type and spacing (body 13 px to 1024 px, 15 px at 2560); one column to `--page-max` 1920 px; text 80
  characters; grids `auto-fit`; 44 px touch targets; safe areas; chrome under 120 px; drawers full screen below 1024 px.
- **Numbers.** Tabular numerals, right-aligned. P&L is signed and colored; everything else is neutral. Kalshi
  prices are in ¢. Times are Israel time with ET beside them where US hours matter.
- **Plain words.** Owner copy says what `terms.js` maps; `terms-test.mjs` bans the jargon and raw ids on every page.
- **Charts.** Use price charts (candles or lines from Lightweight Charts), not bar charts. Sparklines are allowed inline in tables. Drawer OHLC and volume stay
  as the served history snapshot; separately timestamped quotes update the quote header, never create or reshape candles or volume. The OHLC legend's percent is
  the bar against the previous bar's close and says so ("vs prior bar"). The snapshot may contain an in-progress source bar; it does not guarantee completed
  bars. Failed/stale quote reads keep their own label. Colours (`chart-theme.js`, read from the tokens, so both themes): candles and volume `--up` #22ab94 / `--down` #f7525f
  (volume 35%), entry light grey, stop amber, target and our fills cyan, the model violet, a holdout curve `--chart-holdout`, on a true-black pane.
- **Honesty.** Only real accounts show money in the header. The simulation is labelled wherever it appears. A

## Design system v3 (2026-11-09, #2006)

Source of truth for tokens and components: `terminal/static/theme.css` (look) and `terminal/static/v2-ui.js` (markup; its
header comment lists every signature). Pages build from these and never add a one-off colour, size or spacing. Phase-2
page engineers use only what is below; a missing component is a request to the owner of the shared files, not a local copy.

**Tokens.** Surfaces from a true-black page: `--bg` #000, `--panel` / `--surface-1`, `--panel-2` / `--surface-2` (the soft
answer block, dialogs), `--panel-3`; hairlines `--sep` (rules inside surfaces) and `--line` / `--line-2` (strong rules);
fills `--fill-1`, `--fill-2` for hover and active. Text `--text`, `--text-2`, `--muted`. Meaning colours: `--up` #22ab94 and
`--down` #f7525f (TradingView), `--amber` (attention), `--cyan` (links, focus, source chips). Type: `--sans` Inter, `--num`
JetBrains Mono; sizes `--t-0` 12, `--t-1` 13, `--t-2` 15, `--t-3` 22 (fluid `clamp()` from 1024 px); `--lh-prose` 1.6 for prose only. Space `--sp-1..8`
(2 to 48 px, the larger steps fluid), radii `--r-xs` 4, `--r-sm` 6, `--r-md` 8 (data panel), `--r-lg` 14 (soft surface), controls `--ctl-sm` 28 and
`--ctl-md` 36, `--tap` 44. Motion `--dur-1..3` (120 to 250 ms) with `--ease-out`; `prefers-reduced-motion` makes them 1 ms.
The light theme (`html[data-theme="light"]`) overrides the same tokens (#3494: every `v2.css` surface reads a token; `--up` and `--down` are 4.5:1 as text there).
Both charts draw from one palette (`chart-theme.js`, 15 colours, each a `theme.css` token read when the chart is drawn, so they follow the theme) and the tokens `--chart-grid`, `--chart-rule`, `--chart-model`, `--chart-holdout`; a chart module holds no colour literal.

**Components** (HTML-string helpers; text arguments are escaped, `value` and `html` arguments are not):

| Helper | Use |
|---|---|
| `answer({headline, asof, asofTitle, stale, takeaways, sources, follow, lens})` | The first thing on a page; `lens` is the AI lens (`aiLens`, item 3). `headline` one sentence with the key number; `takeaways` at most 3 `{text, tone, href, cites, title}` (what changed, what it means for the book, what needs you); `sources` `[{label, href, asof}]` numbered 1..n, a takeaway cites by number; `follow` at most 3 `{label, href}` pills to the detail. Pass `stale: true` and the as-of turns amber. |
| `statStrip(items, {label})` | One row of key figures. Item `{key, label, value, tone, delta, basis, asof, href, spark, meter, warn, why, title}`. `delta(value, text, basis)` builds the change line (tone from the sign). Empty `value` renders a dash and puts `why` in the hover. 5 across from 1024 px, 3 then 2 below. |
| `panel(title, body, {mn, asof, stale, tag, tools, id, cls})` | A data zone with its header strip: mnemonic (`mn`, a code from `workspace.js` FUNCTIONS), title, tag, the panel's own as-of, tools. |
| `button(label, {variant, size, icon, kbd, href, attrs, title, disabled, loading, pressed, iconOnly, cls})` | Variants `primary` (inverted), `secondary` (default), `ghost`, `danger`; sizes `sm` 28 px, `md` 36 px (44 px hit area on touch). One to three words, never a sentence. `attrs` carries data attributes. |
| `segmented(name, options, current, {label, links, size})` | The one segmented control: range, view and account switches (1D, 1W, 1M): `size: 'sm'` in a panel header or beside a chart. One click handler covers every `.seg-ctl` button on a page; the old `seg` helper and `.vseg` are gone. |
| `kbd(...keys)`, `icon(name)` | A keycap; an inline icon (`arrow`, `external`, `refresh`, `close`, `search`, `chevron`). |
| `sourceChips(sources, {only})`, `followUps(items)` | The numbered `[1]` chips and the "go deeper" pills used by `answer`; usable alone. |
| `commandRow`, `W.FUNCTIONS`, `W.fuzzyScore`, `W.matchCommands`, `W.commandResults` | The command bar. |

**Command bar.** `/` or Ctrl+K (Cmd+K) opens it from anywhere; the field is a prompt (`>`). With no query it lists the
function codes, then every record. A code and Enter opens its page: `DESK`, `POS`, `EQ`, `RISK`, `MKT`, `TRD`, `FILLS`,
`COST`, `JRN`, `RSC`, `SYS`, `SET`, and each panel's own code: `JOB` and `REC` (System), `SLV`, `GATE` and `AI` (Research), `RGM`, `DRV`, `CAL`, `SECT` and `MOV` (Markets). A panel code deep-links to its panel (a section target, so it scrolls and flashes rather than opening a record). A ticker finds its position (Enter opens its drawer), strategy, market or order.
Matching is exact code, then prefix, then substring, then in-order letters ("esa" finds `etf-sma-trend`); arrows move, Enter
opens, Esc closes, the category pills narrow it. A new page adds its codes to `FUNCTIONS` and uses the same code as its
panel's `mn`, so the header strip teaches the keyboard. Typed tickers resolve only to records in the loaded data.

**Shell.** One top bar: brand, five tabs (key numerals 1 to 5 from 1280 px; a bottom tab bar on phones), the command bar
(icon only below 1024 px), notifications, the Paper/Demo badge and the status dot. The footer shows the key hints
(`/` jump, `1-5` pages, `j` `k` move, `?` keys) where there is a keyboard.

**States.** Loading is a skeleton after 300 ms; empty says what to do next; stale turns the as-of amber; error says what
failed and how to fix it; a missing figure is a dash whose hover says why.

### Round 2 (2026-11-09, #2019)

What changed in the shared pieces, and the rules that follow:

- **Takeaways never restate the strip.** The strip holds the figures; a takeaway says what they mean (computed from served fields, absent when
  the read lacks them, never invented). Research drops its loss-limit takeaway for that reason; System names a failing item once, in its table.
- **Hover detail.** A stat cell carries `data-tip` (label, basis, as-of, `src` source, the reason when the value is a dash), shown by
  one floating tip on hover or keyboard focus (`motion.js mountTips`; Esc hides it). A cell without a link takes `tabindex="0"` so
  the tip is reachable without a pointer. The native `title` is gone from stat cells.
- **Number transitions.** A stat value carries `data-tick="<key>"`; `motion.js tickNumbers` rolls changed digits and tints the cell (never on
  first paint, none under `prefers-reduced-motion`).
- **Keyboard rows.** `j` and `k` move a visible cursor (a fill and a cyan edge) down any table whose rows carry `data-id`,
  `data-pos` or `data-row-subject`; Enter opens the row (a position or an asset's drawer, an expanding row). A fills row
  carries `data-row-subject="asset:<venue>|<symbol>"` and an order-unique `id`; a click on its plain text opens the same drawer.
- **The drawer is a security page.** Header: venue, symbol, "Held by <strategy>", last price and change. One mark and one prior-close
  basis per screen (#2355): a held US position outside regular hours shows the broker mark, the figure Value and Today use, "vs 11 Nov
  close" (the last finished session); a quote hours old says "Last trade <time>" and is not coloured. The exit line is "Sell level · 2%
  below 150d avg". The panel never fades (always opaque). Under it the key-figure strip
  (`drawerStats`, a compact stat strip): position, entry (with the last price), value, open P&L (with its percentage) and today; for a
  Kalshi position side and contracts, fill, mark, value and P&L. Then the timeframe control (the shared `segmented`, size sm), the chart
  with the bot's entries, exits and stops, and the side panel: what it is, the gate, stops and size, news and the record. One home per
  fact: the side panel no longer repeats side, quantity, entry, last, value or P&L. A strategy or a name we do not hold has no strip.
- **Command bar.** With no query the last five commands opened come first ("recent"; a record that is no longer loaded is dropped), then
  every code, then the records. `?` lists every function code with the page it opens, in tab order. Recents live in the browser only
  (`desk.recent`).
- **Errors recover.** A failed Desk, Research or System read says what failed and offers `Retry now` (the `button` helper); System's
  "Ask" links are ghost buttons.

## Evidence workspace shell (#160)

Five pages (Desk, Markets, Trades, Research, System; routes `#page[/segment][/id]`) in the top bar, a bottom tab bar on phones (see
"Shell"); the active tab has `aria-current="page"`, every tab is keyboard reachable, the main region has one title. In-page section
jumps use rendered panels and never ask the backend for a chart or experiment named after a section.

**Find evidence** (`/`, Ctrl+K, Cmd+K) extends the command index with held positions and related owner and experiment links. It searches
records, not an AI service. A result shows its source, a separately named timestamp, mode and basis where known, and real related routes;
Research loads on first opening and its generation time is never called a run time. Missing or stale provenance stays explicit; a failed
source marks retained results as previously loaded, and a failed account adds no old positions. A rated stock is a "Desk view" record
(`/api/ratings`, loaded on opening); a typed ticker no record answers offers "Look up <TICKER>" (first for an uppercase ticker). Both open
the asset drawer through `openSubject` (#3316). Click selects, Enter or the primary link opens; arrows, Home/End and Esc work, focus stays in the modal and returns.

**Sources & times** (the footer disclosure) separates response receipt from source snapshots and failure time; an unknown time is
unavailable and freshness is never inferred from HTTP success or the heartbeat (source health lives on System). Its label counts failed
sources ("Sources · 2 failed"). A failed Research or System read shows a retry; a failed list read keeps its last good result with a failure notice, never an invented empty list.

## Decision evidence drilldown (#182)
On Trades, Today, the disclosure **Why the bot traded** opens a served Alpaca order reference or a supplied decision trace ID (`dt-...`;
Find evidence accepts `decision dt-...`, `dt-...` and `order <ref>` as an unverified lookup until the API answers). There is no decision
catalogue: a no-action or blocked evaluation needs its recorded trace ID, and the browser never derives an order reference or rebuilds a
rationale. The drawer keeps `#page/id` routing (other records use `evidence:<kind>:<id>`); Esc closes and restores focus, Tab stays inside,
back, forward and refresh keep the record, a late response never replaces a newer selection, and a 401 offers sign-in at `/login` with the
page fragment. Details lead with the latest recorded evaluation and reason, then the served inputs and constraints (each with source, unit
and time), the submission count, broker fill evidence and the later sleeve valuation (not causal trade P&L). Accepted submissions are never
called fills; fees show their basis; missing evidence is never zero or a past rationale.

## Machine text carries its provenance (ADR 0014, 2026-10-13)

Every piece of text a model wrote (the analyst's brief, ideas and reviews, the forecaster's theses, the AI brief) is
shown with its provenance beside it, in one line: which routine or job, the model, the run time (UTC and local) and
the prompt version (the short commit of `docs/routines/<name>.md` or `lab/desk/brief.py` that produced it). It is laid
out apart from computed facts and never restates a number the page already shows from data. A machine action (an
order, a stop, a kill, a routine post, a release, a restart) is one plain-language row in the activity log with its
source. Nothing a model wrote appears without this line; where the provenance is unknown it says "unknown", never
a guess. `design-review` checks this on every UI PR.

Today the line reads `<routine> · <model> · run <UTC day time> · <IL time> · prompt <commit>` (class `provenance`, below
the AI analyst header, the Markets analyst briefing, the Watch next disclosure and the chart drawer forecast).

Served fields (#889): every analyst document carries `model`, `prompt_version` and `at` at its top level as the routine
posted them (`lab/analyst/documents.py` `provenance`): `/api/desk` `brief`, `analyst.ideas` and `analyst.reviews`; each
forecast row and the forecaster's review carry `model`, `prompt_version` and their own time. A malformed value or none
is served as null; the frontend never infers one and renders null as "unknown".

### Markets: Sources (readings registry, #1648 A5)

Every reading in `/api/markets/sentiment` (`components`) and `market_read.sentiment` (`readings`, `mood.drivers`) carries
the same additive provenance, built once in `lab/data/readings.py`: `id` (canonical, unique per payload: `vix.level`,
`vix.term`, `putcall.equity`, `funding.btc`, `funding.eth`, `oi.btc`, `dominance.btc`, ...; `canonical_id` on `mood.drivers`
where `id` is the legacy key), `source_info` `{key, name, tier, url}` (drivers: `source` is the same object), `as_of`,
`state` (`ok` | `stale` | `missing` | `fallback`), `fallback_for` (why a stand-in served) and `served_from` (`live` |
`cache` | `snapshot`). Funding names the venue that served it: OKX (`okx_funding`, state `fallback`) when Binance refuses
the host. Legacy keys (`key`, `status`, string `source` on sentiment rows) are unchanged aliases until the UI moves. The
numbered source marks and the bottom source list read these fields; the UI never infers a source.
Regime: `conviction` replaces `dispersion` (alias kept); `threshold_distance.{risk_on,risk_off}` = `{threshold, pts}` with
`pts` the signed score move to reach it (+N up, -N down): "+N pts to reach +25".

### Markets rework and the sources rule (#1648 C5, C6)

- **Trend regime:** first line is one sentence from `threshold_distance` ("Risk-on since 30 Oct; flips to neutral if the
  score falls below +25 (15 pts away)"; "since" comes from `regime.score_history`, "or earlier" when the history starts
  inside the run). Then a line chart of the score with the two thresholds drawn and labelled (no dial).
- **Sources rule (every page):** a figure that uses a source carries a small mark "(n)" (`sources.js`); the page ends with
  one "Sources" list that numbers each source once, in first-use order: name, tier, newest `as_of` as an age, status
  (ok, stale, fallback for X, served from cache or snapshot) and how many figures use it. It is built client-side by
  de-duplicating the readings' `source_info`, never inferred. Desk, Trades, Research and System end with the same list (marks
  arrive as their payloads carry `source_info`). There are no per-section "Sources & method" dropdowns; the remaining
  "Method" notes explain computation only.

### What is this drawer and the AI analyst view (#1648 C7, C9, 2026-11-01)
- **One drawer, one open path.** A strategy or an asset opens the same drawer from Desk and from Research: any element with
  `data-subject="strategy:<id>"` or `"asset:<venue>|<symbol>"` (Desk strategy cards, Research "What is this" buttons, Held by and
  Holds now lists, position rows) is handled by `openSubject` in `v2.js`. `subject.js` builds the content.
- **First block "What is this"**: a one-line plain definition; what it is based on (what it trades, the signal, the universe, the
  benchmark; for an asset, the strategies that hold it); its experiment file `lab/experiments/<name>.toml`; its gate verdict
  (PASS trades automatically, INCUBATE a labelled 10%, FAIL does not trade, explore is not evidence), one phrase each.
- **Desk view** (#3316, a US stock or ETF, held or not; `GET /api/lookup` and `/api/earnings`) leads the asset drawer: the label "Model view, not advice; paper only.", what the sleeve does (`action.text`; parked says so first, then "Would do"), the rating (word, conviction, 12-month target, age), thesis, bear case, catalysts, next earnings, Held by, recent decisions (linked to the decision evidence). Each part shows its source and as-of; an unserved part is a dash with its reason; a failed read says what failed and offers Retry now. Headlines stay in News. Display only: no order or approve control. Cut: a crypto pair or Kalshi drawer has none.
- **Rate this now** (#2941 step D, owner 2026-11-23: at most 5 a day): for a stock outside the ratings book with no book rating, the Desk view's "On-demand rating" block (after the rating) offers the owner one button, `POST /api/lookup/rate`, with "<left> of <cap> left today (UTC); display only, never traded". While it runs the button is disabled ("Rating…, one model call, up to a minute"); a refusal (cap used, budget, no price history, contract broken) shows "Not rated: <reason>"; success re-reads the view. A stored on-demand rating shows to every reader under its own label ("On-demand rating: display only, outside the ratings book; the sleeve never trades it.") with word, conviction, target, age, thesis and bear case; it is never the Rating part or the action. An ineligible name tells the owner why as a dash. Viewers and guests get no button (`/auth/session` role), and the server refuses them anyway.
- **Asset order**: Desk view (stocks), What is this, chart with the bot entries, exits and stops, the position (size with units), Held by, News.
  **Strategy order**: What is this, gate, Holds now (assets with size and unit). A strategy drawer has no chart.
- Cut: the Owner fact in the position block (now Held by).
- **AI analyst (Research fold; one line on the Desk lens, `analystWork`)**: the first line says whether the analyst ran and what came of it ("Last run ... by <model>: 3 ideas, 1 filled,
  1 sized, 1 vetoed, quarter size"; a veto trades at 25% size, it never skips), or that it has not run and the next scheduled run from `analyst.runs.next_run_at` (job_runs, read-only).
  Then one table, one row per idea: the analyst said (idea, side, thesis), confidence, the bot did (Filled, Sized, Quarter size with the
  reason), the latest run of each job (analyst, brief, ideas), then its record (passes, position calls, forecast Brier, scorecard); its P&L and trades are under the strategy, linked. The old decision columns fold under
  "Full decision log".
