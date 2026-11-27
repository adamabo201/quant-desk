"""The Markets boards in the shape the UI reads (docs/product/ui-spec.md "Overhaul 2026-10-30", "New payload fields").

* ``extend(read)``: adds to ``/api/market_read`` ``sentiment`` the ``composite`` and, per reading, ``unit``,
  ``percentile_1y``, ``greed_1w``, ``change_1d_unit``, ``spark`` and ``flip_note``, plus the readings ``hy_oas``,
  ``breadth_50d``, ``btc_oi_7d`` and ``trend``; and to ``rates`` the ``curves``, ``spreads.5s30s_bp``,
  ``spread_series``, ``changes_bp``, ``regime``, ``inversions`` and ``book_impact``. It reads only the boards' last
  builds (``lab.desk.markets``), never a provider, so a market read is never held by them. A field with no free source is
  served as ``{status: 'not_served'}`` (``etf_flows_5d``, ``btc_basis``, ``stables_7d``), never dropped or invented.
* ``board(universe, limit)``: ``GET /api/markets/board``.

Percentiles here are 0-1 floats (the boards keep 0-100); sparks are oldest first as ``{t, v}``. Context only.
"""
from __future__ import annotations

from lab.desk.markets import _STATE, HELD, base, serve, status

RISK_ON, RISK_OFF = 0.6, 0.4
COMPOSITE_DAYS = 90
CARRY_DAYS = 5  # a driver's last greed is carried this many days into the composite series, no longer
UNITS = {'pts': 'index', 'ratio': 'ratio', '%': 'pct', 'index': 'index', 'USD bn': 'usd_bn'}
PCT_ANN = ('funding_btc', 'funding_eth')
TBILLS = ('BIL', 'SGOV', 'SHV', 'TBIL', 'USFR', 'CLIP')
DURATION = {'SHY': (1.9, 'DGS2'), 'IEI': (4.4, 'DGS5'), 'IEF': (7.3, 'DGS10'), 'TLH': (11.5, 'DGS20'),
            'TLT': (16.3, 'DGS30'), 'GOVT': (5.9, 'DGS7'), 'EDV': (24.0, 'DGS30')}  # approximate modified duration
NOT_SERVED = {'etf_flows_5d': ('stocks', 'ETF flows (5d)', 'no free source of daily ETF creations/redemptions'),
              'btc_basis': ('crypto', 'BTC quarterly basis', 'not built yet (OKX quarterly vs index is free; next)'),
              'stables_7d': ('crypto', 'Stablecoin supply (7d)', 'DefiLlama is optional and not wired yet')}


def _value(kind: str) -> dict | None:
    v = _STATE[kind]['value']
    return v if isinstance(v, dict) else None


def _src(row: dict) -> str:
    return (row.get('source') or {}).get('name') or ''


def _fmt(x: float | None, unit: str) -> str | None:
    if x is None:
        return None
    return f"{x:+.2f} {'pts' if unit == 'index' else 'pp' if unit in ('pct', 'pct_ann') else unit}"


def _unit(c: dict) -> str:
    return 'pct_ann' if c['key'] in PCT_ANN else UNITS.get(c.get('unit'), c.get('unit') or 'index')


def _flip(c: dict) -> str | None:
    b = c.get('bands') or {}
    if c.get('value') is None or b.get('fear_at') is None:
        return None
    up = c.get('greed_when') == 'rising'
    if c.get('lean') == 'fear':
        return f"Stops reading fearful {'above' if up else 'below'} {b['fear_at']:.4g}."
    if c.get('lean') == 'greed':
        return f"Stops reading greedy {'below' if up else 'above'} {b['greed_at']:.4g}."
    return (f"Fearful {'below' if up else 'above'} {b['fear_at']:.4g}, greedy "
            f"{'above' if up else 'below'} {b['greed_at']:.4g}.")


def fields(c: dict) -> dict:
    """The per-reading additions for one driver component."""
    unit = _unit(c)
    gs = c.get('greed_series') or []
    week = 5 if c.get('market') == 'stocks' else 7
    return {'unit': unit, 'percentile_1y': None if c.get('pct_1y') is None else round(c['pct_1y'] / 100, 3),
            'greed_1w': round(gs[-1 - week][1] / 100, 3) if len(gs) > week else None,
            'change_1d_unit': _fmt(c.get('chg_1d'), unit), 'spark': [{'t': d, 'v': v} for d, v in c.get('spark') or []],
            'flip_note': _flip(c)}


