# Explore-tier protocol

**Parked 2026-11-22, entry gate shut (`safety.EXPLORE_PARTITION`), review 2027-01-15** (owner, `docs/decisions/LEDGER.md`
2026-11-22 simplification 6 line): #2341 is not built and the rules below stay as written for a restart.

**Status (2026-11-12): pre-registered (W5a, #505); no explore order is sent.** `lab/explore/trader.py` runs after
every trader session and returns a labelled refusal while the explore entry gate is shut: every entry of
`lab.trading.safety.EXPLORE_PARTITION` is still False (section 11).

The owner's decisions of 2026-09-28 (sizing, kills, the tier pause and the box, section 5; the early-signal members,
section 9; promotion by a new experiment after a forward holdout of at least 126 sessions, to INCUBATE only, section 4;
the crypto budget, section 10) are in `docs/decisions/LEDGER.md` and ADR 0007. No directional perps in explore is the
2026-10-14 decision (LEDGER, ADR 0019). The desk safeguards and what is still open are in section 14.

`lab/explore/roster.py` encodes these values and refuses any other.

W5b (shadow scorecards) and W5c (the explore trader) implement the rules. `lab/explore/trader.py`, `lab/explore/roster.py` and
`lab/explore/*.toml` are on MONEY_PATHS (`ops/review_gates.py`, #2291), so each change to them needs a risk verdict.

The roster is `lab/explore/cohort-2026-10.toml`. It is checked by `lab/explore/roster.py`, and `python -m lab.explore.roster` prints
the check, the cohort table and the luck table.

## 1. What the explore tier is

The owner's decision (2026-09-28, "start digging deeper"; `docs/decisions/LEDGER.md`, ADR 0007): an explore tier forward-trades FAIL, unrun or newly
pre-registered strategies on paper or demo, even at an expected loss, to learn how they behave while we hold them.

- **Every explore record is labelled "exploration, not evidence".**
  - Explore records never enter `lab/results/trials.jsonl`, the leaderboard or `registry.verdict()`.
  - They never change a verdict, `live.passing()` or a live allocation.
- **The incubation bar changes in one place only, by the owner's decision.** Holding a member in explore never admits it to
  INCUBATE. A member reaches INCUBATE only through a new pre-registered experiment (section 4), and the owner's decision
  lowers INCUBATE's entry holdout requirement from 250 to 126 days for that route alone. Every other INCUBATE and
  DEFAULT_PROMOTION bar stays, and the route raises the holdout t bar. PASS still needs the normal gate, through
  incubation's graduation.
- **The explore and strategy books stay apart.**
  - The explore tier never trades on the strategy account.
  - The strategy trader never trades an explore member.
  - PASS and INCUBATE strategies are not explore members.

## 2. Admission: `mechanical-v1`

A committed spec in `lab/experiments/` is a member when all of these hold:

1. it is a `backtest`, so it runs on the daily engine;
2. it has one completed holdout look, not stale and not funding-contaminated, so a frozen `selected` config and
   out-of-sample statistics exist;
3. its verdict is **FAIL**, since AGENTS.md scopes explore to FAIL, unrun or newly pre-registered strategies;
4. its strategy executes `next_open` or `close`, because `legs` is unsupported live;
5. its instrument is `spot`, because AGENTS.md says a directional perps strategy must pass the gate first;
6. its traded universe routes to one explore venue: all US equities/ETFs, or all crypto spot pairs.

Admission reads executability and governance, never holdout performance. Picking members on the already-seen holdout
is the cherry-pick that the luck benchmark (section 7) warns about. A spec's `live` flag is the strategy-account switch,
so `live = false` does not keep a FAIL spec out. Readiness (section 10) decides when a member may trade.

`lab.explore.roster.admission()` applies the rule and records every reason that applies to each spec:

| code | meaning |
|---|---|
| `study` | not a daily-engine backtest (a study or diagnostic) |
| `no-holdout` | no completed holdout look (unrun) |
| `contaminated` | more than one look, stale, or funding-contaminated |
| `gated` | PASS or INCUBATE: trades on the strategy account or is a validation reference |
| `not-fail` | any other holdout verdict than FAIL |
| `legs` | `legs` execution |
| `perps` | perpetual futures |
| `unroutable` | the universe does not route to one explore venue |

The validator refuses a roster whose members or exclusions disagree with the rule. Every backtest whose holdout was seen
by the registration date must be listed, either as a member or under `[[excluded]]`.

**Cohort 1 at registration (2026-09-28)** admits 27 of the 39 backtests: 25 stock members and 2 crypto members.

Every FAIL is a member. That includes:

- **The near-misses.**
  - vix-term-regime-ls missed the dev DSR bar by 0.0013.
  - ibs-reversion has dev DSR 0.89 and failed the close-timing check.
  - etf-sma-trend-atr-stop has dev DSR 0.61.
  - crypto-risk-regime drew down −50.8% against a −45% bar.
  - momentum-turning-points has Sharpe 0.47 against the 0.5 incubation bar.
- **The expected-loss controls:** stock-reversal-ls, stock-52w-high-ls, pre-fomc, rsi2-pullback,
  ibs-sectors-replication and crypto-xsmom.

Out:

- 8 gated specs:
  - live: etf-sma-trend, etf-tsmom-ls, crypto-trend, crypto-trend-basket;
  - live=false: crypto-trend-atr-stop, crypto-trend-basket-atr-stop, etf-sma-trend-volmanaged,
    sma-trend-broad-replication.
- 2 `legs` specs: overnight-drift and spy-putwrite-vrp.
- 1 perps spec: crypto-trend-ls-perp.
- 1 unrun perps spec: crypto-weekend-reversal.
- 8 studies.

Each `[[excluded]]` entry says why in plain words.

## 3. Frozen configurations

- **Members from results.** A member copies these fields verbatim from `lab/results/<name>.json`:
  - `selected` (as `config`);
  - `hypothesis`, `verdict`, `strategy`;
  - `reasons` (as `gate_reasons`);
  - the holdout stress statistics.

  It also copies its **traded inputs** from its spec: `universe`, `signal_symbols`, `proxies` and `instrument`. The live
  path takes the universe from the spec, so a spec edit that adds or swaps a symbol is refused too. The validator
  refuses any difference, types included: `1` and `1.0` differ, as they do to a strategy.
- **The spec itself is frozen.**
  - Each member records its spec's git blob id (`spec_blob`), so any edit to the spec, even one made together with
    the roster's traded inputs, is refused until a roster PR decides the member's fate (below).
  - One edit changes nothing the trader reads: the strategy-account `live` switch (section 2). A risk-reviewed roster
    PR may re-pin `spec_blob` after it, in the same commit, with the registered blob kept as `first_spec_blob` and
    the rest of the spec unchanged. The member keeps its config, inputs and record (#2880). The validator enforces
    it without git: it rebuilds the `first_spec_blob` spec from the new one by undoing one top-level `live` line,
    parses both, and refuses unless they are equal apart from `live`, or if the old spec cannot be rebuilt or read
    (#2913). A genuine re-freeze goes through the retire or forward-only path below.
  - Every key of the spec's `[fixed]` table must be in the frozen config with the same value. `live.passing` builds a
    rule from `{**fixed, **selected}`, so a `[fixed]` key the config lacks (such as `long_only` on a half book, which
    would also double its long bound) would change the rule.
  - **The explore trader reads a member's parameters from the roster's `config` only** (`lab.explore.roster.member_config`),
    never from the spec's `[fixed]` or `grid`.
- **When a results json or a traded input changes after registration** (a bug fix with a contaminated re-run, a
  `DATA_VERSION` re-look, or a spec edit), the validator refuses the roster until a roster PR decides one of two
  things:
  - the member retires, and its comparability ends;
  - it continues as a forward-only member frozen at its original config and inputs.

  A member is never silently re-frozen.
- **Forward-only members** freeze their parameters in the roster (Correction 5). A forward-only member declares:
  - `config` and a `frozen` date;
  - its traded `universe`;
  - a `strategy` registered in the daily engine;
  - a zero-edge prior (`prior.sharpe = 0.0`) with a vol and its source.

  Cohort 1 has none. The first expected ones are the cohort-2 movers, attention and congress members (section 13).

## 4. Records and promotion

- **Labels.**
  - Every explore record, chart and API field carries "exploration, not evidence". W5b adds the EXPLORE stage.
  - Demo-venue records also carry "demo".
- **Promotion (user decision 2026-09-28; the owner chose "Faster: 126 days").** An explore member is promoted only by a new
  pre-registered `lab/experiments/<name>.toml`, **one per member per cohort**. That experiment:
  - is registered in the member's `promotion` table in the same PR that adds the toml (`experiment`, `tier`,
    `toml_pr`, `toml_blob`);
  - tests the member's frozen strategy, config (as its `[fixed]` table, with no grid) and traded inputs, exactly;
  - carries the cohort's `[promotion]` table exactly, unchanged since it was registered;
  - pins its holdout window in advance, `holdout = [start, end]`: the start on or after the cohort start, the end an
    NYSE session at least **126** sessions on (session 126 counts the start as session 1);
  - is merged into develop before its holdout starts;
  - is evaluated once, at the pinned end.
- **Promotion reaches INCUBATE only** (`docs/decisions/LEDGER.md`, ADR 0007); never straight to PASS.
- **What this changes, plainly.** The owner's decision **lowers INCUBATE's entry holdout requirement from 250 to 126 days**
  for explore promotions. The mechanism already exists in the registry, and this PR doesn't touch `lab/research/registry.py`:
  `registry.Experiment.load` merges a toml's `[promotion]` table over `DEFAULT_PROMOTION`. For cohort 1 (N = 27) the
  promotion toml's `[promotion]` must be exactly (`lab.explore.roster.promotion_override`):

  ```toml
  [promotion]
  min_holdout_days = 126
  min_holdout_alpha_t = inf
  min_holdout_t = 3.15
  ```

  - `min_holdout_days = 126` is the decided holdout length.
  - `min_holdout_alpha_t = inf` makes the alpha check unpassable, so `verdict()` can only return FAIL or INCUBATE.
    INCUBATE is its one branch with a failed check: alpha t ≥ `INCUBATION['min_alpha_t']` (0.5) and Sharpe ≥
    `INCUBATION['min_holdout_sharpe']` (0.5). It can never return PASS. A days-only override would let a strong
    126-day holdout score PASS, and `live.passing()` would then trade it.
  - `min_holdout_t` raises DEFAULT_PROMOTION's holdout t bar from 1.0 to the cohort's multiple-testing bar (below).
  - Every other `DEFAULT_PROMOTION` bar stays: dev DSR 0.90, holdout Sharpe 0.40, drawdown −35%.
  - PASS still needs the normal gate (250 holdout days), reached through incubation's graduation: six months of
    positive forward results and the −25% kill.
- **The gate is the registry; the roster registration is a record.** `registry.verdict` scores the promotion toml
  with that table, and `live.passing()` trades what it scores, whatever the roster says. So every bar that must bind
  what trades is in the `[promotion]` table, and tests run the table through `registry.verdict`: a 130-session holdout
  at t 2.5 scores FAIL, at t 3.15 INCUBATE, and never PASS. The validator checks that the member's registration and
  record are true; the strategy trader never reads them.
- **Every promotion-shaped spec must be registered.** `registry.verdict` scores any committed toml, so the validator
  checks every spec other than the members' own. A spec is a promotion experiment when it:
  - runs a member's frozen rule, compared loosely (the same strategy, one configuration and the same traded inputs,
    whatever their order or int/float spelling);
  - carries the explore alpha cap `min_holdout_alpha_t = inf`; or
  - has a `[promotion]` table that lowers `min_holdout_days` or `min_holdout_t` below `DEFAULT_PROMOTION` (250 days,
    t 1.0). No spec outside the roster does today.

  Each must be registered by exactly one member's `promotion` table, which is then checked in full. An unregistered
  one is refused, and so is a holdout result for it. A member's table is single, so a member has at most one promotion
  experiment per cohort. The committed-roster test runs this over `lab/experiments` in CI, so an unregistered or broken
  promotion toml, or its result, cannot merge. #516 remains the registry's own guard for other overrides.
- **One look, at a pinned end (a desk safeguard, QA M2 of #507).** The holdout end is fixed in the toml before the
  start, and the registry evaluates only `[start, end]`. The validator refuses a result whose holdout does not end at
  the pinned end, so a look taken early is refused, and it also spends the one look. Nobody decides anything on a
  member's forward t before that end: the explore records (section 7) are for learning, not for choosing when to look.
  Under zero edge with the registry's statistic (400,000 simulated paths, seed 20261019), the cohort's family-wise
  error at t ≥ 3.15 is:

  | when the one look is taken | family-wise error over 27 |
  |---|---:|
  | at session 126, fixed in advance | 4.7% (4.94% in the 20,000,000-draw bar simulation) |
  | at session 252, fixed in advance | 3.4% |
  | at any session from 126 to 252, chosen while watching | 17.3% |

- **Commit and merge evidence: recorded, not proven.** Once the experiment has a result, its record must carry the
  toml's first commit and date, and the merge into develop: GitHub's `toml_merged_at` and `toml_merge_commit` (with
  the `toml_pr` and `toml_blob` of the registration).
  - Offline, the validator refuses the record unless the current file hashes to the registered blob, the recorded merge
    predates the holdout start (by UTC date), and the merge is not before the first commit, so the first commit
    predates the holdout too.
  - Wherever full history exists, the recorded commit, date and blob must match it, the first commit must not be dated
    before its parents, and the recorded merge commit must hold the toml at the recorded blob and be dated before the
    holdout start.
  - A registration whose PR merges on or after its holdout start can never record a valid result: that experiment is
    void.
  - This detects accidental edits, not a forgery: blob ids and commit dates are written by whoever commits, CI's
    checkout is shallow (depth 2) and the production image has no history, so an edited toml with an edited record
    passes offline.
  - **The binding evidence is GitHub's own record.** GitHub sets a PR's `merged_at` and merge commit on its side.
    Before a promotion is acted on, QA and W5c's release check fetch `gh api repos/<owner>/<repo>/pulls/<toml_pr>` and
    `gh api 'repos/<owner>/<repo>/contents/lab/experiments/<name>.toml?ref=<merge commit>'` and pass them to
    `lab.explore.roster.merge_anchor_problems`, which refuses unless the PR merged into develop before the holdout start, at
    the recorded time and commit, with the toml at the recorded blob. The validator itself stays offline.
  - Hardening the registry's override merge itself is a separate issue (#516).
- **Multiple-testing bar (a desk safeguard; chosen: a simulated bar on the best of the cohort).** Among 27 zero-edge
  members, the best clears the registry's holdout t ≥ 1 by luck almost surely, since the expected max is about 2.0.
  - The promotion bar is the 95th percentile of the best of N zero-edge **registry holdout t-statistics**
    (`lab.research.metrics.newey_west_t`, Bartlett, 4 lags at 126 sessions), where N is the cohort size. That statistic has
    heavier tails than N(0, 1) over a short holdout, so the normal Šidák bar Φ⁻¹(0.95^(1/N)) = 2.8946 held the
    family-wise error near 9.4% at 126 sessions, not 5%.
  - **Method** (`lab.explore.roster.simulated_t_bars`): 20,000,000 zero-edge holdouts of 126 iid N(0, 1) daily returns, seed
    20260929; for each N, the 0.95^(1/N) quantile of one member's t. The published bar is the upper end of that
    quantile's ±2 standard-error order-statistic band, rounded up to 0.01 (`T_BARS`, N = 1 to 50).
  - **Cohort 1 (N = 27): t ≥ 3.15.** Estimate 3.1452, Monte Carlo standard error 0.0019 (band 3.1414 to 3.1490); the
    simulated family-wise error at 3.15 is 4.94%. A t equal to the published bar passes, in the registry and in the
    validator alike.
  - **One bar for every length.** The critical value is highest at the shortest holdout: in 2,000,000-draw checks
    from 126 to 1,000 sessions (including the lag change at 273) it stays below 3.15, for example about 3.02 at 252
    and 2.97 at 500. So the 126-session value is the conservative one and applies to every promotion holdout. It
    needs an annualised Sharpe of about 4.5 over 126 sessions, 3.15 over 252 and 2.2 over 500. The fast route is open
    only to an exceptional forward record.
  - **Robustness.** Heavier-tailed or GARCH returns lower the critical value (3.05 for t₃ and 3.10 for GARCH(1,1) in
    2,000,000-draw checks), and so does negative autocorrelation. Positive daily autocorrelation raises it: about 3.19
    at ρ = 0.05 and 3.24 at ρ = 0.10, where 3.15 holds the family-wise error near 5.5% and 6.3%. The iid-normal null
    is the reference; positive correlation between members makes the bar more conservative.
  - The alternative, Holm across the cohort's claims, needs the full set of claims at once, but claims arrive at
    different times.
- **Dev DSR is not re-deflated.** The promotion toml runs one configuration, so its dev DSR is deflated at 1 trial,
  not at the member's original grid. The route rests on the forward holdout, which is out of sample for that search,
  and on the cohort bar; the member's original dev DSR stays on its card.

## 5. Sizing, kills and the box (user decision 2026-09-28)

The owner decided equal risk, at most 10% of the explore account per member, long exposure of at most 100% of the account
(no borrowing for longs), a −20% latched kill per member, a −10% tier pause and a 126-session box.

**The account is partitioned.** This is a sizing detail within that decision. The same-day AI sleeve trades 5% of the
same explore account (2026-09-28, `docs/decisions/LEDGER.md`), so:

- the cohort's worst-case long exposure is at most **95%** of the account;
- the AI sleeve holds its **5%**;
- the validator refuses any roster where the two sum to more than 100%.

### Equal risk per member

A member's share of its venue account is `size_i = min(cap, r / σ_i)`:

- `σ_i` is the member's holdout stressed annual vol;
- `r` is set so that the worst-case long exposure equals the cohort share: `Σ size_i · L_i = 0.95` on the explore
  account, and 1.0 of the crypto budget;
- `L_i` is the member's maximum long exposure per unit of capital, read from its strategy code (`max_long_gross`):
  1.0 for most members, 0.5 for the dollar-neutral quantile and sector books, and 0.4 for vol-carry;
  - a test runs each price-driven member's strategy on synthetic prices and checks the bound holds;
- capped members free room for the others, and sizes are floored to 4 decimals.

The validator recomputes every size from this rule (`cohort_sizes`). It never trusts the roster's `size` or its
`max_long_gross`.

The sizes, the worst-case long, gross and short exposure, and each crypto member's share of the crypto budget are
derived numbers: `lab.explore.roster.cohort_sizes` computes them and `python -m lab.explore.roster` prints each member's size.

- Shorts are impossible in a cash account. **The explore account must be a margin account with shorting enabled**,
  and W5c's trader checks it at boot (Alpaca's account `multiplier` above 1 and `shorting_enabled`) and sends no order
  otherwise. Longs stay within the cohort share plus the AI sleeve's 5%, so no borrowing is needed for longs.
- Members that are not ready (section 10) keep their shares in cash.
- The 10% cap applies to the explore account; the crypto members share their own budget
  (`lab/explore/roster.py` `CRYPTO_BUDGET_USD`) by equal risk.

### Kills and the box

- **Member kill: −20% from peak.** It is measured on the member's model NAV marked on closes (the live kills' basis),
  with fill NAV recorded beside it.
  - It latches and flattens, and only the owner clears it.
  - −20% sits between the AI sleeve's −15% and incubation's −25%.
  - Each card shows the model's P(kill) (section 6):
    - about 0.75 for crypto-risk-regime and for crypto-trend-ls-etf;
    - about 0.97 for crypto-xsmom;
    - at most 0.12 for every other member.

    About 3 kills are expected across the cohort. Those likely kills are themselves a finding.
