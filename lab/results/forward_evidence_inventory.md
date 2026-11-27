# Forward-evidence inventory: live sleeves (Stream 3, #122)

## Master42 refresh — 2026-09-27, source 9bd74b5

This addendum supersedes current-state claims in the original dated inventory below; it preserves that record.
Source-only independent review inspected individual experiment/results files, registry mapping and eligibility
code. **No production outcomes, backtest, holdout or software test were run/read for this refresh.** Lifecycle
is source eligibility or a recommended research disposition, not a new running switch. No evidence implies
profitability or authorizes a cap lift. Forty-seven specs comprise 39 backtests (6 PASS, 2 INCUBATE, 30 FAIL,
1 developed/no holdout) and 8 studies. No attempted variant or negative result was deleted.

Current corrections:
- AGENTS now records a predeclared ETF TSMOM cap-lift rule: ≥126 trading days of fill NAV, worst DD ≥−17.1%,
  no −25% kill and positive Sharpe, then a separate risk-reviewed PR. It is **not an observed pass**.
- Two baseline artifacts exist (put-write and turning-points), both for failed experiments and both calendar-
  ineligible. The four eligible sleeves and two crypto overlay references still lack baselines; no band unlocked.
- Calendar source already covers through 2027; missing historical authority/schema certification remains.
- Original forward counts/seed dates below are historical predictions, not current observed counts. Seeded
  epoch provenance does not automatically become broker-confirmed after a suggested period.
- `ledger._alpaca_meta` labels a fill from **current** journal ownership on the background recorder thread.
  An exited holding can become `strategy`; alpha alone does not establish immutable submission ownership.
  `fill_nav._settle` removes pending splits and keeps only 200 settled entries without split. Historical
  causal-link coverage is unknown. The new #321 protocol fails closed
  on this gap before outcomes. This is a source finding, not proof that a particular production row is wrong.
- A paper fill is not a certified lower bound on real execution cost; simulator formation/reference lag can
  distort either direction. Recorder age ≤90s does not certify actual quote timestamp/age.

### Strategy/evidence register

For each name, source is `lab/experiments/<name>.toml` and its individual `lab/results/<name>.json`, or its
study-specific output named in the spec. The leaderboard and study mapper can be stale/overbroad. Holdout
numbers below are already published, stressed historical results; they are not new tests.

