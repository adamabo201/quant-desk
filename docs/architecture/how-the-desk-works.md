# How the desk works (five minutes)
> Purpose: what runs, who decides and how money is protected, in plain words, each line naming the file that decides it.
> Type: explanation · Owner: devops-engineer · Audience: the owner · Last reviewed: 2026-11-12

When this page and the file it names differ, the file is right and this page gets a fix. Rules:
[`AGENTS.md`](../../AGENTS.md). Diagrams: [architecture](overview.md); the model view, which process decides what:
[decision architecture](decision-architecture.md). Words (sleeve, kill, probe...): the
[Glossary](../wiki/Glossary.md).

## 1. What it is
A paper and demo trading desk; no real money moves anywhere. Three parts:
- **The bot** trades Alpaca paper (US stocks and ETFs), OKX and Bybit demo (crypto) and Kalshi demo
  ([venues](venues.md)).
- **The terminal** at https://example.com shows what the bot did and why, read-only; its pages are in the
  [Terminal guide](../wiki/Terminal-guide.md).
- **The research lab** decides what the bot may trade (section 4).

## 2. What runs, and when
| What | When | Where it is decided |
|---|---|---|
| The service: a web process (the terminal, `/api`, `/healthz`) and a trader process (the jobs on threads: the trader, scanners, probes, ledger, alerts, backup...) | always, on one GCP VM | `terminal/scheduler.py` (`CADENCE`), `terminal/split.py`, production configuration "What runs, and when" |
| Stock and ETF sessions: weights to orders | each US session | `lab/trading/live.py` |
| AI jobs: the market brief, AI trade ideas, forecasts, the coordination note | fixed UTC weekday slots | `ops/jobs/schedule.py`, [routines](../routines/README.md) |
| Research loop: next idea, pre-register, develop, one holdout | weekly, on the owner's PC, when `QUEUE.md` has a ready idea | [research routine](../routines/research.md), the owner's PC |
| Idea loop: a local model proposes experiments (at most 5 a run) | weekly, on the owner's PC | `lab/research/local_ideas.py`, [ADR 0036](../decisions/0036-local-model-idea-loop.md) |
| Deploy review | on demand (owner asks, or a release touches money paths) | deploy-review playbook |
| Alerts: a GitHub issue labelled `alert:<class>` when something breaks | hourly, plus a watchdog workflow | `ops/jobs/alerts.py`, `.github/workflows/alerts.yml` |

The loops and who runs each: autonomy.

## 3. Who decides
- **The owner** decides only real money, his credentials, paid plans and removing a safety rule, and he merges
  (`AGENTS.md` "Owner decisions now in force"; every dated decision verbatim in
  the ledger, the reasons in the ADRs beside it).
- **Agents** (Claude sessions and routines, one role each in [`.claude/registry.json`](../../.claude/registry.json))
  analyse, build and open PRs. Every change has an issue and a PR (how we ship).
- **Automation** does the rest without a model: the bot sizes, prices and sends every order; CI and `review-gates`
  decide whether a PR may merge; `ops/release.sh` and `deploy.yml` ship it. A language model never sizes or sends an
  order: AI output is checked by code before it counts (a cited source, numbers found in the inputs).

## 4. How research is judged
An idea becomes one file, `lab/experiments/<name>.toml`, with a one-sentence hypothesis. It is built on the
development window (every configuration counted as a trial, the Sharpe deflated for the number of tries), then the
holdout is looked at once. The verdict is PASS (trades automatically), INCUBATE (a labelled small allocation) or FAIL
(may only forward-trade in the explore tier, never as evidence). The rules: [`lab/experiments/README.md`](../../lab/experiments/README.md),
`AGENTS.md` "Research rules". Today's verdicts live in one place only: `lab/results/leaderboard.json`, shown on
Research. A second opinion before a holdout or a verdict change: the `research-review` skill.

## 5. How money is protected
Layered, each in code, all listed in `AGENTS.md` "Execution safety":
1. Paper and demo endpoints only; the master switch `LAB_LIVE_EXECUTE` is the owner's alone.
2. Per order: a hard notional ceiling (an order over it is withheld, never trimmed) and, for crypto, a fresh-price
   check against an independent mid.
3. Per session: a session that starts down more than the daily loss limit on the prior close sends reductions only.
4. Per strategy (sleeve): an allocation cap and a latched kill on drawdown that only a person clears
   (`live.ALLOCATION_CAPS`, `live.SLEEVE_KILLS`, `live.SLEEVE_PAUSES`).
5. Per change: a PR touching a money path needs one independent risk verdict (`MONEY_PATHS` in
   `ops/review_gates.py`), checked again at release.

Every order carries a receipt of which checks passed (kill switches "Order receipt
(checks)"); the books are reconciled against the broker (reconciliation).

## 6. The AI parts, briefly
The brief and the AI-ideas job read the same ranked news list (`lab/desk/intel.py`); when news cannot be read they say so.
With `AI_IDEAS_TRADE=1` the cleaned ideas trade a small AI-ideas paper sleeve whose size, stop and kill are in
`lab/trading/live.py` ([ADR 0035](../decisions/0035-ai-ideas-trade-on-paper.md)); every idea is scored in shadow either way
(`lab/analyst/shadow_ideas.py`, Research `AI`). How to audit the jobs: the `job-review` skill.

## 7. When something is wrong
| Symptom | Look at | Then |
|---|---|---|
| "Is it up?" | `/healthz`, System page (`JOB`, health) | production configuration "/healthz status flags" |
| An `alert` issue opened | the issue, the System page | the `incident-triage` skill |
| Books do not match the broker | System `REC` | the `recon-break` skill, reconciliation |
| A deploy is not live | `gh run list -w deploy -L 1` | the `deploy` skill (rollback), GCP runbook |
| A PR is red | its checks | the `pr-driver` skill |
| Stop all trading now | the kill switch | kill switches |

Overall status and what waits on you: the Control Tower issue #1220 (rewritten by `ops/jobs/control_tower.py`) and
`.claude/STATE.md`. What shipped: Changes.
