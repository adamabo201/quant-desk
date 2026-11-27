"""Authenticated Kalshi client for the demo account (and read-only production).

Verified against the live API on 2026-09-25:
* Orders use the V2 endpoint ``POST /portfolio/events/orders`` (``side`` bid/ask
  on the YES leg, dollar-string price and count). ``/portfolio/orders`` returns 410.
* The exchange is sharded (``exchange_index`` on each market: crypto 2, baseball,
  tennis and basketball 3, most others 0). Collateral must sit on the market's shard;
  ``transfer`` moves it within the account.
* Fees are reported per fill in ``fee_cost``: ceil to $0.0001 of
  ``0.07 * series fee_multiplier * C * P * (1 - P)`` (MLB multiplier 0.5).
* The demo API returns bursts of 500/502/503/504 (2026-09-25: 503 service_unavailable and
  504 DeadlineExceeded on orders and transfers, 500 on reads). Reads and order POSTs (which carry a
  ``client_order_id``) are retried on those codes only, with jittered exponential backoff: at most
  ``RETRY_ATTEMPTS`` tries and ``RETRY_CALL_SECONDS`` per call, and ``RETRY_CLIENT_SECONDS`` of backoff
  per client (a client serves one cycle), so a bad minute cannot stall the scheduler. Before an order
  is re-sent, and after a timeout, it is looked up by its client order id: an order whose response was
  lost is adopted, never sent twice. Transfers carry no idempotency key and are never retried.
* 429 too_many_requests (2026-09-25 19:01: two orders of an 18-order burst on shard 2) is retried like a 5xx,
  after at least ``RATE_LIMIT_WAIT``: the write bucket refills every second and a 429 carries no Retry-After.
* ``KalshiError`` keeps Kalshi's own error ``code`` and ``reason`` (the body's message), so a caller can act on
  e.g. ``insufficient_balance`` and log the reason in full rather than a cut-off body.

Credentials: ``KALSHI_DEMO_CREDENTIALS_JSON`` ({apiKeyId, privateKeyPem}) for demo,
``KALSHI_MARKET_DATA_KEY_ID`` / ``KALSHI_MARKET_DATA_PRIVATE_KEY`` for production,
which this code only ever reads with.
"""
from __future__ import annotations

import base64
import json
import math
import os
import random
import re
import time
import urllib.error
import urllib.request
import uuid

from lab.trading import safety

BASES = {'demo': 'https://demo-api.kalshi.co', 'prod': 'https://api.elections.kalshi.com'}
TAKER_RATE = 0.07
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
RATE_LIMIT_WAIT = 1.0         # seconds, at least, before a 429 is retried
RETRY_ATTEMPTS = 3            # tries per call, the first included
RETRY_BASE = 0.5              # seconds before the first retry; doubled each retry, half of it jittered
RETRY_CALL_SECONDS = 8.0      # a call stops retrying past this (request time included)
RETRY_CLIENT_SECONDS = 20.0   # backoff one client (one cycle) may sleep in total
TIMEOUT = 20
BALANCE_READS, BALANCE_VOTES = 6, 3  # balance reads at most / agreeing sane reads that settle it (``Kalshi.balance``)
POSITION_READS = 3            # positions reads per call; the newest wins (``Kalshi.positions``)
POSITION_EMPTY_READS = 6      # reads before an all-empty answer is accepted (a stale read is empty)


class KalshiError(RuntimeError):
    """An HTTP error from the Kalshi API; ``status`` is the HTTP code, ``code`` and ``reason`` are Kalshi's own error
    code and message (``{"error": {"code": ..., "message": ...}}``) when the body carries them."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None, reason: str | None = None):
        super().__init__(message)
        self.status, self.code, self.reason = status, code, reason

    def brief(self) -> str:
        """``400 insufficient_balance: <message>``: what is worth logging, without the request line."""
        if not self.code:
            return str(self)
        return f'{self.status} {self.code}' + (f': {self.reason}' if self.reason and self.reason != self.code else '')


def _error_field(detail: str, name: str) -> str | None:
    """One string field of a Kalshi error body. The body may be cut short, so it is searched, not parsed."""
    m = re.search(rf'"{name}"\s*:\s*"((?:[^"\\]|\\.)*)"', detail)
    return m.group(1) if m else None


def _sleep(seconds: float) -> None:  # patched in tests
    time.sleep(seconds)


def backoff(attempt: int) -> float:
    """Delay after failed attempt ``attempt`` (1, 2, ...): half fixed, half jittered, so clients don't retry in step."""
    step = RETRY_BASE * 2 ** (attempt - 1)
    return step / 2 + random.uniform(0, step / 2)


