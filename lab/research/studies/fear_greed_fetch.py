"""Fetch for research queue row 57 (crypto-fear-greed-bitcoin-carry): alternative.me's full daily Crypto Fear & Greed
history up to 2026-10-23, written as fetched (one row per UTC day, sorted) for a data-only snapshot commit.

    python -m lab.research.studies.fear_greed_fetch   # writes lab/results/fear_greed.csv

The file is copied, unchanged, into lab/data/snapshots/alternative_me/fear_greed.csv before any code reads it.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from lab.research import registry
from lab.data import loaders as data
from lab.research.studies import fear_greed_coverage as cov

OUT = registry.RESULTS / 'fear_greed.csv'


def rows(get=None, end: date = cov.END) -> list[tuple[str, int]]:
    """(date, value) per UTC day up to ``end``, sorted; a blank value is dropped, a repeated day keeps its first."""
    out = {}
    for r in json.loads((get or data._get_bytes)(cov.URL))['data']:
        v = str(r.get('value', '')).strip()
        d = datetime.fromtimestamp(int(r['timestamp']), tz=timezone.utc).date()
        if v and d <= end:
            out.setdefault(d, int(v))
    return [(d.isoformat(), out[d]) for d in sorted(out)]


def to_csv(rs: list[tuple[str, int]]) -> str:
    return 'date,value\n' + ''.join(f'{d},{v}\n' for d, v in rs)


def main() -> None:
    rs = rows()
    OUT.write_text(to_csv(rs))
    print(f'{len(rs)} days, {rs[0][0]} to {rs[-1][0]}' if rs else 'no rows')


if __name__ == '__main__':
    main()
