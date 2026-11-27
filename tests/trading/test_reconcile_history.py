"""#795 follow-up (RECON339): the intraday reconciler's refused orders are served, not only logged.

``lab/trading/live.py`` ``_run`` saved and returned a reconcile report but never kept it: reconcile reports are not session runs
(``journal['runs']``, ``journal['last']``), so ``accounts.last_run`` and ``accounts.recent_runs`` never carried them, and
a refused reconcile order never reaches the broker's order list. On 2026-10-05 ``2026-10-05-reconcile-1049`` (sell 34
BMY) and ``-1117`` (sell 3 MSFT) were refused and existed only as activity rows, which leave ``/api/desk`` within about
an hour.

Covered here:

* an executed reconcile that sends one order the broker refuses (HTTP 403) and one it accepts is kept in
  ``state.json['reconcile_runs']`` and served by ``/api/desk`` ``accounts.recent_reconciles`` with its exact report id,
  ``at`` and ``lab-rec-…`` client ids, the refusal with the broker's message, the accepted order counted;
* against the path that keeps nothing (develop's: ``reconcile_history`` returning None), the bodies sent are
  byte-identical, in the same order and number, the returned reports are equal, and ``state.json`` differs only by
  ``reconcile_runs`` (``runs``, ``last``, ``reconcile_tries``, ``reconcile_at`` and the fill book are the same);
* a dry run keeps nothing: ``state.json`` is byte-identical before and after, and the helper is never called;
* a reconcile that sent no order (in line, or fenced with every order withheld) keeps nothing;
* the history keeps the newest ``RECONCILE_HISTORY``, dropping the oldest; ``reconcile_history`` is pure (its inputs are
  unchanged, the entry is a plain-JSON copy without ``ai_ideas``) and never raises.

No network: netguard refuses it."""
from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.trading import live
from lab.analyst import documents as analyst
from tests.trading.test_live import FakeAlpaca, synthetic_panel

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'terminal'))
import service  # noqa: E402  terminal/service.py

AT = datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc)  # 10:30 in New York: the reconcile window, after the open session
REFUSAL = 'insufficient buying power'
JOURNAL = {'runs': [{'id': '2026-09-24-open', 'at': '2026-09-24T14:01:00+00:00', 'session': 'open', 'executed': True,
                     'orders': []}],
           'last': {'id': '2026-09-24-open', 'at': '2026-09-24T14:01:00+00:00', 'session': 'open', 'executed': True,
                    'orders': []},
           'sleeves': {'etf-sma-trend': {'shares': {'SPY': 17, 'VNQ': 146, 'EFA': 127}}}}


