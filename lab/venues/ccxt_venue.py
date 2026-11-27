"""One ccxt adapter for the crypto venues in docs/architecture/venues.md phase 1.

| venue | test env | how ccxt reaches it | private (orders, balance) |
|---|---|---|---|
| ``bybit`` | demo trading (mainnet prices, own matching) | ``enable_demo_trading(True)`` -> api-demo.bybit.com | yes |
| ``okx`` | demo trading | ``set_sandbox_mode(True)`` -> header ``x-simulated-trading: 1`` | yes |
| ``binance`` | spot testnet (own thin books) | ``set_sandbox_mode(True)`` -> testnet.binance.vision | yes, Ed25519 key |
| ``binanceusdm`` | USD-M futures testnet | ``set_sandbox_mode(True)`` -> testnet.binancefuture.com | no: public data only |

ccxt 4.5.84 raises ``NotSupported`` for private calls on the futures testnet (Binance moved futures testing to
demo trading), so ``binanceusdm`` has no keys and its account and order methods raise ``Unsupported``. The spot
testnet signs with an Ed25519 key: ccxt's binance signer takes the PKCS8 PEM as the secret (``eddsa``).

Before any order or cancel the client must point at the test host (every API URL on it, or OKX's
simulated-trading header): an injected or mis-built client is refused, not trusted.

``env='live'`` builds the mainnet client *without keys*: public data only (signals and cost estimates
come from mainnet, see docs/architecture/venues.md), and the order methods refuse it anyway.

Memory: loading every market on four exchanges once cost about 130 MB, so the adapter loads only the
market type it trades (``kind``: perp or spot) and caches that market metadata on disk under
``data/cache/venues/`` for ``MARKETS_TTL``; later processes read the file instead of the API.

``place`` never re-sends on its own. After a network error or timeout (including the Bybit and Binance server replies
whose execution state is unknown, ``UNCERTAIN_REPLIES``), or a duplicate-client-id reply, it looks
the order up among open and recent closed orders by ``clientOrderId`` and adopts it; if the order is not found,
or the lookup fails, it raises ``OrderStateUnknown`` with the client id. These exchanges reject a reused client id
only while the first order is open (Binance, OKX) or not reliably at all, so a blind re-send could fill twice.
``client_id(seed)`` formats an id each exchange accepts. Fees are each exchange's published base tier
(``EXCHANGES[...]['fees']``, read on ``FEES_AS_OF``).

Order status (``_status``): ``filled`` only when the whole amount filled. ccxt calls an order ``closed`` once it is done,
including a Bybit spot order that filled in part and was then cancelled (``PartiallyFilledCanceled``), so that raw
status is read first and otherwise the filled quantity is compared with the amount. (For a quote-sized Bybit spot market
buy ccxt infers the base amount from the fill, so there the amount proves nothing and only the raw status tells.) An
order that is done with part of it filled is ``canceled`` (``expired`` when the venue expired it) with the filled part
in ``filled_qty`` and its ``avg_price``, as the Alpaca and Kalshi adapters report it; ``partially_filled`` stays for an
order that is still working.

ccxt is in requirements.txt (pinned, since the OKX demo perps job, ``lab.trading.perps``) but imported lazily, only
in ``build_exchange``: a process that never builds a ccxt venue never pays its memory (see CHANGELOG).
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from lab.venues import stats as venue_stats
from lab.paths import REPO as ROOT

from lab.venues import Bar, Book, FeeModel, Fill, FundingRate, Instrument, LiveTradingRefused, Order, OrderRequest, PageFull, Position, Quote, Unsupported, check_params, make_client_id, place_idempotent, refuse_live

CACHE_DIR = Path(os.environ.get('LAB_CACHE', ROOT / 'data' / 'cache')) / 'venues'  # as lab.data.loaders.CACHE
BASELINE_DIR = Path(os.environ.get('LAB_VENUES_DIR', ROOT / 'data' / 'venues'))  # git-ignored (data/)
MARKETS_TTL = 24 * 3600  # seconds
CCXT_VERSION = '4.5.91'
# The day the base-tier fees below were last read from each exchange's published schedule. The readiness check
# (lab.marketdata.fills ``fees_known``) fails FEES_MAX_AGE_DAYS later; to refresh, re-read the four pages, update
# ``fees``/``fee_source`` where a rate changed, and move this date (tests.test_marketdata pins the warning lead).
# Read 2026-11-12 (all rates unchanged since 2026-09-25):
#   Bybit   https://www.bybit.com/en/help-center/article/Trading-Fee-Structure (page updated 2026-11-05): VIP 0 spot
#           0.1000%/0.1000%, perpetual & futures 0.0200% maker / 0.0550% taker.
#   OKX     https://www.okx.com/fees (its fee-table data, Regular user): spot 0.080%/0.100%, futures and perpetual
#           0.020%/0.050%.
#   Binance https://www.binance.com/en/fee/schedule: Regular User spot 0.100%/0.100% (without BNB);
#           https://www.binance.com/en/support/faq/360033544231 (updated 2026-05-01): USD-M Regular User 0.02%/0.05%.
FEES_AS_OF = date(2026, 11, 12)

# venue -> test env, how to switch to it, ccxt fetchMarkets types per kind, and published base-tier fees (maker, taker bp)
EXCHANGES: dict[str, dict[str, Any]] = {
    'bybit': {'env': 'demo', 'mode': 'demo', 'types': {'perp': ['linear'], 'spot': ['spot']}, 'seeded': True,
              'fees': {'perp': (2.0, 5.5), 'spot': (10.0, 10.0)}, 'settle': 'USDT',
              'fee_source': 'Bybit VIP 0: derivatives 0.02%/0.055%, spot 0.1%/0.1%'},
    'okx': {'env': 'demo', 'mode': 'sandbox', 'types': {'perp': ['swap'], 'spot': ['spot']},
            'fees': {'perp': (2.0, 5.0), 'spot': (8.0, 10.0)}, 'settle': 'USDT',
            'fee_source': 'OKX Regular user: perpetual swaps 0.02%/0.05%, spot 0.08%/0.10%'},
    'binance': {'env': 'testnet', 'mode': 'sandbox', 'types': {'spot': ['spot']}, 'kind': 'spot', 'seeded': True,
                'fees': {'spot': (10.0, 10.0)}, 'settle': 'USDT',
                'fee_source': 'Binance spot regular VIP 0: 0.1%/0.1% (no BNB discount)'},
    'binanceusdm': {'env': 'testnet', 'mode': 'sandbox', 'types': {'perp': ['linear']}, 'private': False,
                    'fees': {'perp': (2.0, 5.0)}, 'settle': 'USDT',
                    'fee_source': 'Binance USD-M futures regular VIP 0: 0.02%/0.05% (no BNB discount)'},
}
# What each exchange accepts as a client order id (checked before sending: a rejected id is not idempotent),
# its maximum length, and whether ``client_id`` must use letters and digits only
CLIENT_ID = {'bybit': (re.compile(r'[A-Za-z0-9_-]{1,36}'), 36, False),
             'okx': (re.compile(r'[A-Za-z0-9]{1,32}'), 32, True),
             'binance': (re.compile(r'[.A-Z:/a-z0-9_-]{1,36}'), 36, False),
             'binanceusdm': (re.compile(r'[.A-Z:/a-z0-9_-]{1,36}'), 36, False)}
# Every API URL of a test-env client must contain one of these (OKX demo uses the mainnet host plus a header)
TEST_HOSTS = {'bybit': ('api-demo.',), 'binance': ('testnet.binance.vision', 'testnet.binancefuture.com'),
              'binanceusdm': ('testnet.binance.vision', 'testnet.binancefuture.com')}
DEFAULT_SYMBOL = {'perp': 'BTC/USDT:USDT', 'spot': 'BTC/USDT'}
TICKER_BATCH = 100              # symbols per fetch_tickers request (a longer URL fails on Binance)
MIN_SPOT_POSITION_USD = 10.0    # smaller spot balances are dust or testnet seed, not positions
STABLECOINS = frozenset({'USDT', 'USDC', 'FDUSD', 'BUSD', 'TUSD', 'DAI', 'USDP', 'USDE', 'PYUSD', 'USD1'})
STATUS = {'open': 'open', 'canceled': 'canceled', 'cancelled': 'canceled', 'expired': 'expired', 'rejected': 'rejected'}
TIF = {'gtc': 'GTC', 'ioc': 'IOC', 'fok': 'FOK'}
# ccxt exception classes, by name so this module needs no ccxt import to classify them
TRANSIENT = {'NetworkError', 'RequestTimeout', 'ExchangeNotAvailable', 'OnMaintenance', 'DDoSProtection', 'RateLimitExceeded'}
DUPLICATE = {'DuplicateOrderId'}
# ccxt 4.5.84 maps these Bybit replies to generic ExchangeError, not NetworkError:
# 5004 Server Timeout; 10016 System error; 170032 Network error. A submit may have
# succeeded. Other ExchangeError codes include known refusals, so do not use words
# such as "system"/"network" or broaden the generic class across venues.
BYBIT_UNCERTAIN_ORDER_CODES = {'5004', '10016', '170032'}
# Binance (spot and USD-M) documents these as "execution status unknown": -1006 "An unexpected response was received
# from the message bus", -1001 "Internal error; unable to process your request" and -1007 "Timeout waiting for
# response from backend server". ccxt 4.5.84 raises OperationFailed for -1006 and -1001 (neither a NetworkError nor
# an ExchangeError; BadResponse or ExchangeError on other Binance APIs) and RequestTimeout for -1007 on spot, so
# without this table an order that may have executed would be treated as refused and never looked up.
BINANCE_UNCERTAIN_ORDER_CODES = {'-1001', '-1006', '-1007'}
# venue -> (exact ccxt exception class names that carry such a reply, the reply's code fields in ccxt's order of
# precedence, the codes). The class is matched exactly, so typed rejections (InvalidOrder, InsufficientFunds, ...)
# keep their meaning whatever their text says.
UNCERTAIN_REPLIES = {
    'bybit': (frozenset({'ExchangeError'}), ('ret_code', 'retCode'), BYBIT_UNCERTAIN_ORDER_CODES),
    'binance': (frozenset({'OperationFailed', 'BadResponse', 'ExchangeError'}), ('code',), BINANCE_UNCERTAIN_ORDER_CODES),
    'binanceusdm': (frozenset({'OperationFailed', 'BadResponse', 'ExchangeError'}), ('code',), BINANCE_UNCERTAIN_ORDER_CODES),
}


def _names(e: Exception) -> set[str]:
    return {c.__name__ for c in type(e).__mro__}


def _transient(e: Exception) -> bool:
    return bool(_names(e) & TRANSIENT) or isinstance(e, (TimeoutError, ConnectionError))


# ccxt's funding-history ``amount`` per venue, turned into "positive = received": OKX passes ``balChg`` (the balance
# change, positive when received), Bybit passes ``execFee`` (a fee, positive when paid).
FUNDING_SIGN = {'okx': 1, 'bybit': -1}
# Bybit's execution list answers at most 7 days from startTime (v5 /execution/list): a longer read walks the window (#2711)
FUNDING_WINDOW_MS = {'bybit': 7 * 86400 * 1000}

READ_ATTEMPTS = 3
READ_BACKOFF_S = 1.0
# ccxt's read calls: its unified reads and the raw HTTP GETs of its implicit API. The OKX account reads go raw
# (``private_get_account_balance``, ``_positions``, ``_config``) and one unretried 503 there failed the hedge (#2220).
READ_PREFIXES = ('fetch_', 'private_get_', 'public_get_')


def retry_reads(ex, attempts: int = READ_ATTEMPTS, backoff: float = READ_BACKOFF_S):
    """Wrap ``ex``'s read calls (``load_markets``, ``fetch_*`` and the implicit API's raw GETs, ``READ_PREFIXES``;
    never an order call, which is a POST) so a transient error (``RateLimitExceeded``, a timeout, a 503, ...) is
    retried with backoff (``backoff`` x 2^n seconds) before it reaches the caller as a failure. A non-transient error,
    or the last attempt's, is raised unchanged. Reads only: nothing here sends, cancels or sizes an order. Each attempt
    is timed into ``lab.venues.stats`` under ``ex.id`` (``_note_read``, which never raises), #2261."""
    def wrap(fn):
        def call(*a, **k):
            for n in range(attempts):
                started = time.monotonic()
                try:
                    out = fn(*a, **k)
                except Exception as e:  # noqa: BLE001 - classified below; anything not transient is re-raised as it was
                    _note_read(ex, time.monotonic() - started, e)
                    if n + 1 >= attempts or not _transient(e):
                        raise
                    time.sleep(backoff * 2 ** n)
                else:
                    _note_read(ex, time.monotonic() - started, None)
                    return out
        call.__dict__['__wrapped__'] = fn
        return call
    for name in dir(ex):
        if (name == 'load_markets' or name.startswith(READ_PREFIXES)) and callable(getattr(ex, name, None)) \
                and not hasattr(getattr(ex, name), '__wrapped__'):
            setattr(ex, name, wrap(getattr(ex, name)))
    return ex


