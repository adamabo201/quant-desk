"""The Markets page's served boards: the Treasury curve as a trading view, sentiment by its drivers, the crypto market
table and the cross-asset movers board. The curve and the drivers reach the page inside ``/api/market_read``
(``rates`` and ``sentiment``, ``contract.extend``); the tables through ``/api/markets/board`` (``contract.board``) and
``/api/markets/movers`` (terminal/marketdata.py).

Each board is built off the request path, in a background thread, by the scheduler's ``markets`` job (``tick``) at
most every ``TTL[kind]`` seconds; a request only reads the last build (``serve``), so a slow or refused provider never
holds a page. Every body carries ``board``: ``status`` (``ok``, ``stale``, ``error`` or ``pending``), ``built_at``
(when the last good build finished), ``tried_at``, ``error`` (the last failure's text, also while an older good value
is still served, which then reads ``stale``), ``age_s`` and ``ttl_s``. A failed build never empties a board and an old
value is never shown as new: each value inside still carries its own ``as_of`` (the observation's time, not ours).

Display and context only: no sleeve, gate or order reads these boards. ``MARKETS_BOARD=0`` turns the job off (the
endpoints then build once, on the first request).
"""
from __future__ import annotations

import os
import threading
import time

from lab.core.clock import now_iso as _now_iso

TTL = {'curve': 3600, 'sentiment': 900, 'crypto': 60, 'movers': 300}  # seconds between builds
STALE_FACTOR = 3  # a value older than this many TTLs reads stale even when no build failed (the job stopped)
KINDS = tuple(TTL)
POSITION_KEYS = ('positions', 'alpaca_positions', 'positions_index', 'crypto_positions')

_LOCK = threading.Lock()
_STATE = {k: {'value': None, 'built_at': None, 'built_ts': None, 'tried_at': None, 'tried_ts': None, 'error': None,
              'running': False} for k in KINDS}
HELD: dict = {'symbols': frozenset()}  # base symbols the desk holds, set by the scheduler job (``held_from``)


def enabled() -> bool:
    return os.environ.get('MARKETS_BOARD', '1') != '0'


def builders() -> dict:
    from lab.desk.markets import crypto, curve, drivers, movers
    return {'curve': curve.build, 'sentiment': drivers.build, 'crypto': lambda: crypto.build(held=HELD['symbols']),
            'movers': lambda: movers.build(held=HELD['symbols'])}


def refresh(kind: str, build=None) -> dict:
    """One build of ``kind`` now, in this thread; the outcome is stored and returned as ``serve`` would."""
    build = build or builders()[kind]
    started = time.time()
    try:
        value = build()
        with _LOCK:
            _STATE[kind].update(value=value, built_at=_now_iso(), built_ts=time.time(), error=None)
    except Exception as e:  # noqa: BLE001 - a provider's failure is the board's status, never a crash
        with _LOCK:
            _STATE[kind]['error'] = f'{type(e).__name__}: {str(e)[:200]}'
    finally:
        with _LOCK:
            _STATE[kind].update(tried_at=_now_iso(), tried_ts=started, running=False)
    return serve(kind, kick=False)


def export_state() -> dict:
    """Every board's state, copied under the lock, for terminal/split.py ``extras`` (the trader builds the boards)."""
    with _LOCK:
        return {k: dict(v) for k, v in _STATE.items()}


def load_state(published: dict) -> None:
    """The trader's boards into this process's ``_STATE``, in place, so the web process serves what the trader built
    instead of starting its own build (terminal/split.py ``apply_extras``)."""
    with _LOCK:
        for kind, state in published.items():
            if kind in _STATE and isinstance(state, dict):
                _STATE[kind].update(state)


def _start(kind: str, spawn) -> bool:
    with _LOCK:
        if _STATE[kind]['running']:
            return False
        _STATE[kind]['running'] = True
    spawn(kind)
    return True


def _spawn(kind: str) -> None:
    threading.Thread(target=refresh, args=(kind,), daemon=True, name=f'markets-{kind}').start()


def tick(now: float | None = None, spawn=_spawn) -> dict:
    """The scheduler's pass: start a background build of every board whose last try is older than its TTL. Returns
    each board's status at once (never waits on a build)."""
    now = time.time() if now is None else now
    started = [k for k in KINDS if (_STATE[k]['tried_ts'] or 0) + TTL[k] <= now and _start(k, spawn)]
    return {'started': started, 'boards': {k: status(k, now) for k in KINDS}}


def status(kind: str, now: float | None = None) -> dict:
    now = time.time() if now is None else now
    s = _STATE[kind]
    age = None if s['built_ts'] is None else round(now - s['built_ts'])
    if s['value'] is None:
        state = 'error' if s['error'] else 'pending'
    elif s['error'] or (age is not None and age > STALE_FACTOR * TTL[kind]):
        state = 'stale'
    else:
        state = 'ok'
    return {'status': state, 'built_at': s['built_at'], 'tried_at': s['tried_at'], 'error': s['error'], 'age_s': age,
            'ttl_s': TTL[kind], 'running': s['running']}


def serve(kind: str, kick: bool = True, spawn=_spawn) -> dict:
    """The last build of ``kind`` with its ``board`` status; with nothing built yet and no build tried, one is started
    in the background (dev has no scheduler) and the body reads ``pending``."""
    if kick and _STATE[kind]['value'] is None and _STATE[kind]['tried_ts'] is None:
        _start(kind, spawn)
    value = _STATE[kind]['value']
    return {**(value if isinstance(value, dict) else {}), 'board': status(kind)}


def base(symbol: str) -> str:
    """``BTC/USD``, ``BTCUSD``, ``BTC-USDT`` -> ``BTC``; a stock ticker is returned upper-cased."""
    s = str(symbol).upper().replace('-', '/')
    for tail in ('/USDT', '/USD', 'USDT', 'USD'):
        if s.endswith(tail) and len(s) > len(tail):
            return s[:-len(tail)].rstrip('/')
    return s


def _rows(v):
    if not isinstance(v, dict):
        return
    for d in (v, *[x for x in v.values() if isinstance(x, dict)]):
        for key in POSITION_KEYS:
            if isinstance(d.get(key), list):
                yield from d[key]


def held_from(*values) -> frozenset:
    """The symbols held in any account read (lists of position dicts under ``POSITION_KEYS``, at the top or one level
    down), each as given and as its base symbol (``BTCUSD`` -> ``BTC``); a zero quantity is not held."""
    out = set()
    for v in values:
        for p in _rows(v):
            if not isinstance(p, dict) or not p.get('symbol'):
                continue
            try:
                if float(p.get('qty', 1) or 0) == 0:
                    continue
            except (TypeError, ValueError):
                pass
            out.update({base(p['symbol']), str(p['symbol']).upper()})
    return frozenset(out)


def reset() -> None:
    """Forget every build (tests)."""
    with _LOCK:
        for k in KINDS:
            _STATE[k].update(value=None, built_at=None, built_ts=None, tried_at=None, tried_ts=None, error=None,
                             running=False)