| Strategy / family | Recorded state → lifecycle | Evidence and decision / cheapest next discriminator |
|---|---|---|
| etf-sma-trend | PASS → shadow/paper eligible | Promising conditional: SR .969, t3.06, DD−8.46%; PBO .64 warns on selection. **Keep** fixed rule and −20% latched kill; investigate comparable forward accounting, not a new grid. |
| etf-tsmom-ls | PASS → shadow/paper eligible, 10% cap | Weak promising historical result: SR .419, t1.36, DD−11.36%, PBO .89. **Keep capped**; apply the already declared fill-NAV rule, never waive it. |
| crypto-trend; crypto-trend-basket | INCUBATE → shadow/paper eligible | Insufficient alpha evidence (alpha t .787/.675); base DD−34.98%/−43.25%. **Investigate execution** under existing allocation/kills; #321 first. No current holdings inferred. |
| crypto-trend-atr-stop; crypto-trend-basket-atr-stop | PASS, live=false → validation research | Promising overlay references (SR .849/1.137, DD−21.75%/−28.12%); actual base sleeves use these stop rules. **Combine evidence**, not additional allocations. |
| sma-trend-broad-replication | PASS, live=false → validation research | Promising replication SR .798/t2.48/DD−9.91%. **Keep** evidence, no second sleeve. |
| etf-sma-trend-volmanaged | PASS, live=false → research | Incremental claim insufficient: SR .962 vs .969 and same DD. **Pause replacement**; do not treat a gate PASS as beating base. |
| etf-sma-trend-atr-stop; etf-sma-trend-ls; ibs-reversion; vix-term-regime-ls | FAIL → recommend paused | Rejected development DSR .6146/.7424/.8900/.8987. IBS also failed realistic close timing. **Pause**, preserve result; no rounding into PASS. |
| commodity-trend-carry-ls; country-momentum-ls; multi-asset-trend-ls | FAIL → recommend paused | Rejected development and holdout; holdout SR .395/−.020/.320. No new parameter search. |
| news-drift-big-names; overnight-drift; sector-rs-ls | FAIL → recommend paused | Rejected selection/holdout requirements; DSR .3882/.3681/.2080. Positive isolated headline return does not rescue selection/alpha. |
| stock-52w-high-ls; stock-momentum-ls; stock-reversal-ls | FAIL → recommend paused | Rejected DSR .0287/.5233/.0210 and weak/negative holdout. Do not revive for a recent price narrative. |
| dual-momentum; etf-tsmom; halloween; momentum-turning-points | FAIL → recommend paused | Rejected benchmark alpha (t−.212/.226/−1.338/.742); turning-points SR .465 also below incubation .5. No new holdout look. |
| sector-momentum; spy-putwrite-vrp; three-pillar-score; turn-of-month | FAIL → recommend paused | Rejected alpha t .397/−1.284/−.168/−.034. Put-write index is not executable SPY options evidence. |
| ibs-international-replication; ibs-sectors-replication; rsi2-pullback; pre-fomc; vol-carry | FAIL → recommend paused | Rejected holdout SR .308/.067/.119/−.300/.025 plus other failures. No tuning around the seen window. |
| crypto-risk-regime; crypto-xsmom | FAIL → recommend paused | Rejected DD−50.83%/−64.07% against their recorded −45% bar, plus alpha weakness. Do not substitute a different threshold. |
| crypto-trend-ls-etf; crypto-trend-ls-perp | FAIL → recommend paused | Rejected SR .178/.240, t .379/.517; ETF DD−53.37%. No leverage expansion. |
| crypto-weekend-reversal | DEVELOPED, no verdict/holdout → recommend paused | Rejected on development: DSR .1608, SR−.1509, DD−90.49%, four variants; holdout untouched. #360 owns truthful UI/registry state, not a duplicate implementation here. |
| perp-funding-carry | study edge / mapper PASS, live=false → research | Promising conditional simulation, not executable proof. Recent annual returns decayed (PROGRAM); **watch #29**, compare cash, financing, liquidation and transfer risk before more work. |
| cross-venue-funding-spread | study no edge / FAIL → recommend paused | Rejected dev DSR0/SR−.646; later positive holdout cannot repair selection. |
| cross-venue-dislocation | inconclusive / mapper FAIL → paused | Insufficient: zero selected-rule trades; 48-day holdout cannot satisfy 50 independent-trade-day bar. Keep this seen window, no extension. |
| kalshi-crypto-vol-fair | no edge / FAIL → research paused, scanner shadow | Rejected selected θ=.10 rule−3.21¢, 314 events, event t−1.95; scanner θ=.03 result−4.1¢/t−6.25 is a distinct comparison. **Keep scoring, stop building**. |
| kalshi-weather-nws-pfm | no edge / FAIL → research paused | Rejected−4.629¢, 621 events, event t−5.42; historical overlapping research limits blindness claims. |
| kalshi-long-horizon-favourite | developed study, mapper NOT_RUN → research paused | Insufficient dev+1.81¢, 83 events, event t1.59; no holdout. Not unrun. Kalshi freeze bars advancement. |
| hrp-allocator | no edge / FAIL → paused | Rejected development paired HAC t−.40; no holdout. Keep allocation policy. |
| cpcv-gate-check | diagnostic, mapper NOT_RUN → completed research diagnostic | Robustness evidence, not a strategy; historical IBS PASS row is superseded by current individual FAIL. Keep diagnostic and limitations. |
| ai-ideas / AI Kalshi forecasts (outside 47 specs) | existing labelled paper/demo | Insufficient prospective evidence. **Keep within existing controls**; paired same-packet non-AI baseline in docs/archive/PAIRED_ANALYST_EVALUATION.md/#280, timestamp/model/prompt/cost capture before comparison. No reconstructed historical predictions. |
| asset_fair / crypto_fair / weather and other scanners | existing shadow/demo rules, not new promotion | asset_fair adverse−7.6¢/t−2.57 on 10 events; user shadow-only decision retained. Others follow their own existing gates; current scorecards unobserved here. No new Kalshi model work. |
| OKX hedge/mirror; execution probes; retired Kalshi perps | operational overlay / diagnostics / retired entries | Insufficient as alpha evidence. **Keep accounting separate**; compare hedging with smaller original risk/cash. Kalshi perps flatten only under existing ownership. No service/position changed by this register. |