def _note_read(ex, seconds: float, error: Exception | None) -> None:
    """One read attempt of ``ex`` into ``lab.venues.stats`` (``basis: request``). Never raises: the count is a reading
    and can never change the read's result, its retries or its error."""
    try:
        venue_stats.note(str(ex.id), seconds, type(error).__name__ if error is not None else None,
                         str(error)[:200] if error is not None else '', basis='request')
    except Exception:  # noqa: BLE001, S110 - a recorder fault is never the read's failure
        pass


def _reply(venue: str, text: str):
    """The JSON reply body in a ccxt error message ``'<venue> ' + body``, or None. ccxt may append its own text after
    the body (Bybit adds a whitelist hint, ``ccxt/bybit.py`` handle_errors), so only the leading JSON value is read."""
    prefix = venue + ' '
    if not text.startswith(prefix):
        return None
    try:
        # json.loads skipped leading JSON whitespace too; raw_decode does not, so strip exactly that set first
        return json.JSONDecoder().raw_decode(text[len(prefix):].lstrip(' \t\n\r'))[0]
    except ValueError:
        return None


def _order_uncertain(venue: str, e: Exception) -> bool:
    if _transient(e):
        return True
    # Keep typed rejections (InvalidOrder, InsufficientFunds, etc.) unchanged even
    # though their MRO includes ExchangeError. Match the pinned REST formatters,
    # which raise <class>('<venue> ' + JSON response body).
    spec = UNCERTAIN_REPLIES.get(venue)
    if spec is None or type(e).__name__ not in spec[0]:
        return False
    response = _reply(venue, str(e))
    if not isinstance(response, dict):
        return False
    # Match ccxt.safe_string(_2): only nonempty strings and exact int/float values
    # take precedence; empty/nonprimitive legacy values fall back to the next field.
    # Never search nested result fields, messages or client IDs for a code.
    for key in spec[1]:
        code = response.get(key)
        if (type(code) is str and code != '') or type(code) in (int, float):
            return str(code) in spec[2]
    return False