- **Tier pause: −10%.** When a venue book's NAV falls 10% below its peak, new entries and adds pause until the owner clears
  it. Exits and kills still go out.
- **Box: 126 NYSE sessions.** The start is session 1 and the review is session 126 (`lab.explore.roster.review_date`, on
  `lab/calendars/nyse.py`). The review date is fixed at the start and never extended.

### Rounding

- Positions round to whole shares toward zero (`live.whole_shares`).
- A rebalance smaller than 0.5% of member capital is skipped (`live.MIN_TRADE_FRACTION`).
- Each session records the member's rounding gap, Σ|w_held − w_target|.
- A member whose median gap over the box exceeds 25% of its capital is reported **rounding-distorted**: its record
  then measures what this size can hold, not the rule. It is never silently resized. The single-stock long/short
  members (X21 to X23) will likely fall there. This rule awaits risk review in W5c.
- Fractional long orders in the open session are an option for W5c. Fractional orders cannot be shorts or `cls`.

## 6. Strategy cards

Every member has a card with these fields:

- `mechanism`: the mechanism;
- `who_pays`: who pays the premium;
- `works_when` and `fails_when`: the regimes where it works and fails;
- `role`: one or more of diversifier, hedge, regime flag, carry, momentum, mean reversion, seasonality, event, factor;
- `useful_for`: what it is useful for;
- `learn`: what we would learn from holding it.

