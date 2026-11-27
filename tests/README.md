# tests
> Purpose: the lab and service test suites, one folder per `lab/` package plus `terminal/`, run offline.
> Owner: devops-engineer · Last reviewed: 2026-11-13

## What's here
| Entry | What |
|---|---|
| `<package>/` | the tests of `lab/<package>/` (`accounting/`, `research/`, `trading/`, ...); [`terminal/`](terminal/) holds the service suite |
| `test_*.py` | tests not yet moved beside their package (`ops/repo_standards.py` lists them) |
| [`fixtures/`](fixtures/) | recorded venue, data and desk payloads the tests replay; no network |
| [`parallel.py`](parallel.py) | runs exactly what `unittest discover` finds, one module per worker process |
| [`netguard.py`](netguard.py) | refuses every non-loopback connect or DNS lookup and fails the test that tried |
| [`fsguard.py`](fsguard.py) | points `LAB_LIVE_DIR` at a temporary folder and refuses writes to the real `data/live` |
| [`__init__.py`](__init__.py) | installs both guards for the whole package |
| [`explore_gate.py`](explore_gate.py) | helpers for tests of the explore entry gate (`lab.trading.safety.EXPLORE_PARTITION`) |

The ops suite is not here: it lives in [`ops/tests/`](../ops/tests/) beside the code it tests; the UI units sit beside
their modules as `terminal/static/*-test.mjs`.

## How to run and test
```bash
.venv/bin/python -m tests.parallel --workers 8                                   # lab suite
.venv/bin/python -m unittest tests.terminal.test_service tests.terminal.test_replay -q   # service suite
.venv/bin/python -m unittest tests.research.test_baselines                       # one module
```
The first two are suites `ci` runs; every suite is in [`CLAUDE.md`][run] "Run, test, deploy".

## See also
- Repository standard rule S1: where a new test goes.
- Controls: what `ci` runs on each pull request.
- [QA][qa]: browser checks of the pages, locally and against production, outside these suites.

[run]: ../CLAUDE.md
[qa]: ../qa/README.md