Four failed specs (`commodity-trend-carry-ls`, `country-momentum-ls`, `multi-asset-trend-ls`,
`vix-term-regime-ls`) still declare `live=true`; the FAIL verdict prevents source eligibility. "Recommend paused"
is a lifecycle recommendation, not a claim that this audit changed a runtime switch or stopped holdings.

### Bounded initial campaign

Start now with the committed measurement protocol, not another sweep. Search allowance for this iteration:
**one measurement design, zero new alpha variants, zero holdout re-looks**. Existing trials remain append-only.
The first executable task is independent known-answer accounting/attribution feasibility after executor/budget
authority is resolved; collection/results are **not started** by writing the protocol.

1. **Trend/momentum and its execution (active research priority).** Freeze current ETF SMA selected config,
   six unleveraged ETFs SPY/EFA/IEF/DBC/VNQ/GLD, completed adjusted daily inputs, existing next-session rules,
   sizing/8bp stress and existing stops. Compare fixed passive same-universe exposure, SPY and cash on matched
   dates; no retrospective parameter selection. Old holdout is spent. #321 compares the crypto basket's costs
   against the Alpaca USD open with a40bp diagnostic threshold. That cannot validate the Binance USDT backtest
   reference or clear the baseline cost-comparability blocker; secondary venue/currency attribution is still
   necessary. It neither broadens this ETF universe nor promotes crypto alpha.
2. **Funding carry (watch only).** Economic payment for bearing funding/basis/liquidation risk; only #29's
   existing condition reopens its preregistered intraday stress. Freeze original config; cash is essential
   comparator. No additional venue or carry allocation. Current assumption/venue feasibility unresolved.
3. **Options variance premium (paused).** Existing put-write result rejected and index execution is unsuitable.
   A genuinely different executable hypothesis would need its own file, costs, availability and bounded
   parameter allowance before work. No search or new capital is allocated here.

Maintenance: retain config/data versions, missing-feed/attribution flags and estimated fees with each forward
record; reconcile broker events before returns; review only on material missingness, policy/version change,
existing kill trigger or the fixed study endpoint. A material change ends comparability and requires a newly
declared measurement cohort, never silent stitching. Source review and known-answer checks are distinct from
evidence of an economic effect; inconclusive results are valid.

## Original inventory (2026-09-27 at dd339a7; historical)

Written 2026-09-27 against `origin/develop` at `dd339a7`. It is an inventory and a recommendation, not a study: no
develop, holdout, backtest or download ran, no trial was appended, and no production state was read. Every number
comes from code or committed records (`lab/results/<experiment>.json`, `lab/experiments/*.toml`, CHANGELOG, release
notes). Anything that needs production state is marked **[prod]**, and the files it needs are listed in section 6.

## 1. Summary

`lab.live.passing()` on develop's records returns four Alpaca sleeves. Their allocation comes from `allocation_view`,
their kill rule from `kill_rule`, and the live exit rule from `exits.rule_for`.

| Sleeve | Verdict, tier | Allocation of equity | Kill (model-NAV DD) | Live rule vs registry holdout | Holdout stress (Sharpe / t / max DD) | Forward daily returns now | Forward vs backtest band |
|---|---|---|---|---|---|---|---|
| `etf-sma-trend` | PASS, promoted | 56.0% (Sharpe rule 55.86%, +0.14% freed by the tsmom cap, then clipped at 70% of the 80% budget) | −20%, user `SLEEVE_KILLS` | same rule (no exit overlay) | 0.97 / 3.06 / −8.5% | model 0 (first session Fri 09-25; first return at Mon 09-28), fill 0 (inception Mon 09-28) **[prod]** | **blocked**: no baseline artifact |
| `etf-tsmom-ls` | PASS, promoted, capped | 10.0% (rule 24.14%; 14.0% of equity left in cash) | −25%, from the `ALLOCATION_CAPS` kill | same rule | 0.42 / 1.36 / −11.4% | model 0 (first session ≥ 09-25), fill 0 (inception Mon 09-28) **[prod]** | **blocked**: no baseline, and the cap-lift test is undefined |
| `crypto-trend` | INCUBATE | 10.0% | −25%, incubation | **differs**: live adds a fixed 2×ATR(20) intraday stop; the matching holdout is `crypto-trend-atr-stop` (0.85 / 1.88 / −21.8%) | base 0.60 / 1.31 / −35.0% | model ≤ 2 (sessions 09-25..09-27), fill 0 (inception at the first crypto session after the deploy, 09-27 by code path) **[prod]** | **blocked**: no baseline, wrong reference experiment |
| `crypto-trend-basket` | INCUBATE | 10.0% | −25%, incubation | **differs**: live adds a 2×ATR(20) trailing close stop; the matching holdout is `crypto-trend-basket-atr-stop` (1.14 / 1.88 / −28.1%) | base 0.97 / 1.72 / −43.3% | model ≤ 2, fill 0 (inception 09-27 by code path) **[prod]** | **blocked**: same as above |

