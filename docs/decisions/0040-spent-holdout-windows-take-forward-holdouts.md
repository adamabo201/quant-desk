# 0040: A holdout window looked at too often is spent; new experiments on it take forward holdouts only
Date: 2026-11-15 · Status: Accepted 2026-11-24 (`docs/decisions/LEDGER.md`, that day: owner questions 1 to 3 as
recommended, the limit as written, pending baseline looks exempt, forward cohorts unlimited; switched on by #2933) ·
Amends ADR 0002 (one holdout look) for experiments registered after acceptance; changes no existing verdict, bar, cap,
cost or window

## Context
- The desk reality check ([`desk_reality_check.md`](../../lab/results/desk_reality_check.md), E2, #2797) puts most
  PASS and INCUBATE looks at or below the best Sharpe expected by luck from the looks on their window, and below the
  desk-wide one; the 2018-01-01..open window carries most of the desk's looks. The counts and hurdles live in
  [`desk_reality_check.json`](../../lab/results/desk_reality_check.json); this ADR copies none of them.
- Each look was clean (one look per experiment, ADR 0002), but the window as a whole was used for selection: the
  results review (2026-11-14, finding 1) and the forward plan
  (agenda items 2 and 7).
- The owner reviewed this on 2026-11-15 and asked for the weakness to be fixed, without touching what is already
  decided.

## Decision
1. **The look limit.** A window is spent once the best Sharpe that its looks would show by luck alone reaches the
   gate's own holdout Sharpe bar (`registry.DEFAULT_PROMOTION['min_holdout_sharpe']`): past that count a zero-skill
   strategy is expected to clear the bar on that window by selection alone. The limit is the largest N with
   `expected_max_z(N) / sqrt(years) < bar` (Bailey & López de Prado 2014, "The Deflated Sharpe Ratio": their
   approximation of the expected maximum of N standard normals, times the standard error 1 / sqrt(years) of an
   annual Sharpe estimate, the theory sigma E2 uses). `lab.research.spent_windows.look_limit` computes it.
   **What "in advance" means here:** the principle was chosen with the E2 look counts already known, and all the
   post-2013 windows come out spent under it. It is fixed in advance only for the holdouts registered after
   acceptance; it is not evidence that the existing windows are spent, only a rule for what comes next.
2. **The arithmetic** at today's bar of 0.40 (`python -m lab.research.spent_windows` prints it for every recorded and
   forward window from the committed files; `tests/research/test_spent_windows.py` pins these values):

   | window length (years) | sqrt(years) x bar | expected_max_z at N = 2, 3, 4, 5 | look limit |
   |---|---|---|---|
   | 1.0 | 0.40 | **0.52** | 1 |
   | 3.7 | 0.77 | 0.52, **0.85** | 2 |
   | 4.7 | 0.87 | 0.52, 0.85, **1.05** | 3 |
   | 8.7 | 1.18 | 0.52, 0.85, 1.05, **1.19** | 4 |
   | 13.7 | 1.48 | ... at N = 9, **1.52** | 8 |

   The bold value is the first that reaches `sqrt(years) x bar`; the limit is one fewer. The limit is recomputed
   from the span's current length every time, so it drifts as an open window grows. The 8.7-year row is near an edge:
   1.19 against 1.18. The limit moves from 4 to 5 at about 8.9 years, and the exact expected maximum of 5 normals
   (1.16, not the approximation's 1.19) would already give 5. Neither changes today's verdict on the 2018+ window,
   which is several times over either limit.
3. **Looks and spans.** Looks are counted as E2 counts them (`desk_reality_check.load_looks`). A look covers its
   recorded window's start to its last stored point, and it counts against a holdout when it covers at least half
   of the holdout's already-seen days (`spent_windows.shares`). So starts a day or two apart share one count, and a
   holdout mostly inside a looked-at window counts those looks. Under this, every recorded window that starts after
   2012 is spent today; the command's table gives each one's looks and limit.
4. **The rule.** A backtest or discovery toml outside the baseline is refused by the registry
   (`registry.gate_problems`, so develop, holdout and reassess refuse it and the board shows ERROR) when the days its
   holdout has already seen were over their limit at registration. Only looks by other experiments registered on or
   before it count. Once it holds its own look, only looks recorded before that look count: the look that spends a
   window never refuses its owner, and a later look never turns a recorded verdict into an ERROR. The exception is a
   **forward** holdout. The toml's new `registered = "YYYY-MM-DD"` field is on or before the holdout start. The start
   is also on or after `registry.SPENT_WINDOW_RULE_FROM`, and the end is pinned after it. `registered` may not be in
   the future, before `SPENT_WINDOW_RULE_FROM`, or before the toml's first commit (the git author date). The commit
   check is skipped without git, in a shallow clone or before the toml is committed. There the
   `SPENT_WINDOW_RULE_FROM` floor still stops a back-dated holdout, and the research-review checks the push
   timestamp. From #3594 the holdout must also be the one in that first commit, with the same skips (CI's suites job
   holds the full history and fails on a shallow one): a changed holdout is registered under a new toml name. Studies (Kalshi, Polymarket, gate studies) are outside the rule: their looks are not on a comparable
   Sharpe series and E2 does not count them. Discovery tomls are inside it: their holdout is a backtest on the same
   market data.
5. **Report-only hurdles.** Every PASS and INCUBATE row of the board (`registry.leaderboard`, the `/api/research`
   payload) carries its window hurdle and the desk-wide hurdle in `luck_hurdle`, read from the E2 results file. They
   are never a bar, a verdict, a cap or a kill.
6. **Switched on only by the owner's acceptance.** Until then `registry.SPENT_WINDOW_RULE_FROM` is None, the rule
   refuses nothing and the registry does not import it (`python -m lab.research.spent_windows <name>` says what it
   would do). The accepting PR, one small diff (#2933), does the following:
   - sets `registry.SPENT_WINDOW_RULE_FROM` to the acceptance date;
   - rewrites `lab/research/spent_windows_baseline.txt` with `python -m lab.research.spent_windows --baseline`;
   - sets this file's status and adds the owner's words to the ledger;
   - adds `lab/research/spent_windows.py` to the consensus study's pinned `CODE_CLOSURE`, as its tests will say;
   - gives the nightly idea loop's tomls (`lab/research/local_ideas.py`, ADR 0036) a `registered` date and a forward
     holdout. The loop copies its template's windows, so without this its ideas on a spent window stop at the gate.

   The baseline pins each toml's name with its holdout window as of then. A baseline toml whose holdout changes
   loses the exemption and is judged as a new registration. From #3594 the first-commit pin (decision 4) refuses it
   in place too, so a new holdout takes a new toml name.
7. **The owner accepts or changes the number.** Changing the principle (another bar, the empirical sigma, the exact
   expected maximum, a fixed count) is an edit of `look_limit` in the accepting PR, made before any new result on the
   window it frees.

## Expected outcome (how we will know)
- Target: every backtest registered after acceptance whose holdout touches a spent window has a forward holdout, and
  no PASS or INCUBATE registered after acceptance sits on a spent window's past days.
- Measured at review: the count of new tomls refused, the count registered forward, and for each new PASS or INCUBATE
  its Sharpe over T-bills against both hurdles on the board.

## Costs and holes the owner accepts or changes
- **The wait.** Post-2012 ideas wait about a year for their look (the gate's `min_holdout_days`). Windows that are
  mostly before 2013 and not spent stay usable at once.
- **Pending baseline looks are grandfathered.** 23 baseline backtests with a holdout start in 2018-2025 have not had
  their look (counted on 2026-11-15 from `lab/experiments` and `lab/results`). As baseline tomls they stay exempt, so
  the spent windows can still take about 23 more looks after acceptance. The rule applies only to experiments
  registered after it. Ending the exemption for baseline tomls without a look is a stricter choice the owner can make.
- **Forward windows have no look limit in this version.** A one-year window's own limit is 1 (`look_limit(1.0)`), and
  with sigma 1.0 one zero-skill look clears the 0.40 bar about a third of the time. On 2026-11-15, 44 baseline tomls
  share pinned forward windows, most of them 2026-10-26..2027-10-29 or ..2027-10-31. The idea loop will add more.
  The command's second table reports each forward window's tomls (its pending looks) against its limit. This version
  refuses nothing on them.

## Owner questions
1. Accept the principle and the limit it gives (decision 1), or name another bar, sigma or fixed count.
2. Keep the 23 pending baseline looks exempt, or apply the rule to baseline tomls that have not had their look.
3. Forward cohorts: leave them unlimited (as now), limit the looks per forward window the same way, or judge them
   against the desk-wide hurdle as a bar. Each is a separate pre-registered tightening.

## Review date
2027-05-15, six months after the proposal, or at the first forward look under this rule, whichever comes first.

## Outcome (filled at review)
- 2026-11-24, a note, not the review: accepted and switched on by #2933. `SPENT_WINDOW_RULE_FROM` is 2026-11-24; the
  baseline pins the 177 tomls committed that day; the idea loop writes `registered` and, on a spent template window,
  a forward holdout. A malformed or repeated baseline line now raises, which stops every toml load (no orders) rather
  than letting a live sleeve lose its exemption and be sold (risk finding 1 on #2933).
