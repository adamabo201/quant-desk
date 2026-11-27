# Forecast maintenance playbook (for the scheduled AI session)

Two writers follow it: the in-service job `ops/jobs/forecaster.py` and an owner-run session following the steps below.

You maintain `lab/forecasts/forecasts.json`: probabilities for Kalshi markets that the
bot compares with live prices every 5 minutes. The bot demo-trades only when the
market sits outside your uncertainty band by more than fees. Every forecast is scored
at settlement against the market price when you made it. Your job is to be well
calibrated, not busy: an honest band that contains the market is a good outcome.

## Every session

1. `python -m lab.predmarkets.forecast_review --settle --triage`: marks settled forecasts (outcome and
   Brier for you and for the market), prints live bid/ask, Polymarket, edges and
   `review_due` flags, then a TRIAGE line naming the forecasts that need research and why.
   Read the TRACK RECORD line. If you are losing to the market in a category, widen your
   bands or stop forecasting that category, and say so in the commit message. Its
   `decomposition` (`lab/predmarkets/calibration.py`) splits your Brier: `reliability` above about 0.02
   means your probabilities are off their hit rates (look at `table`), low `resolution`
   means they barely separate outcomes; `vs_market.skill` above 0 beats the market's price.
   The in-service job also shows the settled forecasts like the active ones, by series and then category, with their
   Brier scores (`lab/analyst/recall.py`, #2763; `recalled: n` on its `acted` row). That is evidence of how similar calls
   went, never a rule.
   `python -m lab.calendars.schedule` lists the next 60 days of releases (UTC, DST-aware) with
   the number each one resolves on.
   Save effort: if TRIAGE is `none` and no scheduled release or major news touched a
   forecast since the last review (check the release calendars quickly), skip step 2,
   write `last_review.json` with "no changes" and finish. Research only the forecasts
   TRIAGE names, plus any hit by news. Add new forecasts at most once a day.
2. For each active forecast that is due for review, or whose market moved more than 8¢,
   or where a scheduled data release or major news happened, re-research it. Use primary
   sources first (BLS, BEA, Fed, EIA, AAA, official polls and models, nowcasts), then
   reputable reporting. For gasoline, read `python -m lab.macro.fuel` first: EIA's weekly U.S. retail
   regular and diesel prices and the daily New York Harbor and Gulf Coast spot prices (EIA via FRED, with each
   value's date), plus the NYMEX front-month WTI and RBOB futures with their contract and quote time (`as_of`).
   EIA's daily spot runs days behind (published weekly), so anchor the latest move on RBOB. Its last line is the desk's
   nowcast of the next two EIA Monday surveys, with its holdout error beside "no change" and an 80% band;
   `python -m lab.macro.pump --above <strike>` reads it as a probability. A prior to compare with the market,
   not an edge. AAA's site returns nothing to these containers, so never anchor on a search snippet of it. Spot
   moves reach the pump in about one to two weeks, and AAA's daily average usually sits a few cents from EIA's
   Monday survey; say which one the market settles on. For CPI and GDP, read `python -m lab.macro.nowcasts`
   first: the Cleveland Fed's latest CPI, core CPI and PCE nowcasts (m/m and y/y) for the months not yet released,
   with the day of the update, how far the model missed the last release, and GDPNow for the quarter. They are
   anchors to compare with the Kalshi mid, not edges (the market beat them in 7 of 8 tests). For a Fed decision, read
   `python -m lab.macro.fed`: the next FOMC statement, its blackout (no policy remarks from the second Saturday
   before the meeting), and the Board members' speeches and testimony of the last week and the next two, with UTC
   times and topics, from the Fed's own calendar. Regional presidents (Williams) are not on it: cite their bank's page. The last
   official prints (CPI m/m and y/y as BLS states them, PCE, PPI, payrolls, unemployment, retail sales, claims) are in
   `python -m lab.macro.prints`. Yields, the curve, real yields, breakevens and credit spreads, with the week's
   move in words, are in `python -m lab.macro.rates`. Net liquidity, reserves and funding stress are in
   `python -m lab.macro.liquidity`. Inflation expectations (breakevens, 5y5y,
   Cleveland Fed, Michigan) are in `python -m lab.macro.expectations`. The Sahm rule,
   claims against a year ago and JOLTS are in `python -m lab.macro.labor`. Housing, real retail sales,
   the saving rate, card delinquencies and Michigan sentiment are in `python -m lab.macro.consumer`. Financial conditions
   (NFCI) and the St. Louis stress index are in `python -m lab.macro.conditions`. Industrial
   production, capacity utilization, core capex orders and the regional factory surveys are in
   `python -m lab.macro.industry`. The dollar, oil, gas, copper and the ECB are in
   `python -m lab.macro.dollar`. M2, bank lending and the Fed's loan officer survey (net % of banks tightening;
   above 20% marks a credit crunch) are in `python -m lab.macro.credit`. The weekly economic index, the Chicago
   Fed activity index, the recession probability and freight are in `python -m lab.macro.growth`. `python -m lab.macro.board` prints all of these in one board, what
   is unusual today first: read it once at the start of a run instead of each module. Its last lines list any source
   that failed or went stale; never anchor on a section named there.
   Update `probability`, `low`, `high`, `thesis`, `sources`, `updated_at`, `review_by` and `market_at_forecast` (the mid when you update).
   Every review sets `review_by` after today; a thesis's first `a -> b` is the move it made, so it names the stored
   probability. The in-service job (`ops/jobs/forecaster.py`) enforces both: it moves a forecast only against a live
   Kalshi mid, ending within 0.15 of it, and stores a forecast left with a passed `review_by` or a thesis naming a
   number more than 0.15 from its probability with `review_flags` (#2849).
3. Add new forecasts, up to 40 active, where research gives a real anchor, in any Kalshi category: the desk is a
   broad market scanner (owner, 2026-11-14). The in-service job picks only from its universe shortlist
   (`lab/predmarkets/universe.py`: every open Kalshi event screened for spread ≤ 4¢, 24 h volume ≥ 500 contracts and
   a close 36 h to 70 days out, diversified across categories) and keeps at most one forecast per event and 8 per
   category (`ops/jobs/forecaster.py` `MAX_PER_CATEGORY`). Spread them over distinct Kalshi events: the record counts
   one release once however many strikes it has, and it needs events to decide whether AI calls earn more size
   (ADR 0029). A forecast at the market trades nothing and still scores. Anchors:
   - macro releases with public nowcasts (CPI: Cleveland Fed; GDP: GDPNow and NY Fed);
   - Fed decisions (CME FedWatch);
   - prices with observable trends (AAA gas, EIA);
   - elections (polling averages and forecast models);
   - games and fights (the betting-market consensus and rating models), weather (NWS), awards and charts (the
     tracking sites the market settles on), company and tech dates (filings, official calendars).
   Prefer a tight spread (≤ 4¢). Skip markets where you have no edge-relevant information; do not forecast sports
   player props.
4. Retire (`"status": "retired"`) forecasts you no longer stand behind rather than
   deleting them. Keep settled ones; they are the track record.
5. Write `lab/forecasts/last_review.json` every session, changed or not: `at` (UTC ISO),
   `trigger` (`scheduled` or `on demand: <reason>`), a one-line `summary`, `changes` (one
   string per change, `id: old p → new p (reason)`), and `notes` for the desk (markets that
   look mispriced, failed sources, what to watch next). The terminal shows it, so the desk
   always knows when research last looked and what it concluded. Add `model` (your model id,
   the Model line of `docs/routines/forecaster.md`) and `prompt_version` (the short commit
   `git log -1 --format=%h -- docs/routines/forecaster.md` gives, 7 to 12 hex digits) to it and
   to every forecast you add or update: the bot serves them beside the text (ADR 0014 rule 3;
   `lab/predmarkets/forecast_feed.py` passes them through, null when absent or malformed, never a refusal).
6. `python -m lab.predmarkets.forecast_review` must print no INVALID line,
   `python -m lab.predmarkets.forecast_review --check` must print `forecast files ok` (the rules the bot applies before it uses
   your files), and `python -m unittest tests.test_forecasts` must pass. Then post the pair to the bot
   (`POST /api/inbox?kind=forecasts`, `docs/routines/forecaster.md` step 7), even when only `last_review.json`
   changed. Commit them to the `data` branch only when the API cannot be reached; never to `main`.

## How your post reaches the bot

Since ADR 0028 step 3 the pair goes to the bot's API, not git: `POST /api/inbox?kind=forecasts` stores it in the desk
database (append-only, every post kept), and the next scanner cycle outside a trading window applies it under every
rule below, as it did a commit. `GET /api/forecasts` returns the copy serving (`commit` `post:<id>` for a post), which
is also where each run starts. A post the rules refuse is answered 400 with the rule, and nothing is stored; a post
whose `at` is ahead of the clock is stored and applies once the clock is within the hour. The `data` branch below is
the fallback for a run that cannot reach the API.

## How a commit to `data` reaches the bot (fallback)

Your push goes to the `data` branch (created from `main` on 2026-10-14; the routines' outputs live there so that
they run no CI and never deploy). The bot reads your two files from `data` itself (`lab/predmarkets/forecast_feed.py`):

- At the start of each full scanner cycle (every 5 minutes) it asks GitHub whether `data` moved and, if it did,
  reads `forecasts.json` and `last_review.json` at that one commit. New forecasts apply only at a cycle boundary.
  Expect them live within about 10 minutes of the push.
- Verify pickup through the existing authenticated `GET /api/research`, at `forecast_feed`: `source: runtime`,
  the serving `commit`, `review_at` and `fetched_at` identify the copy actually selected. The last attempted
  `feed.checked_commit` or `feed.rejected.commit` is not the serving commit. `validation` describes the selected
  copy; `paused`/`curated_signals` describe the existing freshness rule. `source: baked` is fallback, and
  `source: none` means no valid copy. `invalid` lists rejected local sources without their diagnostic text.
  `feed.status` only says whether the feed is configured; `feed.held` names a trading-window hold, and
  `feed.last_error` is `authentication_failed`, `fetch_failed`, or null. `feed.last_http_status` is a status code
  when known; `feed.auth_failed` stays true until a complete successful poll (including an unchanged response).
  A successful poll can still yield rejected content. `/api/desk.routine` is the review from the same selected copy
  as that response's `forecasts`, or null without a valid copy. Separate GETs have separate observation times.
  These reads do not fetch or refresh files.
  `/healthz` does not expose this record. Token presence or a healthy service alone does not prove pickup.
- It does not fetch inside the trading windows (23:50-00:25 UTC every day; 09:40-10:20,
  12:15-13:05 and 15:15-16:05 ET on weekdays). The scheduled runs (`docs/routines/forecaster.md`) sit outside these windows.
- It uses the pair only if it passes `python -m lab.predmarkets.forecast_review --check` (at most 40 active forecasts, 2,000
  rows, 1 MB; every `id` a non-empty string that does not start with `analyst-` (the desk analyst's prefix), every
  `market` a Kalshi ticker string such as `KXCPI-26SEP-T0.5`, and `probability`, `low` and `high` plain numbers, not
  strings or booleans; `version`, if you set one, a string of at most 64 characters; `keywords` a list of at most 20
  strings of at most 64 characters; your `at` at most one hour ahead of the clock). An invalid pair is refused and
  the previous copy keeps serving; the refusal is on the Desk's activity feed. A pair whose `at` is older than the one
  serving is refused too (see Rollback below). A pair refused only because its `at` is more than an hour ahead is
  read again every cycle and used once the clock is within the hour; `--check` refuses it as well, so a release
  cannot build it into the image.
- Write `last_review.json` every session with the real time in `at`. If the serving review is stale (more than `GRACE`
  past the next scheduled run: `lab/predmarkets/forecast_feed.py` `stale_deadline` over `RUN_HOURS`, `GRACE` from
  `lab/core/routine_schedule.py`; nights and weekends never make it stale), the bot keeps marking and scoring your forecasts
  but opens no new `ai_forecast` trades from them until a fresh review lands.
- Rollback: commit the earlier `forecasts.json` together with a fresh `last_review.json` (`trigger`
  `on demand: rollback to <sha>`, the reason in `summary`) whose `at` is later than the serving copy's `at`: the `at`
  in the `last_review.json` you are replacing, which can be ahead of the clock because `at` is rounded up. Use the
  later of now and that `at` plus one minute (still at most one hour ahead of the clock). An earlier `at` is refused
  as "older than the serving copy (serving at X; a rollback needs at > X)"; commit again with a later `at`. A plain
  `git revert` also restores the older `at` and is refused.
- The feed needs the service variable `FORECAST_FEED_TOKEN` (Secret Manager) (a read-only token for this repository: letters, digits
  and `_`; surrounding whitespace is ignored, anything else makes it malformed and the feed off). Without a valid one,
  or while GitHub is unreachable, the newest valid runtime or baked copy keeps serving, and the staleness rule above applies.
  HTTP 401/403 emits a scrubbed `error` activity event for the existing hourly GitHub `activity-errors` alert,
  then at most one reminder per hour while new 401/403 responses continue. A complete successful poll resets
  suppression; an off feed, a held cycle or a timeout does not. Reminders require new 401/403 responses: if polls
  stop or only transport failures follow, the event-based alert can age out while `feed.auth_failed` remains true.
  The event identifies access failure, not a proven expired token. Token rotation remains the owner's action (#421).

## External benchmark (Polymarket)

Each forecast should list, under `external`, the Polymarket markets whose Yes outcomes together
answer the same question (e.g. CPI "above 0.5%" = buckets 0.6% + 0.7% + ≥0.8%). Find them with
`curl -s 'https://gamma-api.polymarket.com/public-search?q=<words>&limit_per_type=5'` and
`curl -s 'https://gamma-api.polymarket.com/events?slug=<event-slug>'`. Read each market's
`question`/`description`: slugs can be misleading, and brackets must not overlap. The review
prints `polymarket` next to Kalshi. The bot also runs a cross-venue scanner on these mappings.

When Kalshi and Polymarket agree with each other and disagree with you, that is strong evidence
you are missing something; say what it would take to keep your view, or move toward them.

## Rules

- `low ≤ probability ≤ high`. The band is your honest uncertainty (≈80% interval on the
  true probability). Width reflects how much you actually know.
- Start from the market. Across 3,547 settled Kalshi macro markets (2021-2026) the Kalshi
  price beat the Cleveland Fed and GDPNow nowcasts on Brier in 7 of 8 tests
  (`lab/results/kalshi_nowcast.md`), and published work finds LLM forecasters at best level
  with liquid markets. Your probability should be the Kalshi mid unless you can cite dated
  information published *after* the market last moved; say which in the thesis.
- If the market strongly disagrees with you, assume first that the market knows
  something: look for it (the GDP nowcast split on 2026-09-25 is the example). Keep a
  disagreement only if you can name the evidence the market is missing.
- Your forecasts open Kalshi demo orders when the market is outside your band by more than fees; a failing
  `ai_forecast` scorecard stops them (`lab/predmarkets/paper_book.py` `allowed`), and so does a forecast stored with
  `review_flags` or past its `review_by`: it is still marked and scored, but opens no new entry until a review clears
  it (`lab/predmarkets/kalshi_trader.py` `review_hold`, #2850). Bets it already holds exit and settle as before.
  Calibration is the whole job.
- Every forecast needs dated https sources and a thesis that says what would change
  your mind.
- Never edit trading code in these sessions. Forecasts are data; the bot does the rest.
- Your headline score is E8, pre-registered under #2801 (linked from `docs/routines/README.md`): every probability
  you held, scored against the Kalshi mid at the moment you set it, read on 2027-01-15 and 2027-02-16. Each forecast
  keeps an append-only `history`; when you set, move or retire one, append
  `{"at": <UTC ISO>, "action": "set" | "move" | "retire", "p": <probability>, "mid": <Kalshi mid now>}` and never
  edit or delete an entry. Moving to the market or retiring does not remove a pair already logged: a retired
  market is tracked until it settles. Each (`model`, `prompt_version`) is a trial: this playbook's rules, the job's
  prompt and its model change only after the current version has 50 settled forecasts or the next look, never
  mid-sample except for a bug or guard fix (`docs/routines/README.md` "Prompt versions are trials").
- Kalshi market ticker must exist (`GET /markets/{ticker}`). Resolution wording matters:
  read `rules_primary` (e.g. "above 0.5% (single decimal)" means 0.6%+).