Cash is 14.0% of equity (`cash_reason`: "70% single-sleeve cap binds; freed by the etf-tsmom-ls cap"). The
`ai-ideas` 5% sleeve (forward basis `fills`) and the OKX demo perps mirror of the crypto sleeves are budgeted apart
and are out of scope here. The mirror is a second execution venue for the same crypto signals, not a sleeve.

**Bottom line:** no live sleeve can get a forward-vs-backtest band under the current contracts. The first blocker is
not the calendar. All four sleeves (and both ATR-stop references) were held out on 2026-09-25, before baseline export
existed, so `holdout.baseline` is null and README forbids any backfill or re-look. Forward vs **benchmark** (model or
fill NAV vs SPY or BTC on the same dates) is not blocked and needs only production records. Execution cost is
*plausibly* the forward quantity that resolves soonest, but that is a hypothesis: its variance, session dependence
and record coverage have not been measured (section 5).

## 2. Forward evidence per sleeve

**What exists or will exist (code).** Each session writes both of these:

- **Model NAV** (`live.track_sleeve`): the sleeve's target holdings, marked from the previous session's closes to
  this one's, **before fees**. It moves even when every order fails. The kill rules read it, and the terminal's
  `sleeve_history` rebuilds it from the journal's executed session reports (`runs`). Its first point is 1.0, so the
  first forward *return* comes at a sleeve's second session.
- **Fill NAV** (`lab/fill_nav.py`, released 2026-09-26 14:46 in `docs/releases/2026-09-26-1446.md`): broker fills of
  the bot's orders, attributed per sleeve by each order's `split`, marked on the same closes, net of fees. Each sleeve
  gets one record per session in `valuations.jsonl` (append-only; readers keep the last record per
  `<run id>:<sleeve>`). Fields: `model_nav`, `fill_nav`, `divergence` = model − fill, `status`
  (`inception` / `reconciled` / `unavailable`), `reason`, `fees`, `fee_basis`, `capital`, `capital_flow`, `config`.
  An unavailable day is null, never zero, and its P&L waits for the next reconciled valuation, so a later point can
  cover several days.

**Go-live dates.** None is recorded in the repo. The terminal derives "first traded" from the production journal
(`terminal/service.py` `sleeve_history`) **[prod]**. What the repo does pin:

- The trader first ran on 2026-09-25 (`4fb38b6`).
- The first US open was 2026-09-25 with four OPG orders (SPY, EFA, VNQ, DBC, all `etf-sma-trend` names). Three
  expired, so the reconciler was added that day (CHANGELOG, 2026-09-25).
- The crypto sleeves traded from the 2026-09-25 00:10 UTC session. Their ATR stops were wired the same day.
- The `etf-tsmom-ls` holdout finished 2026-09-25 12:52Z, so its first session came no earlier than that day.
- The cap and the kill were decided 2026-09-26.

**Inception basis (code-path inference, not an observed production fact).** `fill_nav.seed` seeds a sleeve only
when it has non-empty targets, has no fill book yet and is not killed. It then gives it the account quantity no
seeded book already claims, pro rata by the unseeded sleeves' targets and **capped at each target**. If the live
sleeves held positions at the 2026-09-26 deploy, their epochs were seeded. Under the UI_SPEC contract, that makes an
epoch `modelled`, not `broker-confirmed`, until a new epoch starts (a kill and revival). Whether each epoch was
actually seeded, and how much of the account the seed claimed, is **unknown until the production `fill_book` and the
first `inception` records are read [prod]**. The cap means the seed need not reproduce the account total: a position
above the sleeves' targets stays unclaimed. Where seeding did happen, the per-sleeve split is an approximation
wherever sleeves share symbols:

