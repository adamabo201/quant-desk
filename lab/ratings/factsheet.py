"""The fact sheet a rating is made from (#2478): deterministic numbers and texts about one name, each with an id.

The rater reads only this sheet and must cite the ids its thesis rests on (``lab.ratings.schema``), so every claim in
a rating traces to a fact here. The sheet uses only data published at or before ``asof``: bars up to that day, the
headlines and Street calls stamped before it. The same inputs give byte-identical output (``render``), so a rating can
be reproduced from its stored sheet.

Facts (ids): ``px.close``, ``px.ret_<h>``, ``px.rel_<bench>_<h>`` and ``px.rel_sector_<h>`` for h in 1m/3m/6m/12m,
``px.vol_60d`` (annualised), ``px.dd_12m`` (worst peak-to-trough), ``px.range_52w`` (where the close sits between the
52-week low and high, 0 to 1), ``px.move_1d_sigma`` (the last day's move in 60-day standard deviations),
``cal.next_earnings``, ``street.consensus`` and ``street.<source id>`` (calls in the last 90 days), and
``news.<source id>`` (the newest headlines).
"""
from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

import pandas as pd

from lab.ratings import street

HORIZONS = (('1m', 21), ('3m', 63), ('6m', 126), ('12m', 252))
VOL_DAYS = 60
NEWS_MAX = 8
STREET_DAYS = 90
STREET_MAX = 5


def _closes(frame: pd.DataFrame, asof: date) -> pd.Series:
    index = pd.to_datetime(frame.index)
    if index.tz is not None:
        index = index.tz_convert(None)
    closes = pd.Series(frame['close'].to_numpy(dtype=float), index=index).sort_index()
    return closes[closes.index.normalize() <= pd.Timestamp(asof)].dropna()


def _ret(closes: pd.Series, days: int) -> float | None:
    return float(closes.iloc[-1] / closes.iloc[-1 - days] - 1) if len(closes) > days else None


def _num(value: float | None, places: int = 4) -> float | None:
    return None if value is None or not math.isfinite(value) else round(float(value), places)


def _when(stamp: str) -> datetime:
    when = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def build(symbol: str, bars: pd.DataFrame, bench: pd.DataFrame, asof: date, *, bench_name: str = 'spy',
          sector_bars: pd.DataFrame | None = None, name: str = '', sector: str = '', periods: int = 252,
          headlines: Iterable[dict] = (), calls: Iterable[dict] = (), next_earnings: str | None = None) -> dict:
    """The sheet for ``symbol`` on ``asof``. ``bench`` is SPY for a stock and BTC for a coin (``bench_name`` names it
    in the ids), ``sector_bars`` the sector ETF (None for coins), ``periods`` the bars in a year for the volatility
    (252 for stocks, 365 for coins). ``headlines`` are the desk's ``{id, at, headline, symbols}`` rows, ``calls``
    ``lab.ratings.street.changes`` output; both may hold other symbols and later items, which are left out."""
    closes = _closes(bars, asof)
    if len(closes) < 2:
        raise ValueError(f'{symbol}: no bars on or before {asof}')
    end = datetime.combine(asof, datetime.max.time(), tzinfo=timezone.utc)
    facts = [{'id': 'px.close', 'label': f'close on {closes.index[-1].date()}', 'value': _num(closes.iloc[-1])}]
    others = [(bench_name, _closes(bench, asof))]
    if sector_bars is not None:
        others.append(('sector', _closes(sector_bars, asof)))
    for label, days in HORIZONS:
        mine = _ret(closes, days)
        facts.append({'id': f'px.ret_{label}', 'label': f'{label} return', 'value': _num(mine)})
        for other_name, other in others:
            theirs = _ret(other, days)
            facts.append({'id': f'px.rel_{other_name}_{label}', 'label': f'{label} return minus {other_name}',
                          'value': _num(None if mine is None or theirs is None else mine - theirs)})
    daily = closes.pct_change().dropna()
    sigma = daily.tail(VOL_DAYS).std() if len(daily) >= VOL_DAYS else None
    year = closes.tail(253)
    drawdown = (year / year.cummax() - 1).min()
    low, high = year.min(), year.max()
    facts += [
        {'id': 'px.vol_60d', 'label': '60-day volatility, annualised',
         'value': _num(None if sigma is None else sigma * math.sqrt(periods))},
        {'id': 'px.dd_12m', 'label': 'worst drawdown in 12 months', 'value': _num(drawdown)},
        {'id': 'px.range_52w', 'label': f'position in the 52-week range {_num(low, 2)}-{_num(high, 2)}',
         'value': _num((closes.iloc[-1] - low) / (high - low) if high > low else None)},
        {'id': 'px.move_1d_sigma', 'label': 'last day move in 60-day standard deviations',
         'value': _num(daily.iloc[-1] / sigma if sigma and sigma > 1e-9 else None, 2)},
        {'id': 'cal.next_earnings', 'label': 'next earnings date', 'value': next_earnings},
    ]
    mine_calls = [c for c in calls if c['symbol'] == symbol]
    seen = street.consensus(mine_calls, symbol, end)
    facts.append({'id': 'street.consensus', 'label': f'Street calls in 12 months ({seen["firms"]} firms, '
                  'from headlines only)', 'value': seen['counts']})
    recent = [c for c in mine_calls if end - timedelta(days=STREET_DAYS) <= _when(c['at']) <= end]
    for call in sorted(recent, key=lambda c: (c['at'], c['source_id']), reverse=True)[:STREET_MAX]:
        facts.append({'id': f'street.{call["source_id"]}', 'label': f'{call["at"][:10]} {call["firm"] or "a firm"} '
                      f'{call["action"]}', 'value': call['to']})
    news = []
    for item in headlines:
        symbols = item.get('symbols') or []
        if isinstance(symbols, str):
            symbols = json.loads(symbols)
        if symbol in symbols and _when(item['at']) <= end:
            news.append(item)
    for item in sorted(news, key=lambda n: (n['at'], str(n['id'])), reverse=True)[:NEWS_MAX]:
        facts.append({'id': f'news.{item["id"]}', 'label': item['at'][:16].replace('T', ' '),
                      'value': item['headline']})
    return {'symbol': symbol, 'name': name, 'sector': sector, 'asof': asof.isoformat(), 'bench': bench_name,
            'facts': facts}


def render(sheet: dict) -> str:
    """The sheet as canonical JSON: the bytes a rating's provenance hashes and the rater reads."""
    return json.dumps(sheet, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def ids(sheet: dict) -> set[str]:
    """The fact ids a rating may cite."""
    return {fact['id'] for fact in sheet['facts']}
