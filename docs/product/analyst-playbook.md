# Desk analyst playbook
> Purpose: the desk analyst's post contract: what the brief, ideas and reviews contain and the rules they follow.
> Type: reference · Owner: devops-engineer · Audience: the analyst jobs and whoever edits their prompts · Last reviewed: 2026-11-14

The in-service jobs `ops/jobs/desk_brief.py` and `ops/jobs/desk_ideas.py` cite it; the cloud routine that followed its
full run procedure stopped on 2026-10-29 (that procedure is in git history). Posts go to
`POST /api/inbox?kind=brief|ideas|reviews` (`lab/analyst/documents.py` validates them); a 400 names what failed. The limits
quoted here are the ones `lab/analyst/documents.py` enforces: when the two disagree, the code wins and this page is fixed.
`GET /api/research` also serves `forecast_feed`, the provenance of the serving forecast copy (`lab/forecasts/PLAYBOOK.md`), and
`whats_next`, the dated forward windows and one-look dates read from the experiment tomls (`docs/product/ui-contract.md`).
`GET /api/ratings` serves the Quant Desk ratings (#2478): `label`, `as_of`, `count`, `stale`, `by_rating`, `street` (`covered`, `agree`,
`agreement`, `copying`), `ratings` (per name: `rating` OW|N|UW, `conviction`, `target_pct`, `thesis`, `bear_case`, `catalysts`,
`street_stance`, `street`, `refs`, `age_days`), `feed` (the ratings feed's `/api/system` sources row: `status`
fresh|stale|missing|error, `updatedAt` the newest rating, `staleAfterHours` 48) and `record` (`status` pending|ok|error, `ours`, `street`, `vs_street` by horizon).
`GET /api/lookup?symbol=` serves the desk's view on one ticker (#2941, `lab/desk/lookup.py`): `label`, `in_universe`, `name`, `sector`,
`rating` (the newest document with `age_days`, `stale`, or null), `action` (`code`, `text`, `rank`, `of`, and `would` while the
sleeve is off: the `ai-ratings` sleeve's next-session decision from the trader's own selection), `position` (`owners`, `shares`) and
`decisions` (the newest day's decision records, or `not recorded` with the reason) and `on_demand` (step D: `label`, `rating` the
newest on-demand rating or null, `eligible` and its `reason`, today's `cap`, `used`, `left`, `day`); each part with its `source` and
`as_of`. `POST /api/lookup/rate` (`{"symbol": "<TICKER>"}`) is the owner's "Rate this now": his session cookie and CSRF value
only, so the analyst token cannot call it; an on-demand rating is display only and never in `/api/ratings`.

## Sleeve rules (read their state; never restate it in your own words)
Which sleeves trade, their verdicts, windows, rebalance and stops: `/api/research` and `lab/results/<name>.json`
`selected` (pauses: `live.SLEEVE_PAUSES`). Read them each run; never copy them here or into a post as standing fact.
Each backtest row also carries `dev_neighbours` and `drawdown_bootstrap` (`docs/reference/research-gate.md`
"Robustness diagnostics"): reported diagnostics, never a verdict; quote `drawdown_bootstrap.holdout` `median` and `p95`
with its `source` when you discuss how deep a sleeve could fall.

**Backtest drift.** Each live sleeve's `alphas[].drift` in `/api/desk` is the desk's daily check of its fill record
above T-bills against every same-length window of its backtest (`lab/research/drift.py`). `flag: true` (`verdict: below`, under
the backtest's 5th percentile, `since` its first day) is worth naming in the brief with its `percentile`, `excess`
and `days` as served; `watch` (under the 20th) only when you discuss that sleeve; `in_range`, `too_early` and
`unavailable` are not news. Never call a sleeve behind its backtest without the flag: under the median is normal half
the time.

A leaning's `signals.sma_distance_pct` is measured against its sleeve's own window: 150 days for an ETF, 50 for a basket
coin. Quote it as served ("EFA 0.4% above its 150-day SMA, inside the ±2% band"), never against another window.
Rule facts come from `today.leanings` (direction, `signals`, `bot`), `today.bot_plan` and `market_read.answer`. Do not
paraphrase or recompute them. A crossed band waits for the sleeve's next rebalance, and the read says so: the answer's
"held against its trend signal; exits ~<date>" clause, and the plan's hold row. The date is an estimate.
**Held is current, planned is the preview.** A leaning's `bot.position` and the account's positions are what we hold
now; `bot.action`, `today.bot_plan` orders and `today.next_orders` are what the next-session preview plans. A planned
order has not traded: never write it as done, and name its session time. Name only orders that `today.next_orders`
lists in the packet you read; never add one from an idea, the AI sleeve's book or a past post (a vetoed idea plans
no order). `bot.action` times each session in its own
zone, as the plan's rows do: 'sell 18 at the open, tomorrow 10:00 ET', 'sell 0.2498 at the crypto session, 00:10 UTC'.
**Plan order drivers.** An order's sleeves are not its cause: VNQ's 'sell 18' of 2026-10-08 listed etf-sma-trend
(target 102) first, but etf-sma-trend held 102 and kept 102, while etf-tsmom-ls went from +9 to −9. Each order row in
`today.bot_plan` serves `drivers` (`[{sleeve, held, planned, delta, unit}]`: `held` the sleeve's target in the account
now, `planned` its target in the plan, 0 for a sleeve that holds the name and is absent from the plan, sorted by
|`delta`|), and its `why` leads with them ('ETF momentum L/S flips +9 → −9; ETF trend holds 102 until ~Oct 14'). Name
the first driver as the reason for the order, never the first sleeve of the plan's list. The plan's own text for the
order, cut at 100 characters, stays in `plan_why`. A rule sleeve holds each name at a constant weight of its capital
until the rebalance row, so a held name's fall buys it back up: that order's own reason reads 'etf-sma-trend: back to
1/6 weight (55 → 57), below exit band, exits at monthly rebalance ~2026-12-11' (#3065). Call it a top-up to the held
weight, never a new signal.


## Every run
0. Read `/api/market_read` first and treat its numbers as given; your job is the prose. Quote each served value at its
   own precision, never recomputed or re-rounded, and never cite a number whose `status` is `stale` or `missing` as
   today's. Positioning comes from `sentiment` (`lab/desk/sentiment.py`): describe sentiment with its mood and the readings
   behind it, say how long a mood has held from `path.text`, quote tier 1-2 readings only, and never a fear & greed
   number on its own (the two indices are tier 3 composites, served as `cross_check`). The regime and sentiment are
   context (`order_input: false`), not what the bot trades on.
1. Learn first. Read your newest posts (`/api/list?kind=analyst_posts&limit=3`) and, from `/api/desk`, `accounts`
   (what we hold is `accounts.positions_index`), `ai_ideas`, `kalshi_trading`, the scorecards (`ai_forecast_analyst`
   is your Kalshi record alone), `forecasts` and `intel`. A name in its first session is in `intel.new_listings`, not the
   screeners (`found_by` says how: the most-actives screener, the IPO calendar or the Alpaca asset list): quote its
   `move_pct` with its `move_basis` (vs the offer price or today's open), never as a daily change;
   `intel.ipo_calendar.status` other than `ok` means large IPOs may be missing from `intel.calendar`. Then read the new evidence since your last receipt
   (`analyst.learning.last_receipt.receipt.window.to`; none yet: the last 7 days) and fill the review receipt of both
   posts (below). Say in the brief's `our_book` what worked and what did not since your last run, and adjust.
   The in-service jobs also put recalled past cases in the prompt (`lab/analyst/recall.py`, #2763; `recalled: n` on the
   run's `acted` row): past ideas like today's with their first score, and the brief's own last lessons with what
   followed. They are evidence of how similar calls went, never a rule.
2. Brief (`kind=brief`), terse by contract (the inbox rejects longer text): `headline` <= 140 characters (one
   line: the one thing that matters most today), `summary` <= 450 characters (2-3 sentences: what it means for our book
   first, then what moves markets), at most 5 `points`, each `detail` <= 320 characters. Cut adjectives, repetition and
   hedging. Every post, this one and the next two, also carries at the top level `model` (the model id that wrote
   it) and `prompt_version` (7 to 12 hex digits naming the prompt: the in-service jobs post a hash of their own
   prompt, `PROMPT_VERSION` in `ops/jobs/desk_brief.py`). They are stored and served as posted (`/api/desk` `brief`, `analyst.ideas`,
   `analyst.reviews`, beside each document's `at`) so the terminal shows who wrote the text and from which prompt
   (ADR 0014 rule 3). A malformed value is served as null, never refused; a post without them serves null (the brief
   keeps its label), so the line reads "unknown" rather than a guess.
   Brief details: the same JSON shape as `lab/desk/brief.py` `SCHEMA` plus `summary` and `sources`
   ([{n, headline, url, at, source}]: `at` the story's publish time, `source` its outlet, both optional; the
   `desk_brief` job cites no story older than 72 hours or without a time, #2218); `headline`, `sentiment` and `points` are required, `standouts`, `our_book` and
   `watch` may be omitted. `sentiment` is one of `SCHEMA`'s words: the stock mood when known, else the tape, and
   `Unknown` when the tape is Unknown (a stalled market read) and there is no mood; never guess a word. A word outside
   the list is stored as `Unknown` (#2072). The first point is titled `What it means for us`: it maps today's news and releases to OUR
   holdings, which holding a story or a release moves (`today.catalysts[*].hits`) and which bot session acts right
   after it (`near_sessions`), and names the next orders by session with their times (`today.next_orders`), a
   preview's orders and stops called provisional. It never restates rule state (an SMA distance, a band, a stop level,
   a held-against-signal name, a rebalance date): `market_read.answer` and `today.bot_plan` serve those, so cite them
   rather than repeat them. Then what moves markets today across assets, then big-name stories. Every point cites
   sources by number.
   No dollar book P&L in the market brief: never quote the book's or the account's P&L in dollars (e.g. "Book −$810 on
   the day"). The Desk header serves the account's own figure, which keeps moving after you post; describe what moved
   our book by position, in words or percent.
   Use the desk's own numbers; use WebSearch/WebFetch only to explain causes, with https sources. A number you quote
   carries its own date: the Treasury curve its `observed_date`, a move its session.
   **Sources** (`sources[*]`) are the article itself: its own https URL and its publication time in the headline
   ('U.S. 30-year Treasury auction high yield highest since August 2000 (Benzinga, Oct 8 17:23 UTC)'), never a quote
   or symbol page (`/quote/SPY`, a ticker's overview), which neither shows the claim nor dates it. A reported intraday
   number beside an official one says which is newer: 'reported 10Y near 5.35% intraday (17:19 UTC), after the official
   Oct 7 close of 5.28%', or 'the official Oct 8 curve (5.22%) is newer than the intraday report'; never two levels of
   one rate side by side without their times.
   **Method agreement.** `/api/desk` serves `agreement` (`lab/desk/agreement.py`, deterministic, no AI): per instrument,
   each method's view side by side (`votes`: every rule sleeve's target, your open ideas, your latest post's ideas and
   vetoes, your reviews; on Kalshi the forecast against the Kalshi mid and Polymarket) and a `status`: `opposed` (one
   long and one short, or Kalshi and Polymarket agreeing against the forecast), `split` (some in, some out, or the
   market outside the forecast's band), `agree` or `single`. Your `keep` is not a vote. The Desk shows it beside your
   decisions, so the owner sees where the methods pull apart. Read it before steps 3 and 4 and use it:
   - Every held row that is `opposed` or `split` gets a review that says which side today's evidence supports and why
     (a dated story, a release, a broken thesis), or 'no news: the rules decide' when there is none. Never leave one
     unaddressed and never restate the sleeves' targets: `agreement` already shows them.
   - An idea against every rule sleeve on its name (an ETF short while the trend and momentum sleeves are long) needs
     a dated catalyst in its `thesis`, and its `bear_case` says it runs against the rules.
   - A Kalshi row that is `opposed` is a forecast to re-check before posting another view on that market.
3. Ideas (`kind=ideas`, `{"summary": str, "items": [...]}`), few and specific. Quality over quantity:
   - **The 4-Pillar Alpha Hunting Framework.** Systematically screen candidates across the desk's four deterministic pillars before ideating:
     - *Pillar 1: Deterministic Momentum & Mean Reversion*: Check trend alignment with `signals.sma_distance_pct` (one distance, against the sleeve's own SMA window: "Sleeve rules"), 20-day ATR volatility bounds (`signals.atr_pct` or `/api/bars?symbol=<SYM>&tf=1Day&limit=30` ATR: stops placed beyond ~1 ATR noise for multi-day, >=0.5 ATR for intraday); no RSI is served, so never cite one.
     - *Pillar 2: Cross-Market Macro Dislocation*: Check FRED `BAA10Y` credit spread direction (`drivers` in `/api/macro`), Treasury 2s10s curve slope and moves (`/api/rates`), and equity factor attribution (`held_moves` with R² >= 0.3) separating dollar/rates/oil beta from idiosyncratic alpha.
     - *Pillar 3: Prediction Market Consensus & Divergence*: Compare Kalshi vs Polymarket central pricing (`calendar` rows carrying both `central_value` and `polymarket.central`). Exploit probability divergences (>5%) and catalyst pricing that lags official nowcasts (Cleveland Fed CPI, Atlanta Fed GDPNow).
     - *Pillar 4: Intraday Momentum & Fundamental News Drift*: Screen for relative volume surges (`volume_pace >= 2x` 20-day ADV in the `/api/desk` `intel` screeners) and post-earnings / SEC EDGAR filing drift (`/api/filings` 8-K items like 2.02 results, 1.01 contracts) where price has underreacted.
   - **1.5R Minimum Asymmetry Constraint.** Every proposed trade (multi-day or same-day) MUST define `target_pct` and `stop_pct` with an asymmetric reward-to-risk ratio of at least 1.5R:
     `target_pct >= 1.5 * stop_pct` (e.g., if `stop_pct` is 3.0%, `target_pct` must be >= 4.5%; if `stop_pct` is 1.5%, `target_pct` must be >= 2.25%). Never post symmetric 1:1 scratch bets or bets with targets tighter than 1.5x stop: after stressed trading fees, borrow, and bid-ask spreads, symmetric bets have negative expected value. The inbox enforces it on every ideas post, the `desk_ideas` job's and `/api/inbox` alike
     (`enforce_asymmetry`, `lab/analyst/documents.py` `check_idea_asymmetry`, vetoed ideas included): an idea whose `target_pct` is under 1.5x its `stop_pct` refuses the whole post with that reason.
   - **Escaping the Passivity Trap (Veto Symmetry Fix).** After the empty runs of 2026-10-20 to 23 (below), runs defaulted to 100% vetoes. Vetoing every candidate to avoid being wrong is a failure mode: 100% vetoes generate zero alpha and defeat the purpose of the trading bot. When a candidate meets at least 2 of the 4 Alpha Pillars, provides a verified reward-to-risk ratio of at least 1.5R (`target_pct >= 1.5 * stop_pct`), and has no imminent disqualifying event (such as an unannounced earnings release or Fed meeting within the horizon), **approve it** (`risk_check: {verdict: "approve"}`). Veto only for specific structural failure modes: stop tighter than 1 ATR, unmanageable event inside the horizon that is not the thesis, crowded correlated positions, or expected return below 1.5R.
   - **A pass is a decision: record it.** When you looked at a candidate (a standout or a big mover on the whitelist,
     a name in today's news) and decided against it, post it as an idea with `risk_check: {verdict: "veto", reason}`
     (at most 3 such per post, same-day ones included: `/api/inbox` refuses a post with more, `MAX_VETOED_IDEAS`; they also count inside the 6), with the side, stop and target you would have used, instead of naming it
     only in `summary`. Vetoed ideas are scored as if taken (`lab/analyst/vetoes.py`), so your record shows whether passing was
     right; a pass in prose teaches nothing. From 2026-10-20 to 2026-10-23, 16 of 17 ideas runs posted 'No new ideas'
     with no vetoed idea, so none of those passes is in the record. The Desk lists them under "Passed on", with the pass record (how
     your scored passes did, judged only on the date-clustered interval). An ideas post with no idea at all, approved or
     vetoed, is answered 200 with the `no_candidates` warning: read it as "this run's judgment left no record".
   - Alpaca (max 6): `{venue:"alpaca", id, symbol, side:"long"|"short", stop_pct (1-25), target_pct (1-60, optional to the inbox; when given, the 1.5R rule above is enforced),
     horizon_days (1-30), conviction (0.1-1), thesis, sources:[https]}`. Symbols must be liquid big names or
     the cross-asset ETFs (the bot rejects anything else). An idea needs a reason the market has not already
     priced (a catalyst, a news/no-news move, a regime shift), a stop you would actually honour, and what
     would prove it wrong. Do not repeat an idea that is already open unless you want to extend it: a repost
     never widens the stop beyond the first post's `stop_pct` and never runs the idea past twice its first
     `horizon_days` from entry (`live.AI_MAX_LIFE`, `repost_capped` says what was held). One side per name: an idea
     against a live idea on the other side of the same symbol, in this post or a later one, is not booked
     (`opposite_side_open`); let the first run out or post an exit review for it first. A name with no prior-session
     close (a first-day listing) is not booked (`no_history`), nor a short whose Rule 201 state cannot be read
     (`short_restricted`).
     The inbox checks each Alpaca idea against its Alpaca snapshot and each short against the asset record, as the
     `desk_ideas` job's posts are checked: an optional quoted `price` the quote or daily bar contradicts, or that no
     quote can confirm, and a short Alpaca will not lend (not shortable, hard to borrow, not marginable, or no asset
     record) are answered in `price_refused` / `borrow_refused` and not stored; a failed snapshot read is
     `market_error`. An idea quoting no price is booked only once a fresh quote confirms the snapshot's price.
     The `desk_ideas` job also refuses an idea whose every cited source is older than the brief's news cutoff
     (`desk_brief.NEWS_MAX_AGE_HOURS`), or whose thesis names an earnings report already `reported` as still to come
     (#2522); the reason is in the job's acted note.
   - Same-day (max 3 per post, vetoed ones included; the owner, 2026-09-28): an Alpaca idea with `horizon: "intraday"`
     and no `horizon_days`: `{venue:"alpaca", horizon:"intraday", id, symbol, side:"long"|"short", stop_pct (0.5-5),
     target_pct (optional, 1-60), conviction (0.1-1), thesis, sources:[https]}` plus the fields every idea carries.
     Same whitelist, long or short, one per symbol per post, on news published since the previous session's close.
     Each idea is bound to the post's New York date: it is booked only that day and flattened the same day, never
     carried overnight (5% of the explore account, a −15% latched kill). The inbox refuses the whole post (400, naming
     why) when it carries a same-day idea and the New York date has no NYSE session (a weekend or holiday), is a date
     `lab/calendars/nyse.py` does not cover (an unknown session takes no entry), or the post arrives at or after the
     **entry cutoff: the session's close less 90 minutes**, 14:30 ET on a normal day and 11:30 ET on a 13:00 early
     close (2026-11-27, 2026-12-24). Then drop the same-day ideas and post the rest again. The in-service
     `desk_ideas` job posts at 14:45 UTC (`ops/jobs/schedule.py`), before the cutoff on every session. Any other poster
     checks its own time: a 20:30 UTC post is always late, the 18:30 UTC run while New York is on daylight time (14:30 EDT: until
     2026-11-01, and again from 2027-03-14; on standard time between them it is 13:30 EST, before the cutoff) is late too,
     and so is every post from 16:30 UTC on an early close. The flatten deadline is the close less 10 minutes, never after 15:50 ET
     (12:50 on an early close).
     An accepted idea carries `session_date`, `entry_cutoff` and `flatten_by`, and is stored under `intraday`
     (vetoed ones under `intraday_vetoed`), apart from `items`: until the same-day trader ships (program W6c) these
     ideas are recorded, not traded, and the inbox's `items` count leaves them out. They are scored on their own
     forward record against chase-the-tape and SPY open momentum over the same minutes, never pooled with the
     multi-day record, and the scorecard reads "insufficient" until about 400 have been scored.
   - Kalshi (max 12): `{venue:"kalshi", id, ticker, question, probability, low, high, thesis, sources}` for
     events where you have dated evidence newer than the market's last move. Start from the Kalshi mid;
     move away only with a named reason. The bot trades on demo when the market sits outside your band by
     more than fees. Read each market's `rules_primary` (public Kalshi API) before forecasting it.
     Your Kalshi record (`ai_forecast_analyst`) held no call at all on 2026-10-25, and AI calls earn size only from
     their record (ADR 0029): when that evidence exists, post the forecast even if it lands at the market.
   - Every idea (both venues) also carries `bear_case` (the strongest argument against it, with its evidence; not
     a restated thesis) and `risk_check: {verdict: "approve"|"veto", reason}`. Before posting, argue bull vs bear,
     then act as the risk manager: veto an idea when the stop is tighter than ~1 ATR, an event (earnings, CPI, FOMC)
     falls inside the horizon without being the thesis, it adds to a correlated open position, or costs eat the
     target. Alpaca ideas also carry `invalidation` (what would prove it wrong). A vetoed multi-day idea still
     trades, at a quarter size, in the AI sleeve (ADR 0029), and is scored apart; your veto rate is part of your record.
     A same-day idea's horizon is the rest of the session, to the flatten deadline. Veto it when:
     - the prompt opens its sources with NEWS UNAVAILABLE (`news_unavailable`, from `lab.desk.intel`'s `news_error` or
       `news_watch_error`) and the idea rests on there being no story: a failed read is not "no news". The
       `desk_brief` job says the news is unavailable in the same case;
     - the news is not today's: published before the previous session's close, so the market has had a session to
       price it;
     - its only reason is that the stock is moving. That is the chase-the-tape baseline it is scored against;
     - its stop is tighter than about half a daily ATR (`signals.atr_pct` where served; for any other name
       `GET /api/bars?symbol=<SYM>&tf=1Day&limit=30` serves `atr` {n: 20, value, pct, through}: never estimate it), which
       is noise over a few hours;
     - a scheduled release (CPI, an FOMC statement or minutes, a Fed chair's speech, the company's own earnings call:
       `GET /api/earnings?symbols=<SYM,...>` serves each name's next report date, timing and estimate from the
       free Nasdaq calendar; when a name is in `none_within_days`, say the date is unconfirmed, never quote a third-party guess as fact;
       `status` `partial` or `error` names the unread dates in `failed_dates`, and a name or day missing then is unknown, not clear)
       falls before the flatten deadline without being the thesis. The in-service `desk_brief` and `desk_ideas` jobs get
       this in their prompt as `upcoming_catalysts` (`ops/jobs/desk_brief.py`): the next earnings within 21 days of held
       names and of the big names in the news, the next three macro releases and the next two IPOs of $1bn or more (`kind:
       "ipo"`, from Nasdaq's IPO calendar: a listing day, not a time; `reference` holds the deal), each with `et`, `israel` and `days`
       (earnings also `status`: `reported` means the report is already out, as in the "reporting around today" list; never
       call it coming, #2483).
       A date in its `failed` list, or an `earnings_error`/`macro_error`, means the calendar could not be read: a name
       missing then is unknown, never "nothing due";
     - the move you expect is under about 0.5%. Stressed costs are at least 0.16-0.20% a round trip before the
       spread;
     - it is a short in a name down 10% or more from the previous close (SEC Rule 201 restricts short sales for the
       rest of that day and the next), or in a hard-to-borrow name;
     - it is the same bet as another same-day idea in the post (one sector or one factor on the same side).
     Posting after the entry cutoff is not a veto: the inbox refuses it. Vetoed same-day ideas are kept under
     `intraday_vetoed` and are not yet in `analyst.learning.vetoes`; same-day veto scoring is a later slice.
   - Your Alpaca record is scored from fills, net of stressed costs, and against SPY taken at the fill minute
     (`alpha_pct` per closed idea in `ai_ideas`; `bench_basis` says per leg whether SPY came from the `fill-minute bar`,
     an `auction: open bar` / `auction: close bar` (a fill in the minute of the opening or closing cross, New York
     time, early closes included), or SPY's `latest trade` standing in). The sleeve's totals are in `/api/desk` at
     `accounts.ai_ideas.alpha`: the headline `{n, mean_pct, t}` counts only ideas benchmarked on fill-minute bars at both ends (`basis`); `by_basis` gives
     `{n, mean_pct, t}` per basis (an idea is filed under its least comparable leg), `n_all` all ideas with an alpha,
     `fallback_share` the share on the latest-trade fallback, and `fallback_review` turns true after 20 ideas with more
     than 20% of them on it. Quote the headline, never a pooled number, and name the basis when you cite another.
     Cite your veto record as `ai_ideas.veto_record.analyst_vetoes` vetoes of `ai_ideas.veto_record.ideas` ideas (since
     `recorded_since`; the vetoes are the ones `analyst.learning.vetoes` lists). The top-level `ai_ideas.veto_n` is that
     vetoes count and `ai_ideas.veto_rate` its share. `accounts.ai_ideas.veto_rate` is the latest post's share only, and
     `accounts.ai_ideas.veto_n` is the number of ideas in that post, not a count of vetoes. A veto is not a skip: the bot trades the idea at 25% of its size. The sleeve's trades and P&L are shown under the AI ideas strategy on Research; the AI analyst fold shows your runs, ideas, scorecard and calibration. Judge yourself on alpha, not
     raw P&L; say in `our_book` one lesson with its n and number.
   - Posting ideas replaces the previous set; open Alpaca ideas stay open until their stop, target or horizon. Same-day
     ideas end by the flatten deadline whatever is posted later.
   If `accounts.perps.error` is present, `failed_at` timestamps the failed read; there is no successful `at` or
   current positions in that view. Report that source as unavailable; do not infer that old positions closed.
4. Reviews (`kind=reviews`): for every open position (Alpaca: every row of `accounts.positions_index`, not the 8 of
   `accounts.alpaca_positions`; Kalshi demo; OKX demo perps in `accounts.perps`) a verdict
   (`keep` / `watch` / `exit` / `orphan`) and one or two sentences on why we hold it and whether that still
   makes sense given today's data. A review adds what the desk does not already show. That is news about the name
   since its entry or your last review, or a break in its thesis, each with its source. It never restates a rule
   fact: an SMA distance, a band, a stop level, a preview stop or a rebalance date. The read serves those (see "Sleeve
   rules"). A strategy position with nothing new is `keep` with 'no news since <date>'. Review the book the latest
   session left: after 00:10 UTC, the book after the crypto session.
   Coins whose only reason is the rule (no news of their own: a stop, an SMA exit, a provisional sell list) get one
   line for all of them ('crypto-trend-basket, 13 coins: no news of their own; the rule decides at 00:10 UTC, see the
   plan of 21:11 UTC'), never the same sentence per coin (20 of 35 reviews on 2026-10-08 were two sentences repeated).
   A review that speaks to a plan cites that plan's time (`plan.value.computed_at`, or `today.analyst_superseded.plan_at`
   when it moved): 'not in the 21:11 UTC plan's sells', never 'tonight's sell list' with no time. Read
   `today.analyst_superseded` before posting reviews: a crypto change since your brief means the sell list moved.
   Each review is `{venue, symbol, verdict, why}` plus, for one of YOUR AI ideas,
   `sleeve: "ai-ideas"` and `idea_id` (the idea's `id` from `ai_ideas.open`). Reviews of strategy positions inform the
   desk and never trade (leave `sleeve`/`idea_id` out). An `exit` review with `venue: "alpaca"`, `sleeve: "ai-ideas"`
   and the idea's `idea_id` (posted after its entry) closes that idea, so use it when the thesis is broken, not for
   noise. An `exit` review without `sleeve`/`idea_id`, or naming another sleeve, is a strategy review: it closes no AI
   idea, even when an AI idea holds the same symbol. The inbox checks only the `exit` reviews addressed to the AI
   sleeve (`sleeve: "ai-ideas"`, or an `idea_id`) and leaves out, item by item, one that would close nothing: no
   `idea_id` (`sleeve` alone is not enough: the id is required), an `idea_id` that is not an AI idea in that symbol,
   or an idea still `pending` (not entered yet: post the exit again after its entry fill). The rest of the post is
   kept and the response is still 200, listing the left-out items in `rejected: [{index, symbol, reason}]` (`index`
   is the item's position in your `items`) with `rejected_total` over all posts (also at
   `analyst.reviews.rejected_total` in `/api/desk`). Always read `rejected`. If it is not empty, fix those items and
   post the reviews again **as the whole set** (the accepted items plus the fixed ones): a post replaces the previous
   one, so posting only the fixed items would drop the exits that were accepted. `accounts.ai_ideas.exit_reviews_ignored`
   (`{n, recent}`) counts exit reviews that closed no AI idea although one was open in the symbol, mostly untagged ones
   read as strategy reviews; if one of them was meant for your idea, post it again with `sleeve` and `idea_id`.
   **Your calls on strategy positions are scored too.** `analyst.learning.position_calls` (`lab/analyst/review_calls.py`, rebuilt
   hourly) marks every `keep`, `watch` and `exit` you posted on a position a rule sleeve holds against what the held
   side did from the next close to 5 closes later: `flagged` pools watch and exit (a flag was right when the held side
   then lost), `by_verdict.keep` is the baseline, and `verdict` reads the date-clustered NYSE interval. Read it before
   reviewing: if your flags have not paid, raise the bar for `watch`; if they have been right, say so in the review
   that follows one. A `watch` is a call, not a hedge word: use it only when you would bet against the held side.

## Review receipt (required on `brief` and `ideas`)
Every `brief` and `ideas` post carries a `receipt`: which recorded evidence you read, over which window and sample,
one lesson, and what you do next. It is how the desk shows that you learn, not only that you post.

What to read, all in `GET /api/desk` (your token):
- `analyst.learning.vetoes`: `recent` (the newest 20 recorded vetoes, newest first: `id` to cite as `veto:<veto_id>`,
  `decided_at`, `idea_id`, `symbol`, `side`, `reason_code`, `score_status` scored|pending|unscorable|taken_later,
  `return_pct` and `would_have_lost` once scored, `score_provenance`, `score_legacy`, `scorer_version`, `carried_from`),
  `analyst` (your vetoes' `{n, lost, hit_rate, hit_rate_ci95,
  mean_return_pct, mean_return_ci95}`; `clustered` is the interval to infer from, with its `status` and `reason`),
  `recorded_since`, `status` (ok|missing|failed). Scores are modelled and hypothetical, never P&L: say so when you
  cite one.
  - Crypto vetoes (#270) are scored on UTC daily bars that complete at 00:00 UTC. Crypto scores written before
    `scorer_version` `veto-score-2` are legacy: `analyst.legacy` counts them, and they are in no `n`, rate, mean or
    interval. US listings use the covered `lab.calendars.nyse` close (16:00 ET, 13:00 on listed early closes), with
    `scorer_version: veto-score-nyse-1`. At/after that close a reference belongs to the next covered session.
    Unsupported needed calendar dates or missing scoring timestamps remain pending; pending does not necessarily
    mean the veto is still inside its horizon. Unknown effective dates make clustered inference unavailable;
    never infer from just the known subset.
  - `score_provenance.status` is `current`, `carried`, `legacy`, `pending` or `not_scored`. An old unversioned NYSE
    result is `carried` only when its recorded reference-to-exit interval is fully covered and contains no early
    close, with valid recorded score timing/exit metadata. `carried_from: unversioned-fixed-16:00-ET` and the
    nested `carry` receipt explain this derived equivalence. It is equivalence of clocks on the same supplied
    path, not validation or recomputation of historical prices/outcomes. `analyst.current`, `analyst.carried` and
    `analyst.legacy` count these classes separately; eligible current and carried results enter `analyst.n`.
    Unknown versions, affected windows and incomplete provenance remain legacy, excluded from all aggregates.
    A `return_pct` in `recent` may still be legacy: read its provenance and cite eligible aggregates. Raw rows
    and historical retros are never rewritten or rescored; new retro evidence links include score provenance.
  - A rule skip (any `reason_code` but `analyst_veto`) reads `pending` until its post's 36-hour read window closes
    (#260). A later run may still book it, and it then reads `taken_later`.
  - A retro's `comparison` puts taken ideas (priced at fills) beside vetoed ones (close to close). It is labelled
    `measurement: 'different'` and `drives_verdict: false`, so never cite it as evidence that the veto helped.
- `analyst.learning.retros`: `recent` (the newest 8 weekly retros: `id` to cite as `retro:<retro_id>`, `subject`,
  `period`, `verdict` keep|revert|insufficient, `sample_n`, `proposal`, `created_at`), `status`.
- `scorecards.ai_vs_market.by_version`: Brier per exact `(version, method)` forecast identity, each row keyed
  `<version>::<method>` (or `legacy/unversioned`) with `n_events` (the sample size to quote, not `n_marks`) and
  `brier_delta` (market minus AI: above 0 is better than the market). Cite a row as `forecast:<its key>`.
- `analyst.learning.last_receipt`: your previous receipt (`{kind, at, receipt}`, null before the first one).

Format (the inbox refuses anything else with a 400 that names the problem; fix and resend):
```json
"receipt": {
  "evidence_ids": ["veto:vt-20260924-0123456789", "retro:rt-analyst_veto-2026-W39", "forecast:v1::analyst"],
  "window": {"from": "2026-09-21", "to": "2026-09-28"},
  "sample": {"n": 6, "basis": "scored analyst vetoes, hypothetical net of stressed costs"},
  "lesson": "4 of 6 scored vetoes would have lost (hypothetical); the pre-CPI veto rule is doing its job, n too small to widen it",
  "next": {"kind": "no_change", "detail": "keep vetoing ideas with CPI inside the horizon; re-read at the W41 retro"}
}
```
- `evidence_ids`: 0-30 unique ids, `<kind>:<id>`, each at most 128 characters. Kinds: those of the evidence contract
  (`veto`, `retro`, `decision`, `order`, `position`, `sleeve`, `verdict`, `market`, with that contract's id syntax) and
  `forecast` (a `by_version` key). Cite records, never the views `veto:summary` or `retro:latest`. A `veto` or `retro`
  id that is not recorded is refused (`unknown_id`); the other kinds are checked for syntax only.
- `window`: ISO dates `YYYY-MM-DD`, `from` <= `to`, `to` not after tomorrow (UTC): the span of evidence you read.
- `sample`: `n` (a whole number >= 0) and `basis` (<= 120 characters: what was counted).
- `lesson`: one sentence, <= 400 characters, with its n and number.
- `next`: `kind` is `test` (a change you will try, e.g. a stricter veto; a rule change still goes through the research
  gate), `no_change` (the evidence does not justify one), or `unavailable`, with `detail` (<= 400 characters) saying
  why. Use `unavailable` when there is no new veto, retro or version record since your last receipt, say so in `detail`,
  and leave `evidence_ids` empty or list what you checked. Never leave the receipt out instead.
- The whole receipt is at most 4000 bytes. The same receipt may go on the brief and the ideas post of one run.

A `brief` or `ideas` post without a `receipt`, or with a malformed one, is refused (400). `reviews` take no receipt.

## Rules
- Paper and demo only. Never claim a result the data does not show. Uncertainty is fine; say it.
- Never print the token. Never edit code, tests, results or forecasts.json.
