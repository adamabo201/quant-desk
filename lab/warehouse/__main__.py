"""The research warehouse CLI (ADR 0039).

    python -m lab.warehouse build [--pull | --desk DIR] [--out FILE]   # rebuild data/warehouse.duckdb
    python -m lab.warehouse q "SELECT * FROM ai.daily_cost ORDER BY day DESC" [--csv] [--max-rows N]
    python -m lab.warehouse views                                       # the saved views and what each answers

``--pull`` restores the newest daily backup first (``BACKUP_GCS_BUCKET`` and ``BACKUP_GCS_TOKEN`` in the environment;
docs/operations/local-pc.md "Research warehouse"). ``q`` opens the file read-only.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from lab.paths import WAREHOUSE
from lab.warehouse import build as wh


def _build(a) -> int:
    desk, key = (Path(a.desk) if a.desk else None), None
    if a.pull:
        desk, key = wh.pull()
        print(f'restored {key} -> {desk}')
    report = wh.build(Path(a.out), desk=desk, backup_key=key)
    width = max((len(t) for t in report['tables']), default=0)
    for table, n in sorted(report['tables'].items()):
        print(f'{table:<{width}}  {n:>9,}')
    print(f"views: {', '.join(report['views']) or 'none'}")
    for name, missing in report['skipped'].items():
        print(f"skipped {name}: no {', '.join(missing)}")
    print(f"wrote {report['out']} at {report['built_at']}")
    return 0


def _query(a) -> int:
    con = wh._duckdb().connect(str(a.db), read_only=True)
    try:
        rel = con.sql(a.sql)
        if rel is None:
            return 0
        if a.csv:
            import csv
            w = csv.writer(sys.stdout)
            w.writerow(rel.columns)
            w.writerows(rel.fetchall())
        else:
            rel.show(max_rows=a.max_rows, max_width=10_000)
    finally:
        con.close()
    return 0


def _views(_a) -> int:
    for v in wh.views():
        print(f"{v['name']:<28} {v['about']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog='python -m lab.warehouse', description=__doc__.split('\n\n')[0])
    sub = p.add_subparsers(dest='cmd', required=True)
    b = sub.add_parser('build', help='rebuild the warehouse')
    src = b.add_mutually_exclusive_group()
    src.add_argument('--pull', action='store_true', help='restore the newest daily backup first')
    src.add_argument('--desk', help='a directory of desk SQLite files (a restored backup)')
    b.add_argument('--out', default=str(WAREHOUSE))
    b.set_defaults(fn=_build)
    q = sub.add_parser('q', help='run one SQL statement read-only')
    q.add_argument('sql')
    q.add_argument('--db', default=str(WAREHOUSE))
    q.add_argument('--csv', action='store_true')
    q.add_argument('--max-rows', type=int, default=50)
    q.set_defaults(fn=_query)
    v = sub.add_parser('views', help='list the saved views')
    v.set_defaults(fn=_views)
    a = p.parse_args(argv)
    try:
        return a.fn(a)
    except Exception as e:  # one line, no traceback: the CLI is for people
        print(f'error: {type(e).__name__}: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