def http_error(code: int, body: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError('https://paper-api.alpaca.markets/v2/orders', code, 'Forbidden', {}, io.BytesIO(body))


class Broker(FakeAlpaca):
    """EFA is held, so the reconciler buys SPY 17 and VNQ 146. ``refuse``: the symbols answered 403 with Alpaca's JSON
    body. Every body is kept as the exact JSON it was sent as, before the session adds its result."""

    def __init__(self, refuse=('SPY',)):
        super().__init__(positions={'EFA': 127})
        self.refuse, self.sent = set(refuse), []

    def order(self, body):
        self.sent.append(json.dumps(body, sort_keys=True))
        if body['symbol'] in self.refuse:
            raise http_error(403, json.dumps({'code': 40310000, 'message': REFUSAL}).encode())
        return super().order(body)


class Clock:
    """``live._capture_now``: the split record's clock, deterministic so two runs' journals compare."""

    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return f'2026-09-24T14:30:{self.n:02d}+00:00'


def submitted(kind='accepted', **extra):
    return {'symbol': 'SPY', 'side': 'sell', 'qty': '3', 'client_order_id': 'lab-rec-2026-10-05-1117-SPY', 'result': kind, **extra}


class Trader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def trade(self, name, api, times=(AT,), execute=True, journal=None, keep=None, fence=None):
        """``live.run`` at each of ``times`` on its own state directory ``name``; with ``keep``, ``reconcile_history`` is
        replaced (None: develop's path, which keeps nothing). Returns (reports, state.json text, its directory)."""
        state = self.root / name
        patches = [patch.object(live, 'STATE_DIR', state), patch.object(live, 'Alpaca', return_value=api),
                   patch.object(live, 'passing', return_value=[]), patch.object(live.data, 'panel', synthetic_panel),
                   patch.object(live, 'crypto_buy_holds', return_value={}), patch.object(live, '_capture_now', Clock()),
                   patch.object(live, 'restore_fence', return_value=fence),
                   patch.object(analyst, 'STATE', self.root / f'{name}-analyst')]
        if keep is not None:
            patches.append(patch.object(live, 'reconcile_history', keep))
        for p in patches:
            p.start()
        try:
            live._save(copy.deepcopy(journal or JOURNAL))
            reports = [live.run(execute=execute, now=t) for t in times]
        finally:
            for p in reversed(patches):
                p.stop()
        return reports, (state / 'state.json').read_text(), state

    def test_a_refused_and_an_accepted_reconcile_order_are_kept_and_served_with_exact_ids(self):
        api = Broker()
        (report,), text, _ = self.trade('kept', api)
        self.assertEqual((report['id'], report['session'], report['at']), ('2026-09-24-reconcile-1030', 'reconcile', AT.isoformat()))
        self.assertEqual([o['client_order_id'] for o in report['orders']],
                         ['lab-rec-2026-09-24-1030-SPY', 'lab-rec-2026-09-24-1030-VNQ'])
        saved = json.loads(text)
        self.assertEqual(len(saved['reconcile_runs']), 1)
        kept = saved['reconcile_runs'][0]
        self.assertEqual(kept, json.loads(json.dumps({k: v for k, v in report.items() if k != 'ai_ideas'}, default=str)))
        self.assertNotIn('ai_ideas', kept)
        self.assertEqual(saved['runs'], JOURNAL['runs'])  # never a session run ...
        self.assertEqual(saved['last'], JOURNAL['last'])  # ... nor the last one
        (row,) = service.recent_reconciles(saved['reconcile_runs'])
        self.assertEqual(row, {
            'id': '2026-09-24-reconcile-1030', 'at': '2026-09-24T14:30:00+00:00', 'session': 'reconcile', 'executed': True,
            'daily_loss': kept['daily_loss'],  # the breaker's block, served on every run row since #1199
            'orders': 2, 'attempted': 2, 'accepted': 1,
            'rejected': [{'symbol': 'SPY', 'side': 'buy', 'qty': '17', 'notional': None,
                          'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'http': 403, 'status': 'rejected',
                          'error': f'HTTP 403: {REFUSAL}'}],
            'unknown': []})
        self.assertEqual(row, service.recent_runs([kept])[0])  # recent_runs's row shape
        self.assertEqual(service.recent_runs(saved['runs']), [])  # the session rows are as before: none sent an order
        self.assertEqual(service.slim_run(saved['last'])['id'], '2026-09-24-open')

    def test_bodies_order_count_runs_and_last_are_identical_to_the_path_that_keeps_nothing(self):
        # Three reconciles: the first sends both, the second retries both (paced 5 minutes), the third gives up.
        times = (AT, AT.replace(minute=36), AT.replace(minute=42), AT.replace(minute=44))
        before, after = Broker(), Broker()
        old, old_text, _ = self.trade('develop', before, times, keep=lambda *a, **k: None)
        new, new_text, _ = self.trade('branch', after, times)
        self.assertEqual(before.sent, after.sent)  # byte-identical JSON bodies, same order, same number
        self.assertEqual(len(after.sent), 4)
        self.assertEqual(before.orders, after.orders)
        self.assertEqual(old, new)  # the reports run() returns
        self.assertEqual([r.get('status') for r in new][-1], 'idle')  # 10:44: paced, nothing new
        old_state, new_state = json.loads(old_text), json.loads(new_text)
        self.assertNotIn('reconcile_runs', old_state)
        self.assertEqual([r['id'] for r in new_state.pop('reconcile_runs')],
                         ['2026-09-24-reconcile-1030', '2026-09-24-reconcile-1036'])  # 10:42 gave up: it sent nothing
        self.assertEqual(old_state, new_state)  # runs, last, tries, reconcile_at, the fill book: all as before
        self.assertEqual(new[2]['skipped'], {'SPY': 'gave up after 2 attempts today', 'VNQ': 'gave up after 2 attempts today'})

    def test_a_dry_run_keeps_nothing(self):
        state = self.root / 'dry'
        calls = []
        keep = lambda *a, **k: calls.append(a) or live.RECONCILE_HISTORY  # never reached in a dry run
        with patch.object(live, 'STATE_DIR', state):
            live._save(copy.deepcopy(JOURNAL))
        before = (state / 'state.json').read_bytes()
        api = Broker()
        (report,), text, _ = self.trade('dry', api, execute=False, keep=keep)
        # trade() saved the same journal again before running: the run itself must leave it as it was
        self.assertEqual(text.replace('\r\n', '\n').encode(), before.replace(b'\r\n', b'\n'))
        self.assertEqual((report['session'], report['executed'], len(report['orders'])), ('reconcile', False, 2))
        self.assertEqual((api.sent, calls), ([], []))

    def test_a_reconcile_that_sent_no_order_is_not_kept(self):
        in_line = copy.deepcopy(JOURNAL)
        in_line['sleeves']['etf-sma-trend']['shares'] = {'EFA': 127}
        (report,), text, _ = self.trade('in-line', Broker(), journal=in_line)
        self.assertEqual((report['session'], report['status'], report['orders']), ('reconcile', 'in_line', []))
        self.assertNotIn('reconcile_runs', json.loads(text))
        fence = {'reason': 'restored from a backup', 'status': 'fenced', 'backup': {'created_at': '2026-09-24T12:00:00+00:00'}}
        api = Broker()
        (report,), text, _ = self.trade('fenced', api, fence=fence)
        self.assertEqual((report['status'], report['orders'], api.sent), ('fenced', [], []))  # both buys withheld
        self.assertEqual(len(report['restore_fence']['withheld']), 2)
        self.assertNotIn('reconcile_runs', json.loads(text))


class Scope(unittest.TestCase):
    """Deploy review 2026-10-09-1720, carry-over 6c: the Desk labels every reconcile session US equity.
    ``terminal/static/v2-model.js`` ``executionSessions`` gives each ``accounts.recent_reconciles`` report
    ``cls: 'us_equity'`` ("lab.trading.live.reconcile trades US equity positions only"), and ``lab/trading/live.py`` ``reconcile`` keeps
    that true by reading only positions whose ``asset_class`` is ``us_equity`` and only the sleeves' ``shares``
    targets. This pins it: with a crypto position off its sleeve's target, another crypto position with no target and
    two US equity positions off target, the reconciler sends orders for the US equity symbols only, and its report names
    no crypto symbol. If the reconciler ever covers crypto, this fails, and that label must change with it."""

    def test_reconcile_orders_and_reports_us_equity_symbols_only(self):
        journal = copy.deepcopy(JOURNAL)
        journal['sleeves']['etf-sma-trend']['shares'] = {'SPY': 17, 'EFA': 127}  # SPY is not held: buy 17
        journal['sleeves']['crypto-trend-basket'] = {  # a crypto sleeve's target, as _plan_crypto writes it
            'kind': 'crypto', 'notional': {'BTC/USD': 5000.0, 'ETH/USD': 2500.0},
            'weights': {'BTC/USD': 0.05, 'ETH/USD': 0.025}, 'capital': 7500.0}
        api = Broker(refuse=())
        # FakeAlpaca reports a symbol ending in USD as asset_class crypto: BTC is 1 dollar of a 5000 dollar target,
        # ETH is not held, PEPE is held with no target; QQQ is held with no target (sell 5), EFA is in line
        api.positions = {'EFA': 127, 'QQQ': 5, 'BTCUSD': 0.01, 'PEPEUSD': 61034510.9}
        rows = api.get('/v2/positions')
        self.assertEqual({r['symbol']: r['asset_class'] for r in rows},
                         {'EFA': 'us_equity', 'QQQ': 'us_equity', 'BTCUSD': 'crypto', 'PEPEUSD': 'crypto'})
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp) / 'state'), \
                patch.object(live, '_capture_now', Clock()), patch.object(analyst, 'STATE', Path(tmp) / 'analyst'):
            report = live.reconcile(api, journal, AT, '2026-09-24', execute=True)
        sent = [json.loads(b) for b in api.sent]
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in sent],
                         [('QQQ', 'sell', '5'), ('SPY', 'buy', '17')])
        self.assertEqual([o['client_order_id'] for o in sent],
                         ['lab-rec-2026-09-24-1030-QQQ', 'lab-rec-2026-09-24-1030-SPY'])
        self.assertEqual([o['symbol'] for o in report['orders']], ['QQQ', 'SPY'])
        self.assertEqual((report['session'], report['skipped']), ('reconcile', {}))
        text = json.dumps(report, default=str)
        for coin in ('BTC', 'ETH', 'PEPE', '/USD'):
            self.assertNotIn(coin, text)
        self.assertEqual(json.loads(json.dumps(journal['reconcile_tries'])), {  # no coin is tried
            'day': '2026-09-24', 'QQQ': {'want': 0, 'n': 1, 'seq': 0}, 'SPY': {'want': 17, 'n': 1, 'seq': 0}})


