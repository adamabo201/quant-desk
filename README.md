# Quant Desk

A trading research desk that ran on paper and demo accounts only: an automated bot, a research lab whose gate
decided what the bot was allowed to trade, and a read-only web terminal. No real money was ever traded.

This is a snapshot of a private project that was stopped in November 2026. It is published as a reference, not as
a product: nothing is deployed, and some tests fail here because recorded data and private files were left out.
What was removed, and which tests that affects, is in [`docs/PUBLIC-SNAPSHOT.md`](docs/PUBLIC-SNAPSHOT.md).

![Architecture: runtime, delivery and research](docs/architecture/diagrams/architecture.svg)

## What it does
- **Trades on paper and demo venues:** US stocks and ETFs on Alpaca paper, crypto on Bybit and OKX demo, event
  contracts on Kalshi demo. Polymarket is a data source only.
- **Decides by a research gate:** an idea is pre-registered, developed, then tested once on a holdout. Only a
  strategy that passes trades automatically ([`lab/experiments/README.md`](lab/experiments/README.md)).
- **Keeps its own books:** fills, cash and positions are reconciled against the broker.
- **Shows everything in one terminal:** a framework-free web UI over a JSON API, with the scheduler that runs every
  job in the same service.
- **Is built mostly by AI agents under written rules:** the roles, skills, hooks and guardrails are in the repo
  ([`AGENTS.md`](AGENTS.md), [`.claude/`](.claude/)).

## Layout
| Path | What |
|---|---|
| [`lab/`](lab/) | the engine: the trader, strategies, the research gate, venue adapters, scanners, accounting |
| [`terminal/`](terminal/) | the one service: the web UI, its JSON API and the scheduler |
| [`ops/`](ops/) | release and review gates, the in-service AI jobs, cloud and CI scripts, the ops test suite |
| [`terraform/`](terraform/) | the infrastructure it ran on: one GCP VM, backups, identities, monitoring |
| [`tests/`](tests/), [`qa/`](qa/) | the Python suites and the browser checks |
| [`docs/`](docs/) | architecture, decision records, the UI spec, the routine prompts |
| [`.claude/`](.claude/) | agent roles, skills and hooks |

## Run it locally
Python 3.12 on Linux or WSL. The terminal starts with empty data and no keys, and sends no orders.
```bash
python3.12 -m venv .venv && .venv/bin/pip install --require-hashes --no-deps -r requirements-test.lock
DESK_ENV=dev DESK_DATA_DIR=./data/dev .venv/bin/python terminal/service.py   # http://127.0.0.1:8080
.venv/bin/python -m unittest tests.terminal.test_service -q                  # one suite
node --test terminal/static/*-test.mjs                                       # the UI suite
```
Every suite and the lint command: [`CLAUDE.md`](CLAUDE.md).

## Where to read first
- [How the desk works](docs/architecture/how-the-desk-works.md): the five-minute version.
- [Architecture overview](docs/architecture/overview.md) and [what runs when](docs/architecture/pipeline.md).
- [Decision records](docs/decisions/): why it is built this way (a plain HTTP server, SQLite, one VM, no framework).
- [The research gate](docs/reference/research-gate.md) and [the glossary](docs/wiki/Glossary.md).

## Licence
MIT ([`LICENSE`](LICENSE)). Bundled third-party files keep their own licences
([`THIRD-PARTY-NOTICES.md`](THIRD-PARTY-NOTICES.md)). Nothing here is financial advice.