- ETF: SPY, EFA, IEF, GLD, DBC and VNQ are in both ETF universes.
- Crypto: BTC and ETH are in both crypto universes.

The approximation should wash out as seeded lots trade away: weeks for the basket (about 10 turns a year), months
for `etf-sma-trend` (about 1.8 a year). Alpaca crypto fees are **estimates**. Fill NAV charges the 25 bp schedule
unless the paper account reports CFEE/FEE activities for the order, and the fill record has no reported fee at all
(section 4). Whether any CFEE has ever been reported is **[prod]**.

**How many observations mean anything.** Assume the forward Sharpe equals the live rule's holdout stress Sharpe. The
time to reach t = 2 is (2/SR)² years:

| Sleeve (live-rule Sharpe) | Years to t = 2 | Forward days | 20-day 90% band on cumulative return, from holdout vol |
|---|---|---|---|
| `etf-sma-trend` (0.97) | 4.3 | ≈ 1,070 NYSE days | ± 3.4% (vol 7.3%) |
| `etf-tsmom-ls` (0.42) | 22.8 | ≈ 5,750 NYSE days | ± 3.2% (vol 6.9%) |
| `crypto-trend` + stop (0.85) | 5.6 | ≈ 2,030 days (24/7) | ± 9.8% (vol 25.5%) |
| `crypto-trend-basket` + stop (1.14) | 3.1 | ≈ 1,130 days (24/7) | ± 9.4% (vol 24.3%) |

The band widths use √(20/252) for ETFs and √(20/365) for crypto.

Consequences, with no bar changed:

- README's 20 forward days is an *eligibility floor* for a band, not significance. At 20 days a band catches only
  gross breakage: a sign error, a missed rebalance, a cost blow-up.
- The incubation graduation rule ("6 months of positive forward results", `registry.INCUBATION`) is about 180 crypto
  days. That is a sign test with low power at these Sharpes, and it should be judged on fill NAV, not model NAV (the
  model NAV is before fees).
- The `etf-tsmom-ls` cap stands "until its forward record matches the backtest", but no test for "matches" is
  pre-registered. At Sharpe 0.42, a return comparison cannot resolve the question for years. The desk needs a
  pre-registered criterion (for example, the realized fill-vs-model gap and cost within the stressed assumption, and
  the drawdown inside the holdout band), set by the user. It must not be improvised later. This inventory does not
  change the cap.
- Model − fill **divergence** and per-fill **cost** are *expected* to be far less noisy than returns, so they may
  resolve in weeks. That is a hypothesis to test: no variance, dependence or coverage estimate exists in the repo.

## 3. What stands between each sleeve and a forward-vs-backtest band

`lab.baselines.assess_readiness` is the gate. Its blockers, applied to the live sleeves:

1. **`baseline_unavailable` (all four; decisive).** `holdout.baseline` is null for all four sleeves and for both
   `-atr-stop` references (holdouts of 2026-09-25, before `1654f9f` added export). The one artifact in
   `lab/results/baselines/` belongs to `spy-putwrite-vrp` (FAIL, not live). README: "no backfill/relook is
   authorized", and chart equity points (the roughly 440 weekly holdout points stored per sleeve) "are never
   substituted". The permitted routes are:
   - a genuine data fix that bumps `DATA_VERSION`, which allows one clean re-look on the same config;
   - an explicit user decision that re-simulating a frozen, already-seen config to regenerate its series is not a new
     look.

   Without one of these, no live sleeve ever gets a band under schema 1 or 2.
2. **`evaluation_revision_not_pinned` (all four).** `evaluated_at_commit` and `evaluation_provenance` are null
   because the holdouts predate provenance pinning. README says historical holdouts "remain unpinned".
3. **`authoritative_calendar_not_certified`.** #307 (`lab/nyse_calendar.py`) is necessary but not sufficient:
   - It covers **2025–2027 only**. The ETF holdouts span 2018-01-02 to 2026-09-25, so 2018–2024 have no authority,
     including the 2018-12-05 unscheduled closure.
   - `lab/baselines.py` does not consume it. Schema 1 hard-codes `complete_market_calendar: False` and `validate`
     rejects any certification, so a new versioned artifact contract (schema 2) plus producer changes are required
     (`docs/baseline-readiness.md`, "smallest next certification slice").
   - Early closes matter for the mark cutoff (13:00 ET) but not for fills, because the ETF sleeves execute
     `next_open` at 10:00–10:10 ET.
   - The crypto sleeves need an explicit UTC 24/7 session authority plus listing boundaries for the basket's 32 coins
     (HYPE, TRUMP, ONDO and others listed inside the holdout). `data._clean` can drop whole dates and carry prices
     forward invisibly.
   - Its forward-side coverage is fine through 2027-12-31, provided `LAST_YEAR` is bumped. `/healthz` shows
     `calendar.covered_through`.
