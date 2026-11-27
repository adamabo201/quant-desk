"""An Alpaca-shaped broker over a ``lab.venues`` spot venue, so the crypto session runs unchanged on a demo venue
(ADR 0010: crypto-trend and crypto-trend-basket move off Alpaca's 25 bp per side to Bybit demo spot).

``lab.trading.live`` talks to its broker through five Alpaca calls on the crypto path: ``get('/v2/account')``,
``get('/v2/positions')``, ``get('/v2/orders?...')`` (the fill book and stale-order cancels), ``get('/v2/orders:by_client_order_id?...')``,
``get('/v2/account/activities?...')`` (reported fees), ``order(body)``, ``cancel(id)`` and the latest-trades data URL. This
class answers each in Alpaca's shape from the venue adapter (``equity``, ``positions``, ``place``, ``order_by_client_id``,
``open_orders``, ``fills``, ``quote``, ``cancel``), so the session, its kill, ATR stop, post-restore fence, buy guard,
daily-loss breaker and fill NAV keep their code and their tests. What Alpaca reports and a venue does not:

* ``last_equity`` (the daily-loss breaker's prior close): the equity this broker read on an earlier UTC day, kept in
  ``<state_dir>/venue_own_equity.json``; until a second day is recorded the breaker says so and never trips (as on a new
  Alpaca account). The venue's ``equity`` is the sleeves' base: on a seeded demo account it leaves out the coins the
  venue credited (#3009); ``venue_equity.json`` held the seeded sum and is no longer read, so no prior close
  on that basis is compared with the new one.
* the order list (``/v2/orders?status=all&after=``): the orders this broker placed, kept in ``<state_dir>/venue_orders.jsonl``
  and refreshed from the venue by client id. An order placed by anything else is not in it, which is what the fill book
  expects (an order missing from a complete list was never placed by the trader).
* fees (``/v2/account/activities``): the venue's own fill records, a fee taken in the coin valued at the fill's price.

Symbols: the session plans in Alpaca's ``BTC/USD`` and reads positions as ``BTCUSD``; the venue trades ``BTC/USDT``
(``quote``). Orders are the venue's: a market buy by notional is sized at the ask (ccxt venues take coins), the
client id is the trader's own (``lab-...``) where the venue accepts it, else its hash (``client_id``: OKX takes letters
and digits only, Bybit at most 36 characters, so a stop's id is hashed there). Lookups by client id hash the trader's id
the same way, and order rows report the trader's id for the hash (kept in the order book), so ``lab.trading.live`` reads its
own ids on every venue (#2263). The switch is ``BYBIT_SPOT_TRADE=1`` (as the perps venues'
``*_PERPS_TRADE``): without it ``order`` refuses, so the session plans and records a refused submission and sends nothing.
"""
from __future__ import annotations

import json
import os
import urllib.parse
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

from lab.core.clock import now_iso
from lab.venues import OrderRequest

_now = partial(now_iso, 'auto')  # ISO with microseconds, as before #2186

TRADE_SWITCH = {'bybit': 'BYBIT_SPOT_TRADE', 'okx': 'OKX_SPOT_TRADE'}
EQUITY_FILE = 'venue_own_equity.json'  # #3009: not venue_equity.json (the seeded sum)
ORDERS_FILE = 'venue_orders.jsonl'
ORDERS_KEEP = 2000  # orders remembered for the fill book's list; older ones are settled or expired long before


def _ts(value) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


