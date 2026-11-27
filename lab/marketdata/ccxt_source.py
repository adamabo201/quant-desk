"""The ccxt transport: keyless MAINNET ccxt clients, for research breadth (any symbol ccxt normalises).

Opt-in (``LAB_MARKETDATA_TRANSPORT=ccxt`` or ``transport='ccxt'``): ccxt is pinned in requirements.txt for the OKX
perps job, but the market-data plane uses it only here, because importing
it costs about 68 MB of RSS (measured 2026-09-25, ccxt 4.5.84). To keep memory down:
* ccxt is imported on the first call, not when this module loads;
* one client per (exchange, kind): Binance and Kraken perps are separate ccxt exchanges (``binanceusdm``,
  ``krakenfutures``), and each client loads only the market type it needs (``fetchMarkets.types``);
* the loaded markets are cached on disk (``data/cache/marketdata/ccxt-<exchange>-<kind>.json``, 24 h) and later
  processes call ``set_markets`` on the file instead of downloading them again.
Clients never get keys, and this module never calls a private or order method.
"""
from __future__ import annotations

import threading

from lab.marketdata import CACHE_DIR, META_TTL, Bar, Book, Funding, FundingRate, Ticker, Unsupported, iso, kind_of, meta, now_ms, num, parse_ms

CCXT_VERSION = '4.5.91'
TIMEOUT_MS = 4000
# venue -> kind -> (ccxt exchange id, fetchMarkets types or None when the exchange takes no such option)
EXCHANGES = {
    'okx': {'spot': ('okx', ['spot']), 'perp': ('okx', ['swap'])},
    'binance': {'spot': ('binance', ['spot']), 'perp': ('binanceusdm', ['linear'])},
    'bybit': {'spot': ('bybit', ['spot']), 'perp': ('bybit', ['linear'])},
    'coinbase': {'spot': ('coinbaseexchange', None)},
    'kraken': {'spot': ('kraken', None), 'perp': ('krakenfutures', None)},
    'hyperliquid': {'perp': ('hyperliquid', ['swap'])},
}


def build(exchange_id: str, types: list | None, kind: str):
    """A keyless ccxt client restricted to ``types`` markets."""
    try:
        import ccxt
    except ImportError as e:
        raise ImportError(f'ccxt is not installed here: pip install -r requirements.txt (ccxt=={CCXT_VERSION})') from e
    ex = getattr(ccxt, exchange_id)({'enableRateLimit': True, 'timeout': TIMEOUT_MS,
                                     'options': {'defaultType': 'swap' if kind == 'perp' else 'spot'}})
    if types:
        fm = ex.options.get('fetchMarkets')
        ex.options['fetchMarkets'] = {**(fm if isinstance(fm, dict) else {}), 'types': types}
    return ex


class CcxtData:
    def __init__(self, venue: str, factory=build, cache_dir=None):
        if venue not in EXCHANGES:
            raise Unsupported(f'ccxt transport: {venue} is not mapped (known: {", ".join(EXCHANGES)})')
        self.venue = venue
        self._factory = factory
        self._cache_dir = cache_dir or CACHE_DIR
        self._clients: dict = {}
        self._lock = threading.Lock()

    def client(self, symbol: str):
        kind = kind_of(symbol)
        spec = EXCHANGES[self.venue].get(kind)
        if not spec:
            raise Unsupported(f'{self.venue}: no {kind} markets on the ccxt transport')
        with self._lock:
            if kind not in self._clients:
                ex = self._factory(spec[0], spec[1], kind)
                markets = meta(f'ccxt-{spec[0]}-{kind}', ex.load_markets, META_TTL, self._cache_dir)
                if not getattr(ex, 'markets', None):
                    ex.set_markets(list(markets.values()))
                self._clients[kind] = ex
            return self._clients[kind]

    def _size(self, ex, symbol: str) -> float:
        """Base units per unit of ccxt's order-book size: ccxt counts contracts on contract markets (OKX swaps:
        0.01 BTC each); inverse contracts are quoted in USD and are not converted."""
        m = (getattr(ex, 'markets', None) or {}).get(symbol) or {}
        return float(m.get('contractSize') or 1.0) if m.get('contract') and m.get('linear') else 1.0

    def ticker(self, symbol: str) -> Ticker:
        ex = self.client(symbol)
        t = ex.fetch_ticker(symbol)
        f = self._size(ex, symbol)
        size = lambda k: num(t.get(k)) * f if num(t.get(k)) is not None else None
        return Ticker(self.venue, symbol, num(t.get('bid')), num(t.get('ask')), num(t.get('last')), size('bidVolume'),
                      size('askVolume'), t.get('timestamp'), now_ms(), num(t.get('markPrice')), num(t.get('indexPrice')))

    def book(self, symbol: str, depth: int = 10) -> Book:
        ex = self.client(symbol)
        b = ex.fetch_order_book(symbol, depth)
        f = self._size(ex, symbol)
        side = lambda rows: tuple((float(r[0]), float(r[1]) * f) for r in (rows or [])[:depth])
        return Book(symbol, side(b.get('bids')), side(b.get('asks')), b.get('datetime') or iso(b.get('timestamp')))

    def funding(self, symbol: str) -> Funding:
        f = self.client(symbol).fetch_funding_rate(symbol)
        interval = f.get('interval') or '8h'
        hours = float(interval[:-1]) if interval.endswith('h') else 8.0
        return Funding(self.venue, symbol, float(f['fundingRate']), hours, f.get('fundingTimestamp') or parse_ms(f.get('fundingDatetime')),
                       f.get('timestamp'), num(f.get('markPrice')), num(f.get('indexPrice')))

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        rows = self.client(symbol).fetch_funding_rate_history(symbol, since, limit)
        return [FundingRate(symbol, float(r['fundingRate']), r.get('datetime') or iso(r.get('timestamp'))) for r in rows][-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        rows = self.client(symbol).fetch_ohlcv(symbol, timeframe, None, limit)
        return [Bar(iso(r[0]), r[1], r[2], r[3], r[4], r[5] if len(r) > 5 else None) for r in rows]