def _duplicate(e: Exception) -> bool:
    text = str(e).lower()
    return bool(_names(e) & DUPLICATE) or ('client' in text and ('duplicate' in text or 'already exist' in text or 'must be unique' in text))


def _iso(ms) -> str | None:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat() if ms else None


def _num(v) -> float | None:
    return float(v) if v not in (None, '') else None


DONE = frozenset({'closed', 'canceled', 'cancelled', 'expired', 'rejected'})  # ccxt statuses of an order that is over
# The venue's own status (in ccxt's ``info``) saying the order filled in part and the rest was cancelled: Bybit V5
# ``orderStatus`` PartiallyFilledCanceled (v3 spot PARTIALLY_FILLED_CANCELLED). ccxt parses it as ``closed``, and for a
# quote-sized spot market buy (``marketUnit`` quoteCoin, or absent on a Buy) it infers the amount as filled + remaining,
# where Bybit leaves 0, so the amount equals the filled part. The raw status therefore wins over the amount comparison.
RAW_PARTIAL_CANCELLED = {'orderStatus': frozenset({'PartiallyFilledCanceled', 'PARTIALLY_FILLED_CANCELLED'})}


def _raw_partial_cancelled(o: dict) -> bool:
    info = o.get('info')
    return isinstance(info, dict) and any(info.get(k) in v for k, v in RAW_PARTIAL_CANCELLED.items())


def _status(o: dict, filled: float, amount: float | None) -> str:
    """The normalised status of a ccxt order (module docstring, "Order status").

    * The venue's raw partial-then-cancel status (``RAW_PARTIAL_CANCELLED``) is ``canceled``, whatever the amounts say.
    * ccxt ``closed`` is ``filled`` only when ``filled`` reaches the amount (with no amount at all, when something
      filled); otherwise its rest was cancelled: ``canceled``. ``remaining`` is never used (Bybit leaves 0 after a cancel).
    * ccxt ``canceled`` / ``expired`` stay so, with any filled part in ``filled_qty``: never promoted to ``filled`` by an
      amount comparison, since ccxt may have inferred the amount from the fill.
    * ``rejected`` only if nothing filled; a refused order with a filled part is ``canceled``."""
    status = o.get('status')
    if _raw_partial_cancelled(o):
        return 'canceled'
    if status == 'open':
        return 'partially_filled' if filled > 0 else 'open'
    if status not in DONE:
        return STATUS.get(status or '', 'open')
    if status == 'closed':
        if amount is not None and amount > 0:
            full = filled > 0 and (filled >= amount or math.isclose(filled, amount, rel_tol=1e-9))
        else:
            full = filled > 0
        return 'filled' if full else 'canceled'
    if status == 'rejected' and filled > 0:
        return 'canceled'
    return STATUS[status]


def _parsed(rows: list) -> list[Order]:
    """The rows that parse as orders (a full page's, for ``PageFull``: one malformed row never hides the error)."""
    out = []
    for o in rows:
        try:
            out.append(_order(o))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _order(o: dict, recovered: bool = False) -> Order:
    filled = float(o.get('filled') or 0)
    amount = o.get('amount')
    status = _status(o, filled, _num(amount))
    return Order(id=o.get('id'), client_id=o.get('clientOrderId'), symbol=o['symbol'], side=o['side'], status=status,
                 qty=float(amount) if amount is not None else None, filled_qty=filled,
                 avg_price=float(o['average']) if o.get('average') else None, type=o.get('type'),
                 limit_price=float(o['price']) if o.get('price') and o.get('type') == 'limit' else None,
                 ts=o.get('datetime') or _iso(o.get('timestamp')), recovered=recovered, raw=o)


def _urls(x) -> list[str]:
    if isinstance(x, dict):
        return [u for v in x.values() for u in _urls(v)]
    return [x] if isinstance(x, str) else []