4. **`input_missingness_provenance_unavailable` (all four).** Normalized frame hashes cannot show which cells were
   imputed. The fix needs raw snapshots and cell masks captured *before* an evaluation, so it cannot be retrofitted
   to these holdouts.
5. **`cost_compatibility_unknown`.** See section 4. Specific gaps:
   - The model NAV is before fees while the holdout is net of stressed costs.
   - Fill NAV omits equity regulatory sell fees and has **no borrow ledger**, but the `etf-tsmom-ls` holdout charges
     1%/yr borrow on its shorts (`BORROW['etf']`). Its fill NAV is therefore biased *up* against its backtest.
6. **`forward_basis_compatibility_unknown`.** Four mismatches need an explicit contract:
   - The crypto sleeves trade *with* ATR stops, so the base experiments' holdouts are the wrong reference; the
     comparison must use the `-atr-stop` holdouts.
   - ETF fills happen at 10:00, while the backtest executes at the open and the valuation marks on closes. The
     execution-timing study measured the 10:00 vs open difference at −0.5 bp (t −0.15) for sma and 0.0 bp for tsmom.
   - Seeded epochs.
   - Multi-day points after unavailable days, and allocation changes recorded as capital flows. The 2026-09-26 cap
     changed tsmom's capital denominator mid-record.

**Usable now:**
- forward vs benchmark on model NAV and fill NAV;
- model − fill divergence as an implementation-shortfall series;
- per-fill slippage against the recorded reference price (section 4 names it and its lag), with fees estimated;
- drawdown against the kill rules.

**Blocked:** any statement that forward returns are inside or outside the backtest band.

## 4. Transaction costs: modelled vs measured

| | Backtest (modelled) | Forward (fill NAV) | Measured against a mid |
|---|---|---|---|
| ETF sleeves | 3 bp base / **8 bp stress** per unit turnover (`cost_bps × turnover`); tsmom adds 1%/yr ETF borrow on shorts | 0 commission; regulatory sell fees omitted; no borrow | `fill_quality.sqlite` slippage against an Alpaca **IEX** reference (`feed=iex`, one venue, not the NBBO), with the source named in the next list |
| Crypto sleeves | 30 bp base / **40 bp stress** per side | CFEE/FEE when the account reports it, else the 25 bp schedule (`fee_basis: schedule…`): **estimated** unless reported | slippage against the Alpaca crypto reference named below; `fee_model` = 25 bp (an estimate); **the reported fee (`fee`) is null for every Alpaca fill** (`ledger.sync_alpaca` passes none), so `fee_actual_bps` is null and fees cannot be measured from this record |
| Research priors | `lab/results/execution_timing.md` (historical bars, not our fills, **gross of fees**). The ETF 10:00 window is as cheap as the open. For crypto, the live 00:10 fill is *proxied* by the 00:00–01:00 hourly VWAP, which was the lowest gross point measured; delaying cost more. Quoted Alpaca half-spreads (alts 5–37 bp, BTC 1.5 bp) were **not** narrower at 00:10 than at other hours. This supports "do not trade late", not "00:10 is the cheapest all-in hour" or "≤ 40 bp". | | |

**What the "mid" in `fill_quality.sqlite` actually is** (`lab/marketdata/fills.py` `record_fill` and `mainnet_mid`,
lines 121–136). There is no mid at the fill instant. `mid_source` is one of:

- `quote`: the venue's **current** quote (bid+ask)/2, read when the background recorder processes the fill, used only
  if the fill is ≤ `FRESH_S` = 90 s old. It lags the fill by 0 to 90 s. Alpaca fills reach the recorder through the
  periodic ledger sync, so how often they arrive within 90 s is **[prod]**.
- `bar_1m`: (open + close)/2 of the venue's **1-minute trade bar** containing the fill, for fills up to
  `MAX_LOOKBACK_MIN` = 1,000 minutes old. It is a trade-price proxy, not a quote mid. It carries bid-ask bounce, has no
  spread information (`bid` and `ask` are null), and a thin alt with no trade in that minute has no bar.
