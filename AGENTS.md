# Rules for working on this repo

> Public snapshot: these are the rules the agents worked under while the project ran. Some name files that are
> not in this snapshot (the state file, the decisions ledger, the process and operations pages);
> see `docs/PUBLIC-SNAPSHOT.md`.

Binding rules for every agent, whatever its vendor. Goal: find and prove a trading edge on Alpaca paper (US stocks and
ETFs), crypto demo venues (Bybit, OKX) and Kalshi demo, then run it on paper or demo. Research throughput first, the
terminal UI second: improve the existing terminal, never build a replacement. Heavy backtests run on the owner's
PC (`ops/pc/research_local.sh`, ADR 0034).

1. Git is the only source of truth: decisions in `docs/decisions/`, state in `.claude/STATE.md` and `ROADMAP.md`.
2. Desired state as code: terraform, env var names (never values), rulesets, routine prompts. Plan before apply.
3. Cheapest thing that works: deterministic code > scripts > AI, the smallest model; no AI calls in CI (the
   mention-triggered Claude workflow, `.github/workflows/claude.yml`, runs only when a person or session writes `@claude`).
4. Agents merge on green checks and release; the owner decides only real money, his credentials, paid plans and
   removing a safety rule. Paper/demo only; never touch secrets.
5. Small diffs, plain language, no new process unless it removes more than it adds.

| What | Where |
|---|---|
| Decisions and their context | ADRs in `docs/decisions/` |
| Research method; the gate | `lab/experiments/AGENTS.md`; `lab/experiments/README.md` |
| Architecture; suites and commands | `docs/architecture/overview.md`; `CLAUDE.md` "Run, test, deploy" |
| Roles, skills, routing, models | `.claude/registry.json`, `.claude/agents/`, `.claude/skills/` |
| UI, venues, analyst, routines | `docs/product/ui-spec.md`, `docs/architecture/venues.md`, `docs/product/analyst-playbook.md`, `docs/routines/` |
| Words and shared figures: one meaning each | `docs/wiki/Glossary.md`, `terminal/figures.json` |

## Session start and leases
- `git fetch origin`, then work in your own worktree off `origin/develop`; never switch branches in a checkout another
  session uses. `python3 ops/github/board.py`: PRs, files two PRs share, issues, alerts, live worktrees. "What's next": `next-task`.
- Leases: the board and `git branch -r`. A file in an open PR or on a
  branch a parallel session is pushing is leased: leave it alone. Anything else is fair game; any session owns its task
  end-to-end across the whole repo. Never push to another session's branch.

## Shipping
- Nothing is fixed or added without an issue (`## Scope`, `## Acceptance Criteria`; reuse an open one, label it
  `in-progress`) and a PR; open a new issue for anything you find and leave. Closing: `pr-driver` step 7.
- WIP budget (2026-11-22): at most ~5 open agent PRs, research first; a non-research PR's issue names the April 2027
  test (ADR 0025) or a safety rule.
- Branch `<vendor>/<topic>` from `origin/develop`, PR to `develop`. Body: `Closes #n`, **What &
  Why** (2-3 bullets), **Verification** (exact command, pass count, `LAB_LIVE_EXECUTE` and cost ceilings untouched).
- Conventional commits (`feat(x):`, `fix(x):`, `ops(x):`, `docs(x):`) ending with the vendor's `Co-Authored-By:`; the
  PR title is the CHANGELOG.md line, so it says what changed.
- Rebase on `origin/develop` to open, merge it in once open (keeps a risk verdict); `python3 ops/check.py` first;
  one push per PR; merge only on green `ci` and `review-gates`; never bypass a ruleset. Releases only through
  `ops/release.sh`, one at a time, then `ops/live_smoke.sh`. Respect the daily LLM budget (`LAB_DAILY_LLM_BUDGET_USD`) and the GitHub
  Actions budget.
- Money paths (`ops/review_gates.py` MONEY_PATHS: what orders, sizes, stops, sets a verdict or holds a secret,
  identity or deploy right) need one independent risk verdict; the rest ships on green checks. Review happens once. At
  most one comment per PR; no status comments on #1220 (the Control Tower) or #1522 unless the owner must act.