def on_test_host(venue: str, ex) -> bool:
    """Whether a ccxt client talks to the venue's test environment only."""
    if venue == 'okx':
        return (getattr(ex, 'headers', None) or {}).get('x-simulated-trading') == '1'
    urls = _urls((getattr(ex, 'urls', None) or {}).get('api'))
    return bool(urls) and all(any(h in u for h in TEST_HOSTS[venue]) for u in urls)


def _secret(value: str) -> str:
    """A PEM pasted into a service variable often arrives with literal backslash-n: restore the newlines."""
    if 'PRIVATE KEY' not in value:
        return value
    return value.replace('\\n', '\n').strip() + '\n'


OKX_LEVELS = {'1': 'Spot', '2': 'Spot and futures', '3': 'Multi-currency margin', '4': 'Portfolio margin'}


def _okx_data(resp: dict) -> list[dict]:
    """The ``data`` of an OKX v5 reply, or its error (``code`` != '0') as an exception."""
    if str(resp.get('code', '0')) != '0':
        raise RuntimeError(f"okx {resp.get('code')}: {resp.get('msg')}")
    return resp.get('data') or [{}]


def _kind(m: dict) -> str:
    if m.get('swap'):
        return 'perp'
    if m.get('future'):
        return 'future'
    if m.get('option'):
        return 'option'
    return 'spot'


def _contract_size(m: dict, kind: str) -> float | None:
    """Base units per contract: ccxt's ``contractSize`` (OKX ``ctVal``, Bybit 1). 1 for spot. A derivative whose market
    lists no contract size gets None, never a guessed 1 (``lab.trading.perps`` then leaves it out, and its fills record no size)."""
    size = m.get('contractSize')
    if size not in (None, '', 0) and isinstance(size, (int, float, str)):
        return float(size)
    return 1.0 if kind == 'spot' else None


def build_exchange(venue: str, env: str, kind: str, keys: dict | None = None):
    """A ccxt client pointed at the venue's test environment (or mainnet, keyless, for env='live'),
    restricted to the market types ``kind`` needs."""
    try:
        import ccxt
    except ImportError as e:
        raise ImportError(f'ccxt is not installed (not in requirements.txt): pip install ccxt=={CCXT_VERSION}') from e
    spec = EXCHANGES[venue]
    config = {'enableRateLimit': True, 'options': {'defaultType': 'swap' if kind == 'perp' else 'spot'}}
    if env != 'live' and spec.get('private', True):
        config.update({k: _secret(v) if k == 'secret' else v for k, v in (keys or {}).items() if v})
    ex = getattr(ccxt, venue)(config)
    fm = ex.options.get('fetchMarkets')
    ex.options['fetchMarkets'] = {**(fm if isinstance(fm, dict) else {}), 'types': spec['types'][kind]}
    if env != 'live':
        if spec['mode'] == 'demo':
            ex.enable_demo_trading(True)
        else:
            ex.set_sandbox_mode(True)
    return ex


class BaselineError(RuntimeError):
    """A recorded baseline cannot be trusted; never silently replace it."""


