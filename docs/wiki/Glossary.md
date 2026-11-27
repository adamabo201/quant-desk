# Glossary

One line per word the terminal shows you, in plain language, and where its exact rule lives. Thresholds and current
values are not copied here: follow the link. Overview: [`docs/architecture/how-the-desk-works.md`](../architecture/how-the-desk-works.md).

## Research

| Word | Meaning | Home |
|---|---|---|
| Experiment | One pre-registered idea: a `lab/experiments/<name>.toml` with a one-sentence hypothesis | [`lab/experiments/README.md`](../../lab/experiments/README.md) |
| Development window | The past data a strategy is built and tuned on; every configuration tried there is a trial | same |
| Trial | One configuration run; appended to `lab/results/trials.jsonl`, never deleted | [`AGENTS.md`](../../AGENTS.md) "Research rules" |
| Holdout | Data kept back and looked at once, after development; a second look contaminates the result | same |
| Sharpe | Return per unit of risk (average excess return divided by its volatility, yearly); higher is steadier | [`lab/experiments/README.md`](../../lab/experiments/README.md) |
| DSR | Deflated Sharpe Ratio: the Sharpe ratio discounted for how many trials were tried, so luck from many tries does not pass | same |
| PASS | The strategy cleared every gate check; it may trade automatically on the strategy paper account | same |
| INCUBATE | Cleared everything but alpha significance; trades a labelled small allocation | same |
| FAIL | Did not clear the gate; it may only forward-trade small in the explore tier, never as evidence | [`lab/explore/PROTOCOL.md`](../../lab/explore/PROTOCOL.md) |
| Verdict | PASS, INCUBATE or FAIL as saved in `lab/results/leaderboard.json`; changing one is a money-path change | `ops/review_gates.py` |
| Alpha | A strategy's return that the market does not explain; the Research page lists each strategy as an alpha | same |
| Edge | The reason a strategy should make money (its hypothesis), or for a bet, the model's price minus the market's | the experiment's toml |
| vs T-bills | Return above Treasury bills; the gate and the AI scorecard measure skill above cash | [ADR 0027](../decisions/0027-gate-scores-returns-above-t-bills.md) |
| Declared benchmark | The series an experiment's toml names as its `benchmark` (SPY, a fund, or the buy-and-hold universe `EW`); a sleeve's forward fill return is shown beside it over the same sessions, as context, never a gate | `lab/accounting/forward_benchmark.py` `declaration`, `lab/desk/alphas.py` `vs_benchmark` |
| Forward window, one look | The holdout dates of an experiment that are still ahead, and the first day its result may be read (`[fixed] look_after`); the Research calendar lists them from the tomls, never by hand | `lab/desk/research_dates.py` |
| Drift (backtest drift) | A daily check that a live strategy is not doing worse than its backtest by more than chance: in range, watch or flagged | `lab/research/drift.py` |
| Explore tier | Small forward paper trading of FAIL or untested strategies; never research evidence | [`lab/explore/PROTOCOL.md`](../../lab/explore/PROTOCOL.md) |
| Shadow | Recorded and scored as if traded, with no order sent | [ADR 0033](../decisions/0033-shadow-ai-ideas.md) |
| Scanner | A job that looks for one kind of opportunity (often Kalshi) and records shadow signals; promising or failing after enough settle | `docs/operations/production-config.md` "What runs, and when" |
| Forecast, Brier | A probability the AI gives for an event; the Brier score measures how close those probabilities came (lower is better) | [`lab/forecasts/PLAYBOOK.md`](../../lab/forecasts/PLAYBOOK.md) |
| Strategy names | `sma` simple moving average, `tsmom` time-series momentum (own past return), `ibs` internal bar strength (close within the day's range), `atr` average true range (a volatility-sized stop), `ls` long/short, `volmanaged` risk scaled by recent volatility | the experiment's toml |

## Money and risk

| Word | Meaning | Home |
|---|---|---|
| Sleeve | One strategy's slice of an account, with its own NAV, allocation, cap and kill: read "strategy" | `lab/trading/live.py` |
| Drawdown, max DD | How far value has fallen from its last peak; the worst such fall | `lab/trading/live.py` |
| Cap | The largest share of the account a sleeve may hold | `live.ALLOCATION_CAPS` |
| Kill (latched) | A loss stop for a whole sleeve: once its drawdown limit is hit it stops opening positions until a person clears it | `live.SLEEVE_KILLS`, [ADR 0005](../decisions/0005-sleeve-caps-and-kills.md) |
| Stop | A loss exit for one position, set when it opens; not a kill | `lab/trading/live.py` |
| Pause | A sleeve switched off on purpose (the crypto sleeves today) | `live.SLEEVE_PAUSES` |
| Kill switch | A setting that stops a whole kind of trading at once (`LAB_LIVE_EXECUTE` for the bot); only the owner flips it | `docs/operations/kill-switches.md` "Kill switch drill" |
| Daily loss limit | A session that starts down too far on the prior close sends only reductions | `docs/operations/kill-switches.md` "Daily-loss circuit breaker" |
| Order ceiling, notional | Notional is an order's dollar size; an order above the ceiling is withheld, never trimmed | [`AGENTS.md`](../../AGENTS.md) "Execution safety" |
| Restore fence | After a restore from backup, new entries wait until the books match the broker again | `docs/operations/backup-restore.md` "Post-restore entry fence" |
| Receipt (checks) | The list on every order of which safety checks it passed or was withheld by | `docs/operations/kill-switches.md` "Order receipt (checks)" |
| Exposure, gross, net | How much of the account is invested: gross adds longs and shorts, net subtracts shorts | `lab/trading/live.py` |
| Invested, ex cash equivalents | Gross exposure over equity; "ex cash equivalents" leaves out the treasury buffer fund, which is cash, not risk | `lab/desk/book.py` `invested`, `live.TREASURY_SYMBOL` |
| Short, long/short | A short profits when the price falls; long/short holds both sides | [ADR 0019](../decisions/0019-strategy-program-gate-rules.md) |
| Treasury buffer, BIL | The cash kept in a T-bill ETF (BIL); being wound down to a small buffer | `live.TREASURY_BUFFER` |
| AI-ideas sleeve | The paper sleeve that trades the model's own cleaned ideas; sized and stopped by code | [ADR 0035](../decisions/0035-ai-ideas-trade-on-paper.md) |
| Orphan | A position no sleeve claims; someone should look at why it is there | the Desk page, `lab/trading/live.py` |
| Reconciliation, residual | Checking the desk's books against the broker's; the residual is the dollar gap left unexplained | `docs/operations/reconciliation.md` |

## Books: orders, fills, trades and P&L

One meaning each, on every page and in every doc. A figure the terminal shows on more than one page has one serving
function, listed in `terminal/figures.json`.

| Word | Meaning | Home |
|---|---|---|
| Order | An instruction sent to a venue to buy or sell, with our client order id. It fills in zero, one or several fills, or is cancelled or refused | `lab/trading/live.py` |
| Fill | One execution of an order at a venue: price, quantity, fee and time. Partial fills of one order share a blotter row and each still counts. The fill count of record is the ledger's, with its start day | `lab/accounting/ledger.py` `summary` |
| Trade (round trip) | An entry and the exit that closed it: one first-in-first-out (FIFO) matched lot in the ledger, with both prices, both fees and its realized P&L. A single execution is a fill, never a trade | `lab/accounting/ledger.py` `match` |
| Position | What one account holds in one symbol now: quantity, the broker's average entry price, mark and value. A closed position (the Journal) runs from open to flat and can hold several trades | the Desk page; `lab/desk/journal_positions.py` |
| Blotter | The orders and fills as sent and filled, newest first: the Trades page's "Orders and fills" | `terminal/static/v2-execution.js` |
| Journal | The Journal page only: closed positions with why each closed, their fills and their costs. The trader's state file (`state.json`, read by `live._journal()`) is the trader state, and System's "Decision log" lists the trader's runs and decisions from it; neither is called a journal | [`docs/product/ui-contract.md`](../product/ui-contract.md) "Journal" |
| Ledger | The desk's own record of every fill and settlement per account, synced from the broker, that reconciles to the broker's books. Realized P&L and the fill count come from it | `docs/operations/reconciliation.md` |
| Equity | An account's value as the broker reports it: cash plus the market value of positions (shorts subtract), as of the read. Accounts have equity; sleeves do not | `lab/trading/live_view.py` `status` |
| Cash, budget | Cash (a venue's "balance"): money not in positions. Budget: the part of an account's equity a tier or job may use (`PERPS_BUDGET_USD`, `EXPLORE_CRYPTO_BUDGET_USD`); shown as a budget beside equity, never as equity | `docs/operations/production-config.md` |
| NAV | Net asset value: a sleeve's value as an index, 1 at its start, chained session by session; on screen "value". A sleeve has a NAV, an account has equity | `docs/operations/reconciliation.md` |
| Model NAV / fill NAV | What the strategy's weights should have made / what the broker's actual fills made, after fees. Model NAV drives kills | same |
| Allocation | The share of an account's equity a sleeve is given (its experiment's `allocation`, never above its cap); in dollars, allocation times the account's equity at the session | `live.ALLOCATION_CAPS` |
| Realized P&L | What closed trades made: (exit price minus entry price) times quantity, signed by direction, less the entry and exit fees; entries matched FIFO per venue, symbol and tag. A close with no recorded entry (before the ledger began) has none and is counted apart | `lab/accounting/ledger.py` `match` |
| Unrealized (open) P&L | What the positions still held would make at the current mark: the broker's figure, on its average entry price. The ledger's open FIFO lots can differ from it by which lots are left | `lab/trading/live_view.py` `status` |
| Day P&L | Account equity now less the broker's prior close (`last_equity`): it includes positions closed today, fees and any flow. "Open day P&L" is only the positions still held | same |
| Return | Time-weighted: the change of a NAV index chained session by session, so deposits, withdrawals and allocation changes are not gains. Base: the sleeve's allocated capital (a sleeve), or equity at the window's start with flows left out (an account) | `lab/trading/live.py` `track_sleeve`, `lab/desk/alphas.py` `fill_forward`, `lab/desk/book.py` `range_benchmarks` (an account's range) |
| Time, day | Stored and served in UTC (ISO 8601). Screens show Israel time (IL), with New York time (ET) beside anything on the US session. A desk day ("today", a Journal day, Fills today) is the Israel calendar day; a broker's day figure (Day P&L) runs from its prior close and says so | `terminal/static/v2-model.js` `dayIL` |
| Window label | Every total, count, mean or median states its window and count: "since 25 Sep, n=755", "November, n=41", "latest 200 fills". Two figures with one name and different windows are each labelled, never shown bare | `terminal/figures.json` |
| Figure of record | The one serving function behind a figure shown on more than one page, with its route; another page reads it or labels its own window | `terminal/figures.json`, `tests/test_figures.py` |

## Markets and trading

| Word | Meaning | Home |
|---|---|---|
| Paper, demo | Simulated accounts with fake money: Alpaca calls them paper, the crypto and Kalshi venues demo | [`docs/architecture/venues.md`](../architecture/venues.md) |
| Venue | A broker or exchange the desk trades or reads (Alpaca, OKX, Bybit, Kalshi, Polymarket) | same |
| Session | One trading run of the bot: a US market session for stocks, fixed slots for crypto | `lab/core/sessions.py` |
| Probe | A tiny test order, bought and sold straight back, that checks fees and costs against the model; not a strategy | `lab/trading/probe.py` |
| Mark, mid | Mark: the price a position is valued at; mid: halfway between the best bid and ask | `lab/trading/live.py` |
| Stale | A price or reading too old to act on; the bot will not buy on a stale price | [`AGENTS.md`](../../AGENTS.md) "Execution safety" |
| Spread, slippage | Spread: the gap between bid and ask. Slippage: a fill's price against the market mid at the fill, in bp, positive is a cost to us. Measured against the price when we decided it is labelled "vs decision" | `lab/marketdata/execution.py` `quality` |
| Rebalance | Trading back to a strategy's target weights | `lab/trading/live.py` |
| Regime | The market's mood as one score from risk-off to risk-on, built from VIX, credit, breadth and other gauges with no fitted weights | `lab/desk/regime.py` |
| Breadth | Whether most stocks move, not just the biggest (equal-weight vs cap-weight S&P 500) | same |
| VIX | The market's expected 30-day volatility of the S&P 500, from option prices | same |
| Catalyst | A dated event that can move a price (earnings, CPI, a Fed decision, a settlement) | `lab/calendars/earnings.py` |
| Perps, funding | Perpetual futures: contracts with no expiry; funding is the periodic payment between longs and shorts that keeps them near spot | `lab/trading/perps.py`, [`docs/architecture/venues.md`](../architecture/venues.md) |
| Hedge, mirror | Demo perps that offset the crypto bets (hedge) or copy the crypto sleeves (mirror) | `lab/trading/perps.py` |
| Carry | Earning the funding or rate difference between two legs; on the Markets page a model scenario, not earned profit | [`docs/architecture/venues/hyperliquid-carry.md`](../architecture/venues/hyperliquid-carry.md) |
| Kalshi contract, bracket | A yes/no contract that pays $1 if its event happens; a bracket is one price range of an event | [`docs/architecture/venues/prediction-markets.md`](../architecture/venues/prediction-markets.md) |
| Settle | When an event's outcome is known and its contracts pay out | same |
| Tokenized overnight | Stock tokens that trade when the US market is closed; their price gap vs the official close | [`docs/architecture/tokenized-venues.md`](../architecture/tokenized-venues.md) |

## Running the desk

| Word | Meaning | Home |
|---|---|---|
| Job | A task the service runs on a timer (the trader, scanners, alerts...); System lists each with its last run | `terminal/scheduler.py` |
| Heartbeat | Proof the bot is alive: the trader's last good run; no beat means the bot stopped | `terminal/service.py` `liveness` |
| As of | When the number was read; a page shows it so an old number is never mistaken for a live one | [`docs/product/ui-spec.md`](../product/ui-spec.md) |
| Basis | The short line under a number saying how it was computed and from what | same |
| Money path | A file that can change what trades or how much; a PR touching one needs a risk verdict | `MONEY_PATHS` in `ops/review_gates.py` |
| Notify path | A file that once was a money path; the gate names it in a notice and needs no verdict | `NOTIFY_PATHS` in `ops/review_gates.py` |
| Risk verdict | One independent review of a money-path PR: the `risk:approve` or `risk:block` label | the `risk-officer` role in [`.claude/agents/`](../../.claude/agents/) |
| `review-gates` | The required check that enforces the verdict rule, re-run on every release | `ops/review_gates.py` |
| Release | develop merged into main by `ops/release.sh`, deployed by `deploy.yml`, checked on `/healthz` | `docs/process/how-we-ship.md` |
| Back-merge | The automatic PR that brings main's release commit back into develop | same |
| Staging | `STAGING=1`: the switch that turns every order and transfer path off (the drills, the VM's burn-in); the Cloud Run staging copy was destroyed on 2026-11-24 | `docs/operations/staging.md` |
| Live smoke | The check after a release that the real site answers and its pages load | `ops/live_smoke.sh` |
| Lease | A file in an open PR belongs to that PR's session until it merges; other sessions leave it alone | [`AGENTS.md`](../../AGENTS.md) "Session start and leases" |
| Routine | A scheduled AI job or cloud agent, defined as code | [`docs/routines/README.md`](../routines/README.md) |
| Role | An agent's job description (`devops-engineer`, `frontend-engineer`...); every commit names one in `Role:` | [`.claude/registry.json`](../../.claude/registry.json) |
| Control Tower | Issue #1220, the generated status page | `ops/jobs/control_tower.py` |
| Function code | A short code (`POS`, `CAL`) that opens a terminal panel from the command bar | [Terminal guide](Terminal-guide.md) |
