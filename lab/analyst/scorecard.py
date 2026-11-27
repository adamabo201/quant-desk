"""The desk analyst's scorecard: how its calls did, by thesis, by horizon, approved or vetoed, against T-bills.

``lab.trading.live.ai_book_view`` serves the AI sleeve's headline alpha over SPY. This reads the same closed ideas (the
book's ``closed`` rows whose ``status`` is ``closed``: priced from fills, net of the stressed costs) and asks what the
owner's review needs (ADR 0029: calls earn size from their record):

* ``hit_rate``: the share of calls whose net return was above zero (directional accuracy), and its binomial z
  against a coin;
* ``alpha``: mean net return minus the same-side SPY return (``alpha_pct``), with its t;
* ``excess_tbill``: mean net return minus what 3-month T-bills paid over the same calendar days, the bar ADR 0027
  sets for every strategy. ``cash`` is ``lab.research.drift.accrual`` over FRED DTB3 (simple interest, actual/365, each day at
  its own rate: the basis of ``alphas[].vs_tbills``; actual/360 until #2031), passed in, never fetched here;
* ``horizon_decay``: the same numbers by days held (``HORIZON_BUCKETS``) and the least-squares slope of alpha per
  day held: a negative slope means the edge, if any, is front-loaded and fades the longer a call is held;
* ``by_thesis``: per pillar (``pillar`` on the idea, else the first "Pillar N" in its thesis, else ``unlabelled``);
* ``brier``: for calls that carried a probability and resolved (``probability`` and ``outcome`` 0/1), the mean
  Brier score and a directional hit rate (``p > 0.5`` and it happened, or ``p < 0.5`` and it did not).

Pure: no clock, network or file outside ``main``'s argument. Hypothetical where the record is: n is small for months,
and every group under ``MIN_N`` is marked ``insufficient``, never read as evidence.
"""
from __future__ import annotations

import json
import math
import re
import sys
from datetime import datetime, timezone

MIN_N = 20
POPULATION = ('booked ideas only: AI ideas the AI-ideas sleeve entered and exited on fills '
              '(not the shadow record, which scores every idea at the next close)')
HORIZON_BUCKETS = ((0, 1, '0-1d'), (1, 5, '1-5d'), (5, 10, '5-10d'), (10, 30, '10-30d'), (30, 10_000, '30d+'))
PILLAR = re.compile(r'\bpillar\s*(\d+)', re.I)


def _f(x) -> float | None:
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _ts(s) -> datetime | None:
    if not isinstance(s, str):
        return None
    try:
        t = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _mean_t(xs: list[float]) -> dict:
    n = len(xs)
    if not n:
        return {'n': 0, 'mean': None, 't': None}
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1)) if n > 1 else 0.0
    return {'n': n, 'mean': round(m, 4), 't': round(m / (sd / math.sqrt(n)), 3) if sd > 0 else None}


def pillar(idea: dict) -> str:
    p = idea.get('pillar')
    if isinstance(p, (str, int)) and str(p).strip():
        return f'pillar {str(p).strip().lower().removeprefix("pillar").strip()}'
    m = PILLAR.search(str(idea.get('thesis') or ''))
    return f'pillar {m.group(1)}' if m else 'unlabelled'


def held_days(idea: dict) -> float | None:
    a, b = _ts(idea.get('entered_at')), _ts(idea.get('exited_at'))
    return max(0.0, (b - a).total_seconds() / 86400) if a and b else None


def tbill_pct(idea: dict, cash) -> float | None:
    """What T-bills paid (percent) from the idea's entry date to its exit date (``cash``: ``lab.research.drift.accrual``), None
    without both dates or rates covering them."""
    a, b = _ts(idea.get('entered_at')), _ts(idea.get('exited_at'))
    bill = cash(a.date().toordinal(), b.date().toordinal()) if cash and a and b and a <= b else None
    return bill * 100 if bill is not None else None


def scored(ideas, cash=None) -> list[dict]:
    """The closed, fill-priced ideas with what the scorecard reads: return and alpha in percent, days held, the
    T-bill return over those days (percent, ``tbill_pct``) and the excess."""
    out = []
    for i in ideas or ():
        if not isinstance(i, dict) or i.get('status') != 'closed':
            continue
        ret = _f(i.get('return_pct'))
        if ret is None:
            continue
        days = held_days(i)
        bill = tbill_pct(i, cash)
        out.append({'symbol': i.get('symbol'), 'side': i.get('side'), 'vetoed': bool(i.get('vetoed')), 'pillar': pillar(i),
                    'return_pct': ret, 'alpha_pct': _f(i.get('alpha_pct')), 'days': days, 'cash_pct': bill,
                    'excess_pct': ret - bill if bill is not None else None,
                    'probability': _f(i.get('probability')), 'outcome': i.get('outcome') if i.get('outcome') in (0, 1) else None})
    return out


