"""The REST transport: each venue's public MAINNET endpoints over plain HTTP (stdlib only, no keys).

| venue | spot | perps | funding (interval) | depth note |
|---|---|---|---|---|
| okx | /api/v5/market/ticker | same, ``-SWAP`` | /public/funding-rate (from fundingTime→nextFundingTime, 8 h for BTC) | swap sizes are contracts × ``ctVal`` (on disk) |
| binance | api.binance.com | fapi.binance.com | /fapi/v1/premiumIndex (8 h unless /fundingInfo says otherwise) | |
| bybit | /v5/market/tickers spot | linear (USDT) | in the linear ticker (``fundingIntervalHour``) | |
| coinbase | /products/{p}/book?level=1 | none (Coinbase International) | none | top of book only: level 2 is the whole book (~1 MB) |
| kraken | /0/public/Depth | futures.kraken.com ``PF_`` | ticker ``fundingRate`` / ``markPrice``, hourly | |
| hyperliquid | none | POST /info l2Book | metaAndAssetCtxs ``funding``, hourly | |

Sizes are in base units (coins). The last bar of ``bars`` may still be in progress. Each source takes a
``fetch(url, body=None)`` (tests pass recorded responses); by default it is ``http_json``.
"""
from __future__ import annotations

import time

from lab.marketdata import TF_SECONDS, Bar, Book, Funding, FundingRate, SourceError, Ticker, Unsupported, cached, http_json, iso, meta, now_ms, num, parse_ms, split_symbol

TICKER_TTL = 2      # seconds: a quote and a funding read of one cross-venue row share one ticker call
FUNDING_TTL = 30
HISTORY_TTL = 900
META_MEMORY = 3600  # seconds disk metadata is also held in memory (no file read per quote)