def new_reading(c: dict) -> dict:
    """A driver the sentiment read does not have, as a reading of the same shape."""
    g = None if c.get('greed') is None else round(c['greed'] / 100, 3)
    st = c['status'] if c['status'] in ('ok', 'stale') else ('failed' if c['status'] == 'error' else 'missing')
    return {'key': c['key'], 'market': c['market'], 'name': c['name'], 'value': c.get('value'),
            'display': None if c.get('value') is None else f"{c['value']:.4g}", 'greed': g,
            'lean': c.get('lean'), 'why': c['why'], 'source': _src(c), 'tier': (c.get('source') or {}).get('tier'),
            'as_of': c.get('as_of'), 'counted': False, 'status': st, 'change_1d': c.get('chg_1d'), **fields(c)}


def oi_7d(c: dict) -> dict | None:
    """BTC open interest's 7-day change (%), ranked in its own record."""
    spark = c.get('spark') or []
    if len(spark) < 8:
        return None
    vals = [v for _, v in spark]
    chg = [(spark[i][0], 100 * (vals[i] / vals[i - 7] - 1)) for i in range(7, len(vals)) if vals[i - 7]]
    from lab.desk.markets import stats
    pct = stats.percentile([v for _, v in chg], len(chg))
    return {'key': 'btc_oi_7d', 'market': 'crypto', 'name': 'BTC open interest, 7d change', 'value': round(chg[-1][1], 2),
            'display': f'{chg[-1][1]:+.1f}%', 'greed': None if pct is None else round(pct / 100, 3),
            'lean': None, 'why': 'Leverage building fast is appetite; unwinding is fear.', 'source': _src(c),
            'tier': (c.get('source') or {}).get('tier'), 'as_of': c.get('as_of'), 'counted': False,
            'status': c['status'] if c['status'] in ('ok', 'stale') else 'failed', 'unit': 'pct',
            'percentile_1y': None if pct is None else round(pct / 100, 3), 'greed_1w': None,
            'change_1d_unit': None, 'spark': [{'t': d, 'v': round(v, 2)} for d, v in chg], 'flip_note': None}


def composite(components: list[dict], days: int = COMPOSITE_DAYS) -> dict:
    """Mean greed (0-1) of the ``ok`` drivers each day, a driver's last greed carried at most ``CARRY_DAYS``."""
    from datetime import date
    used = [c for c in components if c['status'] == 'ok' and c.get('greed') is not None and c.get('greed_series')]
    if not used:
        return {'status': 'failed', 'score': None, 'counted': [], 'spark': [], 'risk_on_above': RISK_ON,
                'risk_off_below': RISK_OFF, 'as_of': None}
    dates = sorted({d for c in used for d, _ in c['greed_series']})[-days:]
    series = []
    for day in dates:
        vals = []
        for c in used:
            hit = [(d, g) for d, g in c['greed_series'] if d <= day][-1:]
            if hit and (date.fromisoformat(day) - date.fromisoformat(hit[0][0])).days <= CARRY_DAYS:
                vals.append(hit[0][1])
        if vals:
            series.append((day, round(sum(vals) / len(vals) / 100, 3)))
    score = round(sum(c['greed'] for c in used) / len(used) / 100, 3)

    def back(n):
        return series[-1 - n][1] if len(series) > n else None
    return {'status': 'ok', 'score': score, 'score_1d': back(1), 'score_1w': back(7),
            'stance': 'risk_on' if score > RISK_ON else 'risk_off' if score < RISK_OFF else 'neutral',
            'risk_on_above': RISK_ON, 'risk_off_below': RISK_OFF, 'counted': [c['key'] for c in used],
            'spark': [{'t': d, 'v': v} for d, v in series],
            'method': 'mean of the counted drivers\' greed (each ranked 0-1 in its own past year; 1 = greediest); '
                      'stale, failed and short drivers are not counted; lab/desk/markets/drivers.py',
            'as_of': max(c['as_of'] for c in used), 'source': 'lab/desk/markets drivers (FRED, CBOE, OKX, Binance, '
                                                               'CoinGecko, Alpaca bars)'}


