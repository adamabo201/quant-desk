"""Alpaca paper as a ``Venue``: a thin wrapper around ``lab.trading.live.Alpaca`` (same client, same endpoints).

Numbers follow what ``lab.trading.live`` uses: equity is ``/v2/account`` ``equity``; positions are signed with
``live._signed_qty`` and crypto symbols read ``BTC/USD`` (``live._crypto_symbol``). Only the paper
endpoint exists in ``lab.trading.live``, so this adapter has no live environment at all.

Re-sending after a timeout is allowed here (``place_idempotent(resend=True)``) because Alpaca rejects a
reused ``client_order_id`` with 422 whatever the first order's state, which ``lab.trading.live`` already relies on for
its once-per-session deterministic ids; the re-send then fails as a duplicate and the order is adopted.
"""
from __future__ import annotations

import os
import urllib.error
import urllib.parse
import time
from datetime import date, datetime, timezone

from lab.trading import options_fence
from lab.venues import Bar, Book, FeeModel, Fill, FundingRate, Instrument, Order, OrderRequest, Position, Quote, check_params, make_client_id, place_idempotent, refuse_live

# The day the fees below were last read from Alpaca's published schedules. The readiness check (lab.marketdata.fills
# ``fees_known``) fails FEES_MAX_AGE_DAYS later; to refresh, re-read both pages, update CRYPTO_FEES where a rate
# changed, and move this date (tests.test_marketdata pins the warning lead). Read 2026-11-13 (unchanged since 2026-09-25):
#   crypto  https://docs.alpaca.markets/docs/crypto-fees (page updated 2025-09-24): tier 1, 30-day volume $0-100,000,
#           0.15% maker / 0.25% taker.
#   stocks  https://files.alpaca.markets/disclosures/library/BrokFeeSched.pdf (revised 2026-10-12): no commissions except
#           index options, the Elite Smart Router and non-retail flow; pass-through SEC fee $0.0000206 x trade value on
#           sells (0.2 bp), FINRA TAF $0, CAT $0.000003 per share: not modelled here.
FEES_AS_OF = date(2026, 11, 13)
CRYPTO_FEES = (15.0, 25.0)
STATUS = {'new': 'open', 'accepted': 'open', 'pending_new': 'open', 'accepted_for_bidding': 'open', 'held': 'open',
          'pending_cancel': 'open', 'pending_replace': 'open', 'calculated': 'open', 'stopped': 'open',
          'partially_filled': 'partially_filled', 'filled': 'filled', 'canceled': 'canceled', 'replaced': 'canceled',
          'expired': 'expired', 'done_for_day': 'expired', 'rejected': 'rejected', 'suspended': 'rejected'}
TIMEFRAMES = {'1m': '1Min', '5m': '5Min', '15m': '15Min', '1h': '1Hour', '1d': '1Day'}


def _num(d: dict, k: str) -> float | None:
    return float(d[k]) if d.get(k) not in (None, '') else None


def _crypto(symbol: str) -> bool:
    return '/' in symbol


def _order(o: dict, recovered: bool = False) -> Order:
    return Order(id=o.get('id'), client_id=o.get('client_order_id'), symbol=o['symbol'], side=o['side'],
                 status=STATUS.get(str(o.get('status')), 'open'), qty=_num(o, 'qty'), filled_qty=_num(o, 'filled_qty') or 0.0,
                 avg_price=_num(o, 'filled_avg_price'), type=o.get('type'), limit_price=_num(o, 'limit_price'),
                 ts=o.get('submitted_at') or o.get('created_at'), recovered=recovered, raw=o)


def _transient(e: Exception) -> bool:
    if isinstance(e, urllib.error.HTTPError):
        return e.code >= 500
    return isinstance(e, OSError)  # timeout, reset, DNS: the order may or may not have arrived


def _duplicate(e: Exception) -> bool:
    if not isinstance(e, urllib.error.HTTPError) or e.code != 422:
        return False
    try:
        body = e.read().decode('utf-8', 'replace')
    except Exception:
        body = ''
    return 'client_order_id' in body


