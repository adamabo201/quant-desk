"""The staging switch: ``STAGING=1`` turns off every order and transfer path, whatever the trade switches say.

The staging service previews branches (docs/operations/ops.md, Staging). It runs the same scheduler as production
on read-only data, so it must never send an order, a cancel or a transfer, even if a trade switch
(``LAB_LIVE_EXECUTE``, ``KALSHI_DEMO_TRADING``, ``OKX_PERPS_TRADE``, ``BYBIT_PERPS_TRADE``, ``KALSHI_PERPS_TRADE``,
``LAB_PROBES``) or a credential leaks into it. Two layers:

* **Entry points** check ``staging()`` first and return a labelled result (``skipped()`` / ``skipped_list()``):
  ``live.run`` (the strategy trader, its stops and cancels, and the AI-ideas sleeve it executes), ``kalshi_trader``
  (``place``, ``withdraw``, ``manage``, ``exits``, ``rebalance_shards``: orders, cancels and shard transfers),
  ``perps.cycle``, ``kalshi_perps.hedge_cycle`` / ``unwind_cycle`` and ``probe.run_due`` / ``round_trip`` /
  ``kalshi_round_trip``. Each path prints ``STAGING: <path> skipped: staging`` once per process, so the deploy log
  shows every path refusing without a line per minute.
* **The wire**: the clients that write to an account (``live.Alpaca._call`` for anything but GET,
  ``kalshi_account.Kalshi._send`` for anything but GET, ``venues.refuse_live`` behind every venue adapter's ``place`` /
  ``cancel`` / ``set_leverage``) call ``guard()``, which raises ``StagingBlocked``. A path the first layer missed fails
  closed here instead of trading.

Staging's and production's market data come from a dedicated, empty Alpaca paper account (``ALPACA_DATA_KEY``/``SECRET``;
production since #2987) that only the market-data sites read (``market_data_keys``); ``staging_boot_check`` refuses a staging boot with strategy keys or
a non-empty data account (below).

**The explore entry gate** (deploy review 2026-10-05, #541; below) is the second refusal here, and it holds in every
environment: nothing syncs, books, attributes or trades on the Alpaca explore account (``alpaca:explore``) until every
consumer of its fills is account-partitioned (``EXPLORE_PARTITION``). It is code, not a switch: no variable opens it.
"""
from __future__ import annotations

import os

SKIPPED = 'staging'
_TRUE = ('1', 'true', 'yes', 'on')
_LOGGED: set[str] = set()


class StagingBlocked(RuntimeError):
    """An order, cancel or transfer was attempted while ``STAGING=1``. Deliberately not an ``OSError`` (as
    ``PermissionError`` is): the clients treat ``OSError`` as a lost response and look the order up or retry."""


def env_flag(name: str, default: bool = False) -> bool:
    """A switch read the one way (#2186): ``1``, ``true``, ``yes`` or ``on`` (any case, spaces ignored) is on, any
    other value is off, and ``default`` holds only when ``name`` is unset. The desk's other switches still read their
    own way (most ``== '1'``, so ``true`` is off there); each moves only where its truth table stays the same."""
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in _TRUE


def staging() -> bool:
    """True when this process is the staging preview (``STAGING=1``). Anything truthy counts: it fails safe."""
    return env_flag('STAGING')


def env() -> str:
    """'staging', 'dev' (``DESK_ENV=dev``) or 'production'."""
    if staging():
        return 'staging'
    return 'dev' if os.environ.get('DESK_ENV') == 'dev' else 'production'


def _note(path: str) -> None:
    if path not in _LOGGED:
        _LOGGED.add(path)
        print(f'STAGING: {path} skipped: staging (STAGING=1 disables every order and transfer path)', flush=True)  # stdout: info, not error


def skipped(path: str, **extra) -> dict:
    """The labelled result of an order entry point that refused under STAGING=1."""
    _note(path)
    return {'status': 'skipped', 'skipped': SKIPPED, 'reason': 'skipped: staging', 'path': path, **extra}


class SkippedList(list):
    """An empty list (so callers that iterate rows behave as with nothing sent) carrying the staging label."""
    skipped = SKIPPED

    def __init__(self, path: str):
        super().__init__()
        self.path = path


def skipped_list(path: str) -> SkippedList:
    _note(path)
    return SkippedList(path)


def guard(what: str) -> None:
    """Raise ``StagingBlocked`` under STAGING=1. The last line before a request that writes to an account."""
    if staging():
        _note(what)
        raise StagingBlocked(f'{what}: skipped: staging (STAGING=1 disables every order and transfer path)')


