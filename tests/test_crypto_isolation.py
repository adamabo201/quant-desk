"""#3032: a failing crypto session fails closed for crypto only.

Before: when ``_plan_crypto`` (or the crypto venue's stale-order cancel) raised something that is not transient (a
missing Bybit baseline, a venue auth error, a bug), the exception left ``live._run`` before ``journal['crypto_attempt']``
was written, so ``crypto_due`` stayed true and every trader minute re-entered the crypto branch and raised again. The
Alpaca equity sessions (open, close, the reconciler) never ran that day, and ``terminal/scheduler.py`` ``trader`` never
reached the explore session or the crypto-missed alert after ``live.run``.

Now the attempt is recorded (retried after ``CRYPTO_RETRY``), the journal is left as it stood before the attempt (or as
``_save_on_abort`` saved it when an order went out), no executed crypto run is written (so the missed-session alert
still fires after 01:10 UTC), the equity session due that minute runs, and the failure is an error row in the activity
log. No network: netguard refuses it."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from lab.trading import live

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py

NOW = datetime(2026, 11, 18, 14, 35, tzinfo=timezone.utc)  # 09:35 New York, a Wednesday: the open session is due
CALENDAR = [{'date': '2026-11-17', 'open': '09:30', 'close': '16:00'}, {'date': '2026-11-18', 'open': '09:30', 'close': '16:00'}]


def alpaca():
    api = MagicMock(configured=True)
    api.get.side_effect = lambda path: CALENDAR if path.startswith('/v2/calendar') else []
    return api


class CryptoFailureDoesNotStarveEquities(unittest.TestCase):
    def setUp(self):
        self.journal = {'runs': [], 'sleeves': {'etf-sma-trend': {'shares': {'SPY': 10}}}}
        self.capi = MagicMock(configured=True)  # the crypto venue: a different broker from Alpaca
        self.plan = MagicMock(side_effect=lambda *a, **k: {'id': '2026-11-18-open', 'session': 'open', 'executed': True, 'orders': []})
        for p in (patch.object(live, 'crypto_api', return_value=self.capi), patch.object(live, 'alpaca_crypto_held', return_value=0.0),
                  patch.object(live, '_plan', self.plan), patch.object(live, 'due_session', return_value='open'),
                  patch.object(live, '_save')):
            self.save = p.start()
            self.addCleanup(p.stop)

    def failing_crypto(self, send=False):
        def plan_crypto(capi, journal, *a, **k):
            journal['sleeves']['bybit-crypto'] = {'kind': 'crypto', 'notional': {'BTC/USD': 1000.0}}  # a half-made plan
            if send:
                journal.setdefault('fill_book', {}).setdefault('pending', {})['lab-2026-11-18-crypto-BTC'] = {'qty': 0.01}
            raise RuntimeError('BaselineError: no Bybit spot baseline')
        return patch.object(live, '_plan_crypto', side_effect=plan_crypto)

    def test_the_equity_session_runs_and_the_attempt_is_recorded(self):
        with self.failing_crypto() as plan_crypto:
            out = live._run(alpaca(), self.journal, NOW, False, None)
        plan_crypto.assert_called_once()
        self.plan.assert_called_once()  # develop: RuntimeError leaves _run before the equity session
        self.assertEqual((out['id'], out['crypto_error']), ('2026-11-18-open', 'RuntimeError: BaselineError: no Bybit spot baseline'))
        self.assertEqual(self.journal['crypto_attempt'], NOW.isoformat())
        self.assertNotIn('bybit-crypto', self.journal['sleeves'])  # the half-made plan is not kept
        self.assertEqual([r['id'] for r in self.journal['runs']], ['2026-11-18-open'])  # no executed crypto run
        self.assertFalse(live.crypto_due(self.journal, NOW))
        self.assertTrue(live.crypto_due(self.journal, NOW + live.CRYPTO_RETRY))  # retried on the bounded schedule
        record = live.crypto_session_record(self.journal, expected=True)
        self.assertTrue(live.crypto_session_health(record, NOW)['missed'])  # the missed-session alert still fires

    def test_the_failure_reason_is_recorded_until_a_session_executes(self):  # #3039
        with self.failing_crypto():
            live._run(alpaca(), self.journal, NOW, False, None)
        record = live.crypto_session_record(self.journal, expected=True)
        self.assertEqual(record['last_failure'], {'at': NOW.isoformat(), 'error': 'RuntimeError: BaselineError: no Bybit spot baseline'})
        self.assertEqual(live.crypto_session_health(record, NOW)['last_failure'], record['last_failure'])
        self.journal['runs'].append({'id': f'{NOW.date().isoformat()}-crypto', 'session': 'crypto', 'executed': True})
        self.assertIsNone(live.crypto_session_record(self.journal, expected=True)['last_failure'])

    def test_the_next_minute_does_not_re_enter_the_crypto_session(self):
        with self.failing_crypto() as plan_crypto:
            live._run(alpaca(), self.journal, NOW, False, None)
            self.plan.side_effect = None
            self.plan.return_value = {'id': '2026-11-18-open', 'session': 'open', 'executed': True, 'orders': []}
            live._run(alpaca(), self.journal, NOW.replace(minute=36), False, None)
        plan_crypto.assert_called_once()

    def test_an_attempt_that_sent_an_order_keeps_what_it_saved(self):
        with self.failing_crypto(send=True):
            out = live._run(alpaca(), self.journal, NOW, True, None)
        self.assertIn('lab-2026-11-18-crypto-BTC', self.journal['fill_book']['pending'])  # the sent order is not lost
        self.assertEqual(self.journal['crypto_attempt'], NOW.isoformat())
        self.assertTrue(self.save.called)
        self.assertEqual(out['id'], '2026-11-18-open')

    def test_the_crypto_session_alone_returns_the_failure(self):
        with self.failing_crypto():
            out = live._run(alpaca(), self.journal, NOW, False, 'crypto')
        self.assertEqual((out['status'], out['id']), ('crypto_failed', '2026-11-18-crypto'))
        self.plan.assert_not_called()
        self.assertEqual(self.journal['crypto_attempt'], NOW.isoformat())


class CryptoVenueCancelDoesNotStarveEquities(unittest.TestCase):
    def test_a_venue_whose_order_list_raises_does_not_stop_the_run(self):
        api, capi = alpaca(), MagicMock(configured=True)

        def cancel(broker, now):
            if broker is capi:
                raise RuntimeError('bybit: 10003 invalid api key')
            return []
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, '_journal', return_value={'runs': [], 'sleeves': {}}), \
                patch.object(live, 'restore_fence', return_value=None), patch.object(live, 'crypto_api', return_value=capi), \
                patch.object(live, 'cancel_stale', side_effect=cancel), patch.object(live, 'check_intraday_stops', return_value=[]), \
                patch.object(live, '_run', return_value={'status': 'idle'}) as run:
            out = live.run(execute=True, now=NOW)
        run.assert_called_once()  # develop: the cancel's RuntimeError leaves live.run every minute
        self.assertEqual(out, {'status': 'idle', 'crypto_cancel_error': 'RuntimeError: bybit: 10003 invalid api key'})


class TraderShowsTheCryptoFailure(unittest.TestCase):
    def setUp(self):
        from lab.core import activity
        from lab.trading import switches
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for p in (patch.object(activity, 'LOG', Path(self.dir.name) / 'activity.jsonl'), patch.object(switches, 'observe'),
                  *(patch.dict(scheduler.JOBS[name]) for name in scheduler.JOBS)):
            p.start()
            self.addCleanup(p.stop)
        scheduler.JOBS['account']['value'] = {}

    def test_an_error_row_and_the_job_value_name_it(self):
        from lab.core import activity
        result = {'status': 'idle', 'crypto_error': 'RuntimeError: boom', 'crypto_cancel_error': 'RuntimeError: down'}
        with patch.object(live, 'run', return_value=result):
            value = scheduler.trader()
        errors = [r['message'] for r in activity.recent(100) if r['kind'] == 'error']
        self.assertTrue(any('Crypto session failed (RuntimeError: boom)' in m for m in errors), errors)
        self.assertTrue(any('stale-order cancel failed (RuntimeError: down)' in m for m in errors), errors)
        self.assertEqual((value['crypto_error'], value['crypto_cancel_error']), ('RuntimeError: boom', 'RuntimeError: down'))


if __name__ == '__main__':
    unittest.main()