class VenueBroker:
    """Alpaca's read and order surface over a spot ``Venue`` (see the module docstring)."""

    def __init__(self, venue, state_dir: Path | str, quote: str = 'USDT'):
        self.venue = venue
        self.id = getattr(venue, 'id', 'venue')
        self.state_dir = Path(state_dir)
        self.quote = quote

    @property
    def configured(self) -> bool:
        return bool(self.venue.configured)

    @property
    def crypto_fee_bps(self) -> float | None:
        """The venue's spot taker fee schedule in bp (``lab.accounting.fill_nav.sync`` nets an unreported buy fee by it), or None
        when the venue states none (``fill_nav`` then uses ``CRYPTO_FEE_BPS`` and labels it)."""
        try:
            return float(self.venue.fee_model(None).taker_bps)
        except (AttributeError, TypeError, ValueError):
            return None

    def trading_enabled(self) -> bool:
        return os.environ.get(TRADE_SWITCH.get(self.id, f'{self.id.upper()}_SPOT_TRADE')) == '1'

    # -------------------------------------------------------------- symbols
    def venue_symbol(self, alpaca: str) -> str:
        """``BTC/USD`` or ``BTCUSD`` -> ``BTC/USDT``."""
        base = alpaca.split('/')[0] if '/' in alpaca else alpaca[:-3]
        return f'{base}/{self.quote}'

    def alpaca_symbol(self, venue_symbol: str) -> str:
        """``BTC/USDT`` -> ``BTC/USD`` (the data and order form; positions report ``BTCUSD``)."""
        return f"{venue_symbol.split('/')[0]}/USD"

    # -------------------------------------------------------------- reads
    def get(self, path: str):
        url = urllib.parse.urlsplit(path)
        q = dict(urllib.parse.parse_qsl(url.query))
        if url.path == '/v2/account':
            return self._account()
        if url.path == '/v2/positions':
            return self._positions()
        if url.path == '/v2/orders:by_client_order_id':
            cid = self.venue_client_id(q.get('client_order_id', ''))
            o = self.venue.order_by_client_id(cid, self._symbol_of(cid))
            return self._order_row(o) if o else None  # None: not in the venue's recent lists
        if url.path == '/v2/orders' and q.get('status') == 'open':
            seeds = self._seeds()
            return [self._order_row(o, seeds) for o in self.venue.open_orders()]
        if url.path == '/v2/orders':
            return self._orders_since(_ts(q.get('after')))
        if url.path == '/v2/account/activities':
            return self._fees_since(_ts(q.get('after')))
        raise NotImplementedError(f'{self.id} broker has no {url.path}')

    def _call(self, url: str, method: str = 'GET', body: dict | None = None, raw: bool = False):
        """The crypto data URL the session reads (``.../crypto/us/latest/trades?symbols=``): the venue's last trade."""
        if 'latest/trades' not in url:
            raise NotImplementedError(f'{self.id} broker has no {url}')
        symbols = [s for s in dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)).get('symbols', '').split(',') if s]
        trades = {}
        for s in symbols:
            vs = self.venue_symbol(s)
            last = self.venue.last_trade(vs) if hasattr(self.venue, 'last_trade') else None  # the venue's last trade
            if last is not None:  # (price, time): the stale-quote guard judges the trade's time, not the server's; a
                price, ts = last  # trade without one carries no ``t`` (never our own clock, which would read as fresh)
                trades[s] = {'p': price, 't': ts} if ts else {'p': price}
                continue
            qt = self.venue.quote(vs)
            if qt.last:
                trades[s] = {'p': qt.last, 't': qt.ts} if qt.ts else {'p': qt.last}
        return {'trades': trades}

    def _account(self) -> dict:
        equity = float(self.venue.equity())
        today = datetime.now(timezone.utc).date().isoformat()
        book = self._equity_book()
        book[today] = equity
        prior = [d for d in sorted(book) if d < today]
        if len(book) > 60:
            for d in sorted(book)[:-60]:
                book.pop(d)
        self._write_json(EQUITY_FILE, book)
        return {'equity': str(equity), 'last_equity': str(book[prior[-1]]) if prior else None, 'status': 'ACTIVE',
                'currency': 'USD', 'venue': self.id}

    def _positions(self) -> list[dict]:
        out = []
        for p in self.venue.positions():
            if p.kind != 'spot' or p.qty <= 0:
                continue
            mv = p.market_value if p.market_value is not None else p.qty * (self.venue.quote(p.symbol).last or 0.0)
            free = self.venue.free_balance(p.symbol.split('/')[0]) if hasattr(self.venue, 'free_balance') else None
            available = min(float(p.qty), float(free)) if free is not None else float(p.qty)  # a resting stop limit locks coins
            out.append({'symbol': self.alpaca_symbol(p.symbol).replace('/', ''), 'asset_class': 'crypto',
                        'qty': repr(float(p.qty)), 'qty_available': repr(available), 'market_value': repr(float(mv)),
                        'current_price': repr(mv / p.qty) if p.qty else None, 'venue': self.id})
        return out

    def _order_row(self, o, seeds: dict | None = None) -> dict:
        # ``filled_qty`` is the venue's gross quantity: a buy fee taken in the coin (Bybit spot, 10 bp) is not netted
        # here. ``lab.accounting.fill_nav.sync`` nets it from the fee rows (``fee_qty`` in ``fee_currency``), or from
        # ``crypto_fee_bps`` when the venue reports none, so the fill book holds what the venue balance holds (#1919).
        seeds = self._seeds() if seeds is None else seeds
        return {'id': o.id, 'client_order_id': seeds.get(o.client_id, o.client_id), 'symbol': self.alpaca_symbol(o.symbol), 'side': o.side,
                'status': o.status, 'type': o.type, 'time_in_force': 'gtc', 'submitted_at': o.ts,
                'qty': repr(float(o.qty)) if o.qty is not None else None, 'filled_qty': repr(float(o.filled_qty or 0.0)),
                'filled_avg_price': repr(float(o.avg_price)) if o.avg_price else None, 'venue': self.id}

    def _orders_since(self, after: datetime | None) -> list[dict]:
        rows, book = [], self._orders_book()
        seeds = self._seeds(book)
        for rec in book:
            at = _ts(rec.get('at'))
            if after and at and at < after:
                continue
            o = self.venue.order_by_client_id(rec['client_order_id'], rec['symbol'])
            if o is not None:
                rows.append(self._order_row(o, seeds))
        return rows

    def _fees_since(self, after: datetime | None) -> list[dict]:
        rows, seen = [], set()
        for symbol in sorted({rec['symbol'] for rec in self._orders_book()}):
            for f in self.venue.fills(symbol, limit=200):
                at = _ts(f.ts)
                if (after and at and at < after) or not f.fee or f.id in seen:
                    continue
                seen.add(f.id)
                base = symbol.split('/')[0]
                usd = f.fee * f.price if f.fee_currency == base else f.fee  # quote (or a third currency) at face value, as the ledger
                rows.append({'id': f.id, 'activity_type': 'CFEE', 'order_id': f.order_id, 'symbol': self.alpaca_symbol(symbol),
                             'net_amount': repr(-float(usd)), 'qty': repr(float(f.qty)), 'price': repr(float(f.price)),
                             'date': f.ts, 'fee_currency': f.fee_currency, 'fee_qty': repr(float(f.fee))})
        return rows

    # -------------------------------------------------------------- orders
    def order(self, body: dict) -> dict:
        if not self.trading_enabled():
            raise PermissionError(f"{TRADE_SWITCH.get(self.id, 'the venue switch')} is not 1: {self.id} spot orders are off")
        symbol = self.venue_symbol(body['symbol'])
        side, kind = body['side'], body.get('type', 'market')
        if body.get('qty') is not None:
            qty = float(body['qty'])
        else:
            ask = self.venue.quote(symbol).ask
            if not ask or ask <= 0:
                raise ValueError(f'{self.id}: no ask for {symbol}, a notional buy cannot be sized')
            qty = float(body['notional']) / ask
        seed = body['client_order_id']
        req = OrderRequest(symbol, side, self.venue_client_id(seed), qty=qty, type=kind,
                           limit_price=float(body['limit_price']) if body.get('limit_price') else None,
                           tif=body.get('time_in_force', 'gtc'))
        at = _now()
        rec = {'client_order_id': req.client_id, 'symbol': symbol, 'at': at, **({'seed': seed} if req.client_id != seed else {})}
        self._remember(rec)  # before the request: a lost reply still has its lookup
        o = self.venue.place(req)
        self._remember({**rec, 'order_id': o.id})
        return self._order_row(o)

    def cancel(self, order_id: str) -> None:
        symbol = next((rec['symbol'] for rec in self._orders_book() if rec.get('order_id') == order_id), None)
        if symbol is None:
            for o in self.venue.open_orders():
                if o.id == order_id:
                    symbol = o.symbol
                    break
        self.venue.cancel(order_id, symbol)

    # -------------------------------------------------------------- state
    def venue_client_id(self, client_order_id: str) -> str:
        """The id the venue holds for the trader's ``client_order_id``: the id itself, or its deterministic hash where the
        venue refuses it (``client_id``). ``lab.accounting.fill_nav.sync`` matches its pending orders by it too: a row of
        an order sent before #2263 reports the hash, its order-book record having no ``seed`` (#2421)."""
        return self.venue.client_id(client_order_id) if client_order_id else client_order_id

    def _seeds(self, book: list[dict] | None = None) -> dict[str, str]:
        """The trader's id for each hashed venue id this broker sent (``seed`` in the order book)."""
        return {rec['client_order_id']: rec['seed'] for rec in (self._orders_book() if book is None else book) if rec.get('seed')}

    def _symbol_of(self, client_order_id: str) -> str | None:
        return next((rec['symbol'] for rec in self._orders_book() if rec['client_order_id'] == client_order_id), None)

    def _equity_book(self) -> dict:
        try:
            doc = json.loads((self.state_dir / EQUITY_FILE).read_text())
            return {k: float(v) for k, v in doc.items()} if isinstance(doc, dict) else {}
        except (OSError, ValueError, TypeError):
            return {}

    def _orders_book(self) -> list[dict]:
        try:
            lines = (self.state_dir / ORDERS_FILE).read_text().splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get('client_order_id') and rec.get('symbol'):
                out.append(rec)
        by_id: dict[str, dict] = {}
        for rec in out:  # one row per client id, the latest record (the one with the venue's order id)
            by_id[rec['client_order_id']] = {**by_id.get(rec['client_order_id'], {}), **rec}
        return list(by_id.values())[-ORDERS_KEEP:]

    def _remember(self, rec: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with open(self.state_dir / ORDERS_FILE, 'a') as f:
            f.write(json.dumps(rec) + '\n')

    def _write_json(self, name: str, doc) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_dir / (name + '.tmp')
        tmp.write_text(json.dumps(doc, indent=1, sort_keys=True))
        os.replace(tmp, self.state_dir / name)