# ------------------------------------------------------------------ explore entry gate (deploy review 2026-10-05, #541)
# Ledger v4 (#534) stores each fill's account, but the consumers of the fills do not separate accounts yet (#534's
# "W5c activation prerequisites", #529). The first explore fill synced or booked today would land in the strategy
# account's trips, notifications, fill lists, replay and execution-quality record. So every explore entry point refuses
# until each consumer below is partitioned.
#
# Each entry is a code-reviewed fact, not a setting. The PR that partitions a consumer flips its entry to True in the
# same commit, with its tests and a RISK verdict (this file is a money path). No environment variable, argument or
# switch opens the gate. W5c's explore trader and W6c's same-day trader call ``require_explore_partitioned`` where they
# select the explore account. ``explore_guard`` stops any request a client holding the explore key would send.
EXPLORE_PARTITION = {
    # lab/trips.py groups by fills.account and calls ledger.match(con, account=...) once per account
    'trips': False,
    # lab/core/notifications.py labels each Alpaca row by its fills.account (an alpaca:explore key) and queries per account
    'notifications': False,
    # terminal/service.py's fill lists (desk summary, list, snapshot fills) filter or label each fill by its account
    'fill_lists': False,
    # terminal/replay.py's fill allowlist keeps a safe account label, so a replay never merges two accounts' fills
    'replay_list': False,
    # lab/marketdata/fills.py's store and execution.fill_fields() key on the account, or exclude explore explicitly
    'execution_quality': False,
    # explore fills get an immutable, account-scoped attribution source (explore- ids, their own split records), so
    # attribute() stops re-reading them as 'unattributed' on every pass
    'attribution': False,
}
EXPLORE_KEYS = ('ALPACA_EXPLORE_KEY', 'ALPACA_EXPLORE_SECRET')


class ExploreNotPartitioned(RuntimeError):
    """A sync, booking, attribution or order on the Alpaca explore account was attempted before every consumer of its
    fills is account-partitioned (``EXPLORE_PARTITION``). Deliberately not an ``OSError`` (as with ``StagingBlocked``):
    the clients treat ``OSError`` as a lost response and look the order up or retry."""


def explore_partitioned() -> list[str]:
    """The prerequisites still missing, in table order; empty only when every entry is exactly ``True``."""
    return [name for name, done in EXPLORE_PARTITION.items() if done is not True]


def require_explore_partitioned(what: str) -> None:
    """Raise ``ExploreNotPartitioned``, naming the missing prerequisites, unless every one is done. Call it before any
    read of or write to the explore account and before any explore booking, at the point that selects the account."""
    missing = explore_partitioned()
    if missing:
        raise ExploreNotPartitioned(f"{what}: refused: the alpaca:explore account's fills are not account-partitioned "
                                    f"yet (missing: {', '.join(missing)}; lab.trading.safety.EXPLORE_PARTITION)")


def explore_client(key: str | None) -> bool:
    """True when an Alpaca client holds the explore account's key (``ALPACA_EXPLORE_KEY``). Never when that key is
    also the strategy key: the strategy client is never affected by this gate, and a shared key is for W5c's identity
    check to refuse. A backstop only: a ledger account is always named by its caller, never inferred from a key."""
    k = (key or '').strip()
    explore, strategy = (os.environ.get(name, '').strip() for name in (EXPLORE_KEYS[0], STRATEGY_KEYS[0]))
    return bool(k) and k == explore and k != strategy


def explore_guard(key: str | None, what: str) -> None:
    """The wire: ``live.Alpaca._call`` runs this before every request, reads included, since reading the explore
    account's fills is a sync. A client holding the explore key gets ``ExploreNotPartitioned`` while the gate is
    shut."""
    if explore_client(key):
        require_explore_partitioned(what)


# ------------------------------------------------------------------ market-data keys (read-only)
# User decision (2026-09-26): staging gets its own dedicated, EMPTY Alpaca paper account, used only for market data
# (``ALPACA_DATA_KEY`` / ``ALPACA_DATA_SECRET``); production got its own such account on 2026-11-23 (#2987). Only the market-data fetch sites (``intel._alpaca_headers``, which
# ``regime`` delegates to, ``data._alpaca``, ``scanners._alpaca_headers``) read keys
# through ``market_data_keys()``. The trader, the account and order clients (``live.Alpaca``, ``lab/venues/*``) read
# only the strategy keys, so the data key never reaches an order or account path (tests/test_market_data_keys.py).
DATA_KEYS = ('ALPACA_DATA_KEY', 'ALPACA_DATA_SECRET')
STRATEGY_KEYS = ('ALPACA_STRATEGY_KEY', 'ALPACA_STRATEGY_SECRET')
PAPER_API = 'https://paper-api.alpaca.markets'  # as lab.trading.live.PAPER; not imported (live imports this module)