The member also carries its `comparator` and an `expected` block of **model estimates**. The model is a geometric
Brownian motion at the holdout Sharpe `S` and annual vol `σ`, drift μ = S·σ, over the box of `τ = 126/252 = 0.5` years,
marked daily (126 sessions, or 183 UTC days for crypto):

- mean simple return = exp(μτ) − 1
- median and 90% band = exp((μ − σ²/2)τ ± 1.645·σ√τ) − 1, with volatility drag
- P(loss) = Φ(−(S − σ/2)·√τ). Under zero edge this is above 0.5, because the NAV compounds.
- P(kill) = P(the NAV falls 20% below its running peak on some daily mark)

P(kill) is computed exactly for that model, without sampling (`p_kill`):

- the drawdown is a Markov chain on a 400-cell grid, whose result is unchanged at 1,600 cells;
- a test checks it against a seeded simulation.

These are model estimates and they flatter the members:

- a selected config's holdout Sharpe is biased up;
- fat tails and autocorrelation are ignored.

`ibs-reversion` also carries an `expected_early` block, from the Sharpe of its signal computed at 15:30 in
`lab/results/ibs_timing.json`. That block mixes windows: the 15:30 Sharpe is from 2023-26 and the vol from the 2018-26
holdout. The validator recomputes every model number.