- Zero debt: no dead or commented-out code, pinned dependencies, every bug fix with a regression test that fails without
  it. A change to a route, field or rule a playbook names (`docs/product/analyst-playbook.md`, `lab/forecasts/PLAYBOOK.md`,
  `docs/process/deploy-review-playbook.md`) updates it in the same commit. Routines commit docs and forecasts only.

## Research rules
Research method (new idea, trials, the idea loop, costs, forecasts and alternative data): `lab/experiments/AGENTS.md`.
These bind what trades and stay here:
- Look at the holdout once. Never change code, costs or windows after seeing it and re-run. A bug fix is noted in the
  changelog and the re-run is contaminated (`--force` records it). A genuine data fix bumps `lab.data.loaders.DATA_VERSION`;
  the holdout may then be re-run once and the old result stays in `previous_holdouts`.
- Only PASS strategies trade automatically, on the strategy paper account; INCUBATE trades a labelled 10% allocation.
  Never widen the incubation bar for a strategy. A PASS whose holdout was seen (directly or through its components) is
  capped at 10% with a latched −25% kill until its forward record matches: ≥126 live sessions on fill NAV, worst
  drawdown within 1.5× the holdout max DD, the kill never hit, forward Sharpe > 0; the lift is a risk-reviewed PR.
  A sleeve's verdict lives only in `lab/results/<name>.json`, which `live.passing()` reads; its cap or owner kill
  only in `live.ALLOCATION_CAPS` and `live.SLEEVE_KILLS` (an owner kill only the owner clears), a retirement only in
  `live.RETIRED` (a risk-reviewed PR). Never copy a verdict or cap into a doc; link to them.
- Explore tier (`lab/explore/PROTOCOL.md`, `lab/explore/roster.py`): forward-trades FAIL, unrun or new strategies on paper or
  demo; never research evidence, never admits to INCUBATE. Equal risk, ≤10% of the explore account per member, long ≤100%,
  cohort 95%, −20% latched kill per member, −10% tier pause, a 126-session box; stocks on `ALPACA_EXPLORE_KEY`, crypto on
  OKX/Bybit demo within `EXPLORE_CRYPTO_BUDGET_USD` ($5,000); no directional perps; promotion only by a new
  pre-registered experiment with a ≥126-session forward holdout, to INCUBATE. Staging never writes to it.
- ADR 0019: strategy short limits (net ≥ −25%, short gross ≤ 50%, per name ≤ 10% of equity and ≤ 1% of 20-day ADV) are
  enforced by a risk-reviewed PR before a second long/short sleeve trades; sentiment or Black-Litterman tilts need a
  holdout PASS, RISK, ≥20 shadow sessions and the owner's yes.

## Execution safety
- Paper and demo only. Only the owner changes `LAB_LIVE_EXECUTE`. (Fact: production runs it at 1, which sends orders to
  the Alpaca paper and demo endpoints only, `lab/trading/live.py`.) Production Kalshi credentials are market-data only.
  Never push secrets (production ones live in Secret Manager); demo/paper credentials may be handled directly.
- The bot is fully automated, the terminal read-only. `lab/trading/live.py` owns the Alpaca strategy account; probes sell only
  what they bought. A session starting down ≥3% on the prior close (`DAILY_LOSS_LIMIT_PCT`) sends reductions only. Every
  Alpaca order passes `_ceiling_check` last: one over `MAX_ORDER_NOTIONAL_USD` ($25,000) is withheld, never trimmed.
- Crypto guards (`lab/trading/live.py`): a buy needs a fresh price (`STALE_QUOTE`, 30 min) within `PRICE_MISMATCH_BP` (150 bp)
  of the Coinbase mid, else `held unless fresh`. A sell never waits: on a stale mark it is a gtc limit at the fresh mid
  less `SELL_BAND_BP` (150 bp), market without a fresh mid; a stale-mark stop unfilled after `STALE_ORDER` (15 min) is
  re-sent as market. These guards never change sizing, stops, caps or the gate.
- Alpaca trades stocks and ETFs, and defined-risk options on paper only within ADR 0037 (order code only after a
  risk review). Crypto sleeves run on Bybit demo spot (`CRYPTO_VENUE`; about $50k, no top-up, ADR 0010) and stay
  paused on Alpaca (`live.SLEEVE_PAUSES` `venue`, ADR 0025). Tokenized stocks: the owner confirmed eligibility (2026-11-14) and
  the instruments exist on Bybit and OKX demo (`docs/architecture/tokenized-venues.md`); token and stock ideas cross-apply only as new
  pre-registered experiments.