def extend_sentiment(senti: dict, regime: dict | None = None) -> dict:
    board = _value('sentiment')
    comps = {c['key']: c for c in (board or {}).get('components') or []}
    for market in ('stocks', 'crypto'):
        m = senti.get(market)
        if not isinstance(m, dict) or not isinstance(m.get('readings'), list):
            continue
        have = set()
        for r in m['readings']:
            have.add(r.get('key'))
            c = comps.get(r.get('key'))
            r.update(fields(c) if c else {'unit': None, 'percentile_1y': None, 'greed_1w': None,
                                          'change_1d_unit': None, 'spark': [], 'flip_note': None})
        for key in ('hy_oas', 'breadth_50d') if market == 'stocks' else ():
            if key in comps and key not in have:
                m['readings'].append(new_reading(comps[key]))
        if market == 'crypto' and 'oi_btc' in comps and 'btc_oi_7d' not in have:
            r = oi_7d(comps['oi_btc'])
            if r:
                m['readings'].append(r)
        if market == 'stocks' and 'trend' not in have:
            score = (regime or {}).get('score')
            lean = 'greed' if (score or 0) > 15 else 'fear' if (score or 0) < -15 else 'neutral' if score is not None else 'unknown'
            as_of = (regime or {}).get('computed_at') or (regime or {}).get('observed_newest')
            m['readings'].append({'key': 'trend', 'market': 'stocks', 'name': 'Trend regime score',
                                  'value': score, 'display': None if score is None else f'{score:+.0f}',
                                  'unit': 'index', 'greed': None if score is None else round((score + 100) / 200, 3),
                                  'lean': lean, 'as_of': as_of,
                                  'source': 'lab/desk/regime.py (Alpaca bars)', 'status': 'ok' if score is not None
                                  else 'missing', 'counted': False, 'percentile_1y': None, 'greed_1w': None,
                                  'change_1d_unit': None, 'spark': [], 'flip_note': None,
                                  'why': 'Prices, not positioning: the -100..100 regime read.'})
        for key, (mk, name, why) in NOT_SERVED.items():
            if mk == market and key not in have:
                m['readings'].append({'key': key, 'market': mk, 'name': name, 'value': None, 'greed': None,
                                      'status': 'not_served', 'why': why, 'counted': False})
    comp = composite(list(comps.values())) if comps else {'status': 'not_served', 'score': None, 'counted': []}
    senti['composite'] = {**comp, 'board': status('sentiment')}
    return senti


def extend_rates(rates: dict, held: frozenset = frozenset()) -> dict:
    c = _value('curve')
    if not c:
        rates['board'] = status('curve')
        return rates
    pts = c['curve']['points']
    rates['curves'] = {k: {'as_of': next((p[f'{key}_as_of'] for p in pts if p.get(f'{key}_as_of')), None),
                           'curve': [{'tenor': p['tenor'], 'yield_pct': p.get(key)} for p in pts]}
                       for k, key in (('1w', 'w1'), ('1m', 'm1'), ('1y', 'y1'))}
    sp = c['spreads']
    spreads = rates.get('spreads') if isinstance(rates.get('spreads'), dict) else {}
    spreads['5s30s_bp'] = sp['5s30s'].get('now_bp')
    rates['spreads'] = spreads
    rates['spread_series'] = {f'{k}_bp': sp[k].get('series') or [] for k in ('2s10s', '3m10y', '5s30s')}
    rates['changes_bp'] = {p['tenor']: {'d1': p.get('chg_d1_bp'), 'w1': p.get('chg_w1_bp'), 'm1': p.get('chg_m1_bp'),
                                        'y1': p.get('chg_y1_bp')} for p in pts}
    m1 = c['regime']['m1']

    def lab(x):
        return x if x and x.split()[-1] in ('steepener', 'flattener') else 'mixed'
    rates['regime'] = {'label': (lab(m1['label']) or 'mixed').replace(' ', '_'), 'window': '1m', 'd2y_bp': m1['d2y_bp'],
                       'd10y_bp': m1['d10y_bp'], 'week': c['regime']['w1'],
                       'monthly': [{'month': r['month'], 'label': lab(r['label']).replace(' ', '_')}
                                   for r in c.get('monthly') or []]}
    rates['inversions'] = {k: {'inverted': sp[k].get('inverted'), 'since': sp[k].get('inverted_since'),
                               'last_cross': sp[k].get('last_cross')} for k in ('2s10s', '3m10y', '5s30s')}
    rates['book_impact'] = book_impact(c, held)
    rates['real_yields'], rates['breakevens'] = c.get('real'), c.get('breakevens')
    rates['curve_board'] = {'as_of': c['as_of'], 'lag_days': c['lag_days'], 'source': c['source']['name'],
                            'source_url': 'https://fred.stlouisfed.org/series/DGS10',
                            'status': 'stale' if c['status'] == 'stale' else status('curve')['status'],
                            'errors': c.get('errors') or {}}
    return rates


def book_impact(c: dict, held: frozenset) -> list[dict]:
    """Deterministic: a held T-bill ETF earns about the 3-month yield; a held Treasury ETF moved about minus its
    duration times its tenor's 1-week yield change."""
    by = {p['id']: p for p in c['curve']['points']}
    out = []
    for sym in sorted(held):
        if sym in TBILLS and by.get('DGS3MO', {}).get('now') is not None:
            y = by['DGS3MO']['now']
            out.append({'symbol': sym, 'sleeve': None, 'kind': 'tbill_carry', 'value': y, 'unit': 'pct',
                        'text': f'{sym} earns about the 3-month bill, {y:.2f}% a year.'})
        elif sym in DURATION and by.get(DURATION[sym][1], {}).get('chg_w1_bp') is not None:
            dur, sid = DURATION[sym]
            move = by[sid]['chg_w1_bp']
            value = round(-dur * move / 100, 2)
            out.append({'symbol': sym, 'sleeve': None, 'kind': 'duration', 'value': value, 'unit': 'pct',
                        'text': f"{sym} (duration ~{dur}y): {by[sid]['tenor']} {move:+d} bp this week is about "
                                f"{value:+.2f}% on price."})
    return out