`lab/explore/sleeve-cards.toml` holds the same cards for the 8 PASS/INCUBATE backtests (Correction 10). They are not
members, and their P(kill) is at the explore −20% kill for comparison only.

## 7. Luck benchmark

After T sessions, a zero-edge member's t-statistic is about N(0, 1). The registry's HAC t has heavier tails over a short
holdout (about twice the normal tail beyond 2.9 at 126 sessions), so this table, a normal approximation, understates
luck at short horizons; the promotion bar is simulated for that statistic instead (section 4). The best of N zero-edge
members therefore shows, by luck alone, about:

- E[max t] = ∫ z · N·φ(z)·Φ(z)^(N−1) dz (`lab.explore.roster.expected_max`, Simpson's rule on [−10, 10]);
- its 95th percentile, Φ⁻¹(0.95^(1/N)), since P(max ≤ x) = Φ(x)^N (`max_quantile`). The promotion bar replaces it
  with the simulated value for the registry's statistic: 3.15 for N = 27 (section 4);
- the annualised Sharpe equal to that t after T sessions, t·√(252/T).

| N | E[max t] | 95th pct t | Sharpe after 63 | after 126 | after 252 |
|---:|---:|---:|---:|---:|---:|
| 5 | 1.16 | 2.32 | 2.33 | 1.64 | 1.16 |
| 6 | 1.27 | 2.39 | 2.53 | 1.79 | 1.27 |
| 7 | 1.35 | 2.44 | 2.70 | 1.91 | 1.35 |
| 8 | 1.42 | 2.49 | 2.85 | 2.01 | 1.42 |
| 9 | 1.49 | 2.53 | 2.97 | 2.10 | 1.49 |
| 10 | 1.54 | 2.57 | 3.08 | 2.18 | 1.54 |
| 11 | 1.59 | 2.60 | 3.17 | 2.24 | 1.59 |
| 12 | 1.63 | 2.63 | 3.26 | 2.30 | 1.63 |
| 13 | 1.67 | 2.66 | 3.34 | 2.36 | 1.67 |
| 14 | 1.70 | 2.68 | 3.41 | 2.41 | 1.70 |
| 15 | 1.74 | 2.71 | 3.47 | 2.45 | 1.74 |
| 16 | 1.77 | 2.73 | 3.53 | 2.50 | 1.77 |
| 17 | 1.79 | 2.75 | 3.59 | 2.54 | 1.79 |
| 18 | 1.82 | 2.77 | 3.64 | 2.57 | 1.82 |
| 19 | 1.84 | 2.78 | 3.69 | 2.61 | 1.84 |
| 20 | 1.87 | 2.80 | 3.73 | 2.64 | 1.87 |
| 27 (cohort 1) | 2.00 | 2.89 | 4.00 | 2.83 | 2.00 |

How to read it:

- Compare a member's forward **t**, not its Sharpe. The crypto members annualise on 365 days.
- With cohort 1's N = 27, the best zero-edge member is expected to show t ≈ 2.0, a Sharpe of about 2.8 after 126
  sessions. A best member below the 95th percentile (t 2.89 here, 3.15 for the registry's statistic at 126 sessions)
  is consistent with luck.
- Members are correlated (much of the cohort is trend), which lowers the expected max. QA's correlated simulation
  gives 1.74. The independent table is therefore a conservative, higher bar.
- Displays show the cohort aggregate first, the best member always beside this benchmark, and killed members still
  listed.
- Watching forward t is for learning. It never decides a promotion look, which happens once, at the end pinned in the
  promotion toml before its start (section 4).

## 8. Comparators

| key | what |
|---|---|
| `cash` | BIL total return (1-3 month T-bills): what the capital earns doing nothing |
| `spy` | SPY total return |
| `passive-6040` | 60% SPY / 40% IEF, rebalanced on the first session of each month |
| `passive-crypto` | 50% BTC / 50% ETH spot, rebalanced on the first UTC day of each month |

Each card names a primary comparator:

- market-neutral books use cash;
- equity-timing members use SPY;
- multi-asset long-only trend uses 60/40;
- crypto members use the crypto mix.

Every member is also shown against cash and the other comparators of its asset class.

## 9. Close-executed members: "early signal" (user decision 2026-09-28)

Six members execute at the close: ibs-reversion, ibs-international-replication, ibs-sectors-replication,
rsi2-pullback, turn-of-month and pre-fomc.

- **How explore trades them.** The signal is computed from the partial day in the close session, as `lab.trading.live` does:
  15:35 to 15:48 ET on a normal day, with the window following the real close on early-close days, and `cls` orders.
  They are labelled **early signal**.
- **The carve-out, for explore only.** The research rule stays as it is for the strategy account
  (`lab/experiments/AGENTS.md`): before a close-executed strategy goes live, its signal must survive being computed
  about 15 minutes early. The six explore members trade the early-signal version without that check first; their forward record *is* the early-signal test.
- **What we already know.** IBS lost most of its Sharpe at 15:30 (1.24 to 0.30), so the ibs-reversion card carries
  both bands. turn-of-month and pre-fomc trade on a calendar known in advance, but they are not ready (section 10).
- **Same-day AI ideas.** On the explore account, they need a working-order skip for any symbol with a pending `cls`
  order (Correction 2).

## 10. Account routing and readiness

- **The 25 stock members** trade the Alpaca explore paper account (`ALPACA_EXPLORE_KEY`/`SECRET`), never the strategy
  account. It must be a margin account with shorting enabled (section 5), which W5c checks at boot.
  - They run through W5c's own trader (`lab/explore/trader.py`, added to MONEY_PATHS), with their own journal and
    `explore-` client-order ids.
  - Staging never writes to the explore account. Its empty-account boot guard becomes an identity check in the same
    release as the first explore order (AGENTS.md).
  - crypto-trend-ls-etf trades US ETFs (IBIT, ETHA), so it is a stock member.
- **The 2 crypto members** (crypto-risk-regime, crypto-xsmom) trade demo-venue spot.
  - The venue is the crypto demo venue (`lab/trading/live.py` `CRYPTO_VENUE`).
  - Their budget is `EXPLORE_CRYPTO_BUDGET_USD` (user decision 2026-09-28; the value is `lab/explore/roster.py`
    `CRYPTO_BUDGET_USD`), taken from the demo equity the perps mirror does not use and kept separate from
    `PERPS_BUDGET_USD`.
  - Their records are labelled "demo".
- **Tokenized stocks:** no member routes there.

**Readiness.** A member trades only when `lab.explore.roster.readiness` finds no blocker; `tradeable(roster)` lists those
members. The blockers are derived from the member's strategy, config and venue, never declared, and the validator
refuses a roster whose `ready` / `not_ready` disagree with them. A blocker clears only through a code change once its
missing piece exists. Seven members are not ready:

| member | blocker | why |
|---|---|---|
| news-drift-big-names, three-pillar-score | `alt-data` | They need a production cache of Benzinga news or SEC XBRL panels. An empty cache does not raise; it trades a wrong book. |
| turn-of-month, pre-fomc | `next-row-calendar` | Their signal reads the next row of the price index, which a live panel does not have, so they never enter. The trader must feed the next NYSE session. |
| etf-sma-trend-atr-stop | `exit-overlay` | Its config carries an ATR exit rule. `live.strategy_targets` would pass the `exit_*` keys straight to the strategy, so the trader must split the rule off and apply it. |
| crypto-risk-regime, crypto-xsmom | `venue-pending` | The demo-venue spot path waits for the census and Correction 3: kill latch on venue NAV, stops on venue prices, venue-generic fill NAV, perps fence. |

halloween stays ready. On a live panel it switches one session late at each change, for the same next-row reason, and
its card says so.

## 11. Start date and the validator

- **Start and review.**
  - `start = ""` is a placeholder. The explore trader's first release PR sets it to an NYSE session after the
    registration date.
  - `review` is set with it, as session 126.
- **What `lab.explore.roster.validate(trading=True)` refuses:**
  - an unset start or an inconsistent review;
  - any config, hypothesis, verdict, holdout or traded input that drifts from its results json or spec, a spec that is
    not the registered blob, and a spec `[fixed]` key the frozen config lacks;
  - a member the rule does not admit;
  - duplicate members;
  - a missing card field;
  - a declared readiness that disagrees with the derived one;
  - a size other than the recomputed equal-risk size;
  - a worst-case long exposure over the cohort share, or cohort plus AI sleeve over 100% of the account;
  - any kill, pause, cap, box, crypto budget or promotion rule other than the decided values;
  - a promotion registration or record that skips the section 4 rule (an inexact `[promotion]` table, an unpinned or
    short holdout window, a holdout before the cohort start, a merge after it, a result that does not end at the
    pinned end);
  - any promotion-shaped spec that no member registers, or a holdout result for one.
- **W5c's duty.** W5c must:
  - call it before every order session, send nothing if it raises, and trade `tradeable(roster)` only;
  - also call `lab.trading.safety.require_explore_partitioned` where it selects the explore account, before its boot check
    and every order session, and send nothing while it raises. This is the explore entry gate (deploy review
    2026-10-05, #541): it stays shut until every consumer of the explore account's fills is account-partitioned
    (`lab.trading.safety.EXPLORE_PARTITION`);
  - build each member's weights from `member_config(member)` and the roster's traded inputs, never from the spec's
    `[fixed]` or `grid`;
  - check at boot that the explore account is a margin account with shorting enabled, and send nothing otherwise;
  - before a promotion is acted on, run `merge_anchor_problems` on GitHub's record of the promotion toml's merge
    (section 4).
- **Offline and deterministic.** The module reads committed files, plus local git history for a promotion record's
  commits, and never the clock or the network.

## 12. Review at the end of the box

On the review date, each member gets a status in the scanners' vocabulary:

- **promising**: mean > 0 and t ≥ 2;
- **failing**: mean < 0 and t ≤ −1;
- **inconclusive**: otherwise.

Killed members are listed with their kill date. The review shows the cohort aggregate against its comparators, and the
best member against the luck benchmark.

Then every member retires and is flattened, unless a new cohort roster lists it again. That roster is a new PR,
registered before its own start. A renewed member starts a new record, never stitched to the old one.

## 13. Cohort 2 (planned)

Cohort 2: not before #372; candidates are the roster's `[[planned]]` entries.

## 14. Decisions

**Decided by the owner on 2026-09-28** (`docs/decisions/LEDGER.md`, ADR 0007):

- **D2:** equal-risk sizes, at most 10% of the explore account per member, long exposure of at most 100% of the account
  (the cohort 95%, the same-day AI sleeve 5%); a −20% latched member kill, a −10% tier pause and a 126-session box.
- **D4:** the six close-executed members trade the early signal, labelled "early signal", in explore only.
- **D5:** promotion by a new experiment with a forward holdout of at least 126 sessions ("Faster: 126 days"), to
  INCUBATE only; it lowers INCUBATE's entry holdout requirement from 250 to 126 days for that route (section 4).
- **The crypto budget:** `EXPLORE_CRYPTO_BUDGET_USD` (`lab/explore/roster.py` `CRYPTO_BUDGET_USD`), separate from
  `PERPS_BUDGET_USD`.

**Decided 2026-10-14** (LEDGER, ADR 0019): no directional perps in explore.

**Desk safeguards, not user decisions** (added in QA of #507; each only tightens): the cohort's simulated t bar in the
promotion override (3.15 for N = 27), one registered promotion experiment per member per cohort and no unregistered
one, a holdout end pinned in advance with the one look at that end, the recorded commit and GitHub merge evidence, and
the frozen spec blobs and `[fixed]` tables.

**Still open:**

- **The owner:** D3, mechanical admission, which keeps PASS live=false references out.
- **Risk review:**
  - this PR's sizes, kills and cohort rules (the roster PR gets risk review);
  - W5c's implementation;
  - the rounding rule and the short margin (the margin-account boot check, section 5).