class CcxtVenue:
    def __init__(self, venue: str, env: str | None = None, kind: str | None = None, keys: dict | None = None,
                 exchange=None, cache_dir: Path | None = None, baseline_dir: Path | None = None):
        if venue not in EXCHANGES:
            raise KeyError(f'unknown ccxt venue {venue!r}; known: {", ".join(EXCHANGES)}')
        spec = EXCHANGES[venue]
        env = env or spec['env']
        kind = kind or spec.get('kind', 'perp')
        if env not in (spec['env'], 'live'):
            raise ValueError(f"{venue}: env is {spec['env']!r} (test) or 'live' (read-only public data)")
        if kind not in spec['types']:
            raise ValueError(f'{venue}: kind is one of {sorted(spec["types"])}')
        self.id, self.env, self.kind, self.spec = venue, env, kind, spec
        self.private = spec.get('private', True)
        self._keys = {} if env == 'live' or not self.private else {k: v for k, v in (keys or {}).items() if v}
        self.ex = exchange if exchange is not None else retry_reads(build_exchange(venue, env, kind, self._keys))
        self.cache_dir = Path(cache_dir) if cache_dir else CACHE_DIR
        self.baseline_dir = Path(baseline_dir) if baseline_dir else BASELINE_DIR
        self._loaded = False

    @property
    def configured(self) -> bool:
        need = ('apiKey', 'secret', 'password') if self.id == 'okx' else ('apiKey', 'secret')
        return self.env != 'live' and self.private and all(self._keys.get(k) for k in need)

    def client_id(self, seed: str | None = None) -> str:
        pattern, max_len, alnum = CLIENT_ID[self.id]
        return make_client_id(seed, pattern, max_len, alnum)

    def _private(self) -> None:
        if not self.private:
            raise Unsupported(f'{self.id} {self.env}: public data only (ccxt refuses private calls on the futures testnet)')

    def _trading_client(self, what: str) -> None:
        """Order methods run only on a test env, on a venue with private access, through a test-host client."""
        refuse_live(self.env, what)
        self._private()
        if not on_test_host(self.id, self.ex):
            raise LiveTradingRefused(f'{what} refused: the {self.id} client does not point at its {self.env} host')

    # -------------------------------------------------------------- market metadata (cached on disk)
    @property
    def cache_file(self) -> Path:
        return self.cache_dir / f'{self.id}-{self.env}-{self.kind}.json'

    def markets(self) -> dict:
        if self._loaded:
            return self.ex.markets
        path = self.cache_file
        if path.exists() and time.time() - path.stat().st_mtime < MARKETS_TTL:
            try:
                cached = json.loads(path.read_text())
            except ValueError:
                cached = None
            if (isinstance(cached, dict) and cached
                    and all(isinstance(m, dict) and isinstance(m.get('symbol'), str) and 'id' in m for m in cached.values())):
                self.ex.set_markets(list(cached.values()))
                self._loaded = True
                return self.ex.markets
            # unreadable, or not a market map: treat as missing and reload from the exchange
        markets = self.ex.load_markets()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(markets, default=str))
        tmp.replace(path)
        self._loaded = True
        return markets

    def instruments(self, kind: str | None = None) -> list[Instrument]:
        out = []
        for m in self.markets().values():
            k = _kind(m)
            if kind and k != kind:
                continue
            prec, lim = m.get('precision') or {}, m.get('limits') or {}
            out.append(Instrument(self.id, m['symbol'], k, base=m.get('base'), quote=m.get('quote'), active=m.get('active') is not False,
                                  tick_size=prec.get('price'), lot_size=prec.get('amount'), min_qty=(lim.get('amount') or {}).get('min'),
                                  min_notional=(lim.get('cost') or {}).get('min'), contract_size=_contract_size(m, k),
                                  settle=m.get('settle'), expiry=m.get('expiryDatetime'), venue_symbol=m.get('id')))
        return out

    def fee_model(self, symbol: str | None = None) -> FeeModel:
        kind = self.kind
        if symbol and symbol in (self.ex.markets or {}):
            kind = _kind(self.ex.markets[symbol])
        maker, taker = self.spec['fees'].get(kind, self.spec['fees'][self.kind])
        return FeeModel(self.id, FEES_AS_OF, maker, taker, source=self.spec['fee_source'])

    # -------------------------------------------------------------- account
    def equity(self) -> float:
        """Account value in USD(T). OKX: ``totalEq`` of /account/balance (ccxt's fetch_balance also calls a funding
        endpoint that demo trading refuses with 50038). Perp venues: the settle-currency total. Spot venues: the quote
        balance plus ``positions()`` at their last price; on a pre-seeded test account (``seeded``) those are the
        coins held beyond the registered baseline, so coins the venue credited are never equity (#3009: the crypto
        sleeves' capital and daily-loss base). A seeded account without a baseline raises before any fetch (never
        the seeded sum); no read creates one."""
        self._private()
        if self.id == 'okx':
            return float(_okx_data(self.ex.private_get_account_balance())[0].get('totalEq') or 0.0)
        if self.seeded:
            self._required_baseline()
        cash = float(self._balances().get(self.spec['settle']) or 0.0)
        if self.kind != 'spot':
            return cash
        return cash + sum(float(p.market_value or 0.0) for p in self.positions())

    def _balances(self) -> dict[str, float]:
        """Total balance per asset. Reads never register or replace a baseline."""
        return {c: float(q) for c, q in (self.ex.fetch_balance().get('total') or {}).items() if q is not None}

    def free_balance(self, coin: str) -> float | None:
        """The coin's free (sellable) balance, None when the venue does not report one. Read-only."""
        self._private()
        free = (self.ex.fetch_balance().get('free') or {}).get(coin)
        return float(free) if free is not None else None

    def last_trade(self, symbol: str) -> tuple[float, str | None] | None:
        """The venue's last public trade of ``symbol``: ``(price, time)``, None when it reports none. Read-only; the
        stale-quote guard uses the trade's own time where a ticker carries only the server's."""
        self.markets()
        trades = self.ex.fetch_trades(symbol, None, 1) or []
        if not trades:
            return None
        t = trades[-1]
        return float(t['price']), t.get('datetime') or _iso(t.get('timestamp'))

    def _prices(self, coins) -> dict[str, float]:
        """coin -> last price in the quote currency, for coins with a ``<coin>/USDT`` market (the quote itself is 1).
        Prices are fetched ``TICKER_BATCH`` symbols per request: the Binance spot testnet seeds ~500 assets, and one
        request naming them all fails (URL too long)."""
        quote = self.spec['settle']
        markets = self.markets()
        coins = set(coins)
        out = {quote: 1.0} if quote in coins else {}
        symbols = sorted(f'{c}/{quote}' for c in coins if c != quote and f'{c}/{quote}' in markets)
        for i in range(0, len(symbols), TICKER_BATCH):
            for sym, t in (self.ex.fetch_tickers(symbols[i:i + TICKER_BATCH]) or {}).items():
                if t and t.get('last') is not None:
                    out[sym.split('/')[0]] = float(t['last'])
        return out

    # -------------------------------------------------------------- baseline of a pre-seeded test account
    @property
    def seeded(self) -> bool:
        """A test account the venue pre-funds with assets nobody bought (Binance spot testnet: ~460 sizeable balances;
        Bybit demo: BTC, USDC and others), so its positions and equity are read against a registered baseline."""
        return bool(self.spec.get('seeded')) and self.env != 'live' and self.kind == 'spot'

    @property
    def baseline_file(self) -> Path:
        return self.baseline_dir / f'{self.id}-{self.env}-baseline.json'

    def _validate_baseline(self, doc: dict) -> dict:
        if not isinstance(doc, dict) or doc.get('venue') != self.id or doc.get('env') != self.env:
            raise BaselineError('baseline identity is invalid')
        try:
            at = datetime.fromisoformat(doc['at'])
            if at.utcoffset() is None:
                raise ValueError('missing timezone')
        except (KeyError, TypeError, ValueError):
            raise BaselineError('baseline timestamp is invalid') from None
        if 'registration' in doc and doc['registration'] not in ('explicit_register', 'explicit_reset'):
            raise BaselineError('baseline registration provenance is invalid')
        balances = doc.get('balances')
        if not isinstance(balances, dict):
            raise BaselineError('baseline balances are invalid')
        for asset, qty in balances.items():
            try:
                valid = (isinstance(asset, str) and bool(asset.strip()) and
                         type(qty) in (int, float) and math.isfinite(qty) and qty >= 0)
            except OverflowError:
                valid = False
            if not valid:
                raise BaselineError('baseline asset or quantity is invalid')
        return doc

    def baseline(self) -> dict | None:
        """Validated recorded baseline, or None only when no file exists. Failures never reset it."""
        try:
            # A dangling symlink is a broken record, not an absent baseline.
            text = self.baseline_file.read_text()
        except FileNotFoundError:
            if self.baseline_file.is_symlink():
                raise BaselineError('baseline file is unreadable') from None
            return None
        except (OSError, UnicodeError):
            raise BaselineError('baseline file is unreadable') from None
        try:
            doc = json.loads(text)
        except ValueError:
            raise BaselineError('baseline file is invalid JSON') from None
        return self._validate_baseline(doc)

    def _required_baseline(self) -> dict:
        doc = self.baseline()
        if doc is None:
            raise BaselineError('baseline missing: review then run: '
                                f'python -m lab.venues check {self.id} --register-baseline')
        return doc

    def _write_baseline(self, totals: dict[str, float], *, replace: bool = True,
                        registration: str | None = None) -> dict:
        doc = {'venue': self.id, 'env': self.env, 'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
               'balances': dict(totals)}
        if registration is not None:
            doc['registration'] = registration
        self._validate_baseline(doc)  # validate zero/False/NaN too, before dropping zero balances
        doc['balances'] = {c: q for c, q in sorted(totals.items()) if q}
        path = self.baseline_file
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
                tmp = Path(stream.name)
                json.dump(doc, stream, indent=0, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            if replace:
                os.replace(tmp, path)
            else:
                try:
                    os.link(tmp, path)  # explicit initial registration cannot overwrite a concurrent writer
                except FileExistsError as e:
                    winner = self.baseline()
                    if winner is None:
                        raise BaselineError('baseline changed during registration') from e
                    return winner
            if os.name != 'nt':
                directory = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return doc

    def register_baseline(self) -> dict:
        """Explicit create-only registration; preserve a valid existing document without any account read.

        Legacy records have unknown registration provenance. Never migrate them or repair invalid records
        here; only an explicit reset may replace a recorded baseline.
        """
        self._private()
        if not self.seeded:
            raise Unsupported(f'{self.id} {self.env}: not a pre-seeded account, no baseline')
        existing = self.baseline()
        if existing is not None:
            return existing
        return self._write_baseline(self._balances(), replace=False, registration='explicit_register')

    def reset_baseline(self) -> dict:
        """Explicitly replace the baseline with current balances (the CLI's ``--reset-baseline``)."""
        self._private()
        if not self.seeded:
            raise Unsupported(f'{self.id} {self.env}: not a pre-seeded account, no baseline')
        return self._write_baseline(self._balances(), registration='explicit_reset')

    def _deltas(self, totals: dict[str, float], baseline: dict) -> dict[str, float]:
        base = baseline['balances']
        return {c: totals.get(c, 0.0) - float(base.get(c) or 0.0) for c in set(totals) | set(base)
                if abs(totals.get(c, 0.0) - float(base.get(c) or 0.0)) > 1e-12}

    def equity_vs_baseline(self) -> float | None:
        """P&L since the baseline of a pre-seeded account: each asset's change in quantity, valued at today's price
        (the quote at 1; assets without a USDT market are not counted). None for non-seeded venues;
        an absent or invalid seeded-account baseline raises before balance or ticker reads."""
        self._private()
        if not self.seeded:
            return None
        baseline = self._required_baseline()
        deltas = self._deltas(self._balances(), baseline)
        prices = self._prices(deltas)
        return sum(q * prices[c] for c, q in deltas.items() if c in prices)

    def positions(self) -> list[Position]:
        self._private()
        quote = self.spec['settle']
        if self.id == 'okx':
            return self._okx_positions()
        if self.kind == 'spot':
            # Rule: a spot position is a coin other than the quote currency and the stablecoins, with a USDT market,
            # whose value at its last price is at least MIN_SPOT_POSITION_USD. On a pre-seeded test account
            # (``seeded``) the quantity is the balance minus the baseline, so the venue's seed is not a position
            # and a sale of seeded coins shows as a negative quantity.
            baseline = self._required_baseline() if self.seeded else None
            totals = self._balances()
            qty = self._deltas(totals, baseline) if (self.seeded and baseline is not None) else totals
            qty = {c: q for c, q in qty.items() if c != quote and c not in STABLECOINS and q}
            prices = self._prices(qty)
            return [Position(f'{c}/{quote}', q, 'spot', market_value=q * prices[c],
                             raw={'currency': c, 'qty': q, 'total': totals.get(c, 0.0), 'last': prices[c]})
                    for c, q in sorted(qty.items()) if c in prices and abs(q * prices[c]) >= MIN_SPOT_POSITION_USD]
        out = []
        for p in self.ex.fetch_positions():
            n = float(p.get('contracts') or 0)
            if not n:
                continue
            signed = -abs(n) if p.get('side') == 'short' else abs(n)
            out.append(Position(p['symbol'], signed, 'perp', avg_price=p.get('entryPrice'),
                                market_value=p.get('notional'), unrealized_pnl=p.get('unrealizedPnl'), raw=p))
        return out

    def _okx_positions(self) -> list[Position]:
        """OKX from its account endpoints: perps from /account/positions (net mode: ``pos`` is signed; long/short
        mode: the ``posSide`` gives the sign), spot from the non-USDT balances of /account/balance."""
        quote = self.spec['settle']
        if self.kind == 'spot':
            details = _okx_data(self.ex.private_get_account_balance())[0].get('details') or []
            return [Position(f"{d['ccy']}/{quote}", float(d.get('eq') or d.get('cashBal') or 0), 'spot', raw=d)
                    for d in details if d.get('ccy') != quote and float(d.get('eq') or d.get('cashBal') or 0)]
        by_id = {m['id']: sym for sym, m in self.markets().items()}
        out = []
        for p in _okx_data(self.ex.private_get_account_positions({'instType': 'SWAP'})):
            n = float(p.get('pos') or 0)
            if not n:
                continue
            if p.get('posSide') == 'short':
                n = -abs(n)
            num = lambda k: float(p[k]) if p.get(k) not in (None, '') else None
            out.append(Position(by_id.get(p['instId'], p['instId']), n, 'perp', avg_price=num('avgPx'),
                                market_value=num('notionalUsd'), unrealized_pnl=num('upl'), raw=p))
        return out

    def account_info(self) -> dict:
        """Venue account settings that decide what can trade. OKX: ``acctLv`` 1 is Spot mode; perps need 2
        (Spot and futures) or higher, which the user switches in the OKX demo settings."""
        self._private()
        if self.id == 'bybit':
            return self._bybit_account_info()
        if self.id != 'okx':
            return {}
        c = _okx_data(self.ex.private_get_account_config())[0]
        level = str(c.get('acctLv') or '')
        return {'account_level': level, 'account_mode': OKX_LEVELS.get(level, level), 'position_mode': c.get('posMode'),
                'perps_enabled': level in ('2', '3', '4')}

    BYBIT_MARGIN = {'REGULAR_MARGIN': 'cross', 'ISOLATED_MARGIN': 'isolated', 'PORTFOLIO_MARGIN': 'portfolio'}

    def _bybit_account_info(self) -> dict:
        """Bybit (v5 /account/info): a unified account (``unifiedMarginStatus`` 3+) in cross margin (REGULAR_MARGIN) can
        trade USDT perps. Position mode is per symbol on Bybit; ``positionIdx`` 0 on BTCUSDT is one-way (``net_mode``),
        1/2 is hedge mode. Keys as OKX's: account_mode, margin_mode, position_mode, perps_enabled."""
        r = self.ex.private_get_v5_account_info()
        if str(r.get('retCode', 0)) != '0':
            raise RuntimeError(f"bybit {r.get('retCode')}: {r.get('retMsg')}")
        info = r.get('result') or {}
        status, margin = int(info.get('unifiedMarginStatus') or 0), self.BYBIT_MARGIN.get(info.get('marginMode') or '', info.get('marginMode'))
        mode = None
        if self.kind == 'perp':
            lev = self.ex.fetch_leverage(DEFAULT_SYMBOL['perp']) or {}
            idx = ((lev.get('info') or {}).get('info') or lev.get('info') or {}).get('positionIdx')
            mode = {0: 'net_mode', 1: 'long_short_mode', 2: 'long_short_mode'}.get(int(idx)) if idx not in (None, '') and isinstance(idx, (int, str)) else None
        return {'account_mode': f'unified (status {status})' if status >= 3 else f'classic (status {status})', 'margin_mode': margin,
                'position_mode': mode, 'perps_enabled': status >= 3 and margin == 'cross'}

    def fills(self, symbol: str | None = None, limit: int = 50) -> list[Fill]:
        self._private()
        out = []
        for t in self.ex.fetch_my_trades(symbol, None, limit):
            fee = t.get('fee') or {}
            info = t.get('info') or {}
            out.append(Fill(id=t.get('id'), order_id=t.get('order'), symbol=t['symbol'], side=t['side'], qty=float(t['amount']),
                            price=float(t['price']), fee=fee.get('cost'), fee_currency=fee.get('currency'),
                            ts=t.get('datetime') or _iso(t.get('timestamp')), taker=(t.get('takerOrMaker') == 'taker') if t.get('takerOrMaker') else None,
                            client_id=t.get('clientOrderId') or info.get('orderLinkId') or info.get('clOrdId') or info.get('clientOrderId'), raw=t))
        return out

    # -------------------------------------------------------------- orders (test envs only)
    def place(self, req: OrderRequest) -> Order:
        self._trading_client('place')
        check_params(req.params)
        if req.qty is None:
            raise ValueError('ccxt venues take qty (contracts for perps, coins for spot), not notional')
        pattern = CLIENT_ID[self.id][0]
        if not pattern.fullmatch(req.client_id):
            raise ValueError(f'{self.id} rejects client id {req.client_id!r} (allowed: {pattern.pattern}); use client_id(seed)')
        self.markets()
        symbol = req.symbol
        amount = float(self.ex.amount_to_precision(symbol, req.qty))
        price = float(self.ex.price_to_precision(symbol, req.limit_price)) if req.type == 'limit' else None
        params = {**req.params, 'clientOrderId': req.client_id}  # ours last: params cannot override it
        if req.reduce_only:
            params['reduceOnly'] = True
        if req.post_only:
            params['postOnly'] = True
        if req.type == 'limit' and not req.post_only and req.tif in TIF:
            params['timeInForce'] = TIF[req.tif]

        def send() -> Order:
            return _order(self.ex.create_order(symbol, req.type, req.side, amount, price, dict(params)))

        return place_idempotent(send, lambda: self.order_by_client_id(req.client_id, symbol),
                                lambda e: _order_uncertain(self.id, e), _duplicate,
                                resend=False, client_id=req.client_id)

    def order_by_client_id(self, client_id: str, symbol: str | None = None) -> Order | None:
        """Open orders first, then recent closed/cancelled ones. Errors propagate: after a failed placement a
        failed lookup means the order's state is unknown (``place`` raises ``OrderStateUnknown``)."""
        closed = (self.ex.fetch_canceled_and_closed_orders if self.ex.has.get('fetchCanceledAndClosedOrders')
                  else self.ex.fetch_closed_orders)
        for fetch in (self.ex.fetch_open_orders, closed):
            for o in fetch(symbol, None, 50):
                if o.get('clientOrderId') == client_id:
                    return _order(o, recovered=True)
        return None

    def cancel(self, order_id: str, symbol: str | None = None) -> None:
        self._trading_client('cancel')
        self.ex.cancel_order(order_id, symbol)

    def orders_since(self, since: datetime, limit: int = 50) -> list[Order]:
        """The venue's own record of this ``kind``'s orders submitted since ``since`` (closed, cancelled and open; one
        page each), read from the exchange and not from a local book a restore rolls back. Raises on a full page: the
        list may be incomplete. Read-only."""
        self._private()
        self.markets()
        closed = (self.ex.fetch_canceled_and_closed_orders if self.ex.has.get('fetchCanceledAndClosedOrders')
                  else self.ex.fetch_closed_orders)
        ms, out = int(since.timestamp() * 1000), []
        for fetch in (closed, self.ex.fetch_open_orders):
            rows = fetch(None, ms, limit)
            if len(rows) >= limit:
                raise ValueError(f'{len(rows)} {self.id} orders since {since.isoformat()} fill the page: the list may be incomplete')
            out += [_order(o) for o in rows]
        return out

    # Bybit V5's own order record, read page by page with its bytes for a receipted census (lab.accounting.venue_census,
    # #2839). GETs only; the two list endpoints the demo account serves (docs/v5/demo "Available API List").
    ORDER_RECORD = {'/v5/order/history': 'private_get_v5_order_history', '/v5/order/realtime': 'private_get_v5_order_realtime'}

    def order_record_page(self, endpoint: str, params: dict) -> tuple[dict, bytes]:
        """One page of Bybit's own order record (``ORDER_RECORD``: ``/v5/order/history``, closed orders by
        ``startTime``/``endTime`` and ``cursor``; ``/v5/order/realtime``, open orders by ``cursor``) as ``(reply,
        body bytes)``: the reply the venue returned and the exact bytes it came in (``last_http_response``; the reply
        re-serialised when the client kept none). Raises on a transport error or a ``retCode`` other than 0. Bybit only,
        never on mainnet. Read-only: a GET; nothing here sends, cancels, amends or sizes."""
        self._private()
        if self.id != 'bybit' or endpoint not in self.ORDER_RECORD:
            raise Unsupported(f'{self.id}: the order record census reads Bybit {sorted(self.ORDER_RECORD)} only')
        if self.env == 'live' or not on_test_host(self.id, self.ex):
            raise LiveTradingRefused(f'order record refused: the census reads the {self.id} demo host only')
        self.ex.last_http_response = None
        reply = getattr(self.ex, self.ORDER_RECORD[endpoint])(dict(params))
        if not isinstance(reply, dict) or str(reply.get('retCode')) != '0':
            got = reply if isinstance(reply, dict) else {}
            raise RuntimeError(f"bybit {endpoint} {got.get('retCode')}: {str(got.get('retMsg'))[:80]}")
        raw = self.ex.last_http_response
        body = raw.encode() if isinstance(raw, str) and raw else json.dumps(reply, separators=(',', ':')).encode()
        return reply, body

    def open_orders(self, symbol: str | None = None, limit: int = 100) -> list[Order]:
        """Resting orders (all of this venue's ``kind`` when ``symbol`` is None). Raises ``PageFull`` (a ValueError) on a
        full page: the list may be incomplete, so a caller that reserves what rests must not act on part of it; the
        error carries the listed orders, which a caller may still cancel. Read-only."""
        self._private()
        self.markets()
        rows = self.ex.fetch_open_orders(symbol, None, limit)
        if len(rows) >= limit:
            raise PageFull(f'{len(rows)} {self.id} open orders fill the page: the list may be incomplete',
                           orders=_parsed(rows))
        return [_order(o) for o in rows]

    def set_leverage(self, symbol: str, leverage: int, margin_mode: str = 'cross') -> dict:
        """Set a perp's leverage (an account setting, so guarded like an order: test env and test host only).
        OKX: /account/set-leverage with ``mgnMode``; in net position mode no ``posSide`` is needed."""
        self._trading_client('set_leverage')
        if self.kind != 'perp':
            raise Unsupported(f'{self.id}: leverage is a perp setting')
        self.markets()
        if self.id == 'okx':
            return _okx_data(self.ex.set_leverage(leverage, symbol, {'marginMode': margin_mode}))[0]
        # Bybit: the margin mode is an account setting (``account_info``), not a leverage parameter, and an unchanged
        # leverage is refused with 110043 "leverage not modified", which means it is already set.
        try:
            return self.ex.set_leverage(leverage, symbol) or {}
        except Exception as e:
            if '110043' in str(e):
                return {'leverage': leverage, 'unchanged': True}
            raise

    # -------------------------------------------------------------- market data
    def quote(self, symbol: str) -> Quote:
        t = self.ex.fetch_ticker(symbol)
        bid, ask = t.get('bid'), t.get('ask')
        if bid is None or ask is None:  # binanceusdm's 24h ticker has no touch: read it from the book
            b = self.book(symbol, 5)
            bid, ask = (b.bids[0][0] if b.bids else None), (b.asks[0][0] if b.asks else None)
        return Quote(symbol, bid=bid, ask=ask, last=t.get('last'), ts=t.get('datetime') or _iso(t.get('timestamp')))

    def book(self, symbol: str, depth: int = 10) -> Book:
        b = self.ex.fetch_order_book(symbol, depth)
        side = lambda rows: tuple((float(r[0]), float(r[1])) for r in (rows or [])[:depth])
        return Book(symbol, side(b.get('bids')), side(b.get('asks')), b.get('datetime') or _iso(b.get('timestamp')))

    def bars(self, symbol: str, timeframe: str = '1d', limit: int = 100) -> list[Bar]:
        return [Bar(_iso(r[0]) or '', r[1], r[2], r[3], r[4], r[5] if len(r) > 5 else None)
                for r in self.ex.fetch_ohlcv(symbol, timeframe, None, limit)]

    def funding_history(self, symbol: str, since: int | None = None, limit: int = 100) -> list[FundingRate]:
        if self.kind != 'perp':
            return []
        return [FundingRate(r['symbol'], float(r['fundingRate']), r.get('datetime') or _iso(r.get('timestamp')))
                for r in self.ex.fetch_funding_rate_history(symbol, since, limit)]

    def funding_payments(self, since: int | None = None, limit: int = 100) -> list[dict]:
        """The funding this account paid or received since ``since`` (ms), oldest first: ccxt ``fetch_funding_history``
        (OKX: bills archive type 8, ``balChg`` positive when received; Bybit: the execution list with ``execType``
        Funding, ``execFee`` positive when paid). Each row: ``{id, symbol, ticker, amount, currency, ts}``, ``amount``
        in the settle currency, positive when the account RECEIVED funding (``FUNDING_SIGN``). A row without an id or an
        amount is left out. One private GET through ``retry_reads``; read-only: nothing here sends, cancels or sizes.

        A venue with a window (``FUNDING_WINDOW_MS``, Bybit: 7 days) is read window by window from ``since`` to now
        (``endTime`` on each GET), and ``funding_cover`` (ms) is the earliest time from which every window was answered
        whole: ``since``, or the oldest row of the newest window that came back full (a full page may hide older rows
        in it). Without a window ``funding_cover`` is None and the caller's page rule applies (#2711)."""
        self.funding_cover = None
        if self.kind != 'perp':
            return []
        sign = FUNDING_SIGN.get(self.id, 1)
        window = FUNDING_WINDOW_MS.get(self.id)
        if window and since is not None:
            rows, start, end_all, cover = [], int(since), int(time.time() * 1000), int(since)
            while start < end_all:
                end = min(start + window, end_all)
                got = list(self.ex.fetch_funding_history(None, start, limit, {'endTime': end}))
                rows += got
                if len(got) >= limit:  # a full window: coverage restarts at its oldest row
                    cover = max(cover, min((int(r['timestamp']) for r in got if r.get('timestamp')), default=end))
                start = end
            self.funding_cover = cover
        else:
            rows = self.ex.fetch_funding_history(None, since, limit)
        out, seen = [], set()
        for r in rows:
            amount, fid = r.get('amount'), r.get('id')
            if amount is None or not fid or str(fid) in seen:
                continue
            seen.add(str(fid))
            info = r.get('info') or {}
            out.append({'id': str(fid), 'symbol': r.get('symbol'), 'ticker': info.get('instId') or info.get('symbol'),
                        'amount': sign * float(amount), 'currency': r.get('code'),
                        'ts': r.get('datetime') or _iso(r.get('timestamp'))})
        return sorted(out, key=lambda r: (str(r['ts'] or ''), r['id']))
