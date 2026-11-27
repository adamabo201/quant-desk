"""Alpaca and Kalshi market data through the existing clients (``lab.trading.live.Alpaca`` via the Alpaca venue adapter,
``lab.predmarkets.kalshi_account.public`` for Kalshi production). Both are read-only here.

Alpaca's crypto data (``/v1beta3/crypto/us``) answers without keys; its stock data needs the strategy account's
keys (``ALPACA_STRATEGY_KEY``/``SECRET``). Kalshi reads production with no key at all (public market data).
"""
from __future__ import annotations

from lab.marketdata import Bar, Book, Funding, FundingRate, Ticker, Unsupported, iso, now_ms, num, parse_ms


class AlpacaData:
    venue = 'alpaca'

    def __init__(self, api=None):
        from lab.venues.alpaca import AlpacaVenue
        self.v = AlpacaVenue(api=api)  # api=None: lab.trading.live.Alpaca() with the strategy account's keys

    @property
    def configured(self) -> bool:
        return self.v.configured

    def ticker(self, symbol: str) -> Ticker:
        s = self.v._snapshot(symbol)
        q, t = s.get('latestQuote') or {}, s.get('latestTrade') or {}
        return Ticker(self.venue, symbol, num(q.get('bp')) or None, num(q.get('ap')) or None, num(t.get('p')),
                      num(q.get('bs')), num(q.get('as')), parse_ms(q.get('t') or t.get('t')), now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        return self.v.book(symbol, depth)

    def funding(self, symbol: str) -> Funding:
        raise Unsupported('alpaca: spot only, no funding')

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        raise Unsupported('alpaca: spot only, no funding')

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        if timeframe == '4h':
            raise Unsupported('alpaca: no 4h bars wired (1m, 5m, 15m, 1h, 1d)')
        return self.v.bars(symbol, timeframe, limit)


class KalshiData:
    """Kalshi production (``api.elections.kalshi.com``), public endpoints only. Prices are YES dollars (0-1)."""
    venue = 'kalshi'
    PERIOD = {'1m': 1, '1h': 60, '1d': 1440}

    def __init__(self, public=None):
        from lab.venues.kalshi import KalshiVenue
        self.v = KalshiVenue(env='live', client=_NoClient(), public=public)
        self.public = self.v._public

    configured = True

    def ticker(self, symbol: str) -> Ticker:
        m = self.v._market(symbol)
        return Ticker(self.venue, symbol, num(m.get('yes_bid_dollars')) or None, num(m.get('yes_ask_dollars')) or None,
                      num(m.get('last_price_dollars')), num(m.get('yes_bid_size_fp')), num(m.get('yes_ask_size_fp')),
                      parse_ms(m.get('updated_time')), now_ms())

    def book(self, symbol: str, depth: int = 10) -> Book:
        b = self.v.book(symbol, depth)
        return Book(b.symbol, b.bids, b.asks, b.ts or iso(now_ms()))

    def funding(self, symbol: str) -> Funding:
        raise Unsupported('kalshi: event contracts have no funding')

    def funding_history(self, symbol: str, limit: int = 100, since: int | None = None) -> list[FundingRate]:
        raise Unsupported('kalshi: event contracts have no funding')

    def bars(self, symbol: str, timeframe: str = '1h', limit: int = 100) -> list[Bar]:
        """Candlesticks of the YES price: the traded close, or the quote midpoint in a period without a trade.
        ``Bar.ts`` is the period's start, as every other source (Kalshi stamps a candle with its end)."""
        if timeframe not in self.PERIOD:
            raise Unsupported(f'kalshi: candles are 1m, 1h or 1d, not {timeframe}')
        m = self.v._market(symbol)
        series = (m.get('event_ticker') or symbol).split('-')[0]
        step = self.PERIOD[timeframe]
        end = now_ms() // 1000
        start = end - (limit + 1) * step * 60
        body = self.public(f'/series/{series}/markets/{symbol}/candlesticks?start_ts={start}&end_ts={end}&period_interval={step}')
        out = []
        for c in body.get('candlesticks') or []:
            p, b, a = c.get('price') or {}, c.get('yes_bid') or {}, c.get('yes_ask') or {}
            bid, ask = num(b.get('close_dollars')), num(a.get('close_dollars'))
            mid = (bid + ask) / 2 if bid is not None and ask is not None and 0 < bid <= ask < 1 else None
            close = num(p.get('close_dollars'))
            c0 = close if close is not None else mid
            if c0 is None or not c.get('end_period_ts'):
                continue
            pick = lambda k: num(p.get(k)) if num(p.get(k)) is not None else c0
            out.append(Bar(iso((int(c['end_period_ts']) - step * 60) * 1000), pick('open_dollars'), pick('high_dollars'), pick('low_dollars'), c0,
                           num(c.get('volume_fp'))))
        return out[-limit:]


class _NoClient:
    """KalshiVenue wants a trading client; the data source never trades, so it gets one that has no keys."""
    configured = False
