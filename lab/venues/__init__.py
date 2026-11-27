"""Venue adapter layer (docs/architecture/venues.md, phase 1): one ``Venue`` protocol for brokers and exchanges.

Every venue has an ``env``: paper, demo, testnet or live. Order methods (``place``, ``cancel``) refuse
``live``; a live instance can only read public data, and the registry never gives it keys. ``place``
needs a client id and never sends a second order for it blindly: after a timeout, a lost response or a
duplicate-id rejection the adapter looks the order up by that client id and adopts it. If the order is not
found (or the lookup fails), only a venue that rejects a reused client id *permanently* re-sends; the ccxt
venues raise ``OrderStateUnknown`` instead (see ``place_idempotent``). ``client_id(seed)`` formats an id
the venue accepts (OKX: letters and digits only, at most 32).

What the order paths use (all on paper or demo accounts): ``lab.trading.perps`` sends the demo perps orders
through the ccxt adapter (``ccxt_venue``) and records each fill's fee model from its schedule; ``lab.trading.live``
sends the crypto session's orders through ``broker_shape.VenueBroker`` when ``CRYPTO_VENUE`` names a demo venue (the
default, Alpaca, keeps its own client) and reads demo-venue crypto holdings and ``missing_credentials``;
``lab.trading.probe`` sends its demo spot round trips here. The ledger syncs demo-venue fills through it, and the desk
book and ``lab.marketdata`` read accounts, quotes and fees. The Alpaca stock session and the Kalshi trader still call
their own clients; the Alpaca and Kalshi adapters only wrap those clients (golden tests in ``tests/test_venues.py`` pin
that they return the same numbers). ``python -m lab.venues check <venue>`` is a read-only smoke test for when keys
are added.

Credentials come from environment variables (``CREDENTIALS``), never from the repo.
"""
from __future__ import annotations

import hashlib
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Callable, Protocol, runtime_checkable

from lab.trading import safety

ENVS = ('paper', 'demo', 'testnet', 'live')
TEST_ENVS = ('paper', 'demo', 'testnet')
KINDS = ('spot', 'perp', 'option', 'binary', 'tokenized', 'future')
SIDES = ('buy', 'sell')
ORDER_TYPES = ('market', 'limit')
TIFS = ('gtc', 'ioc', 'fok', 'day', 'cls', 'opg')
# Normalised order states; each adapter keeps the venue's own status in ``Order.raw``. ``filled``: the whole quantity
# filled. ``partially_filled``: part filled and still working. An order that is done with only part filled is
# ``canceled`` (or ``expired``) with the filled part in ``filled_qty``: read the outcome from the status and the quantity
# from ``filled_qty``. ``qty`` may not show the gap (ccxt infers a quote-sized Bybit market buy's amount from its fill).
STATUSES =('open', 'partially_filled', 'filled', 'canceled', 'expired', 'rejected')
# Venue-specific client-id fields: the adapter writes the id itself, so ``params`` may not carry one.
CLIENT_ID_PARAMS = frozenset(k.lower() for k in ('clientOrderId', 'orderLinkId', 'clOrdId', 'newClientOrderId',
                                                 'client_order_id', 'origClientOrderId'))


class LiveTradingRefused(PermissionError):
    """An order method was called on a live venue. Paper, demo and testnet only until the user decides otherwise."""


class Unsupported(NotImplementedError):
    """The venue does not offer this (or its API shape is not verified yet)."""


class OrderStateUnknown(RuntimeError):
    """An order may or may not have reached the venue (timeout or lost response, and the lookup by client id
    found nothing or failed). Not re-sent: reconcile by ``order_by_client_id(client_id)`` before trying again."""

    def __init__(self, client_id: str, cause: Exception):
        super().__init__(f'order {client_id!r}: state unknown after {type(cause).__name__}: {str(cause)[:200]}; '
                         'look it up by client id before re-sending')
        self.client_id = client_id
        self.cause = cause