def fee(price: float, contracts: float = 1, multiplier: float = 1.0, rate: float = TAKER_RATE) -> float:
    """Kalshi fee for one fill, as Kalshi reports it (rounded up to $0.0001)."""
    return math.ceil(round(rate * multiplier * contracts * price * (1 - price) * 1e4, 6)) / 1e4


class Kalshi:
    def __init__(self, env: str = 'demo', base: str | None = None):
        self.env = env
        self.base = base or BASES[env]  # perps live on a separate host (lab.predmarkets.kalshi_perps)
        self.retries = self.recovered = 0  # this client's retried requests, and orders found by client order id
        self.slept = 0.0
        self.positions_confirmed = True  # whether the last ``positions()`` read was confirmed
        self.positions_rows: list = []   # every market row of that read, flat ones included (``kalshi_trader.unconfirmed_bets``)
        if env == 'demo':
            raw = os.environ.get('KALSHI_DEMO_CREDENTIALS_JSON')
            creds = json.loads(raw) if raw else {}
            self.key_id, pem = creds.get('apiKeyId'), creds.get('privateKeyPem')
        else:
            self.key_id, pem = os.environ.get('KALSHI_MARKET_DATA_KEY_ID'), os.environ.get('KALSHI_MARKET_DATA_PRIVATE_KEY')
        self._key = None
        if self.key_id and pem:
            from cryptography.hazmat.primitives import serialization
            self._key = serialization.load_pem_private_key(pem.encode(), password=None)

    @property
    def configured(self) -> bool:
        return self._key is not None

    def _send(self, method: str, path: str, body: dict | None = None, timeout: float = TIMEOUT):
        """One signed request, no retries."""
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        if method != 'GET' and self.env != 'demo':
            raise PermissionError('production Kalshi access is read-only in this codebase')
        if method != 'GET':
            safety.guard(f'kalshi {self.env} {method} {path.split("?")[0]}')  # STAGING=1: no order, cancel or transfer
        full = '/trade-api/v2' + path
        ts = str(int(time.time() * 1000))
        sig = self._key.sign((ts + method + full.split('?')[0]).encode(),
                             padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
                             hashes.SHA256())
        req = urllib.request.Request(self.base + full, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'KALSHI-ACCESS-KEY': self.key_id, 'KALSHI-ACCESS-TIMESTAMP': ts,
                                              'KALSHI-ACCESS-SIGNATURE': base64.b64encode(sig).decode(),
                                              'Content-Type': 'application/json'})
        started, failure = time.monotonic(), None
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            failure = e
            detail = e.read()[:300].decode('utf-8', 'replace')
            raise KalshiError(f'kalshi {self.env} {method} {path.split("?")[0]} -> {e.code}: {detail}', e.code,
                              _error_field(detail, 'code'), _error_field(detail, 'message')) from None
        except Exception as e:  # noqa: BLE001 - noted for the count, then raised unchanged
            failure = e
            raise
        finally:
            _note_request(self.env, time.monotonic() - started, failure)

    def _call(self, method: str, path: str, body: dict | None = None, lookup=None):
        """A request, retried on 429/500/502/503/504 when that is safe: always for GET, and for a POST only with
        ``lookup`` (a function that finds the order by its client order id). ``lookup`` is asked before each
        re-send, after a timeout and after a duplicate-id rejection, so an order that reached the exchange is
        returned rather than sent again. Everything else (transfers, cancels) is sent once."""
        started, attempt = time.monotonic(), 0
        while True:
            attempt += 1
            spent = time.monotonic() - started
            try:
                return self._send(method, path, body, timeout=TIMEOUT if attempt == 1 else max(3.0, min(TIMEOUT, RETRY_CALL_SECONDS - spent)))
            except KalshiError as e:
                error = e
                text = str(e).lower()
                if lookup is not None and attempt > 1 and (e.status == 409 or 'duplicate' in text or 'already exists' in text):
                    found = self._lookup(lookup)  # an earlier attempt got through; only its response was lost
                    if found:
                        return found
                    raise
                if e.status not in RETRY_STATUS or not (method == 'GET' or lookup is not None):
                    raise
            except OSError:  # timeout or dropped connection: the order may have reached the exchange
                if lookup is not None:
                    found = self._lookup(lookup)
                    if found:
                        return found
                raise
            if lookup is not None:
                found = self._lookup(lookup)  # a 504 can mean "accepted, response lost"
                if found:
                    return found
            delay = max(backoff(attempt), RATE_LIMIT_WAIT) if error.status == 429 else backoff(attempt)
            if (attempt >= RETRY_ATTEMPTS or time.monotonic() - started + delay > RETRY_CALL_SECONDS
                    or self.slept + delay > RETRY_CLIENT_SECONDS):
                raise error
            _sleep(delay)
            self.slept += delay
            self.retries += 1

    def _lookup(self, lookup):
        try:
            found = lookup()
        except Exception:
            return None
        if found:
            self.recovered += 1
        return found

    def get(self, path: str):
        """Reads retry transient 429/500/502/503/504 errors (the demo API returns bursts of them)."""
        return self._call('GET', path)

    # -------------------------------------------------------------- account views
    # The demo API answers some account reads from an older snapshot of the account, field by field. Measured on
    # 2026-09-26 (read-only, 60 back-to-back balance reads and 70 positions reads): the cash field read $917.99 instead of
    # $861.93 in about 1 read in 7, the shard breakdown and ``portfolio_value`` (0 instead of $17.55) were stale in about
    # 1 in 8 each, independently, so one balance read can disagree with itself; about 1 positions read in 4 came back
    # empty (no positions, no event positions). A single read made the Kalshi balance series alternate between the two
    # values and the terminal show a position one minute and none the next. So balance and positions are read several
    # times and the answer is chosen from the reads (``balance``, ``positions``).
    def balance(self, exchange_index: int | None = None) -> dict:
        """Cash on the account (``total_usd``: the demo's ``balance_dollars``, equal to the sum of the shards; with
        ``exchange_index``, that shard's "available balance" as Kalshi's Get Balance documents it),
        Kalshi's own ``portfolio_value_usd``, the shards, and ``confirmed``. Reads until ``BALANCE_VOTES`` reads that agree with
        themselves (the shards add up to the cash, the cents field matches the dollars) agree on cash and shards, at most
        ``BALANCE_READS``; without such a majority the most common sane read is used and ``confirmed`` is False.
        ``portfolio_value`` is not voted on: it goes stale on its own and nothing here values the account with it (the
        terminal's account value is cash plus the positions marked at the production mid, ``kalshi_trader.account_view``)."""
        votes, reads, last = {}, {}, None
        for _ in range(BALANCE_READS):
            last = self.get('/portfolio/balance' + (f'?exchange_index={exchange_index}' if exchange_index is not None else ''))
            if not _balance_sane(last, exchange_index):
                continue
            key = _balance_key(last)
            votes[key] = votes.get(key, 0) + 1
            reads[key] = last
            if votes[key] >= BALANCE_VOTES:
                break
        best = max(votes, key=votes.get) if votes else None
        b = reads[best] if best is not None else last
        ok = best is not None and votes[best] >= BALANCE_VOTES
        return {'total_usd': float(b.get('balance_dollars') or b['balance'] / 100),
                'portfolio_value_usd': (b.get('portfolio_value') or 0) / 100,
                'shards': {x['exchange_index']: float(x['balance']) for x in b.get('balance_breakdown', [])},
                'updated_ts': b.get('updated_ts'), 'confirmed': ok}

    def positions(self) -> list[dict]:
        """Open positions (non-zero ``position_fp``). ``POSITION_READS`` reads; the newest one wins: the read whose most
        recently updated market position is newest (a stale read is empty or older; flat positions are listed too, so a
        fresh read of an account that traded is never empty). When every read is empty it reads on, up to
        ``POSITION_EMPTY_READS``: six stale reads in a row are about 1 in 4,000 at the measured rate (QA, PR #107: three
        were 1 in 64). ``positions_confirmed`` is True when the chosen read lists any market position, or when every
        read agreed. An empty answer can still be stale: callers that know the bot holds contracts check that too
        (``kalshi_trader.unconfirmed_bets``, which reads ``positions_rows``: every row of the chosen read, flat ones
        included)."""
        pages = [self.get('/portfolio/positions?limit=200') for _ in range(POSITION_READS)]
        listed = lambda page: bool((page or {}).get('market_positions'))
        while not any(listed(pg) for pg in pages) and len(pages) < POSITION_EMPTY_READS:
            pages.append(self.get('/portfolio/positions?limit=200'))  # "empty" is also what a stale read says: read on
        newest = lambda page: max((str(r.get('last_updated_ts') or '') for r in (page or {}).get('market_positions') or []), default='')
        page = max(pages, key=lambda pg: (newest(pg), len((pg or {}).get('market_positions') or [])))
        self.positions_confirmed = bool(newest(page)) or all(_positions_key(pg) == _positions_key(page) for pg in pages)
        self.positions_rows = list((page or {}).get('market_positions') or [])  # flat rows too, with their timestamps
        return _open(page)

    def fills(self, limit: int = 20, order_id: str | None = None) -> list[dict]:
        q = f'?limit={limit}' + (f'&order_id={order_id}' if order_id else '')
        return self.get('/portfolio/fills' + q).get('fills', [])

    def snapshot(self) -> dict:
        """Terminal view: balance per shard, open positions and recent fills."""
        return {'env': self.env, 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'balance': self.balance(),
                'positions': [{k: p.get(k) for k in ('ticker', 'position_fp', 'market_exposure_dollars',
                                                    'realized_pnl_dollars', 'fees_paid_dollars')} for p in self.positions()],
                'recent_fills': [{k: f.get(k) for k in ('ticker', 'action', 'side', 'count_fp', 'yes_price_dollars',
                                                       'fee_cost', 'is_taker', 'created_time')} for f in self.fills(10)]}

    # -------------------------------------------------------------- demo trading
    def transfer(self, amount_usd: float, source_shard: int, destination_shard: int) -> dict:
        """Not retried: the endpoint has no idempotency key, so a retry after a lost response could move money twice."""
        return self._call('POST', '/portfolio/intra_exchange_instance_transfer',
                          {'source': 'event_contract', 'destination': 'event_contract',
                           'amount': int(round(amount_usd * 1e4)),
                           'source_exchange_shard': source_shard, 'destination_exchange_shard': destination_shard})

    def order(self, ticker: str, side: str, price: float, count: int, exchange_index: int,
              tif: str = 'immediate_or_cancel', reduce_only: bool = False, client_order_id: str | None = None) -> dict:
        """side: 'bid' buys YES, 'ask' sells YES (and so buys NO). tif: immediate_or_cancel,
        good_till_canceled or fill_or_kill. Retried on 5xx; a lost response is recovered by the client order id."""
        cid = client_order_id or str(uuid.uuid4())
        return self._call('POST', '/portfolio/events/orders', {
            'ticker': ticker, 'client_order_id': cid, 'side': side, 'count': f'{count:.2f}',
            'price': f'{price:.4f}', 'time_in_force': tif, 'self_trade_prevention_type': 'taker_at_cross',
            'post_only': False, 'cancel_order_on_pause': False, 'reduce_only': reduce_only,
            'subaccount': 0, 'exchange_index': exchange_index}, lookup=lambda: self.find_order(cid, ticker))

    def find_order(self, client_order_id: str, ticker: str) -> dict | None:
        """The order with this client order id on this market, in any state (resting, filled or cancelled), shaped
        like an order response (``order_id``, ``fill_count``). One request, no retries."""
        orders = self._send('GET', f'/portfolio/orders?ticker={ticker}&limit=200', timeout=5).get('orders', [])
        o = next((o for o in orders if o.get('client_order_id') == client_order_id), None)
        if not o or not o.get('order_id'):
            return None
        return {**o, 'fill_count': o.get('fill_count_fp') or o.get('fill_count') or 0, 'recovered': True}

    def resting_orders(self) -> list[dict]:
        return self.get('/portfolio/orders?status=resting&limit=200').get('orders', [])

    def get_order(self, order_id: str) -> dict:
        return self.get(f'/portfolio/orders/{order_id}').get('order', {})

    def cancel(self, order_id: str, exchange_index: int, ticker: str) -> dict:
        return self._call('DELETE', f'/portfolio/events/orders/{order_id}?exchange_index={exchange_index}&market_ticker={ticker}')