- `given`: a mid the caller passes. The Alpaca path passes none.
- `unavailable` or `unit_mismatch`: no slippage.

Existing records therefore do **not** certify contemporaneous all-in execution cost. At best they give slippage
against a lagged quote or a 1-minute trade proxy, plus an estimated fee.

Caveats on the measured side:

- `venues[].quality` (`lab/marketdata/execution.py`) is **per venue, not per sleeve**. It pools strategy, probe and
  other fills over the last 200 fills.
- Per-sleeve cost needs the `alpha` column. Netted session orders are tagged `a+b`: the ETF sleeves overlap on six
  symbols and the crypto sleeves on BTC and ETH.
- Readiness judges data parity only after `READY_FILLS` = 20 measured fills.
- Alpaca paper fills are simulated off the same quotes, so slippage measures spread capture, not market impact or
  queue position. It is a lower bound on live cost.
- Production numbers (n, median and p90 slip per venue) are **[prod]**. Nothing in the repo holds them.

Where the stress is most plausibly optimistic (an arithmetic hypothesis, not a measurement): `crypto-trend-basket`
turns over about 10.3 times a year (the ATR-stop holdout). If its thin coins pay the 25 bp scheduled taker fee plus
their quoted 5–37 bp half-spread, the cost is **30–62 bp per side against a 40 bp stress**. Each 10 bp per side is about 1.0% a year on this sleeve. The ETF sleeves (0.5–2.5 bp half-spreads
at 10:00 against an 8 bp stress) and `crypto-trend` (BTC and ETH, 1.5 bp half-spread) have ample margin.

## 5. Recommendation: one execution evidence task, feasibility first

**Hypothesis to test (implementation shortfall, Perold 1988; effective bid-ask spread, Roll 1984):**
`crypto-trend-basket`'s execution cost on Alpaca per side is at or below the 40 bp stressed cost its holdout
assumed. The cost is signed slippage against a pre-registered reference price plus the fee. Today the fee can only be
the **estimated** 25 bp schedule, labelled as such. Nothing here says 00:10 UTC is the cheapest all-in hour; the
timing study supports only "do not trade late" (section 4).

Why this is the candidate:
- **Stakes.** On quoted spreads, this sleeve has the thinnest margin between modelled and plausible cost (section 4).
- **Governance.** It needs no backtest, no holdout and no Kalshi work.
- **Decisions it informs.** It feeds the basket's incubation graduation (after fees) and the cost-compatibility
  blocker above.
- **Power is unproven.** Whether cost resolves faster than returns depends on per-fill variance, dependence within a
  session and record coverage. None of these is known from the repo.

