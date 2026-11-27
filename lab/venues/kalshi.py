"""Kalshi as ``Venue``s: thin wrappers around ``lab.predmarkets.kalshi_account.Kalshi`` (event contracts) and
``lab.predmarkets.kalshi_perps.Perps`` (perpetual futures), both on the demo account.

Numbers follow the current code: equity is ``balance`` ``total_usd + portfolio_value_usd`` (what the
demo trader sizes on); perps equity is ``kalshi_perps.account_view`` ``equity``; fills carry the
exchange-reported ``fee_cost`` and read buy/sell from ``book_side`` like ``lab.accounting.ledger``. Orders go through
the wrapped clients unchanged, so the retry and lost-response recovery by client order id is theirs.

Event contracts are quoted on the YES leg: ``buy`` is a YES bid, ``sell`` a YES ask (buying NO).
``env='live'`` reads production with the market-data key; the client itself refuses to write there.
"""
from __future__ import annotations

from datetime import date

from lab.predmarkets import kalshi_account, kalshi_perps, paper_book
from lab.predmarkets.kalshi_account import Kalshi
from lab.venues import Bar, Book, FeeModel, Fill, FundingRate, Instrument, Order, OrderRequest, Position, Quote, Unsupported, check_params, make_client_id, refuse_live

# The days the fee models below were last read from Kalshi's published schedule. The readiness check
# (lab.marketdata.fills ``fees_known``) fails FEES_MAX_AGE_DAYS later; to refresh, re-read the page, update the rate
# where it changed, and move the date (tests.test_marketdata pins the warning lead).
# Event contracts, read 2026-11-13 (unchanged): https://kalshi.com/docs/kalshi-fee-schedule.pdf ("Last updated and
#   effective: July 7, 2026"): taker fees = round up(M x 0.07 x C x P x (1-P)) to a centicent, M the series multiplier
#   (default 1); maker fees use 0.0175 with M default 0, so only on the series the schedule lists.
FEES_AS_OF = date(2026, 11, 13)
# Perps (#2440): the demo account's own schedule, read 2026-11-22 from GET /margin/fee_tier_rates on the demo perps host
# (tests/fixtures/venues/kalshi_perps_fee_tier_rates.json): kalshi_prime tier 0 is 2 bp maker / 12 bp taker
# (maker_fee_rate 0.0002, taker_fee_rate 0.0012), the model's numbers, so only the date moves. The public PDF (5 bp
# maker) and the CFTC filing of 2026-10-19 (4/2 bp self-clearing) describe other schedules than the one this account pays.
PERPS_FEES_AS_OF = date(2026, 11, 22)
PERPS_FEES_SOURCE = 'Kalshi demo GET /margin/fee_tier_rates, kalshi_prime tier 0 (read 2026-11-22, #2440)'
TIF = {'gtc': 'good_till_canceled', 'ioc': 'immediate_or_cancel', 'fok': 'fill_or_kill'}
STATUS = {'resting': 'open', 'pending': 'open', 'executed': 'filled', 'filled': 'filled', 'canceled': 'canceled',
          'cancelled': 'canceled', 'expired': 'expired', 'rejected': 'rejected'}
MAX_PAGES = 5  # instruments(): at most 5,000 open markets per call (Kalshi lists tens of thousands)


def _f(v) -> float | None:
    return float(v) if v not in (None, '') else None


def _yes_side(o: dict, default: str | None = None) -> str | None:
    """buy/sell of the YES leg from an order or fill, whichever fields the endpoint returned."""
    book_side = o.get('book_side') or (o.get('side') if o.get('side') in ('bid', 'ask') else None)
    if book_side:
        return 'buy' if book_side == 'bid' else 'sell'
    side, action = o.get('outcome_side') or o.get('side'), o.get('action')
    if side in ('yes', 'no') and action in ('buy', 'sell'):
        return action if side == 'yes' else ('sell' if action == 'buy' else 'buy')
    return default


def _order(o: dict, symbol: str, side: str | None, qty: float | None = None, immediate: bool = False) -> Order:
    """``immediate``: an IOC/FOK order, whose unfilled rest is cancelled at once."""
    filled = float(o.get('fill_count_fp') or o.get('fill_count') or 0)
    qty = qty if qty is not None else _f(o.get('initial_count_fp') or o.get('count_fp') or o.get('count'))
    status = STATUS.get(o.get('status') or '')
    if status is None:
        status = 'filled' if qty and filled >= qty else 'canceled' if immediate else 'partially_filled' if filled else 'open'
    elif status == 'open' and filled and qty and filled < qty:
        status = 'partially_filled'
    price = _f(o.get('yes_price_dollars') or o.get('price'))
    return Order(id=o.get('order_id'), client_id=o.get('client_order_id'), symbol=o.get('ticker') or symbol,
                 side=_yes_side(o, side) or side or 'buy', status=status, qty=qty, filled_qty=filled, type='limit',
                 limit_price=price, ts=o.get('created_time'), recovered=bool(o.get('recovered')), raw=o)