class PageFull(ValueError):
    """A list read came back a full page, so it may be incomplete. ``orders``: the rows it did list, for a caller
    that may act on those (cancel what it lists) but never treat them as the whole (reserve, size or place)."""

    def __init__(self, message: str, orders: list | None = None):
        super().__init__(message)
        self.orders = list(orders or ())


def make_client_id(seed: str | None = None, pattern: re.Pattern | None = None, max_len: int = 36,
                   alnum: bool = False) -> str:
    """``seed`` itself when the venue accepts it; otherwise ``lab`` + a hash of it (deterministic, so a retried
    session keeps its id), or ``lab`` + random hex without a seed. ``alnum``: letters and digits only."""
    if seed and len(seed) <= max_len and (pattern is None or pattern.fullmatch(seed)):
        return seed
    digest = hashlib.sha256(seed.encode()).hexdigest() if seed else uuid.uuid4().hex + uuid.uuid4().hex
    prefix = 'lab' if alnum else 'lab-'
    return prefix + digest[:max_len - len(prefix)]


def refuse_live(env: str, what: str) -> None:
    safety.guard(f'venue {what}')  # STAGING=1 refuses every order method first, whatever the env
    if env not in TEST_ENVS:
        raise LiveTradingRefused(f'{what} refused: env is {env!r}; only {", ".join(TEST_ENVS)} may trade')


# ------------------------------------------------------------------ data


@dataclass(frozen=True)
class Instrument:
    venue: str
    symbol: str                      # the symbol the adapter's other methods take
    kind: str                        # one of KINDS
    base: str | None = None
    quote: str | None = None
    active: bool = True
    tick_size: float | None = None
    lot_size: float | None = None    # order quantity step
    min_qty: float | None = None
    min_notional: float | None = None
    contract_size: float | None = 1.0  # units of ``base`` per contract (1 for spot and shares; None: the venue lists none)
    settle: str | None = None
    expiry: str | None = None
    venue_symbol: str | None = None  # the venue's own id, when it differs


@dataclass(frozen=True)
class FeeModel:
    """Fees per fill. ``kind='bps'``: maker/taker basis points of notional. ``kind='kalshi'``: Kalshi's
    ``ceil(rate * C * P * (1 - P))`` to $0.0001. ``as_of`` is when the schedule was read from the venue."""
    venue: str
    as_of: date
    maker_bps: float = 0.0
    taker_bps: float = 0.0
    kind: str = 'bps'
    rate: float | None = None        # kalshi: taker rate (0.07)
    maker_rate: float | None = None  # kalshi: maker rate where charged
    source: str = ''

    def fee(self, price: float, qty: float, maker: bool = False, multiplier: float = 1.0) -> float:
        if self.kind == 'kalshi':
            from lab.predmarkets.kalshi_account import fee
            rate = (self.maker_rate or 0.0) if maker else (self.rate or 0.0)
            return fee(price, qty, multiplier, rate) if rate else 0.0
        return abs(price * qty) * (self.maker_bps if maker else self.taker_bps) / 1e4


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float | None
    ask: float | None
    last: float | None = None
    ts: str | None = None

    @property
    def mid(self) -> float | None:
        return (self.bid + self.ask) / 2 if self.bid and self.ask else None

    @property
    def half_spread_bps(self) -> float | None:
        m = self.mid
        return (self.ask - self.bid) / 2 / m * 1e4 if (m and self.ask is not None and self.bid is not None) else None


@dataclass(frozen=True)
class Book:
    symbol: str
    bids: tuple[tuple[float, float], ...]  # (price, size), best first
    asks: tuple[tuple[float, float], ...]
    ts: str | None = None


