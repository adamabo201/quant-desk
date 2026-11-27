# lab
> Purpose: the desk's engine: what it trades, how it decides, how it researches and how it keeps its books.
> Owner: backend-engineer · Last reviewed: 2026-11-13

## What's here
One package per job; each package's `__init__.py` docstring lists its modules.

| Entry | What |
|---|---|
| [`trading/`](trading/) | the order paths: the Alpaca strategy trader (`live.py`), demo perps, stops and exits, probes, the pre-trade checks, the owner switches |
| [`explore/`](explore/) | the explore tier: its [protocol](explore/PROTOCOL.md), roster and trader |
| [`strategies/`](strategies/) | the strategy library (`library.py`) and the signal and weight rules it names |
| [`research/`](research/) | the research gate (`registry.py`), the backtester, baselines, metrics, the idea loop and the studies |
| [`experiments/`](experiments/) | one pre-registered toml per idea; the research method |
| [`results/`](results/) | what the gate wrote: `trials.jsonl`, `leaderboard.json`, one results file per experiment |
| [`accounting/`](accounting/) | the books: fills ledger, fill NAV, reconciliation, cash flows, costs |
| [`venues/`](venues/) | the venue adapters for brokers and exchanges, demo and paper only |
| [`marketdata/`](marketdata/) | the read-only mainnet data plane across venues |
| [`data/`](data/) | price and series loaders (`DATA_VERSION`), alternative data, filings, news, data receipts |
| [`macro/`](macro/) | the official macro readers and the macro board |
| [`calendars/`](calendars/) | market, bond, earnings and release calendars |
| [`predmarkets/`](predmarkets/) | Kalshi reads and the Kalshi demo trader, the labelled paper book, Polymarket reads |
| [`scanners/`](scanners/) | the shadow signal scanners and their signal store |
| [`desk/`](desk/) | the book, journal, regime, intel, brief, risk and the Markets boards the terminal serves |
| [`analyst/`](analyst/) | the AI analyst's documents checked before the bot uses them, its scorecard and shadow ideas |
| [`forecasts/`](forecasts/) | the AI forecasts as data and their [playbook](forecasts/PLAYBOOK.md) |
| [`quant/`](quant/) | option pricing, Greeks and implied volatility |
| [`core/`](core/) | the desk database and migrations, backups, notifications, sessions, build info, the one atomic file write (`fsio.py`) and wall clock (`clock.py`) |
| [`paths.py`](paths.py), [`__main__.py`](__main__.py) | the repository paths every module reads; the research CLI (`python -m lab`) |
| `venue_stats.py` | per-venue read counts, failures and timings for `/api/system` |

## How to run and test
The lab suite under [`tests/`](../tests/) mirrors these packages; commands in [`CLAUDE.md`][run] "Run, test, deploy".
`python -m lab list` prints the experiments and their verdicts. Heavy research runs on the owner's PC through
`ops/pc/research_local.sh` ([the research gate][gate]).

## See also
- [Architecture overview][arch]: how the service, scheduler and lab connect.
- [`AGENTS.md`][rules] "Research rules" and "Execution safety": what may trade and how orders are fenced.
- [The research gate][gate]: develop, holdout and verdicts.
- [Venues][venues]: brokers, exchanges and their data.

[run]: ../CLAUDE.md
[gate]: ../docs/reference/research-gate.md
[arch]: ../docs/architecture/overview.md
[rules]: ../AGENTS.md
[venues]: ../docs/architecture/venues.md