def _next_hour(ms: int) -> int:
    return (ms // 3_600_000 + 1) * 3_600_000


def _levels(rows, depth: int, factor: float = 1.0, reverse: bool | None = None) -> tuple:
    out = [(float(r[0]), float(r[1]) * factor) for r in rows or []]
    if reverse is not None:
        out.sort(key=lambda x: x[0], reverse=reverse)
    return tuple(out[:depth])


class RestSource:
    venue = ''

    def __init__(self, fetch=None):
        self._fetch = fetch

    def get(self, url: str, body: dict | None = None):
        return (self._fetch or http_json)(url, body)

    def _cached(self, what: str, key, ttl: float, fn):
        return cached((self.venue, what, key, id(self._fetch)), ttl, fn)

    def funding(self, symbol: str) -> Funding:
        raise Unsupported(f'{self.venue}: no perps on this source')

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        raise Unsupported(f'{self.venue}: no perps on this source')


# ------------------------------------------------------------------ OKX

class Okx(RestSource):
    venue = 'okx'
    BASE = 'https://www.okx.com'
    BAR = {'1m': '1m', '5m': '5m', '15m': '15m', '1h': '1H', '4h': '4H', '1d': '1Dutc'}

    @staticmethod
    def inst(symbol: str) -> str:
        base, quote, settle = split_symbol(symbol)
        return f'{base}-{quote}-SWAP' if settle else f'{base}-{quote}'

    def _data(self, path: str) -> list:
        r = self.get(self.BASE + path)
        if str(r.get('code', '0')) != '0':
            raise SourceError(f"okx {r.get('code')}: {r.get('msg')}")
        return r.get('data') or []

    def contract(self, symbol: str) -> float:
        """Base units per contract of a swap (``ctVal`` when it is quoted in the base coin), cached on disk."""
        inst = self.inst(symbol)
        if not inst.endswith('-SWAP'):
            return 1.0
        m = self._cached('contract', inst, META_MEMORY, lambda: meta(f'okx-{inst}', lambda: {k: v for k, v in self._data(
            f'/api/v5/public/instruments?instType=SWAP&instId={inst}')[0].items() if k in ('ctVal', 'ctValCcy', 'ctType', 'instId')}))
        if m.get('ctValCcy') != split_symbol(symbol)[0]:
            raise Unsupported(f'okx {inst}: contracts are not quoted in the base coin')
        return float(m['ctVal'])

    def ticker(self, symbol: str) -> Ticker:
        inst = self.inst(symbol)
        d = self._data(f'/api/v5/market/ticker?instId={inst}')[0]
        f = self.contract(symbol)
        size = lambda k: num(d.get(k)) * f if num(d.get(k)) is not None else None
        return Ticker(self.venue, symbol, num(d.get('bidPx')), num(d.get('askPx')), num(d.get('last')), size('bidSz'), size('askSz'),
                      parse_ms(d.get('ts')), now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        d = self._data(f'/api/v5/market/books?instId={self.inst(symbol)}&sz={min(max(depth, 1), 400)}')[0]
        f = self.contract(symbol)
        return Book(symbol, _levels(d.get('bids'), depth, f), _levels(d.get('asks'), depth, f), iso(parse_ms(d.get('ts'))))

    def funding(self, symbol: str) -> Funding:
        inst = self.inst(symbol)

        def load():
            d = self._data(f'/api/v5/public/funding-rate?instId={inst}')[0]
            nxt, after = parse_ms(d.get('fundingTime')), parse_ms(d.get('nextFundingTime'))
            interval = (after - nxt) / 3_600_000 if nxt and after and after > nxt else 8.0
            return Funding(self.venue, symbol, float(d['fundingRate']), interval, nxt, parse_ms(d.get('ts')))
        return self._cached('funding', symbol, FUNDING_TTL, load)

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        rows = self._data(f'/api/v5/public/funding-rate-history?instId={self.inst(symbol)}&limit={min(max(limit, 1), 100)}')
        out = [FundingRate(symbol, float(r.get('realizedRate') or r['fundingRate']), iso(parse_ms(r.get('fundingTime'))))
               for r in reversed(rows)]
        return [r for r in out if since is None or parse_ms(r.ts) >= since][-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        perp = symbol.count(':') > 0
        rows = self._data(f'/api/v5/market/candles?instId={self.inst(symbol)}&bar={self.BAR[timeframe]}&limit={min(max(limit, 1), 300)}')
        # volume: spot row[5] is base; a swap's row[5] is contracts and row[6] is base
        return [Bar(iso(int(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4]), num(r[6] if perp else r[5]))
                for r in reversed(rows)]


# ------------------------------------------------------------------ Binance

class Binance(RestSource):
    venue = 'binance'
    SPOT = 'https://api.binance.com'
    FUT = 'https://fapi.binance.com'
    SPOT_DEPTHS = (5, 10, 20, 50, 100, 500, 1000)
    FUT_DEPTHS = (5, 10, 20, 50, 100, 500, 1000)

    @staticmethod
    def sym(symbol: str) -> tuple[str, bool]:
        base, quote, settle = split_symbol(symbol)
        if settle and settle != quote:
            raise Unsupported(f'binance {symbol}: only USDⓈ-M (linear) perps are wired')
        return base + quote, bool(settle)

    def ticker(self, symbol: str) -> Ticker:
        s, perp = self.sym(symbol)
        d = self.get(f"{self.FUT}/fapi/v1/ticker/bookTicker?symbol={s}" if perp else f"{self.SPOT}/api/v3/ticker/bookTicker?symbol={s}")
        return Ticker(self.venue, symbol, num(d.get('bidPrice')), num(d.get('askPrice')), None, num(d.get('bidQty')), num(d.get('askQty')),
                      parse_ms(d.get('time')), now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        s, perp = self.sym(symbol)
        limit = next((n for n in (self.FUT_DEPTHS if perp else self.SPOT_DEPTHS) if n >= depth), 1000)
        d = self.get(f"{self.FUT}/fapi/v1/depth?symbol={s}&limit={limit}" if perp else f"{self.SPOT}/api/v3/depth?symbol={s}&limit={limit}")
        return Book(symbol, _levels(d.get('bids'), depth), _levels(d.get('asks'), depth), iso(parse_ms(d.get('E')) or now_ms()))

    def intervals(self) -> dict:
        """symbol -> funding interval hours for the perps Binance lists in /fundingInfo (the rest settle every 8 h)."""
        return self._cached('intervals', None, META_MEMORY, lambda: meta(
            'binance-funding-intervals',
            lambda: {r['symbol']: r.get('fundingIntervalHours') for r in self.get(f'{self.FUT}/fapi/v1/fundingInfo') or []}))

    def funding(self, symbol: str) -> Funding:
        s, perp = self.sym(symbol)
        if not perp:
            raise Unsupported(f'binance {symbol}: spot has no funding')

        def load():
            d = self.get(f'{self.FUT}/fapi/v1/premiumIndex?symbol={s}')
            try:
                interval = float(self.intervals().get(s) or 8)
            except Exception:
                interval = 8.0
            return Funding(self.venue, symbol, float(d['lastFundingRate']), interval, parse_ms(d.get('nextFundingTime')),
                           parse_ms(d.get('time')), num(d.get('markPrice')), num(d.get('indexPrice')))
        return self._cached('funding', symbol, FUNDING_TTL, load)

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        s, _ = self.sym(symbol)
        q = f'symbol={s}&limit={min(max(limit, 1), 1000)}' + (f'&startTime={int(since)}' if since else '')
        rows = self.get(f'{self.FUT}/fapi/v1/fundingRate?{q}') or []
        return [FundingRate(symbol, float(r['fundingRate']), iso(parse_ms(r.get('fundingTime')))) for r in rows][-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        s, perp = self.sym(symbol)
        q = f'symbol={s}&interval={timeframe}&limit={min(max(limit, 1), 1000)}'
        rows = self.get(f'{self.FUT}/fapi/v1/klines?{q}' if perp else f'{self.SPOT}/api/v3/klines?{q}') or []
        return [Bar(iso(int(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4]), num(r[5])) for r in rows]


# ------------------------------------------------------------------ Bybit

class Bybit(RestSource):
    venue = 'bybit'
    BASE = 'https://api.bybit.com'
    INTERVAL = {'1m': '1', '5m': '5', '15m': '15', '1h': '60', '4h': '240', '1d': 'D'}

    @staticmethod
    def sym(symbol: str) -> tuple[str, str]:
        base, quote, settle = split_symbol(symbol)
        if not settle:
            return 'spot', base + quote
        if settle == quote == 'USDT':
            return 'linear', base + quote
        if settle == base:
            return 'inverse', base + quote
        raise Unsupported(f'bybit {symbol}: USDT linear and inverse perps are wired')

    def _result(self, path: str) -> tuple[dict, int | None]:
        r = self.get(self.BASE + path)
        if r.get('retCode') not in (0, '0'):
            raise SourceError(f"bybit {r.get('retCode')}: {r.get('retMsg')}")
        return r.get('result') or {}, parse_ms(r.get('time'))

    def _ticker_row(self, symbol: str) -> tuple[dict, int | None]:
        cat, s = self.sym(symbol)

        def load():
            res, t = self._result(f'/v5/market/tickers?category={cat}&symbol={s}')
            rows = res.get('list') or []
            if not rows:
                raise SourceError(f'bybit {symbol}: not listed')
            return rows[0], t
        return self._cached('ticker', symbol, TICKER_TTL, load)

    def ticker(self, symbol: str) -> Ticker:
        d, t = self._ticker_row(symbol)
        return Ticker(self.venue, symbol, num(d.get('bid1Price')), num(d.get('ask1Price')), num(d.get('lastPrice')),
                      num(d.get('bid1Size')), num(d.get('ask1Size')), t, now_ms(), num(d.get('markPrice')), num(d.get('indexPrice')))

    def book(self, symbol: str, depth: int = 10) -> Book:
        cat, s = self.sym(symbol)
        res, t = self._result(f'/v5/market/orderbook?category={cat}&symbol={s}&limit={min(max(depth, 1), 200)}')
        return Book(symbol, _levels(res.get('b'), depth), _levels(res.get('a'), depth), iso(parse_ms(res.get('ts')) or t))

    def funding(self, symbol: str) -> Funding:
        if self.sym(symbol)[0] == 'spot':
            raise Unsupported(f'bybit {symbol}: spot has no funding')
        d, t = self._ticker_row(symbol)
        return Funding(self.venue, symbol, float(d['fundingRate']), float(d.get('fundingIntervalHour') or 8),
                       parse_ms(d.get('nextFundingTime')), t, num(d.get('markPrice')), num(d.get('indexPrice')))

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        cat, s = self.sym(symbol)
        q = f'category={cat}&symbol={s}&limit={min(max(limit, 1), 200)}'
        if since:
            q += f'&startTime={int(since)}&endTime={now_ms()}'
        res, _ = self._result(f'/v5/market/funding/history?{q}')
        rows = [FundingRate(symbol, float(r['fundingRate']), iso(parse_ms(r.get('fundingRateTimestamp')))) for r in res.get('list') or []]
        return list(reversed(rows))[-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        cat, s = self.sym(symbol)
        res, _ = self._result(f'/v5/market/kline?category={cat}&symbol={s}&interval={self.INTERVAL[timeframe]}&limit={min(max(limit, 1), 1000)}')
        return [Bar(iso(int(r[0])), float(r[1]), float(r[2]), float(r[3]), float(r[4]), num(r[5])) for r in reversed(res.get('list') or [])]


# ------------------------------------------------------------------ Coinbase (Exchange public API, spot)

class Coinbase(RestSource):
    venue = 'coinbase'
    BASE = 'https://api.exchange.coinbase.com'
    GRANULARITY = {'1m': 60, '5m': 300, '15m': 900, '1h': 3600, '1d': 86400}

    @staticmethod
    def product(symbol: str) -> str:
        base, quote, settle = split_symbol(symbol)
        if settle:
            raise Unsupported('coinbase: the Exchange public API is spot only (perps are on Coinbase International)')
        return f'{base}-{quote}'

    def ticker(self, symbol: str) -> Ticker:
        d = self.get(f'{self.BASE}/products/{self.product(symbol)}/book?level=1')
        bid, ask = (d.get('bids') or [[None, None]])[0], (d.get('asks') or [[None, None]])[0]
        return Ticker(self.venue, symbol, num(bid[0]), num(ask[0]), None, num(bid[1]), num(ask[1]), parse_ms(d.get('time')), now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        """The top of the book only: level 2 returns the whole aggregated book (about 1 MB for BTC-USD)."""
        t = self.ticker(symbol)
        return Book(symbol, ((t.bid, t.bid_size),) if t.bid else (), ((t.ask, t.ask_size),) if t.ask else (), iso(t.time))

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        if timeframe not in self.GRANULARITY:
            raise Unsupported(f'coinbase: no {timeframe} candles (granularities: {", ".join(self.GRANULARITY)})')
        rows = self.get(f'{self.BASE}/products/{self.product(symbol)}/candles?granularity={self.GRANULARITY[timeframe]}') or []
        # [time, low, high, open, close, volume], newest first, at most 300
        return [Bar(iso(int(r[0]) * 1000), float(r[3]), float(r[2]), float(r[1]), float(r[4]), num(r[5])) for r in reversed(rows)][-limit:]


# ------------------------------------------------------------------ Kraken (spot) and Kraken Futures (perps)

class Kraken(RestSource):
    venue = 'kraken'
    SPOT = 'https://api.kraken.com'
    FUT = 'https://futures.kraken.com'
    OHLC = {'1m': 1, '5m': 5, '15m': 15, '1h': 60, '4h': 240, '1d': 1440}
    HISTORY_KEEP = 2000  # hourly funding rows kept from the full history the endpoint returns (~1 MB)

    @staticmethod
    def pair(symbol: str) -> tuple[str, bool]:
        base, quote, settle = split_symbol(symbol)
        k = 'XBT' if base == 'BTC' else base
        if settle:
            if settle != 'USD' or quote != 'USD':
                raise Unsupported(f'kraken {symbol}: Kraken Futures multi-collateral perps are BASE/USD:USD')
            return f'PF_{k}USD', True
        return f'{k}{quote}', False

    def _spot(self, path: str) -> dict:
        r = self.get(self.SPOT + path)
        if r.get('error'):
            raise SourceError('kraken: ' + '; '.join(map(str, r['error']))[:200])
        res = r.get('result') or {}
        pairs = [v for k, v in res.items() if k != 'last']
        if not pairs:
            raise SourceError('kraken: empty result')
        return pairs[0]

    def _fut_ticker(self, symbol: str) -> tuple[dict, int | None]:
        p, _ = self.pair(symbol)

        def load():
            r = self.get(f'{self.FUT}/derivatives/api/v3/tickers/{p}')
            if r.get('result') != 'success' or not r.get('ticker'):
                raise SourceError(f"kraken futures {p}: {r.get('error') or r.get('result')}")
            return r['ticker'], parse_ms(r.get('serverTime'))
        return self._cached('fut-ticker', symbol, TICKER_TTL, load)

    def ticker(self, symbol: str) -> Ticker:
        p, perp = self.pair(symbol)
        if perp:
            d, t = self._fut_ticker(symbol)
            return Ticker(self.venue, symbol, num(d.get('bid')), num(d.get('ask')), num(d.get('last')), num(d.get('bidSize')),
                          num(d.get('askSize')), t, now_ms(), num(d.get('markPrice')), num(d.get('indexPrice')))
        # Depth, not Ticker: the ticker rounds the touch size to whole lots, the book gives it exactly (and a time)
        b = self.book(symbol, 1)
        bid, ask = (b.bids[0] if b.bids else (None, None)), (b.asks[0] if b.asks else (None, None))
        return Ticker(self.venue, symbol, bid[0], ask[0], None, bid[1], ask[1], None, now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        p, perp = self.pair(symbol)
        if perp:
            r = self.get(f'{self.FUT}/derivatives/api/v3/orderbook?symbol={p}')
            b = r.get('orderBook') or {}
            return Book(symbol, _levels(b.get('bids'), depth, reverse=True), _levels(b.get('asks'), depth, reverse=False),
                        iso(parse_ms(r.get('serverTime'))))
        d = self._spot(f'/0/public/Depth?pair={p}&count={min(max(depth, 1), 500)}')
        # a live snapshot: its levels' own times are when each last changed, which says nothing about staleness
        return Book(symbol, _levels(d.get('bids'), depth), _levels(d.get('asks'), depth), iso(now_ms()))

    def funding(self, symbol: str) -> Funding:
        """Kraken's ticker ``fundingRate`` is absolute (USD per contract per hour); the relative rate is it over the mark
        price (as its own history's ``relativeFundingRate``, and as ccxt computes it)."""
        _, perp = self.pair(symbol)
        if not perp:
            raise Unsupported(f'kraken {symbol}: spot has no funding')
        d, t = self._fut_ticker(symbol)
        mark = num(d.get('markPrice'))
        if not mark:
            raise SourceError(f'kraken {symbol}: no mark price')
        return Funding(self.venue, symbol, float(d['fundingRate']) / mark, 1.0, _next_hour(t or now_ms()), t, mark, num(d.get('indexPrice')))

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        p, perp = self.pair(symbol)
        if not perp:
            raise Unsupported(f'kraken {symbol}: spot has no funding')

        def load():
            rates = (self.get(f'{self.FUT}/derivatives/api/v4/historicalfundingrates?symbol={p}') or {}).get('rates') or []
            return [(parse_ms(r['timestamp']), float(r['relativeFundingRate'])) for r in rates[-self.HISTORY_KEEP:]]
        rows = self._cached('history', symbol, HISTORY_TTL, load)
        return [FundingRate(symbol, rate, iso(ts)) for ts, rate in rows if since is None or ts >= since][-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        p, perp = self.pair(symbol)
        if perp:
            start = int(time.time()) - (limit + 1) * TF_SECONDS[timeframe]
            rows = (self.get(f'{self.FUT}/api/charts/v1/trade/{p}/{timeframe}?from={start}') or {}).get('candles') or []
            return [Bar(iso(int(r['time'])), float(r['open']), float(r['high']), float(r['low']), float(r['close']), num(r.get('volume')))
                    for r in rows][-limit:]
        d = self._spot(f'/0/public/OHLC?pair={p}&interval={self.OHLC[timeframe]}')
        return [Bar(iso(int(r[0]) * 1000), float(r[1]), float(r[2]), float(r[3]), float(r[4]), num(r[6])) for r in d][-limit:]


# ------------------------------------------------------------------ Hyperliquid (perps)

class Hyperliquid(RestSource):
    venue = 'hyperliquid'
    INFO = 'https://api.hyperliquid.xyz/info'
    CTX_TTL = 15  # one metaAndAssetCtxs call (~70 kB) serves funding, mark and oracle for every coin

    @staticmethod
    def coin(symbol: str) -> str:
        base, quote, settle = split_symbol(symbol)
        if settle != 'USDC' or quote != 'USDC':
            raise Unsupported(f'hyperliquid {symbol}: perps are BASE/USDC:USDC (spot is not wired)')
        return base

    def _post(self, body: dict):
        return self.get(self.INFO, body)

    def contexts(self) -> dict:
        """coin -> asset context (funding, markPx, oraclePx, midPx, ...), for every listed perp."""
        def load():
            universe, ctxs = self._post({'type': 'metaAndAssetCtxs'})
            return {u['name']: c for u, c in zip(universe.get('universe') or [], ctxs)}
        return cached(('hyperliquid', 'ctx', id(self._fetch)), self.CTX_TTL, load)

    def ticker(self, symbol: str) -> Ticker:
        b = self.book(symbol, 1)
        ctx = {}
        try:
            ctx = self.contexts().get(self.coin(symbol)) or {}
        except Exception:
            pass  # the book alone gives the quote
        bid, ask = (b.bids[0] if b.bids else (None, None)), (b.asks[0] if b.asks else (None, None))
        return Ticker(self.venue, symbol, bid[0], ask[0], None, bid[1], ask[1], parse_ms(b.ts), now_ms(),
                      num(ctx.get('markPx')), num(ctx.get('oraclePx')))

    def book(self, symbol: str, depth: int = 10) -> Book:
        d = self._post({'type': 'l2Book', 'coin': self.coin(symbol)})
        levels = d.get('levels') or [[], []]
        side = lambda rows: tuple((float(r['px']), float(r['sz'])) for r in rows[:depth])
        return Book(symbol, side(levels[0]), side(levels[1]), iso(d.get('time')))

    def funding(self, symbol: str) -> Funding:
        coin = self.coin(symbol)
        ctx = self.contexts().get(coin)
        if not ctx:
            raise SourceError(f'hyperliquid {coin}: not listed')
        now = now_ms()
        return Funding(self.venue, symbol, float(ctx['funding']), 1.0, _next_hour(now), now, num(ctx.get('markPx')), num(ctx.get('oraclePx')))

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        start = int(since) if since else now_ms() - (limit + 1) * 3_600_000
        rows = self._post({'type': 'fundingHistory', 'coin': self.coin(symbol), 'startTime': start}) or []
        return [FundingRate(symbol, float(r['fundingRate']), iso(r.get('time'))) for r in rows][-limit:]

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        end = now_ms()
        start = end - (limit + 1) * TF_SECONDS[timeframe] * 1000
        rows = self._post({'type': 'candleSnapshot', 'req': {'coin': self.coin(symbol), 'interval': timeframe,
                                                             'startTime': start, 'endTime': end}}) or []
        return [Bar(iso(int(r['t'])), float(r['o']), float(r['h']), float(r['l']), float(r['c']), num(r.get('v'))) for r in rows][-limit:]


REST = {'okx': Okx, 'binance': Binance, 'bybit': Bybit, 'coinbase': Coinbase, 'kraken': Kraken, 'hyperliquid': Hyperliquid}