class History(unittest.TestCase):
    def test_the_cap_drops_the_oldest(self):
        kept = [{'id': f'r{i}'} for i in range(live.RECONCILE_HISTORY)]
        frozen = copy.deepcopy(kept)
        out = live.reconcile_history(kept, {'id': 'new', 'orders': [submitted()]})
        self.assertEqual(len(out), live.RECONCILE_HISTORY)
        self.assertEqual((out[0]['id'], out[-2]['id'], out[-1]['id']), ('r1', f'r{live.RECONCILE_HISTORY - 1}', 'new'))
        self.assertEqual(kept, frozen)  # pure: the history it was given is unchanged
        self.assertEqual([r['id'] for r in live.reconcile_history([{'id': 'a'}, {'id': 'b'}], {'id': 'c', 'orders': [submitted()]}, cap=2)],
                         ['b', 'c'])

    def test_only_reports_that_sent_an_order_are_kept(self):
        plan = {'symbol': 'SPY', 'side': 'sell', 'qty': '3'}  # a dry run's order: never sent, no result
        withheld = {**plan, 'result': 'withheld: restore fence'}
        for report in ({'orders': []}, {'orders': [plan]}, {'orders': [withheld]}, {'status': 'idle'}, None, 'x'):
            self.assertIsNone(live.reconcile_history([{'id': 'a'}], report), report)
        for result in ('accepted', 'error: HTTP Error 403: Forbidden'):
            self.assertEqual(len(live.reconcile_history([{'id': 'a'}], {'orders': [plan, submitted(result)]})), 2)

    def test_the_entry_is_a_plain_json_copy_without_ai_ideas(self):
        report = {'id': '2026-10-05-reconcile-1049', 'at': '2026-10-05T14:49:00+00:00', 'session': 'reconcile',
                  'executed': True, 'orders': [submitted('error: HTTP Error 403: Forbidden', error='HTTP 403: no')],
                  'skipped': {}, 'ai_ideas': {'pending': 1}, 'when': datetime(2026, 10, 5, tzinfo=timezone.utc)}
        frozen = copy.deepcopy(report)
        (entry,) = live.reconcile_history(None, report)  # no history yet
        self.assertNotIn('ai_ideas', entry)
        self.assertEqual(entry['when'], '2026-10-05 00:00:00+00:00')  # as state.json writes it (default=str)
        self.assertEqual(report, frozen)
        report['orders'][0]['result'] = 'changed later'
        self.assertEqual(entry['orders'][0]['result'], 'error: HTTP Error 403: Forbidden')  # not aliased to the report
        self.assertEqual(len(live.reconcile_history({'not': 'a list'}, frozen)), 1)  # an unreadable history starts again

    def test_never_raises(self):
        circular = {'orders': [submitted()]}
        circular['self'] = circular
        for report in (circular, {'orders': 5}, {'orders': [submitted()], 'x': float('nan')} | {'bad': object()}):
            try:
                out = live.reconcile_history([], report)
            except Exception as e:  # pragma: no cover - the assertion below names it
                self.fail(f'raised {e!r}')
            if report is circular or report.get('orders') == 5:
                self.assertIsNone(out)
        self.assertIsNone(live.reconcile_history([], {'orders': [submitted()]}, cap='x'))


class Served(unittest.TestCase):
    def test_recent_reconciles_are_newest_first_and_capped(self):
        reports = [{'id': f'2026-10-05-reconcile-{1000 + i:04d}', 'at': f'2026-10-05T14:{i:02d}:00+00:00', 'session': 'reconcile',
                    'executed': True, 'orders': [submitted()]} for i in range(12)]
        rows = service.recent_reconciles(reports)
        self.assertEqual(len(rows), service.RECENT_RECONCILES)
        self.assertEqual([r['id'] for r in rows[:2]], ['2026-10-05-reconcile-1011', '2026-10-05-reconcile-1010'])
        self.assertEqual((service.recent_reconciles(None), service.recent_reconciles([])), ([], []))


if __name__ == '__main__':
    unittest.main()