def extend(read: dict) -> dict:
    """``/api/market_read`` with the contract's additions; a failure here never breaks the read."""
    try:
        if isinstance(read.get('sentiment'), dict):
            extend_sentiment(read['sentiment'], read.get('regime') if isinstance(read.get('regime'), dict) else None)
        if isinstance(read.get('rates'), dict):
            extend_rates(read['rates'], HELD['symbols'])
    except Exception as e:  # noqa: BLE001
        read.setdefault('errors', {})['markets_contract'] = f'{type(e).__name__}: {str(e)[:120]}'
    return read


UNIVERSES = ('book', 'crypto', 'stocks', 'kalshi')


def _crypto_rows(held: frozenset) -> list[dict]:
    rows = (_value('crypto') or {}).get('rows') or []
    return [{'rank': r['rank'], 'symbol': r['symbol'], 'name': r['name'], 'asset_class': 'crypto', 'price': r['price'],
             'change_1h_pct': r['chg_1h_pct'], 'change_24h_pct': r['chg_24h_pct'], 'change_7d_pct': r['chg_7d_pct'],
             'market_cap_usd': r['market_cap'], 'volume_24h_usd': r['volume_24h'], 'spark_7d': r['spark_7d'],
             'held': r['symbol'] in held, 'planned': False, 'ai': False, 'venues': [],
             'chart_symbol': f"{r['symbol']}/USD", 'as_of': r['as_of']} for r in rows]


def _stock_rows(held: frozenset) -> list[dict]:
    rows = [r for r in (_value('movers') or {}).get('rows') or [] if r['class'] != 'crypto']
    out = []
    for i, r in enumerate(rows, 1):
        closes = [v for _, v in r.get('spark') or []]
        out.append({'rank': i, 'symbol': r['symbol'], 'name': r['name'], 'asset_class': 'etf',
                    'price': r['last'], 'change_1h_pct': None, 'change_24h_pct': r['chg_pct'],
                    'change_7d_pct': r.get('chg_7d_pct'), 'market_cap_usd': None, 'volume_24h_usd': None,
                    'spark_7d': closes[-8:], 'spark_interval': '1d', 'held': r['symbol'] in held, 'planned': False,
                    'ai': False, 'venues': ['alpaca'], 'chart_symbol': r['symbol'], 'z': r.get('z'),
                    'as_of': r['as_of']})
    return out


def board(universe: str = 'crypto', limit: int = 50) -> dict:
    """``GET /api/markets/board``: the crypto table (CoinGecko), the desk's ETF universe from its daily bars, or the
    holdings in either; ``kalshi`` is ``not_served`` here (the Kalshi list lives on its own endpoints)."""
    universe = universe if universe in UNIVERSES else 'crypto'
    limit = max(1, min(int(limit or 50), 100))
    held = frozenset(HELD['symbols']) | frozenset(base(s) for s in HELD['symbols'])
    if universe == 'kalshi':
        return {'universe': universe, 'status': 'not_served', 'rows': [], 'as_of': None, 'source': None,
                'note': 'Kalshi markets are served by /api/desk and /api/kalshi/candles; not on this board yet.'}
    kinds = {'crypto': ('crypto',), 'stocks': ('movers',), 'book': ('crypto', 'movers')}[universe]
    boards = {k: serve(k)['board'] for k in kinds}
    rows = (_crypto_rows(held) if 'crypto' in kinds else []) + (_stock_rows(held) if 'movers' in kinds else [])
    if universe == 'book':
        rows = [r for r in rows if r['held']]
    worst = [b['status'] for b in boards.values()]
    st = 'failed' if 'error' in worst else 'stale' if 'stale' in worst else 'pending' if 'pending' in worst else 'ok'
    stamps = [r['as_of'] for r in rows if r.get('as_of')]
    return {'universe': universe, 'as_of': max(stamps) if stamps else None, 'status': st,
            'source': {'crypto': 'CoinGecko /coins/markets (tier 2)',
                       'stocks': "Alpaca daily bars via lab.data (tier 1; daily, not intraday)",
                       'book': 'CoinGecko and Alpaca daily bars'}[universe],
            'source_url': 'https://www.coingecko.com/' if universe == 'crypto' else None,
            'rows': rows[:limit], 'boards': boards}