class AlpacaVenue:
    id = 'alpaca'

    def __init__(self, env: str = 'paper', api=None):
        if env != 'paper':
            raise ValueError('lab.trading.live.Alpaca only knows the paper endpoint; there is no live Alpaca venue')
        from lab.trading import live
        self._live = live
        self.env = env
        self.api = api or live.Alpaca(os.environ.get('ALPACA_STRATEGY_KEY', ''), os.environ.get('ALPACA_STRATEGY_SECRET', ''))

    @property
    def configured(self) -> bool:
        return self.api.configured

    def client_id(self, seed: str | None = None) -> str:
        return make_client_id(seed, max_len=128)

    # -------------------------------------------------------------- account
    def equity(self) -> float:
        return float(self.api.get('/v2/account')['equity'])

    def positions(self) -> list[Position]:
        out = []
        for p in self.api.get('/v2/positions'):
            crypto = p.get('asset_class') == 'crypto'
            out.append(Position(symbol=self._live._crypto_symbol(p['symbol']) if crypto else p['symbol'],
                                qty=self._live._signed_qty(p), kind='option' if options_fence.is_option(p) else 'spot', avg_price=_num(p, 'avg_entry_price'),
                                market_value=_num(p, 'market_value'), unrealized_pnl=_num(p, 'unrealized_pl'), raw=p))
        return out

    def fills(self, symbol: str | None = None, limit: int = 50) -> list[Fill]:
        rows = self.api.get(f'/v2/account/activities/FILL?direction=desc&page_size={int(limit)}') or []
        out = [Fill(id=a.get('id'), order_id=a.get('order_id'), symbol=a['symbol'], side=a['side'].split('_')[0],
                    qty=float(a['qty']), price=float(a['price']), fee=None, ts=a.get('transaction_time'), raw=a)
               for a in rows]  # Alpaca takes crypto fees in kind; the FILL activity carries no fee
        return [f for f in out if symbol is None or f.symbol in (symbol, symbol.replace('/', ''))]

    # -------------------------------------------------------------- orders (paper only)
    def place(self, req: OrderRequest) -> Order:
        refuse_live(self.env, 'place')
        check_params(req.params)
        body = {**req.params, 'symbol': req.symbol, 'side': req.side, 'type': req.type, 'time_in_force': req.tif,
                'client_order_id': req.client_id}  # ours last: params cannot override them
        if req.qty is not None:
            body['qty'] = f'{req.qty:.9f}'.rstrip('0').rstrip('.')
        else:
            body['notional'] = f'{req.notional:.2f}'
        if req.type == 'limit':
            body['limit_price'] = f'{req.limit_price:g}'
        return place_idempotent(lambda: _order(self.api.order(body)),
                                lambda: self.order_by_client_id(req.client_id), _transient, _duplicate,
                                resend=True, client_id=req.client_id)

    def order_by_client_id(self, client_id: str, symbol: str | None = None) -> Order | None:
        try:
            o = self.api.get('/v2/orders:by_client_order_id?client_order_id=' + urllib.parse.quote(client_id))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        return _order(o, recovered=True) if o and o.get('id') else None

    def cancel(self, order_id: str, symbol: str | None = None) -> None:
        refuse_live(self.env, 'cancel')
        self.api.cancel(order_id)

    # -------------------------------------------------------------- market data
    def _snapshot(self, symbol: str) -> dict:
        if _crypto(symbol):
            q = urllib.parse.quote(symbol)
            return (self.api._call(f'{self._live.DATA_API}/v1beta3/crypto/us/snapshots?symbols={q}').get('snapshots') or {}).get(symbol) or {}
        return (self.api.snapshots([symbol]) or {}).get(symbol) or {}

    def quote(self, symbol: str) -> Quote:
        s = self._snapshot(symbol)
        q, t = s.get('latestQuote') or {}, s.get('latestTrade') or {}
        return Quote(symbol, bid=q.get('bp') or None, ask=q.get('ap') or None, last=t.get('p'), ts=q.get('t') or t.get('t'))

    def book(self, symbol: str, depth: int = 10) -> Book:
        if not _crypto(symbol):  # Alpaca has no stock depth: the top of book is all there is
            q = self._snapshot(symbol).get('latestQuote') or {}
            bid, ask = q.get('bp') or None, q.get('ap') or None
            return Book(symbol, ((bid, float(q.get('bs') or 0)),) if bid else (), ((ask, float(q.get('as') or 0)),) if ask else (), q.get('t'))
        q = urllib.parse.quote(symbol)
        b = (self.api._call(f'{self._live.DATA_API}/v1beta3/crypto/us/latest/orderbooks?symbols={q}').get('orderbooks') or {}).get(symbol) or {}
        side = lambda rows, rev: tuple(sorted(((float(r['p']), float(r['s'])) for r in rows or []), key=lambda x: x[0], reverse=rev)[:depth])
        return Book(symbol, side(b.get('b'), True), side(b.get('a'), False), b.get('t'))

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        """The latest ``limit`` bars, oldest first; ``Bar.ts`` is the bar's start. Alpaca's bars endpoints start at the
        beginning of the current day when no ``start`` is given, so a bare ``limit`` returned the day's first bars
        (00:00 UTC onward), not the latest ones. Ask from a start far enough back, newest first, and reverse."""
        tf = TIMEFRAMES[timeframe]
        q = urllib.parse.quote(symbol)
        crypto = _crypto(symbol)
        secs = {'1m': 60, '5m': 300, '15m': 900, '1h': 3600, '1d': 86400}[timeframe]
        # stocks trade ~6.5 of 24 hours and 5 of 7 days (as terminal/marketdata.py's chart bars)
        stretch = 1.3 if crypto else (1.6 if secs >= 86400 else 5.0)
        start = time.time() - limit * secs * stretch - (0 if crypto else 4 * 86400)
        since = urllib.parse.quote(datetime.fromtimestamp(start, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))
        window = f'timeframe={tf}&start={since}&limit={limit}&sort=desc'
        if crypto:
            rows = (self.api._call(f'{self._live.DATA_API}/v1beta3/crypto/us/bars?symbols={q}&{window}')
                    .get('bars') or {}).get(symbol) or []
        else:
            rows = self.api._call(f'{self._live.DATA_API}/v2/stocks/{q}/bars?{window}&feed=iex').get('bars') or []
        rows = sorted(rows, key=lambda r: r['t'])[-limit:]
        return [Bar(r['t'], r['o'], r['h'], r['l'], r['c'], r.get('v')) for r in rows]

    # -------------------------------------------------------------- metadata
    def instruments(self, kind: str | None = None, asset_class: str | None = None) -> list[Instrument]:
        if kind not in (None, 'spot'):
            return []
        q = f'&asset_class={asset_class}' if asset_class else ''
        out = []
        for a in self.api.get(f'/v2/assets?status=active{q}') or []:
            crypto = a.get('class') == 'crypto'
            base, quote = (a['symbol'].split('/') + [None])[:2] if crypto else (a['symbol'], 'USD')
            out.append(Instrument(self.id, a['symbol'], 'spot', base=base, quote=quote, active=bool(a.get('tradable')),
                                  tick_size=_num(a, 'price_increment'), lot_size=_num(a, 'min_trade_increment'),
                                  min_qty=_num(a, 'min_order_size'), venue_symbol=a.get('id')))
        return out

    def fee_model(self, symbol: str | None = None) -> FeeModel:
        if symbol and _crypto(symbol):
            return FeeModel(self.id, FEES_AS_OF, *CRYPTO_FEES, source='Alpaca crypto fee schedule, tier 1 (< $100k 30-day volume)')
        return FeeModel(self.id, FEES_AS_OF, 0.0, 0.0, source='Alpaca stocks/ETFs: commission-free (regulatory sell fees not modelled)')

    def funding_history(self, symbol: str, since: int | None = None, limit: int = 100) -> list[FundingRate]:
        return []  # spot only: no funding