def summary(rows: list[dict]) -> dict:
    n = len(rows)
    hits = sum(r['return_pct'] > 0 for r in rows)
    hz = (hits - n / 2) / math.sqrt(n / 4) if n else None
    return {'n': n, 'hit_rate': round(hits / n, 4) if n else None, 'hit_z': round(hz, 3) if hz is not None else None,
            'return': _mean_t([r['return_pct'] for r in rows]),
            'alpha': _mean_t([r['alpha_pct'] for r in rows if r['alpha_pct'] is not None]),
            'excess_tbill': _mean_t([r['excess_pct'] for r in rows if r['excess_pct'] is not None]),
            'status': 'ok' if n >= MIN_N else 'insufficient'}


def _slope(points: list[tuple[float, float]]) -> float | None:
    if len(points) < 3:
        return None
    mx = sum(x for x, _ in points) / len(points)
    my = sum(y for _, y in points) / len(points)
    vx = sum((x - mx) ** 2 for x, _ in points)
    return round(sum((x - mx) * (y - my) for x, y in points) / vx, 5) if vx > 0 else None


def brier(rows: list[dict]) -> dict:
    pr = [(r['probability'], r['outcome']) for r in rows
          if r['probability'] is not None and 0 <= r['probability'] <= 1 and r['outcome'] is not None]
    if not pr:
        return {'n': 0, 'brier': None, 'directional': None}
    called = [(p, o) for p, o in pr if p != 0.5]
    return {'n': len(pr), 'brier': round(sum((p - o) ** 2 for p, o in pr) / len(pr), 5),
            'directional': round(sum((p > 0.5) == (o == 1) for p, o in called) / len(called), 4) if called else None}


def build(ideas, cash=None, tbill: dict | None = None) -> dict:
    """The scorecard (module doc) over a book's closed ideas. ``tbill``: what ``cash`` reads, served as is
    (``{rate, as_of, source, basis}``: the latest rate and its date); ``tbill_rate`` is its ``rate``."""
    rows = scored(ideas, cash)
    buckets = []
    for lo, hi, label in HORIZON_BUCKETS:
        b = [r for r in rows if r['days'] is not None and lo <= r['days'] < hi]
        if b:
            buckets.append({'bucket': label, **summary(b)})
    by_thesis = {}
    for name in sorted({r['pillar'] for r in rows}):
        by_thesis[name] = summary([r for r in rows if r['pillar'] == name])
    return {'all': summary(rows), 'approved': summary([r for r in rows if not r['vetoed']]),
            'vetoed': summary([r for r in rows if r['vetoed']]),
            'horizon_decay': {'buckets': buckets,
                              'alpha_slope_per_day': _slope([(r['days'], r['alpha_pct']) for r in rows
                                                             if r['days'] is not None and r['alpha_pct'] is not None])},
            'by_thesis': by_thesis, 'brier': brier(rows), 'tbill_rate': (tbill or {}).get('rate'), 'tbill': tbill, 'min_n': MIN_N,
            'population': POPULATION,
            'basis': 'closed fill-priced AI ideas, net of stressed costs (lab.live.ai_idea_pnl); hypothetical until n >= min_n'}


def main(argv=None) -> None:
    """``python -m lab.analyst.scorecard <journal.json> [tbill_rate]``: the scorecard of the AI book in a journal file
    (``journal['ai']`` or a bare book with ``closed``), T-bills at a flat annual rate on ``lab.research.drift``'s day count."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise SystemExit('usage: python -m lab.analyst.scorecard <journal.json> [tbill_rate]')
    with open(args[0], encoding='utf-8') as f:
        doc = json.loads(f.read())
    book = doc.get('ai') if isinstance(doc.get('ai'), dict) else doc
    from lab.research import drift
    rate = float(args[1]) if len(args) > 1 else None
    cash = (lambda a, b: rate * (b - a) / drift.DAY_COUNT) if rate is not None else None
    tbill = {'rate': rate, 'as_of': None, 'source': 'flat rate given on the command line', 'basis': drift.TBILL_BASIS} if cash else None
    print(json.dumps(build(book.get('closed') or [], cash, tbill), indent=1))


if __name__ == '__main__':
    main()