- `lab/trading/perps.py`: OKX demo perps hedge demo crypto bets and mirror the crypto sleeves (`PERPS_MIRROR=0` off), sized on
  min(demo equity, `PERPS_BUDGET_USD`, shown on the Settings page), orders only with `OKX_PERPS_TRADE=1` (env `demo`; `PERPS_VENUE=bybit`
  moves it). Kalshi demo perps are only flattened. A new directional perps strategy passes the gate first.
- Scanners record shadow signals; `lab/predmarkets/kalshi_trader.py` orders on Kalshi demo only; `lab/predmarkets/paper_book.py` is a labelled
  simulation, never shown as a balance. `EARN_FIRST` scanners (`event_consensus`) stay shadow until promising
  (≥50 settled, net > 0, t ≥ 2). No real-money Kalshi order. The Kalshi maker shadow (ADR 0023) sends no order of any
  kind before its one look on or after 2027-02-01. Polymarket is data only: it has no demo, so order code waits for a
  study PASS, a forward shadow, the real-money preconditions and the owner's go (ADR 0026).
- AI ideas (ADR 0033, 0035): `ops/jobs/desk_ideas.py` records and scores them in shadow, and with `AI_IDEAS_TRADE=1`
  posts them to the AI-ideas paper sleeve, whose sizes, stops and latched kill stay in `lab/trading/live.py` (mechanics in `lab/trading/live_ai.py`); any other AI
  sleeve needs a gate experiment and the owner's go. ADR 0038 is that go for the desk's own ratings: with
  `AI_RATINGS_TRADE=1` the Overweights stored in the desk database trade the long-only `ai-ratings` paper sleeve. AI Kalshi forecasts trade on demo. An owner approve
  path for AI ideas needs its own token, no free-form ticket, a hash-chained log, a flag and a risk review.

## Owner decisions now in force
One current line per topic; the dated wording is in `docs/decisions/LEDGER.md`.
- Review and release: RISK only on MONEY_PATHS (narrowed 2026-11-22); releases any time; release
  PRs keep path filters, ops checks always run (2026-10-27); one fresh reviewer, once (2026-10-13).
- Process: any session owns its task, leases by open PR (2026-10-29); issues for everything (2026-11-04); the bar and
  per-role lessons (2026-10-14); the loops in `docs/process/autonomy.md`; the owner decides only real money, his credentials,
  paid plans and removing a safety rule.
- Platform: one service on one GCP VM behind Cloudflare at example.com (ADR 0024, 0031); one SQLite desk database
  (ADR 0028); one page module per page (`terminal/static/`).
- Cash: BIL winds down to a 5% buffer, `TREASURY_BUFFER` (2026-11-07).
- Money goal: dropped in April 2027 unless etf-sma-trend's fill NAV is positive after 126 sessions and the books reconcile
  clean four weeks running (ADR 0025); a failed behaviour check means wait to session 252 (ADR 0041).
  Endgame (`docs/research/2026-09-28-endgame.md`): paper only; AI jobs use the Claude credit (2026-11-22).
- Prediction markets: new Kalshi and Polymarket work goes through the gate (ADR 0026).
- New backtests on spent windows hold out forward (ADR 0040, 2026-11-24).
- Parked (2026-11-22): the explore tier, the ai-ratings sleeve and options (ADR 0037).
- Paused (2026-11-24): the PC's weekly idea loop (task disabled, not deleted); the research and ratings loops run on.
- 2026-11-15: the 24/7 price informs the day's decisions (#2916); the tokenized-gap sleeve is not owner-mandated
  (#2915).

## Never again
- Never commit a file whose `git ls-files --eol` index side is not i/lf (except binaries and lab/data/snapshots); the repo's .gitattributes enforces LF. (2026-10-29; seen 1x)
- Always add every new exception class to terminal/service.py KNOWN_ERROR_CLASSES in the same PR (tests/test_liveness.py RepoExceptionClasses). (2026-10-29; seen 1x)