**Step 1: an evidence-feasibility check (this is the next task, #321), not yet a pre-registered study.** Before any
outcome is read, the #321 pre-registration must state:

- **Reference price, with its venue, lag and bias.** The backtest's price is the **open of the day after the signal
  bar** (t+1), on **Binance USDT** history. The live fill is on **Alpaca USD** at least 10 minutes later. The
  candidate references are:
  - (a) the Binance `<COIN>USDT` open of bar t+1, which is the backtest's own price;
  - (b) the Alpaca `<COIN>/USD` 1Day open of bar t+1, which is venue-matched.

  Neither is the signal bar's own open. Which one is primary is a feasibility question, and the other is reported
  alongside it. Neither is a mid, and neither is identical to both the backtest price and the live venue. The
  `fill_quality` reference (`quote` lagging by ≤ 90 s, or the `bar_1m` trade proxy) is a secondary diagnostic reported
  by `mid_source`, never pooled with the primary. See the worked example below.
- **Fees.** The fee is the 25 bp schedule, labelled *estimated*, unless reported CFEE/FEE activities exist for the
  order. Slippage is tested separately from the fee.
- **Sample and attribution.** Fills whose `alpha` is `crypto-trend-basket` alone. BTC and ETH orders netted with
  `crypto-trend` (`a+b`) are excluded or split by the order's recorded `split`, stated in advance. A result on
  sole-owner fills covers the non-BTC/ETH coins, not the whole sleeve.
- **Horizon and inference.** A fixed final horizon in rebalances, or a stated sequential rule, with no conditional
  extension. The variance and within-session dependence assumptions behind the horizon must be written down as
  assumptions, and inference is clustered by session.
- **Coverage threshold.** The share of fills with a usable reference below which the result is `insufficient`.

- **Drift is not assumed away.** The shortfall against the t+1 open includes the price move from 00:00Z to the fill.
  Conditional on a trend decision, that move need not be zero-mean: continuation or reversal just after the daily
  close is plausible. Its sign and size are a hypothesis to test, reported as a separate component, not assumed.

**Worked UTC example** (one crypto-trend-basket session, per `lab/live.py` and `lab/backtest.py`; the dates are
illustrative, and whether 2026-09-27 is a rebalance day depends on the sleeve's 7-day schedule):

| Step | Time (UTC) | What the code does |
|---|---|---|
| Signal bar t | bar labelled **2026-09-26**, from 2026-09-26T00:00Z to 2026-09-27T00:00Z | `data.bars` labels a daily bar by its UTC start. It prefers **Binance `<COIN>USDT`** klines and falls back to Alpaca 1Day bars only if Binance fails. Which source served a live session is not recorded in the session report **[prod]**. |
| Decision | from **2026-09-27T00:10Z** (`CRYPTO_START`) | `live._plan_crypto` slices `prices.loc[:yesterday]` with `yesterday` = 2026-09-26, so it keeps completed bars only. Targets come from the close of bar t (as of 2026-09-27T00:00Z). The same close marks the model NAV and the fill NAV (`last`). A missed session runs late, possibly hours later; one blocked by stale data retries every 15 minutes. |
| Order submit | seconds after the decision, ≥ 00:10Z | Alpaca market orders, `gtc`: buys by USD notional, sells by quantity. Submit times are in `fill_book.pending[*].submitted_at` and `decision_trace.jsonl` **[prod]**. |
| Fill | Alpaca `transaction_time`, expected ≥ 00:10Z | The Alpaca paper fill on `<COIN>/USD` **[prod]**. |
| Backtest price | open of bar **t+1 = 2026-09-27**, at **2026-09-27T00:00Z**, Binance USDT | `to_legs('next_open')`: the new weights hold from the open of t+1 (intraday leg `target.shift(1)`), and the cost is charged there on turnover. |
| Primary reference (candidate) | the same bar-t+1 open at 2026-09-27T00:00Z, from Binance (a) or Alpaca (b) | The lag to the fill is ≥ 10 minutes plus latency, or hours on a late run. |
| Recorded reference (secondary) | the fill time plus ≤ 90 s (`quote`), or the 1-minute bar containing the fill (`bar_1m`) | `fills.mainnet_mid` on Alpaca data. |

**Known, unmeasured mismatches** (feasibility questions for #321, not corrections):
- **Venue and quote currency.** The backtest's prices (and probably the live signal and the marks) are Binance USDT,
  while live fills are Alpaca USD. Alpaca data is used only as a fallback. The Binance/Alpaca and USDT/USD basis per
  coin is unmeasured.
- **Late runs.** A catch-up or stale-data retry fills hours after the t+1 open. The timing study priced this at tens
  of bp on the basket, gross.
- **Stop-fill timing.** Trailing-stop exits are checked on the completed close at the session and sell at about 00:10Z.
  The overlay backtest's exit price convention must be matched to that before stop fills are pooled with rebalance
  fills.

No fill count, standard error or confirmation threshold is asserted here. Setting them is part of the
pre-registration. The existing holdout, its costs and all bars stay unchanged whatever the result. A cost above the
stress would motivate a *new* experiment (for example, a liquidity-screened basket), not a re-labelled one.

## 6. Production data this inventory could not read

Everything below lives under `LAB_LIVE_DIR` on the production volume.

- `state.json`, from which the desk needs:
  - `runs`, for each sleeve's first executed session (the go-live date);
  - `killed`;
  - `fill_book`, for seeded epochs, pending orders and the outbox.
- `valuations.jsonl`, for the counts of `inception`, `reconciled` and `unavailable` per sleeve, `fee_basis`, and
  divergence.
- `fill_quality.sqlite`, for per-venue and per-`alpha` slippage, mid source and coverage.
- The ledger database, for order tags `strategy` / `probe` / `other`.
- `decision_trace.jsonl`, for session inputs and order ids.

The terminal serves the same data as `forward_fill` and `divergence` per sleeve, and `venues[].quality`.