@dataclass(frozen=True)
class Bar:
    ts: str
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: float                        # signed, in order units (shares, coins, contracts); short < 0
    kind: str = 'spot'
    avg_price: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None
    raw: dict = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: str                        # buy | sell (Kalshi: of the YES leg)
    client_id: str                   # required: makes ``place`` idempotent
    qty: float | None = None
    notional: float | None = None    # quote-currency amount instead of qty (where the venue supports it)
    type: str = 'market'
    limit_price: float | None = None
    tif: str = 'gtc'
    reduce_only: bool = False
    post_only: bool = False
    params: dict = field(default_factory=dict, compare=False)  # venue-specific extras (read-only once built)

    def __post_init__(self):
        if not self.client_id:
            raise ValueError('an order needs a client id')
        if self.side not in SIDES:
            raise ValueError(f'side must be one of {SIDES}')
        if self.type not in ORDER_TYPES:
            raise ValueError(f'type must be one of {ORDER_TYPES}')
        if self.tif not in TIFS:
            raise ValueError(f'tif must be one of {TIFS}')
        if (self.qty is None) == (self.notional is None):
            raise ValueError('give exactly one of qty and notional')
        if (self.qty is not None and self.qty <= 0) or (self.notional is not None and self.notional <= 0):
            raise ValueError('qty/notional must be positive (the side gives the direction)')
        if self.type == 'limit' and not self.limit_price:
            raise ValueError('a limit order needs a limit price')
        check_params(self.params)
        # A read-only copy: the check above cannot be undone by mutating the dict after construction
        # (adapters also re-check in ``place``, see ``check_params``).
        object.__setattr__(self, 'params', MappingProxyType(dict(self.params)))


def check_params(params) -> None:
    """``params`` may not carry a client id: the adapter writes ``OrderRequest.client_id`` itself, and a second id
    would bypass the idempotent lookup. Called when a request is built and again inside each adapter's ``place``."""
    clash = sorted(str(k) for k in (params or {}) if str(k).lower() in CLIENT_ID_PARAMS)
    if clash:
        raise ValueError(f'params may not set the client id ({", ".join(clash)}): use client_id')


@dataclass(frozen=True)
class Order:
    id: str | None
    client_id: str | None
    symbol: str
    side: str
    status: str                      # one of STATUSES
    qty: float | None = None
    filled_qty: float = 0.0
    avg_price: float | None = None
    type: str | None = None
    limit_price: float | None = None
    ts: str | None = None
    recovered: bool = False          # found by client id after a lost response, not sent twice
    raw: dict = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class Fill:
    id: str | None
    order_id: str | None
    symbol: str
    side: str
    qty: float
    price: float
    fee: float | None = None
    fee_currency: str | None = None
    ts: str | None = None
    taker: bool | None = None
    client_id: str | None = None
    raw: dict = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class FundingRate:
    symbol: str
    rate: float                      # per funding interval, as a fraction
    ts: str | None = None


@runtime_checkable
class Venue(Protocol):
    id: str
    env: str

    @property
    def configured(self) -> bool: ...
    def client_id(self, seed: str | None = None) -> str: ...
    def equity(self) -> float: ...
    def positions(self) -> list[Position]: ...
    def place(self, req: OrderRequest) -> Order: ...
    def cancel(self, order_id: str, symbol: str | None = None) -> None: ...
    def order_by_client_id(self, client_id: str, symbol: str | None = None) -> Order | None: ...
    def fills(self, symbol: str | None = None, limit: int = 50) -> list[Fill]: ...
    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]: ...
    def quote(self, symbol: str) -> Quote: ...
    def book(self, symbol: str, depth: int = 10) -> Book: ...
    def instruments(self, kind: str | None = None) -> list[Instrument]: ...
    def fee_model(self, symbol: str | None = None) -> FeeModel: ...
    def funding_history(self, symbol: str, since: int | None = None, limit: int = 100) -> list[FundingRate]: ...


# ------------------------------------------------------------------ idempotent placement


