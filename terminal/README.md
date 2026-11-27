# terminal
> Purpose: the desk's one service: the read-only web terminal, its JSON API, and the scheduler that runs the bot's jobs.
> Owner: backend-engineer · Last reviewed: 2026-11-13

## What's here
| Entry | What |
|---|---|
| [`service.py`](service.py) | the stdlib HTTP service: `/api/*` JSON, `/healthz`, the static UI; its only writes are the analyst inbox and the sign-in |
| [`scheduler.py`](scheduler.py) | every job of the bot (trader, probes, scanners, ledger, alerts, backup, the AI jobs) and its cadence, `CADENCE` |
| [`split.py`](split.py) | the trader and the web service as two processes when `DESK_PROCESS` asks for it (production) |
| [`auth.py`](auth.py) | the dashboard sign-in and its sessions; no order or analyst authority |
| [`research_routes.py`](research_routes.py), [`research_decisions.py`](research_decisions.py) | the Research page's routes and its read-only projection of reviewed proposals |
| [`marketdata.py`](marketdata.py) | chart candles, quotes and the strategy account's equity curve, read-only |
| [`openapi.py`](openapi.py) | the API contract, served at `GET /api/openapi.json` |
| [`replay.py`](replay.py) | staging's idle lifecycle and the shared redaction patterns |
| [`dev_proxy.py`](dev_proxy.py) | a dev-only read-only proxy to review the real UI with production data |
| [`static/`](static/) | the UI: one module per page, the shared design system, and each module's `-test.mjs` |
| [`figures.json`](figures.json) | each figure two screens show: where it is computed, served and shown |
| [`package.json`](package.json) | marks the static modules as ES modules for `node --test` |
| `RELEASE` | the marker `ops/release.sh` commits in each release: its time and the range it ships |

## How to run and test
```bash
DESK_ENV=dev DESK_DATA_DIR=./data/dev .venv/bin/python terminal/service.py   # the UI on 127.0.0.1:8080, no login, no jobs
.venv/bin/python -m unittest tests.terminal.test_service tests.terminal.test_replay -q   # service suite
node --test terminal/static/*-test.mjs                                        # UI suite
```
Python tests for this folder live in [`tests/terminal/`](../tests/terminal/); every suite: [`CLAUDE.md`][run]
"Run, test, deploy".

## Diagram
![Runtime: the production VM, its web and trader processes and the services they call](../docs/architecture/diagrams/runtime.svg)

## See also
- [UI spec][ui]: the binding rules every page follows; [UI contract][contract]: the payloads it reads.
- [Architecture overview][arch]: process mode, data and platform.
- Production config: where each setting lives and who reads it.

[run]: ../CLAUDE.md
[ui]: ../docs/product/ui-spec.md
[contract]: ../docs/product/ui-contract.md
[arch]: ../docs/architecture/overview.md
