"""Treasury par yield curve parsing and market rates views (extracted from lab.desk.regime).

Pure parsing and view projection for daily US Treasury yields and spreads.
"""
from __future__ import annotations

import csv
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
import io
import math
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
TENORS = (('1M', '1 Mo'), ('3M', '3 Mo'), ('6M', '6 Mo'), ('1Y', '1 Yr'), ('2Y', '2 Yr'),
          ('5Y', '5 Yr'), ('10Y', '10 Yr'), ('30Y', '30 Yr'))
TREASURY_CSV = ('https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/all/{month}'
                '?type=daily_treasury_yield_curve&field_tdr_date_value_month={month}&page&_format=csv')
TREASURY_GRACE = timedelta(hours=12)


def _exact(x) -> Fraction | None:
    if isinstance(x, Fraction):
        return x
    if isinstance(x, bool):
        return None
    if isinstance(x, int):
        return Fraction(x, 1)
    if isinstance(x, float):
        return Fraction(str(x)) if math.isfinite(x) else None
    if isinstance(x, str):
        try:
            return Fraction(x.strip())
        except (ValueError, ZeroDivisionError):
            return None
    return None


def half_up(x, digits: int = 0, scale: int = 1) -> float | None:
    v = _exact(x)
    if v is None:
        return None
    if scale != 1:
        v *= scale
    shift = 10 ** digits
    unit = Fraction(1, 2 * shift)
    q = (v + unit) if v >= 0 else (v - unit)
    n = math.floor(q * shift) if v >= 0 else math.ceil(q * shift)
    return float(Fraction(n, shift))


def _bp(a: float | None, b: float | None) -> float | None:
    """a - b in basis points at one decimal, exactly on the published yields."""
    return half_up(_exact(a) - _exact(b), 1, 100) if _exact(a) is not None and _exact(b) is not None else None


def parse_treasury_csv(text: str) -> list[dict]:
    """Treasury's par yield curve CSV -> [{date, curve: {tenor: yield_pct}}], oldest first."""
    out = []
    for row in csv.DictReader(io.StringIO(text.lstrip('\ufeff'))):
        try:
            d = datetime.strptime((row.get('Date') or '').strip(), '%m/%d/%Y').date().isoformat()
        except ValueError:
            continue
        curve = {}
        for tenor, col in TENORS:
            try:
                v = float((row.get(col) or '').strip())
            except ValueError:
                continue
            if math.isfinite(v):
                curve[tenor] = v
        if curve:
            out.append({'date': d, 'curve': curve})
    return sorted({r['date']: r for r in out}.values(), key=lambda r: r['date'])


def treasury_due(now: datetime) -> str:
    """The newest par-yield record date the Treasury curve is overdue without."""
    from lab.calendars import bond as bond_calendar
    return bond_calendar.previous_business_day((now - TREASURY_GRACE).astimezone(NY).date()).isoformat()


def rates_view(data: dict | None, now: datetime, error: str | None = None) -> dict:
    """``market_read.rates``: the latest official par yield curve and spreads."""
    from lab.calendars import bond as bond_calendar
    from lab.desk import regime
    records = (data or {}).get('records') or []
    last, prev = (records[-1] if records else None), (records[-2] if len(records) > 1 else None)
    due = treasury_due(now)
    failed = (data or {}).get('retrieval_error')
    expected_sess = regime.last_closed_session(now) if hasattr(regime, 'last_closed_session') else ''
    out = {'as_of': None, 'curve': [], 'previous': None, 'spreads': {'2s10s_bp': None, '3m10y_bp': None},
           'status': 'error' if error and not last else 'missing', 'source': 'us-treasury',
           'source_name': 'U.S. Treasury Daily Treasury Par Yield Curve Rates',
           'source_url': (data or {}).get('url') or TREASURY_CSV.format(month=now.astimezone(NY).strftime('%Y%m')),
           'expected_session': expected_sess, 'unit': 'percent', 'basis': 'par yield, bond-equivalent, end of day',
           'scored': False, 'error': error,
           'observed_date': None, 'comparison_date': None, 'comparison_business_days': None, 'period': 'daily',
           'intraday': False, 'publication': 'latest published', 'calendar': 'us-bond-market (SIFMA full closes)',
           'quote_time': 'about 15:30 ET on each bond-market business day (Treasury samples closing bid quotes then; the '
                         'CSV carries no publication time)',
           'expected_date': due, 'records_behind': None, 'grace_hours': TREASURY_GRACE.total_seconds() / 3600,
           'retrieved_at': (data or {}).get('retrieved_at'), 'retrieval_error': failed,
           'comparison_error': (data or {}).get('comparison_error'),
           'calendar_covered': bond_calendar.covers(now.astimezone(NY).date()),
           'status_reason': ('the Treasury fetch failed and nothing is cached' if error and not last
                             else 'no Treasury records arrived')}
    if not last:
        return out
    c = last['curve']
    behind = bond_calendar.business_days_between(date.fromisoformat(last['date']), date.fromisoformat(due))
    overdue = last['date'] < due
    status = 'stale' if overdue or failed else 'ok'
    reason = (f"the {due} curve is overdue: the latest record is {last['date']} ({behind} business-day record"
              f"{'s' if behind != 1 else ''} missing)" if overdue else
              f"the latest retrieval failed ({failed}); these are the last records retrieved" if failed else
              f"the latest published curve ({last['date']}); a newer one is not overdue before noon ET after its business day")
    if not prev and out['comparison_error']:
        reason += f"; the previous record is missing: last month's retrieval failed ({out['comparison_error']})"
    out.update(as_of=last['date'], status=status, observed_date=last['date'], records_behind=behind, status_reason=reason,
               curve=[{'tenor': t, 'yield_pct': c[t]} for t, _ in TENORS if t in c],
               spreads={'2s10s_bp': _bp(c.get('10Y'), c.get('2Y')), '3m10y_bp': _bp(c.get('10Y'), c.get('3M'))})
    if prev:
        p = prev['curve']
        out['previous'] = {'as_of': prev['date'], 'curve': [{'tenor': t, 'yield_pct': p[t]} for t, _ in TENORS if t in p],
                           'change_bp': {t: _bp(c.get(t), p.get(t)) for t, _ in TENORS if t in c}}
        out['comparison_date'] = prev['date']
        out['comparison_business_days'] = bond_calendar.business_days_between(date.fromisoformat(prev['date']),
                                                                              date.fromisoformat(last['date']))
    return out