def place_idempotent(send: Callable[[], Order], lookup: Callable[[], Order | None], transient: Callable[[Exception], bool],
                     duplicate: Callable[[Exception], bool], attempts: int = 2, resend: bool = True,
                     client_id: str | None = None) -> Order:
    """Send an order without ever duplicating it.

    After a transient failure (timeout, dropped connection, 5xx) or a duplicate-client-id rejection the order is
    looked up by its client id and adopted if found. Otherwise:
    * the lookup itself failed: the original error is raised (``OrderStateUnknown`` when ``resend`` is off);
    * a duplicate rejection: raised, never re-sent;
    * a transient failure: re-sent (same client id, up to ``attempts`` sends) only with ``resend``, which a venue
      may use only if it rejects a reused client id permanently (Alpaca). Venues that forget ids once an order is
      closed (Binance, OKX; ccxt venues in general) pass ``resend=False`` and get ``OrderStateUnknown``: a
      filled order is not always visible to the lookup yet, and a re-send would fill twice."""
    for attempt in range(1, attempts + 1):
        try:
            return send()
        except Exception as e:
            dup = duplicate(e)
            if not (dup or transient(e)):
                raise
            try:
                found = lookup()
            except Exception as lookup_error:
                if resend or dup:
                    raise e from lookup_error
                raise OrderStateUnknown(client_id or '?', e) from e
            if found:
                return found
            if dup:
                raise
            if not resend:
                raise OrderStateUnknown(client_id or '?', e) from e
            if attempt == attempts:
                raise
    raise OrderStateUnknown(client_id or '?', RuntimeError('exhausted attempts without order state'))


# ------------------------------------------------------------------ registry

# venue id -> (default env, environment variables holding its test credentials)
CREDENTIALS: dict[str, tuple[str, tuple[str, ...]]] = {
    'alpaca': ('paper', ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET')),
    'kalshi': ('demo', ('KALSHI_DEMO_CREDENTIALS_JSON',)),
    'kalshi-perps': ('demo', ('KALSHI_DEMO_CREDENTIALS_JSON',)),
    'bybit': ('demo', ('BYBIT_DEMO_KEY', 'BYBIT_DEMO_SECRET')),
    'okx': ('demo', ('OKX_DEMO_KEY', 'OKX_DEMO_SECRET', 'OKX_DEMO_PASSPHRASE')),
    'binance': ('testnet', ('BINANCE_TESTNET_KEY', 'BINANCE_TESTNET_PRIVATE_KEY')),  # spot testnet, Ed25519 PEM
    'binanceusdm': ('testnet', ()),  # public data only: ccxt refuses private calls on the futures testnet
}


def missing_credentials(venue_id: str) -> list[str]:
    return [v for v in CREDENTIALS[venue_id][1] if not os.environ.get(v)]


def get(venue_id: str, env: str | None = None, **kwargs) -> Venue:
    """The adapter for ``venue_id`` in its test environment (``CREDENTIALS``). ``env='live'`` gives a
    read-only instance without keys (ccxt venues: mainnet public data; Kalshi: the production
    market-data key)."""
    if venue_id not in CREDENTIALS:
        raise KeyError(f'unknown venue {venue_id!r}; known: {", ".join(CREDENTIALS)}')
    default, names = CREDENTIALS[venue_id]
    env = env or default
    if env not in ENVS:
        raise ValueError(f'env must be one of {ENVS}')
    if venue_id == 'alpaca':
        from lab.venues.alpaca import AlpacaVenue
        return AlpacaVenue(env=env, **kwargs)
    if venue_id == 'kalshi':
        from lab.venues.kalshi import KalshiVenue
        return KalshiVenue(env=env, **kwargs)
    if venue_id == 'kalshi-perps':
        from lab.venues.kalshi import KalshiPerpsVenue
        return KalshiPerpsVenue(env=env, **kwargs)
    from lab.venues.ccxt_venue import CcxtVenue
    keys = {} if env == 'live' else dict(zip(('apiKey', 'secret', 'password'), (os.environ.get(n, '') for n in names)))
    return CcxtVenue(venue_id, env=env, keys=keys, **kwargs)