class KalshiVenue:
    """Event contracts on the demo account (``KALSHI_DEMO_CREDENTIALS_JSON``)."""
    id = 'kalshi'

    def __init__(self, env: str = 'demo', client: Kalshi | None = None, public=None):
        if env not in ('demo', 'live'):
            raise ValueError("Kalshi has 'demo' (trading) and 'live' (read-only market data)")
        self.env = env
        kenv = 'demo' if env == 'demo' else 'prod'
        self.k = client or Kalshi(kenv)
        self._public = public or (lambda path: kalshi_account.public(path, env=kenv))

    @property
    def configured(self) -> bool:
        return self.k.configured

    def client_id(self, seed: str | None = None) -> str:
        return make_client_id(seed, max_len=64)

    def _market(self, ticker: str) -> dict:
        return self._public(f'/markets/{ticker}')['market']

    # -------------------------------------------------------------- account
    def equity(self) -> float:
        b = self.k.balance()
        return b['total_usd'] + b['portfolio_value_usd']  # what kalshi_trader.place sizes on

    def positions(self) -> list[Position]:
        out = []
        for p in self.k.positions():
            q = float(p.get('position_fp') or p.get('position') or 0)  # YES > 0, NO < 0
            cost = float(p.get('market_exposure_dollars') or 0)
            out.append(Position(symbol=p['ticker'], qty=q, kind='binary', avg_price=cost / abs(q) if q else None, raw=p))
        return out

    def fills(self, symbol: str | None = None, limit: int = 50) -> list[Fill]:
        out = []
        for f in self.k.fills(limit):
            if symbol and f.get('ticker') != symbol:
                continue
            out.append(Fill(id=f.get('fill_id') or f.get('trade_id'), order_id=f.get('order_id'), symbol=f['ticker'],
                            side=_yes_side(f) or '', qty=float(f.get('count_fp') or f.get('count') or 0),
                            price=float(f['yes_price_dollars']), fee=float(f.get('fee_cost') or 0), fee_currency='USD',
                            ts=f.get('created_time'), taker=f.get('is_taker'), client_id=f.get('client_order_id'), raw=f))
        return out

    # -------------------------------------------------------------- orders (demo only)
    def place(self, req: OrderRequest) -> Order:
        refuse_live(self.env, 'place')
        check_params(req.params)
        if req.type != 'limit' or req.qty is None:
            raise ValueError('Kalshi orders are limit orders with a contract count (qty) and a YES price')
        if req.tif not in TIF:
            raise ValueError(f'Kalshi time in force is one of {sorted(TIF)}')
        shard = req.params.get('exchange_index')
        if shard is None:
            shard = int(self._market(req.symbol).get('exchange_index') or 0)
        o = self.k.order(req.symbol, 'bid' if req.side == 'buy' else 'ask', req.limit_price or 0.0, int(req.qty), shard,
                         tif=TIF[req.tif], reduce_only=req.reduce_only, client_order_id=req.client_id)
        return _order({'client_order_id': req.client_id, **o}, req.symbol, req.side, req.qty, immediate=req.tif != 'gtc')

    def order_by_client_id(self, client_id: str, symbol: str | None = None) -> Order | None:
        if not symbol:
            raise ValueError('Kalshi looks orders up per market: pass the ticker')
        o = self.k.find_order(client_id, symbol)
        return _order(o, symbol, None) if o else None

    def cancel(self, order_id: str, symbol: str | None = None) -> None:
        refuse_live(self.env, 'cancel')
        if not symbol:
            raise ValueError('Kalshi cancels need the ticker (for its shard)')
        self.k.cancel(order_id, int(self._market(symbol).get('exchange_index') or 0), symbol)

    # -------------------------------------------------------------- market data (public)
    def quote(self, symbol: str) -> Quote:
        m = self._market(symbol)
        return Quote(symbol, bid=_f(m.get('yes_bid_dollars')) or None, ask=_f(m.get('yes_ask_dollars')) or None,
                     last=_f(m.get('last_price_dollars')), ts=m.get('updated_time'))

    def book(self, symbol: str, depth: int = 10) -> Book:
        b = self._public(f'/markets/{symbol}/orderbook').get('orderbook_fp') or {}
        return Book(symbol, tuple(paper_book.bids(b, 'yes')[:depth]), tuple(paper_book.asks(b, 'yes')[:depth]))

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        raise Unsupported('Kalshi candlesticks are not wired: the scanners work from live snapshots')

    def instruments(self, kind: str | None = None, series: str | None = None) -> list[Instrument]:
        if kind not in (None, 'binary'):
            return []
        out, cursor = [], ''
        for _ in range(MAX_PAGES):
            page = self._public('/markets?status=open&limit=1000' + (f'&series_ticker={series}' if series else '')
                                + (f'&cursor={cursor}' if cursor else ''))
            for m in page.get('markets', []):
                out.append(Instrument(self.id, m['ticker'], 'binary', quote='USD', active=m.get('status') in (None, 'active', 'open'),
                                      tick_size=float((m.get('price_ranges') or [{}])[0].get('step') or 0.01),
                                      lot_size=1.0, min_qty=1.0, expiry=m.get('close_time'),
                                      venue_symbol=m.get('event_ticker')))
            cursor = page.get('cursor')
            if not cursor or not page.get('markets'):
                break
        return out

    def fee_model(self, symbol: str | None = None) -> FeeModel:
        return FeeModel(self.id, FEES_AS_OF, kind='kalshi', rate=kalshi_account.TAKER_RATE, maker_rate=0.0,
                        source='Kalshi taker fee ceil(0.07*C*P*(1-P)) to $0.0001, times the series fee_multiplier '
                               '(MLB 0.5); maker fees only on some series, not modelled')

    def funding_history(self, symbol: str, since: int | None = None, limit: int = 100) -> list[FundingRate]:
        return []  # event contracts: no funding


