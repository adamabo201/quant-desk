"""Step 0 for research queue row 52 (crypto-fear-greed-bitcoin): does alternative.me serve the Crypto Fear & Greed
Index's daily history with no gaps from its start (2018-02-01) to 2026-10-23? The research runner runs it.

    python -m lab.research.studies.fear_greed_coverage   # writes lab/results/fear_greed_coverage.json

It records the HTTP outcome, the first and last dates, how many calendar days in between have no value and how many
days repeat. It writes no index values and books no returns of any rule; a gap or a failed request stops the row as
blocked (data) before its pre-registration.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from lab.research import registry
from lab.data import loaders as data

OUT = registry.RESULTS / 'fear_greed_coverage.json'
URL = 'https://api.alternative.me/fng/?limit=0&format=json'
END = date(2026, 10, 23)


def coverage(get=None, end: date = END) -> dict:
    get = get or data._get_bytes
    try:
        rows = json.loads(get(URL))['data']
        days = [datetime.fromtimestamp(int(r['timestamp']), tz=timezone.utc).date() for r in rows
                if str(r.get('value', '')).strip() != '']
    except Exception as e:   # the outcome is the result: any failure is recorded, never raised
        return {'ok': False, 'error': f'{type(e).__name__}: {e}'[:200]}
    days = [d for d in days if d <= end]
    if not days:
        return {'ok': True, 'days': 0, 'span': None, 'missing_days': None, 'repeated_days': 0}
    have = set(days)
    first, last = min(have), max(have)
    return {'ok': True, 'days': len(have), 'span': [first.isoformat(), last.isoformat()],
            'missing_days': (last - first).days + 1 - len(have), 'repeated_days': len(days) - len(have)}


def main() -> None:
    out = coverage()
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + '\n')
    print(json.dumps(out, indent=1, sort_keys=True))


if __name__ == '__main__':
    main()
