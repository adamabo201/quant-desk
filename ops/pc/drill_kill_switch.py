"""Kill-switch and venue drill, non-destructive, and the real-money readiness report (docs/strategy/live-roadmap.md section 4).

Two parts, neither of which flips a variable, sends an order or reaches a venue:

1. **Wire drill** (``wire_drill``), offline, in-process, against fake clients that count every call:
   * under ``STAGING=1`` every venue's cancel (Alpaca paper, Kalshi demo, OKX demo through ccxt) and the shared guard
     refuse with ``StagingBlocked`` before the client is touched: the switch that turns every order path off holds;
   * a venue adapter on a non-test env (Kalshi ``live``, OKX ``live``) refuses an order method with
     ``LiveTradingRefused`` whatever STAGING says: live trading has no code path (ADR 0001);
   * with STAGING off, an emergency cancel on Alpaca paper and Kalshi demo reaches the client exactly once: the
     cancel path a drill would use is wired;
   * ``LAB_LIVE_EXECUTE`` unset reads as off (``terminal.scheduler.switch_settings``): a missing variable never
     trades. ``LAB_LIVE_EXECUTE`` is the *paper* trader's kill switch; this drill never sets it on a service, and
     the owner's monthly drill (docs/operations/kill-switches.md "Kill switch drill") is what exercises it in production.
2. **Readiness** (``readiness``), pure over the service's own JSON (``/api/system`` and ``/api/desk``): the seven
   preconditions of LIVE_ROADMAP section 4, each ``met`` / ``not_met`` / ``unknown`` / ``owner`` (only the owner
   can provide it) with its evidence, plus the Bybit demo probe status ADR 0010's switch waits on.

CLI: ``python ops/pc/drill_kill_switch.py [--system system.json] [--desk desk.json] [--fetch] [--markdown out.md]``.
``--fetch`` GETs both from ``DESK_URL`` with ``DESK_ANALYST_TOKEN`` (the token the service accepts on ``/api/*``;
``DESK_READ_TOKEN`` does not open it); without inputs only the wire drill runs.
Exit 0 when the wire drill passes, 1 when any of its checks fails (the readiness verdict never fails the run).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PRECONDITIONS = ('books_reconcile', 'forward_record', 'cost_gap_measured', 'alerts_and_drill', 'venue_jurisdiction',
                 'capital_sized', 'adr')
CANDIDATE = 'etf-sma-trend'
FORWARD_SESSIONS = 126
CLEAN_WEEKS = 4
DRILL_DAYS = 30
TIMEOUT_S = 20


# ------------------------------------------------------------------ fakes

class _Counter:
    """A client that records every call and answers nothing."""

    def __init__(self):
        self.calls: list[tuple] = []

    def __getattr__(self, name):
        def call(*args, **kw):
            self.calls.append((name, args, kw))
            return {}
        return call


class _FakeExchange(_Counter):
    urls = {'api': {'rest': 'https://www.okx.com'}}
    options: dict = {}
    headers: dict = {}


@contextmanager
def _env(**values):
    old = {k: os.environ.get(k) for k in values}
    try:
        for k, v in values.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _expect_raise(name: str, fn, exc_name: str, client: _Counter | None = None) -> dict:
    try:
        fn()
    except Exception as e:  # noqa: BLE001 - the drill reports what was raised
        ok = type(e).__name__ == exc_name and (client is None or not client.calls)
        return {'check': name, 'ok': ok, 'raised': type(e).__name__,
                'client_calls': len(client.calls) if client else None, 'expect': exc_name}
    return {'check': name, 'ok': False, 'raised': None, 'client_calls': len(client.calls) if client else None,
            'expect': exc_name}


def wire_drill() -> dict:
    """Every wire check (module doc, part 1); ``ok`` only when all hold. The guards' own "STAGING: ... skipped" notes
    go to stderr, so stdout stays the report."""
    with redirect_stdout(sys.stderr):
        return _wire_drill()


def _wire_drill() -> dict:
    from lab.trading import safety
    from lab.venues.alpaca import AlpacaVenue
    from lab.venues.ccxt_venue import CcxtVenue
    from lab.venues.kalshi import KalshiVenue
    checks = []
    with _env(STAGING='1'):
        checks.append(_expect_raise('staging: the shared guard', lambda: safety.guard('drill'), 'StagingBlocked'))
        a = _Counter()
        checks.append(_expect_raise('staging: Alpaca paper cancel', lambda: AlpacaVenue(api=a).cancel('o1'),
                                    'StagingBlocked', a))
        k = _Counter()
        checks.append(_expect_raise('staging: Kalshi demo cancel',
                                    lambda: KalshiVenue('demo', client=k, public=lambda p: {}).cancel('o1', 'KXA-1'),
                                    'StagingBlocked', k))
        x = _FakeExchange()
        checks.append(_expect_raise('staging: OKX demo cancel',
                                    lambda: CcxtVenue('okx', exchange=x, keys={'apiKey': 'k', 'secret': 's'}).cancel('o1', 'BTC/USDT'),
                                    'StagingBlocked', x))
    with _env(STAGING=None):
        k = _Counter()
        checks.append(_expect_raise('live env: Kalshi cancel refused',
                                    lambda: KalshiVenue('live', client=k, public=lambda p: {}).cancel('o1', 'KXA-1'),
                                    'LiveTradingRefused', k))
        x = _FakeExchange()
        checks.append(_expect_raise('live env: OKX cancel refused',
                                    lambda: CcxtVenue('okx', env='live', exchange=x).cancel('o1', 'BTC/USDT'),
                                    'LiveTradingRefused', x))
        a = _Counter()
        AlpacaVenue(api=a).cancel('o1')
        checks.append({'check': 'emergency cancel: Alpaca paper reaches the client', 'ok': [c[0] for c in a.calls] == ['cancel'],
                       'client_calls': len(a.calls)})
        k = _Counter()
        kv = KalshiVenue('demo', client=k, public=lambda p: {'market': {'exchange_index': 0}})
        try:
            kv.cancel('o1', 'KXA-1')
            ok = [c[0] for c in k.calls] == ['cancel']
            err = None
        except Exception as e:  # noqa: BLE001
            ok, err = False, f'{type(e).__name__}: {e}'[:160]
        checks.append({'check': 'emergency cancel: Kalshi demo reaches the client', 'ok': ok, 'client_calls': len(k.calls),
                       **({'error': err} if err else {})})
    with _env(LAB_LIVE_EXECUTE=None):
        try:
            sys.path.insert(0, str(ROOT / 'terminal'))
            import scheduler  # noqa: PLC0415 - terminal/ is not a package
            v = scheduler.switch_settings()['LAB_LIVE_EXECUTE']
            checks.append({'check': 'LAB_LIVE_EXECUTE unset reads off', 'ok': v['value'] is False and v['default'] is False,
                           'value': v['value']})
        except Exception as e:  # noqa: BLE001 - reported, not raised
            checks.append({'check': 'LAB_LIVE_EXECUTE unset reads off', 'ok': False, 'error': f'{type(e).__name__}: {e}'[:160]})
    return {'ok': all(c['ok'] for c in checks), 'checks': checks}


# ------------------------------------------------------------------ readiness

def _get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _when(s) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(s).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _alpha(desk: dict, name: str) -> dict:
    for a in _get(desk, 'alphas') or []:
        if isinstance(a, dict) and a.get('id') == name:
            return a
    return {}


def readiness(system: dict | None, desk: dict | None, now: datetime | None = None, candidate: str = CANDIDATE) -> dict:
    """The seven preconditions (module doc, part 2). ``met`` counts only ``met``; ``unknown`` is never a pass."""
    now = now or datetime.now(timezone.utc)
    system, desk = system or {}, desk or {}
    out = {}
    rec = _get(system, 'reconciliation_record') or {}
    weeks = rec.get('clean_weeks_in_a_row')
    out['books_reconcile'] = {'status': 'unknown' if weeks is None else 'met' if weeks >= CLEAN_WEEKS else 'not_met',
                              'evidence': f'reconciliation_record.clean_weeks_in_a_row = {weeks} (need {CLEAN_WEEKS})'}
    a = _alpha(desk, candidate)
    drift = a.get('drift') or {}
    sessions, fill = drift.get('sessions'), drift.get('fill_return')
    if sessions is None:
        fwd = 'unknown'
    elif sessions < FORWARD_SESSIONS:
        fwd = 'not_met'
    else:
        fwd = 'met' if (fill or 0) > 0 and not (a.get('risk') or {}).get('killed') else 'not_met'
    out['forward_record'] = {'status': fwd, 'evidence': f'{candidate}: {sessions} fill-NAV sessions (need {FORWARD_SESSIONS}), '
                             f'fill return {fill}; forward Sharpe and drawdown vs 1.5x holdout are read at the review'}
    costs = _get(desk, 'costs') or {}
    flagged = costs.get('flagged')
    out['cost_gap_measured'] = {'status': 'unknown' if flagged is None else 'not_met' if flagged else 'met',
                                'evidence': f'cost ledger flagged strategies: {flagged}' if flagged is not None
                                else 'no cost ledger in the desk body'}
    sw = _get(desk, 'settings', 'switches', 'switches') or _get(system, 'settings', 'switches', 'switches') or {}
    ex = _get(sw, 'LAB_LIVE_EXECUTE', 'exercised') or {}
    at = _when(ex.get('at'))
    drilled = at is not None and now - at <= timedelta(days=DRILL_DAYS)
    out['alerts_and_drill'] = {'status': 'not_met' if not drilled else 'owner',
                               'evidence': f"LAB_LIVE_EXECUTE exercised at {ex.get('at')} ({'within' if drilled else 'not within'} "
                               f'{DRILL_DAYS} days); alert paging waits on the owner\'s key (#106)'}
    out['venue_jurisdiction'] = {'status': 'owner', 'evidence': 'written eligibility, tax treatment and licence question (LIVE_ROADMAP section 6)'}
    out['capital_sized'] = {'status': 'owner', 'evidence': 'first live sleeve <= min($5,000, 10% of live capital) with a pre-registered stop'}
    out['adr'] = {'status': 'not_met', 'evidence': 'no ADR names a live strategy, venue, size and stop rule (docs/decisions/)'}
    probes = _get(desk, 'probes', 'value') or _get(desk, 'probes') or {}
    bybit = probes.get('bybit_spot') if isinstance(probes, dict) else None
    probe = {'status': 'unknown', 'evidence': 'no probe summary in the desk body'}
    if isinstance(bybit, dict):
        n = bybit.get('probes') or 0
        probe = {'status': 'ok' if n else 'none', 'probes': n, 'last_at': bybit.get('last_at'),
                 'avg_actual_cost_bps': bybit.get('avg_actual_cost_bps'), 'model_cost_bps': bybit.get('model_cost_bps'),
                 'evidence': f'{n} Bybit demo spot round trips recorded (ADR 0010 wants a week of readings before the switch)'}
    met = sum(v['status'] == 'met' for v in out.values())
    return {'at': now.isoformat(timespec='seconds'), 'preconditions': out, 'met': met, 'of': len(PRECONDITIONS),
            'ready': met == len(PRECONDITIONS), 'bybit_probe': probe, 'basis': 'docs/strategy/live-roadmap.md section 4'}


def markdown(drill: dict, ready: dict | None) -> str:
    lines = ['# Kill-switch drill and live readiness', '', f"Wire drill: **{'pass' if drill['ok'] else 'FAIL'}**", '']
    lines += [f"- {'ok' if c['ok'] else 'FAIL'}: {c['check']}" for c in drill['checks']]
    if ready:
        lines += ['', f"Readiness: {ready['met']} of {ready['of']} met ({ready['at']})", '']
        lines += [f"- {k}: **{v['status']}**: {v['evidence']}" for k, v in ready['preconditions'].items()]
        lines += ['', f"Bybit demo probe: {ready['bybit_probe']['status']}: {ready['bybit_probe']['evidence']}"]
    return '\n'.join(lines) + '\n'


def _fetch(path: str) -> dict:
    base = os.environ.get('DESK_URL', 'https://example.com').rstrip('/')
    token = os.environ.get('DESK_ANALYST_TOKEN')
    req = urllib.request.Request(base + path, headers={'User-Agent': 'desk-kill-drill', **({'Authorization': f'Bearer {token}'} if token else {})})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
        return json.load(r)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='python ops/pc/drill_kill_switch.py')
    ap.add_argument('--system')
    ap.add_argument('--desk')
    ap.add_argument('--fetch', action='store_true')
    ap.add_argument('--markdown')
    args = ap.parse_args(argv)
    drill = wire_drill()
    system = json.loads(Path(args.system).read_text()) if args.system else None
    desk = json.loads(Path(args.desk).read_text()) if args.desk else None
    if args.fetch:
        system, desk = system or _fetch('/api/system'), desk or _fetch('/api/desk')
    ready = readiness(system, desk) if (system or desk) else None
    print(json.dumps({'drill': drill, 'readiness': ready}, indent=1, default=str))
    if args.markdown:
        Path(args.markdown).write_text(markdown(drill, ready))
    return 0 if drill['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