class KalshiPerpsVenue:
    """Kalshi perpetual futures on the demo perps exchange (same credentials as the demo account)."""
    id = 'kalshi-perps'

    def __init__(self, env: str = 'demo', perps: kalshi_perps.Perps | None = None):
        if env != 'demo':
            raise ValueError('only the demo perps host is wired (kalshi_perps.DEMO_HOST)')
        self.env = env
        self.perps = perps or kalshi_perps.Perps()

    @property
    def configured(self) -> bool:
        return self.perps.configured

    def client_id(self, seed: str | None = None) -> str:
        return make_client_id(seed, max_len=64)

    def equity(self) -> float:
        return kalshi_perps.account_view(self.perps)['equity']

    def positions(self) -> list[Position]:
        return [Position(symbol=p['market_ticker'], qty=float(p['position']), kind='perp', avg_price=_f(p.get('entry_price')),
                         unrealized_pnl=_f(p.get('unrealized_pnl')), raw=p)
                for p in self.perps.raw_positions() if int(p.get('subaccount') or 0) == 0]

    def fills(self, symbol: str | None = None, limit: int = 50) -> list[Fill]:
        raise Unsupported('the perps fills endpoint is not verified yet')

    def place(self, req: OrderRequest) -> Order:
        refuse_live(self.env, 'place')
        check_params(req.params)
        if req.type != 'limit' or req.qty is None:
            raise ValueError('Kalshi perps orders are limit orders with a contract count')
        if not req.post_only and req.tif != 'ioc':
            raise ValueError('Kalshi perps: post_only (maker, good till cancelled) or tif=ioc (taker)')
        o = self.perps.order(req.symbol, 'bid' if req.side == 'buy' else 'ask', req.limit_price or 0.0, req.qty,
                             reduce_only=req.reduce_only, maker=req.post_only, client_order_id=req.client_id)
        return _order({'client_order_id': req.client_id, **o}, req.symbol, req.side, req.qty, immediate=not req.post_only)

    def order_by_client_id(self, client_id: str, symbol: str | None = None) -> Order | None:
        o = self.perps.find_order(client_id)  # resting orders only (what the perps client can look up)
        return _order(o, symbol or o.get('ticker', ''), None) if o else None

    def cancel(self, order_id: str, symbol: str | None = None) -> None:
        refuse_live(self.env, 'cancel')
        self.perps.cancel(order_id)

    def book(self, symbol: str, depth: int = 10) -> Book:
        b = self.perps.book(symbol)
        side = lambda rows, rev: tuple(sorted(((float(p), float(q)) for p, q in rows or []), key=lambda x: x[0], reverse=rev)[:depth])
        return Book(symbol, side(b.get('bids'), True), side(b.get('asks'), False))

    def quote(self, symbol: str) -> Quote:
        b = self.book(symbol, 1)
        return Quote(symbol, bid=b.bids[0][0] if b.bids else None, ask=b.asks[0][0] if b.asks else None)

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        raise Unsupported('Kalshi perps candles are not wired')

    def instruments(self, kind: str | None = None) -> list[Instrument]:
        if kind not in (None, 'perp'):
            return []
        tickers = sorted(set(kalshi_perps.PERP.values()) | set(kalshi_perps.MIRROR_TICKERS.values()))
        by_ticker = {t: p for p, t in {**kalshi_perps.MIRROR_TICKERS, **kalshi_perps.PERP}.items()}
        out = []
        for t in tickers:
            try:
                size = kalshi_perps.contract_size(self.perps, t)
            except Exception:
                continue  # not listed on this host
            if size:
                base, quote = by_ticker[t].split('-')
                out.append(Instrument(self.id, t, 'perp', base=base, quote=quote, contract_size=size, lot_size=1.0,
                                      min_qty=1.0, settle='USD'))
        return out

    def fee_model(self, symbol: str | None = None) -> FeeModel:
        return FeeModel(self.id, PERPS_FEES_AS_OF, 2.0, 12.0, source=PERPS_FEES_SOURCE)

    def funding_history(self, symbol: str, since: int | None = None, limit: int = 100) -> list[FundingRate]:
        rows = self.perps.k.get(f'/margin/funding_rates/historical?ticker={symbol}').get('funding_rates', [])
        return [FundingRate(symbol, float(r['funding_rate']), r.get('funding_time') or r.get('time') or r.get('ts'))
                for r in rows[:limit]]
