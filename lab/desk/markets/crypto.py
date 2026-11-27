"""The crypto market table (``/api/markets/crypto``), CoinMarketCap-style: the top ``TOP`` coins by market cap with
rank, price, 1h/24h/7d change, market cap, 24h volume and a 7-day sparkline, the desk's holdings flagged (``held``).

Source: CoinGecko's free keyless ``/coins/markets`` and ``/global`` (tier 2: an established vendor's volume-weighted
price across exchanges; the venues' own books stay the price of record for orders). Free plan: about 5-15 calls a
minute and no key; the board makes two calls per build, one build every ``lab.desk.markets.TTL['crypto']`` (60 s, the board's cache
bound), so about 2,900 calls a day. A 429 or a timeout keeps the last good table (``board.status: stale``). Each row carries
CoinGecko's own ``last_updated``; the table's ``as_of`` is the newest of them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from lab.desk.markets import stats
from lab.desk.markets.drivers import CG_GLOBAL, _get_json, parse_cg_global

TOP = 100  # the board serves limit 50 or 100
SPARK_POINTS = 42  # the 168 hourly 7-day points thinned to every 4 hours
MARKETS = ('https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page={}&page=1'
           '&sparkline=true&price_change_percentage=1h,24h,7d')
SOURCE = {'key': 'coingecko', 'name': 'CoinGecko /coins/markets (free, keyless)', 'tier': 2,
          'url': 'https://www.coingecko.com/'}


def _f(x):
    try:
        return None if x is None else float(x)
    except (TypeError, ValueError):
        return None


def parse_markets(body: list, held: frozenset = frozenset()) -> list[dict]:
    if not isinstance(body, list) or not body:
        raise ValueError('CoinGecko markets: no rows')
    rows = []
    for c in body:
        sym = str(c.get('symbol') or '').upper()
        spark = ((c.get('sparkline_in_7d') or {}).get('price')) or []
        rows.append({'rank': c.get('market_cap_rank'), 'id': c.get('id'), 'symbol': sym, 'name': c.get('name'),
                     'price': _f(c.get('current_price')),
                     'chg_1h_pct': _f(c.get('price_change_percentage_1h_in_currency')),
                     'chg_24h_pct': _f(c.get('price_change_percentage_24h_in_currency',
                                             c.get('price_change_percentage_24h'))),
                     'chg_7d_pct': _f(c.get('price_change_percentage_7d_in_currency')),
                     'market_cap': _f(c.get('market_cap')), 'volume_24h': _f(c.get('total_volume')),
                     'spark_7d': [round(v, 8) for v in stats.thin([float(v) for v in spark if v is not None],
                                                                  SPARK_POINTS)],
                     'as_of': c.get('last_updated'), 'held': sym in held})
    rows.sort(key=lambda r: (r['rank'] is None, r['rank'] or 0))
    return rows


def compute(markets: list, glob: dict | None, held: frozenset = frozenset(), glob_error: str | None = None) -> dict:
    rows = parse_markets(markets, held)
    stamps = [r['as_of'] for r in rows if r['as_of']]
    return {'as_of': max(stamps) if stamps else None, 'rows': rows, 'held': [r['symbol'] for r in rows if r['held']],
            'global': glob, 'errors': {'global': glob_error} if glob_error else {}, 'source': SOURCE,
            'fetched_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'units': {'price': 'USD', 'change': '%', 'market_cap': 'USD', 'volume_24h': 'USD'}}


def build(held: frozenset = frozenset(), get=_get_json) -> dict:
    markets = get(MARKETS.format(TOP))
    glob, err = None, None
    try:
        glob = parse_cg_global(get(CG_GLOBAL))
    except Exception as e:  # noqa: BLE001
        err = f'{type(e).__name__}: {str(e)[:120]}'
    return compute(markets, glob, held, err)
