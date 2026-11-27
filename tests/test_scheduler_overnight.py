"""The overnight risk refresh and the crypto planner event (expert critique round 4, ranks 4 and 13: R4-BB-04, R4-TV-04,
R4-PPX-04, R4-PPX-06).

Rank 4: ``book.risk`` was refreshed hourly and only early after an account outage, so after the 00:10 UTC session sold
about $4.45k of crypto (38% of the crypto book) it described the book before the session for up to an hour, and a
minute-stop fill never refreshed it. Now (terminal/scheduler.py) a fill owes a run: the risk job runs on the first pass
whose account read holds other positions (symbol -> qty) than its last run used (``risk_fill``), reusing that day's
bars, while a re-mark (same quantities) owes nothing. The run also reads this process's plan for the post-plan book.

Rank 13: the planner logged 'New plan' only when the US orders changed, so the 21:12Z crypto plan (no ADA or DOT sell)
superseded the analyst's 20:43Z read with no event. Now the preview logs 'Crypto plan changed for <session>: + buy DOT;
− sell ADA (14 orders)' when the crypto session's order set (side and coin) changes, under its own kind 'crypto_plan'
(re-review of #749: as kind 'plan' the Desk's timeline diffed it as a whole plan, 'US session 1 -> 0 orders'); every
'plan' row stays a 'New plan.' row, and lab.desk.regime's ``PLAN_EVENT`` does not match the wording either, so
``plan_changes`` (US orders) reads the same events as before. ``/api/pulse`` ``events`` carries the new kind.

Review of #749: a run between the NYSE close and the moment its daily bar has settled (20 minutes later) could only
value the shares at the broker's last trade, an after-hours print, and nothing ran the job again until its next hour.
Now a class completing a session owes a run (``risk_session``). No network, no credentials, no sleep."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

from tests import test_scheduler_warm_restart as warm
from tests.test_scheduler_warm_restart import scheduler  # terminal/scheduler.py, as the warm-restart tests import it
from lab.desk import regime
from lab.core import activity

PLAN = warm.fixture_plan()  # the 2026-10-08 production plan (crypto session 2026-10-08T00:10Z)


def account(**qty):
    """A current account read holding SPY and BTC (``qty`` overrides a quantity; marks move with ``mv``)."""
    q = {'SPY': 12.0, 'BTCUSD': 0.0686, **{k: v for k, v in qty.items() if k != 'mv'}}
    mv = qty.get('mv', 1.0)
    return {'account': {'status': 'current', 'equity': 98_500.0}, 'sleeves': {},
            'positions': [{'symbol': s, 'asset_class': 'crypto' if s.endswith('USD') else 'us_equity', 'qty': x,
                           'market_value': round(x * (774.0 if s == 'SPY' else 81_600.0) * mv, 2), 'owners': ['x']}
                          for s, x in q.items() if x]}


class Clock:
    now = 1_790_000_000.0

    @classmethod
    def time(cls):
        return cls.now


class FillOwesRisk(warm.WarmCase):
    """A fill (a session's or a minute stop's) owes the risk job a run in that pass; a re-mark does not."""
    loop = warm.FirstPass.loop

    def run_passes(self, reads, preview=None, sessions=None):
        """One pass a minute per account read in ``reads`` (``warm.FAILED``: a failed account read), with the real risk
        job; the bar read (``lab.desk.risk.fetch_bars``) and the view (``lab.desk.risk.build``) are counted. ``sessions``: the
        completed sessions (``lab.desk.risk.sessions_through``) in each pass, the last one holding on (default: 10-07 for
        both classes throughout). Returns ``(bar reads, views)``: the pass of each bar read, and (pass, SPY qty, plan)
        of each view built."""
        reads, fetched, built, passes = list(reads), [], [], []
        sessions = sessions or [{'stocks': '2026-10-07', 'crypto': '2026-10-07'}]

        def account_job():
            out = reads.pop(0)
            if out is warm.FAILED:
                raise scheduler.ReadFailed('Alpaca account read failed: ReadTimeout: timed out', warm.FAILED_ACCOUNT)
            return out

        def fetch_bars(symbols, now, headers, fetch=None):
            fetched.append(len(passes))
            return {s: [{'t': '2026-10-07T04:00:00Z', 'c': 1.0}] for s, _ in symbols}, {'stocks': {'through': '2026-10-07'}}

        def build(account, bars, now, plan=None):
            qty = {p['symbol']: p['qty'] for p in account['positions']}
            built.append((len(passes), qty.get('SPY'), plan))
            return {'book': {'vol_1d_usd': 1.0}, 'window': {'last': '2026-10-07'}}
        jobs = {name: (lambda: {}) for name in scheduler.JOB_FNS}
        jobs.update(account=account_job, risk=scheduler.risk_job, preview=preview or (lambda: {}))
        def through(now):
            return dict(sessions[min(len(passes), len(sessions) - 1)])
        with patch('lab.trading.safety.market_data_headers', return_value={'APCA-API-KEY-ID': 'PKTEST'}), \
                patch('lab.desk.risk.fetch_bars', side_effect=fetch_bars), patch('lab.desk.risk.build', side_effect=build), \
                patch('lab.desk.risk.sessions_through', side_effect=through):
            self.loop(jobs, passes=len(reads), clock=Clock, step=60, between=passes.append)
            if scheduler._RISK.thread:
                scheduler._RISK.thread.join(10)
        return fetched, built

    def test_a_fill_runs_the_risk_in_that_pass_on_that_days_bars(self):
        """Pass 1 runs by cadence; pass 3's account read shows the session's fill (SPY 12 -> 10), so the risk runs in
        pass 3, 57 minutes before its cadence, on the bars pass 1 read; passes 2, 4 and 5 (the same quantities, marks
        moved in pass 5) owe nothing."""
        fetched, built = self.run_passes([account(), account(), account(SPY=10.0), account(SPY=10.0), account(SPY=10.0, mv=1.01)])
        self.assertEqual([(n, qty) for n, qty, _ in built], [(0, 12.0), (2, 10.0)])
        self.assertEqual(fetched, [0])  # pass 3 reused pass 1's bars: same symbols, same completed sessions
        job = scheduler.JOBS['risk']
        self.assertEqual((job['runs'], job['error']), (2, None))
        self.assertEqual(job['value']['sources']['stocks']['window_last'], '2026-10-07')
        self.assertEqual(scheduler._RISK_BOOK['positions'], {'SPY': 10.0, 'BTCUSD': 0.0686})

    def test_a_stop_that_closes_a_coin_owes_a_run_and_a_new_coin_reads_its_bars(self):
        fetched, built = self.run_passes([account(), account(BTCUSD=0.0), account(BTCUSD=0.0, DOTUSD=55.0)])
        self.assertEqual([n for n, _, _ in built], [0, 1, 2])  # the stop's fill (pass 2), then a buy (pass 3)
        self.assertEqual(fetched, [0, 2])  # DOT was in no read: pass 3 reads the bars again

    def test_no_fill_run_while_the_account_fails_or_a_run_is_in_flight(self):
        fetched, built = self.run_passes([account(), warm.FAILED, account(SPY=10.0)])
        self.assertEqual([n for n, _, _ in built], [0, 2])  # nothing in the failed pass; the fill once it reads again
        with patch.dict(scheduler.JOBS['account'], value=account(SPY=8.0)), \
                patch.dict(scheduler._RISK_BOOK, positions={'SPY': 10.0, 'BTCUSD': 0.0686}):
            self.assertTrue(scheduler.risk_fill())
            self.assertTrue(scheduler.risk_owed())
            with patch.object(scheduler._RISK, 'progress', return_value=(3, True)):
                self.assertFalse(scheduler.risk_owed())  # the run in flight publishes its own outcome
        with patch.dict(scheduler.JOBS['account'], value=warm.FAILED_ACCOUNT), \
                patch.dict(scheduler._RISK_BOOK, positions={'SPY': 10.0}):
            self.assertFalse(scheduler.risk_fill())
        with patch.dict(scheduler.JOBS['account'], value=account()), patch.dict(scheduler._RISK_BOOK, positions=None):
            self.assertFalse(scheduler.risk_fill())  # no run yet: the cadence runs it

    def test_the_run_reads_this_process_plan_never_a_restored_one(self):
        plan = warm.fixture_plan(datetime.now(timezone.utc))
        fetched, built = self.run_passes([account()], preview=lambda: plan)
        self.assertIs(built[0][2], plan)
        with patch.dict(scheduler.JOBS['preview'], value=plan, restored={'ok_at': 'x', 'source': 'y', 'at': None}):
            self.assertIsNone(scheduler.current('preview'))  # what risk_job passes for a restored plan


class SessionOwesRisk(warm.WarmCase):
    """Review of #749: a class completing a session (the NYSE close's bar settled 20 minutes after the close, as the
    market read counts it, #760; a coin's UTC day 15 minutes after midnight UTC) owes the risk job a run on the next
    pass, reading the new bars."""
    loop = warm.FirstPass.loop
    run_passes = FillOwesRisk.run_passes
    BEFORE = {'stocks': '2026-10-07', 'crypto': '2026-10-07'}  # 16:05 ET on 10-08: the 10-08 bar is not readable yet
    CLOSED = {'stocks': '2026-10-08', 'crypto': '2026-10-07'}  # 16:20 ET: settled

    def test_the_close_becoming_readable_runs_the_risk_on_the_new_bars(self):
        """Pass 1 runs by cadence at 16:05 ET (shares at the last trade, 'extended_hours_last'); in pass 3 the 10-08 bar
        is readable, so the risk runs then on a new read (not the reused one), 58 minutes before its cadence; passes 2, 4
        and 5 owe nothing. Before, nothing ran until the hour: the after-hours marks were served for up to 75 minutes."""
        fetched, built = self.run_passes([account()] * 5, sessions=[self.BEFORE, self.BEFORE, self.CLOSED])
        self.assertEqual([n for n, _, _ in built], [0, 2])
        self.assertEqual(fetched, [0, 2])  # the new session is in no earlier read
        self.assertEqual(scheduler._RISK_BOOK['through'], self.CLOSED)
        self.assertEqual(scheduler.JOBS['risk']['runs'], 2)

    def test_a_coins_new_utc_day_runs_it_too_and_a_failing_account_waits(self):
        utc = {'stocks': '2026-10-08', 'crypto': '2026-10-08'}  # 00:15 UTC on 10-09
        fetched, built = self.run_passes([account(), warm.FAILED, account(), account()], sessions=[self.CLOSED, utc])
        self.assertEqual([n for n, _, _ in built], [0, 2])  # not while the account read fails: once it reads again
        self.assertEqual(fetched, [0, 2])
        self.assertEqual((scheduler.JOBS['risk']['runs'], scheduler.JOBS['risk']['error']), (2, None))  # no failing run
        with patch.dict(scheduler.JOBS['account'], value=account()), patch.dict(scheduler._RISK_BOOK, through=None), \
                patch('lab.desk.risk.sessions_through', return_value=utc):
            self.assertFalse(scheduler.risk_session())  # no run yet: the cadence runs it
            self.assertFalse(scheduler.risk_owed())


def crypto_plan(session='2026-10-09T00:10:00+00:00', orders=()):
    return {'status': 'preview', 'session_at': '2026-10-09T10:00:00-04:00', 'computed_at': '2026-10-08T21:11:49+00:00',
            'orders': [{'symbol': 'VNQ', 'side': 'sell', 'qty': '18'}],
            'crypto': {'session_at': session, 'orders': [dict(o) for o in orders]}}


SELLS = [{'symbol': f'{c}/USD', 'side': 'sell', 'qty': '1'} for c in ('ADA', 'ARB', 'BCH', 'BTC', 'CRV', 'DOGE', 'ETH', 'LTC',
                                                                       'PEPE', 'SHIB', 'SOL', 'SUSHI', 'XRP', 'YFI')]


class CryptoPlanEvent(warm.WarmCase):
    """The preview logs a change of the crypto session's order set as its own planner event."""

    KINDS = {'plan', 'crypto_plan'}  # the planner's events: whole plans and crypto changes (served kinds)

    def preview_runs(self, *plans):
        """``scheduler.preview`` once per plan, published as the loop publishes it; returns the planner events logged."""
        for plan in plans:
            with patch('lab.trading.live.preview', return_value=json.loads(json.dumps(plan))):
                scheduler.run_job('preview', scheduler.preview)
            self.assertIsNone(scheduler.JOBS['preview']['error'])
        return [e['message'] for e in reversed(activity.recent(50, self.KINDS))]

    def test_a_changed_order_set_is_logged_with_its_side_and_coin(self):
        before = SELLS[:1] + SELLS[2:] + [{'symbol': 'AAVE/USD', 'side': 'sell', 'qty': '2'}]  # ADA ... YFI less ARB, plus AAVE
        after = [{'symbol': 'DOT/USD', 'side': 'buy', 'notional': '71.09'}] + SELLS[1:]  # DOT and ARB in; ADA, AAVE out
        events = self.preview_runs(crypto_plan(orders=before), crypto_plan(orders=after))
        self.assertEqual(events[1:], ['Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; + sell ARB; − sell ADA; − sell AAVE '
                                      '(14 orders)'])
        self.assertTrue(events[0].startswith('New plan. US session'))  # the first plan's US event, as before
        self.assertEqual(activity.recent(1, self.KINDS)[0]['kind'], 'crypto_plan')

    def test_every_plan_row_is_a_whole_plan_and_the_crypto_row_has_its_own_kind(self):
        # Re-review of #749: the Desk's timeline (desk-model.js) diffs every 'plan' row against the previous one as a
        # whole plan. Logged as 'plan', the crypto row between two 'New plan.' rows read 'Plan changed: US session
        # 1 -> 0 orders (- sell 18 VNQ); crypto session 15 -> - orders', and the next 'New plan.' row 'US session 0 -> 2
        # orders (+ buy 1 IEF, sell 18 VNQ)' (develop's, #742's and #744's desk-model.js alike).
        vnq = [{'symbol': 'VNQ', 'side': 'sell', 'qty': '18'}]
        before = SELLS + [{'symbol': 'AAVE/USD', 'side': 'sell', 'qty': '2'}]
        after = [o for o in SELLS if o['symbol'] != 'ADA/USD'] + [{'symbol': 'DOT/USD', 'side': 'buy', 'notional': '71.09'}]
        self.preview_runs(crypto_plan(orders=before) | {'orders': vnq}, crypto_plan(orders=after) | {'orders': vnq},
                          crypto_plan(orders=after) | {'orders': [{'symbol': 'IEF', 'side': 'buy', 'qty': '1'}] + vnq})
        rows = [(e['kind'], e['message']) for e in reversed(activity.recent(50))]
        self.assertEqual(rows, [
            ('plan', 'New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 15 orders'),
            ('crypto_plan', 'Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA; − sell AAVE (14 orders)'),
            ('plan', 'New plan. US session 2026-10-09T10:00: buy 1 IEF, sell 18 VNQ; crypto session: 14 orders')])
        self.assertTrue(all(m.startswith('New plan. ') for m in (e['message'] for e in activity.recent(50, {'plan'}))))

    def test_the_pulse_carries_the_crypto_plan_event(self):
        self.preview_runs(crypto_plan(orders=SELLS), crypto_plan(orders=SELLS[1:]))
        events = [(e['kind'], e['message']) for e in warm.service.pulse()['events']]
        self.assertEqual(events[0], ('crypto_plan', 'Crypto plan changed for 2026-10-09T00:10Z: − sell ADA (13 orders)'))
        self.assertEqual([k for k, _ in events], ['crypto_plan', 'plan'])

    def test_the_round_4_example(self):
        before = [o for o in SELLS if o['symbol'] != 'DOT/USD']
        after = [o for o in SELLS if o['symbol'] != 'ADA/USD'] + [{'symbol': 'DOT/USD', 'side': 'buy', 'notional': '71.09'}]
        events = self.preview_runs(crypto_plan(orders=before), crypto_plan(orders=after))
        self.assertEqual(events[-1], 'Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA (14 orders)')

    def test_a_resize_the_first_plan_or_a_restored_one_logs_no_crypto_event(self):
        resized = [{**o, 'qty': '3'} for o in SELLS]
        events = self.preview_runs(crypto_plan(orders=SELLS), crypto_plan(orders=resized))
        self.assertEqual([e for e in events if e.startswith('Crypto')], [])  # sizes moved, the set did not
        self.assertEqual(len(events), 1)  # the US orders did not change either
        with patch.dict(scheduler.JOBS['preview'], value=crypto_plan(orders=SELLS[:3]), restored={'ok_at': 'x', 'source': 'y', 'at': None}):
            self.assertIsNone(scheduler.crypto_plan_change(scheduler.current('preview') or {}, crypto_plan(orders=SELLS)))
        self.assertIsNone(scheduler.crypto_plan_change({}, crypto_plan(orders=SELLS)))
        self.assertIsNone(scheduler.crypto_plan_change({'status': 'preview'}, crypto_plan(orders=SELLS)))  # no crypto block

    def test_a_crypto_block_without_a_plan_is_unavailable_not_zero_orders(self):
        # #3049: waiting for the Bybit baseline (lab/trading/live_view.py) the block has ``error`` and ``orders: []``.
        # The 'New plan' row said 'crypto session: 0 orders' and the change row removed all 14 coins '(0 orders)'
        waiting = crypto_plan() | {'orders': [{'symbol': 'IEF', 'side': 'buy', 'qty': '1'}]}
        waiting['crypto'] |= {'status': 'waiting_baseline', 'error': 'waiting for the bybit baseline'}
        events = self.preview_runs(crypto_plan(orders=SELLS), waiting, crypto_plan(orders=SELLS[:1]))
        self.assertEqual(events, ['New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 14 orders',
                                  'New plan. US session 2026-10-09T10:00: buy 1 IEF; crypto session: plan unavailable',
                                  'Crypto plan unavailable for 2026-10-09T00:10Z: waiting for the bybit baseline',
                                  'New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 1 orders',
                                  'Crypto plan changed for 2026-10-09T00:10Z: + sell ADA (1 orders)'])
        self.assertIsNone(scheduler.crypto_plan_change(waiting, waiting))  # said once
        self.assertEqual(regime.plan_event(events[1]), ('2026-10-09T10:00', ['buy 1 IEF']))

    def test_a_later_session_lists_its_orders_as_added(self):
        events = self.preview_runs(crypto_plan(orders=SELLS),
                                   crypto_plan('2026-10-10T00:10:00+00:00', [{'symbol': 'BTC/USD', 'side': 'buy', 'notional': '25'}]))
        self.assertEqual(events[-1], 'Crypto plan changed for 2026-10-10T00:10Z: + buy BTC (1 orders)')

    def test_plan_event_and_plan_changes_never_read_it(self):
        message = 'Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA (14 orders)'
        self.assertIsNone(regime.PLAN_EVENT.fullmatch(message))
        self.assertIsNone(regime.plan_event(message))
        t = datetime(2026, 10, 8, 20, 43, 26, tzinfo=timezone.utc)
        us = [{'kind': 'plan', 'at': (t - timedelta(hours=4)).isoformat(),
               'message': 'New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 15 orders'},
              {'kind': 'plan', 'at': (t + timedelta(minutes=29)).isoformat(),
               'message': 'New plan. US session 2026-10-09T10:00: buy 1 IEF, sell 18 VNQ; crypto session: 14 orders'}]
        crypto = [{'kind': k, 'at': (t + timedelta(minutes=28)).isoformat(), 'message': message}
                  for k in ('crypto_plan', 'plan')]  # its kind, and the wording under 'plan' as well
        self.assertEqual(regime.plan_changes(us + crypto, t), regime.plan_changes(us, t))
        self.assertEqual(regime.plan_changes(us + crypto, t), ['+ buy 1 IEF'])


if __name__ == '__main__':
    unittest.main()
