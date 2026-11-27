# lab/warehouse
> Purpose: the research warehouse (ADR 0039): one DuckDB file on the owner's PC that answers desk and research questions in SQL.
> Owner: backend-engineer · Last reviewed: 2026-11-14

## What's here
| Entry | What it is |
|---|---|
| [`build.py`](build.py) | `build`: copies the desk's SQLite files, the results and the bar cache (a view) into `data/warehouse.duckdb`; `pull`: restores the newest verified daily backup |
| [`__main__.py`](__main__.py) | the CLI: `build [--pull \| --desk DIR]`, `q "SQL" [--csv]`, `views` |
| [`views/`](views/) | the saved queries, one `<schema>.<name>.sql` each: a leading comment says what it answers, `-- needs:` names its tables |

Schemas: one per desk SQLite file (`desk`, `ledger`, `scanners`, ...), `market.bars`, `research.trials`,
`research.leaderboard`, `research.results` (`research.results_json` with the body as JSON), `meta.sources`, and the
saved views (`ai.*`, `trading.*`, `research.*`, `ops.*`, `market.*`). Read-only on its sources. Nothing the service,
the trader or the gate reads comes from here. A strategy uses desk data only through a pre-registered experiment.

To add a view: write `views/<schema>.<name>.sql` (`CREATE VIEW <schema>.<name> AS ...`), and add its expected rows to
`tests/warehouse/test_build.py` on the fixture. A view whose tables exist must build.

## How to run and test
`python -m unittest tests.warehouse.test_build -q` (needs `duckdb`, from `requirements-test.txt`). The PC commands:
`docs/operations/local-pc.md` "Research warehouse".

## See also
- [ADR 0039](../../docs/decisions/0039-research-warehouse.md): why DuckDB on the PC, and when Postgres instead.
- [ADR 0028](../../docs/decisions/0028-one-desk-database.md): the desk database the warehouse reads.