def _pair(names: tuple[str, str]) -> tuple[str, str] | None:
    key, secret = (os.environ.get(n, '').strip() for n in names)
    return (key, secret) if key and secret else None


def market_data_keys() -> tuple[str, str] | None:
    """(key, secret) for Alpaca *market data* reads: the data account's pair when both are set (staging, and production
    since #2987), else the strategy account's pair (a PC or a host without the data pair), else None. Every such read
    names its feed (``iex``, or ``sip`` ending ``SIP_DELAY`` back), so which free-plan account answers never changes a price. Never pass these to an order or account client."""
    return _pair(DATA_KEYS) or _pair(STRATEGY_KEYS)


def dedicated_data_account() -> bool:
    """True while the dedicated market-data pair is set (after ``staging_boot_check``, which drops a refused pair):
    lets a page say where market data comes from without naming the variables or touching their values."""
    return _pair(DATA_KEYS) is not None


def market_data_headers() -> dict | None:
    keys = market_data_keys()
    return {'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1]} if keys else None


def _refuse(reason: str) -> None:
    import sys
    print(f'STAGING boot refused: {reason}', file=sys.stderr, flush=True)
    raise SystemExit(2)


def _drop_data_keys(reason: str) -> str:
    for name in DATA_KEYS:
        os.environ.pop(name, None)
    print(f'STAGING: serving without Alpaca market data: {reason}', flush=True)
    return 'no_alpaca_data'


def _paper_get(path: str, headers: dict):
    import json
    import urllib.request
    req = urllib.request.Request(PAPER_API + path, headers={**headers, 'User-Agent': 'research-desk/staging-guard'})
    with urllib.request.urlopen(req, timeout=15) as r:  # GET only: this check never writes
        return json.load(r)


def staging_boot_check(get=None) -> str:
    """Run once at service startup. Outside ``STAGING=1`` it does nothing ('off'). On staging:

    * any strategy key set (``ALPACA_STRATEGY_KEY`` / ``ALPACA_STRATEGY_SECRET``): refuse to boot (exit 2);
    * ``ALPACA_DATA_KEY`` set: one read-only check of that paper account (GET ``/v2/positions`` and GET
      ``/v2/orders?status=open&limit=1``). A position or an open order means it is not the dedicated empty account:
      refuse to boot. A failed check (network, HTTP error, bad body, incomplete pair, not a paper key) removes the data
      keys from this process, which then serves without Alpaca data ('no_alpaca_data');
    * an empty account: 'data_key_ok'. No data key: 'no_data_key'.

    Log lines name variables only, never a value. ``get(path, headers)`` is injectable for tests."""
    if not staging():
        return 'off'
    for name in STRATEGY_KEYS:
        if os.environ.get(name, '').strip():
            _refuse(f'{name} is set; staging holds no strategy account keys (market data uses ALPACA_DATA_KEY, '
                    'docs/operations/ops.md Staging)')
    if not os.environ.get(DATA_KEYS[0], '').strip():
        for name in DATA_KEYS:
            os.environ.pop(name, None)
        return 'no_data_key'
    keys = _pair(DATA_KEYS)
    if keys is None:
        return _drop_data_keys('ALPACA_DATA_SECRET is not set')
    if not keys[0].startswith('PK'):
        return _drop_data_keys('ALPACA_DATA_KEY is not an Alpaca paper key')
    headers = {'APCA-API-KEY-ID': keys[0], 'APCA-API-SECRET-KEY': keys[1]}
    get = get or _paper_get
    try:
        positions = get('/v2/positions', headers)
        orders = get('/v2/orders?status=open&limit=1', headers)
        if not isinstance(positions, list) or not isinstance(orders, list):
            raise ValueError('unexpected response shape')
    except Exception as e:  # noqa: BLE001 - any failed check fails closed: no data key, never a boot with it
        return _drop_data_keys(f'the ALPACA_DATA_KEY account check failed ({type(e).__name__})')
    if positions or orders:
        _refuse(f'the ALPACA_DATA_KEY account holds {len(positions)} position(s) and '
                f"{'an open order' if orders else 'no open orders'}; staging's data account must be a dedicated, "
                'empty paper account (docs/operations/ops.md Staging)')
    print('STAGING: ALPACA_DATA_KEY checked (paper account, no positions, no open orders); '
          'used for market data only', flush=True)
    return 'data_key_ok'