def _open(page: dict) -> list[dict]:
    return [r for r in (page or {}).get('market_positions', []) if float(r.get('position_fp') or r.get('position') or 0) != 0]


def _positions_key(page: dict) -> list:
    return sorted((r.get('ticker'), r.get('position_fp') or r.get('position'), r.get('market_exposure_dollars'), r.get('last_updated_ts'))
                  for r in (page or {}).get('market_positions') or [])


def _balance_key(b: dict) -> tuple:
    return (b.get('balance'), b.get('balance_dollars'),
            tuple(sorted((x.get('exchange_index'), x.get('balance')) for x in b.get('balance_breakdown') or [])))


def _balance_sane(b: dict, exchange_index: int | None = None) -> bool:
    """A balance read that agrees with itself: the shards add up to the cash (for one shard's read, ``exchange_index``:
    that shard's entry equals the cash), and the cents field matches the dollars field (to the cent). Reads with only
    one of the fields are taken as they are."""
    try:
        cash = float(b['balance_dollars']) if b.get('balance_dollars') is not None else None
        if cash is None:
            return True
        if b.get('balance') is not None and abs(float(b['balance']) / 100 - cash) >= 0.01:
            return False
        shards = b.get('balance_breakdown')
        if not shards:
            return True
        if exchange_index is not None:
            return any(int(x['exchange_index']) == exchange_index and abs(float(x['balance']) - cash) < 0.005 for x in shards)
        return abs(sum(float(x['balance']) for x in shards) - cash) < 0.005
    except (TypeError, ValueError, KeyError):
        return False


def _note_request(env: str, seconds: float, error: BaseException | None) -> None:
    """One signed request into ``lab.venues.stats`` (``kalshi`` for demo, ``kalshi_<env>`` otherwise; ``basis:
    request``, #2261). Never raises: the count can never change a request's result, its retries or its error."""
    try:
        from lab.venues import stats as venue_stats  # here: the production import paths never load lab.venues
        venue_stats.note('kalshi' if env == 'demo' else f'kalshi_{env}', seconds,
                         type(error).__name__ if error is not None else None,
                         str(error)[:200] if error is not None else '', basis='request')
    except Exception:  # noqa: BLE001, S110 - a recorder fault is never the request's failure
        pass


def public(path: str, env: str = 'demo'):
    """Unauthenticated read, retried like ``Kalshi.get`` on 500/502/503/504."""
    started, attempt = time.monotonic(), 0
    while True:
        attempt += 1
        try:
            with urllib.request.urlopen(BASES[env] + '/trade-api/v2' + path, timeout=TIMEOUT) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            delay = backoff(attempt)
            if e.code not in RETRY_STATUS or attempt >= RETRY_ATTEMPTS or time.monotonic() - started + delay > RETRY_CALL_SECONDS:
                raise
        _sleep(delay)
