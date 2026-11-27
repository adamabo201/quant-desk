"""The decision trace of the strategy trader (lab/trading/decision_trace.py; #122 C19/C20, Astra's four amendments).

Proves: a real ``_plan`` run writes one schema-1 record per sleeve decision with its inputs (as of the value used),
constraints and orders; a failing trace never changes an order or stops state.json, and leaves a served failure marker;
caps and kills are captured when they bind; no-action and blocked decisions are recorded once per evaluation run, not
per poll; ids are deterministic and retries join their trace; fills join by client_order_id at read time; and orders
sent before the trace existed stay ``not recorded``.
"""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import decision_trace as dt, live
from lab.desk import evidence as ev
from tests.trading.test_live import FakeAlpaca, crypto_panel, experiment


def up_panel(symbols, refresh=False):
    """Every symbol rises steadily (each at its own pace), so a trend sleeve holds all of them."""
    idx = pd.bdate_range('2024-01-01', '2026-09-23')
    close = pd.DataFrame({s: np.linspace(50, 100 + 10 * i, len(idx)) for i, s in enumerate(symbols)}, idx)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1e6}


def at(hh, mm, day=24):  # New York (UTC-4)
    return datetime(2026, 9, day, hh + 4, mm, tzinfo=timezone.utc)


def flat_next_day(symbols, refresh=False):
    """The synthetic panel with a 2026-09-24 bar equal to the 23rd's, so the 25th's open sees the same prices."""
    p = up_panel(symbols)
    return {k: pd.concat([v, v.iloc[[-1]].set_axis([pd.Timestamp('2026-09-24')])]) for k, v in p.items()}


class NextDayAlpaca(FakeAlpaca):
    def get(self, path):
        if path.startswith('/v2/calendar') and 'end=2026-09-25' in path:
            return [{'date': '2026-09-24', 'open': '09:30', 'close': '16:00'}, {'date': '2026-09-25', 'open': '09:30', 'close': '16:00'}]
        return super().get(path)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        for p in (patch.object(live, 'STATE_DIR', self.dir), patch.object(live.data, 'panel', up_panel),
                  patch.dict(os.environ, {'DESK_COMMIT_SHA': 'abc1234def'})):
            p.start()
            self.addCleanup(p.stop)

    def run_open(self, api, exps, now=None):
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            return live.run(execute=True, now=now or at(10, 5))

    def records(self):
        return dt.read(self.dir)

    def by(self, sleeve, symbol):
        return next(r for r in self.records() if r['sleeve'] == sleeve and r['decision']['symbol'] == symbol)


class SessionRecords(Base):
    def test_a_real_open_session_writes_one_versioned_record_per_decision(self):
        api = FakeAlpaca()
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        report = self.run_open(api, exps)
        bought = {o['symbol'] for o in api.orders}
        self.assertTrue(bought)
        for sym in bought:
            r = self.by('trend', sym)
            self.assertEqual((r['schema'], r['session'], r['run_id'], r['status']), (1, 'open', '2026-09-24-open', 'sent'))
            self.assertEqual(r['code_commit'], 'abc1234def')
            self.assertEqual(r['decided_at'], report['at'])
            d = r['decision']
            self.assertEqual((d['unit'], d['prior_qty'], d['reason_code']), ('shares', 0.0, 'enter'))
            self.assertEqual(d['target_qty'], report['sleeves']['trend']['shares'][sym])
            self.assertAlmostEqual(d['target_weight'], report['sleeves']['trend']['weights'][sym])
            self.assertEqual(r['orders'], [f'lab-2026-09-24-open-{sym}'])
            self.assertEqual(r['submissions'][0]['result'], 'accepted')
            names = {i['name']: i for i in r['inputs']}
            # Amendment 3: the close used is the completed bar of 2026-09-23, dated as such, not the write time.
            self.assertEqual((names[f'{sym} close']['as_of'], names[f'{sym} close']['unit']), ('2026-09-23', 'USD/share'))
            self.assertAlmostEqual(names[f'{sym} close']['value'], report['sleeves']['trend']['explain'][sym]['close'])
            self.assertEqual((names['account equity']['value'], names['account equity']['unit']), (100000.0, 'USD'))
            self.assertIn('config window', names)
            self.assertEqual({c['rule'] for c in r['constraints']} >= {'session'}, True)
            self.assertEqual(r['account'], {'held_qty': 0.0, 'net_target_qty': d['target_qty']})
        state = json.loads((self.dir / 'state.json').read_text())
        self.assertEqual(state['decision_trace']['outbox'], [])  # flushed before state.json

    def test_dry_runs_and_previews_write_no_trace(self):
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        with patch.object(live, 'Alpaca', return_value=FakeAlpaca()), patch.object(live, 'passing', return_value=exps):
            live.run(execute=False, now=at(10, 5))
            live.preview(now=at(3, 0))
        self.assertFalse((self.dir / dt.FILE).exists())

    def test_a_failing_trace_sends_the_same_orders_saves_state_and_leaves_a_marker(self):
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        good = FakeAlpaca(positions={'XYZ': 5})
        self.run_open(good, exps)
        clean = json.loads((self.dir / 'state.json').read_text())

        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        bad = FakeAlpaca(positions={'XYZ': 5})
        with patch.object(live, 'STATE_DIR', Path(other.name)), \
                patch.object(dt, 'session_records', side_effect=RuntimeError('builder bug')), \
                patch.object(dt, 'flush', side_effect=OSError('disk full')):
            self.run_open(bad, exps)
        self.assertEqual(bad.orders, good.orders)  # byte-identical order bodies, in the same order
        broken = json.loads((Path(other.name) / 'state.json').read_text())
        failures = [f for f in broken.pop('decision_trace')['failures'] if f['stage'] == 'build']
        clean.pop('decision_trace')
        self.assertEqual(json.dumps(broken, sort_keys=True), json.dumps(clean, sort_keys=True))  # the same state, saved
        self.assertEqual(len(failures), 1)
        self.assertEqual(sorted(failures[0]['orders']), sorted(o['client_order_id'] for o in bad.orders))
        self.assertFalse((Path(other.name) / dt.FILE).exists())

    def test_a_failed_write_is_retried_and_marked_until_then(self):
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        with patch.object(dt, 'flush', side_effect=OSError('disk full')):
            self.run_open(FakeAlpaca(), exps)
        state = json.loads((self.dir / 'state.json').read_text())
        queued = state['decision_trace']['outbox']
        self.assertTrue(queued)
        self.assertEqual(state['decision_trace']['failures'][-1]['stage'], 'write')
        live._save(state)  # the next save writes the queue
        self.assertEqual({r['trace_id'] for r in self.records()}, {r['trace_id'] for r in queued})

    def test_a_malformed_decision_trace_value_still_saves_state_and_leaves_orders_unchanged(self):
        """#177: the queue-size log lines in _save computed their count outside any guard, so a malformed
        decision_trace value in state (not a dict) crashed _save itself before state.json was written."""
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        good = FakeAlpaca(positions={'XYZ': 5})
        self.run_open(good, exps)
        clean_order_ids = [o['client_order_id'] for o in good.orders]

        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        state_dir = Path(other.name)
        state_dir.mkdir(exist_ok=True)
        (state_dir / 'state.json').write_text(json.dumps({'sleeves': {}, 'runs': [], 'decision_trace': 'not-a-dict'}))
        bad = FakeAlpaca(positions={'XYZ': 5})
        with patch.object(live, 'STATE_DIR', state_dir):
            self.run_open(bad, exps)  # must not raise: state.json is still saved
        self.assertEqual([o['client_order_id'] for o in bad.orders], clean_order_ids)  # orders unaffected
        state = json.loads((state_dir / 'state.json').read_text())
        self.assertTrue(state['sleeves'])  # state.json was saved despite the malformed value

    def test_constraints_are_captured_when_a_cap_binds(self):
        trend = experiment('etf-sma-trend', 'sma_trend', ['SPY'], {'window': 50}, 0.7)
        capped = experiment('credit-spread-equity-filter', 'sma_trend', ['GLD'], {'window': 50}, 0.1)
        trend.allocation_rule = {'rule': 'sharpe', 'rule_allocation': 0.63, 'freed_in': 0.07, 'freed_from': ['credit-spread-equity-filter']}
        capped.allocation_rule = {'rule': 'sharpe', 'rule_allocation': 0.37,
                                  'cap': {'max': 0.1, 'decided': '2026-09-26', 'by': 'user', 'reason': 'PBO', 'freed': 0.27,
                                          'to_cash': 0.2, 'kill': -0.25}}
        self.run_open(FakeAlpaca(), [trend, capped])
        cap = {c['rule']: c for c in self.by('credit-spread-equity-filter', 'GLD')['constraints']}
        self.assertEqual((cap['allocation_cap']['value'], cap['allocation_cap']['limit']), (0.1, 0.1))
        self.assertEqual(cap['cash_share']['value'], 0.2)
        self.assertEqual((cap['allocation_cap_kill']['limit'], cap['allocation_cap_kill']['effect']), (-0.25, 'not triggered'))
        self.assertIn('max_sleeve_share', cap)
        took = {c['rule']: c for c in self.by('etf-sma-trend', 'SPY')['constraints']}
        self.assertEqual(took['allocation_cap_freed_in']['value'], 0.07)
        self.assertEqual(took['sleeve_kill']['limit'], -0.20)

    def test_a_kill_that_binds_is_recorded_with_its_value_and_the_sale(self):
        trend = experiment('etf-sma-trend', 'sma_trend', ['SPY'], {'window': 50}, 0.56)
        last = float(up_panel(['SPY'])['close']['SPY'].iloc[-1])
        mark = last / 0.8
        live._save({'sleeves': {'etf-sma-trend': {'shares': {'SPY': 10}, 'marks': {'SPY': mark}, 'capital': 10 * mark,
                                                  'nav': 1.0, 'peak': 1.0}}, 'runs': []})
        api = FakeAlpaca(positions={'SPY': 10})
        self.run_open(api, [trend])
        r = self.by('etf-sma-trend', 'SPY')
        self.assertEqual((r['decision']['reason_code'], r['decision']['target_qty'], r['decision']['prior_qty']), ('killed', 0.0, 10.0))
        self.assertEqual((r['status'], r['orders']), ('sent', ['lab-2026-09-24-open-SPY']))
        kill = {c['rule']: c for c in r['constraints']}['sleeve_kill']
        self.assertAlmostEqual(kill['value'], -0.20)
        self.assertEqual(kill['limit'], -0.20)
        self.assertTrue(kill['effect'].startswith('fired this session'))


class NoActionAndBlocked(Base):
    """Amendment 1: evaluated no-action and blocked decisions are recorded, once per evaluation run."""

    def test_an_unchanged_target_is_a_decided_hold_record_without_an_order(self):
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        api = NextDayAlpaca()
        with patch.object(live.data, 'panel', flat_next_day):
            self.run_open(api, exps)
            first = len(api.orders)
            api.positions = {o['symbol']: float(o['qty']) for o in api.orders}  # filled: the account is on target
            self.run_open(api, exps, now=at(10, 5, day=25))
        self.assertTrue(first)
        self.assertEqual(len(api.orders), first)  # nothing to trade the next day
        nxt = [r for r in self.records() if r['run_id'] == '2026-09-25-open']
        self.assertEqual({r['decision']['symbol'] for r in nxt}, {o['symbol'] for o in api.orders})
        self.assertEqual({(r['status'], tuple(r['orders'])) for r in nxt}, {('decided', ())})
        # the flat day nudges the weights: a change below the minimum trade keeps the prior target, and says so
        for r in nxt:
            self.assertIn(r['decision']['reason_code'], ('hold', 'min_trade_hold'))
            self.assertEqual(r['decision']['delta'], 0.0)
            if r['decision']['reason_code'] == 'min_trade_hold':
                c = {c['rule']: c for c in r['constraints']}['min_trade_fraction']
                self.assertLess(c['value'], c['limit'])

    def test_a_stale_sleeve_is_a_skipped_record(self):
        stale = lambda symbols, refresh=False: {k: v.loc[:'2026-09-22'] for k, v in up_panel(symbols).items()}
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        with patch.object(live.data, 'panel', stale):
            self.run_open(FakeAlpaca(), exps)
        (r,) = self.records()
        self.assertEqual((r['status'], r['decision']['reason_code'], r['decision']['symbol']), ('skipped', 'stale_data', None))
        stale_c = {c['rule']: c for c in r['constraints']}['stale_data']
        self.assertEqual(stale_c['value'], ['SPY', 'GLD'])

    def test_a_latched_kill_is_one_sleeve_record_per_session(self):
        trend = experiment('etf-sma-trend', 'sma_trend', ['SPY'], {'window': 50}, 0.56)
        live._save({'sleeves': {}, 'runs': [], 'killed': {'etf-sma-trend': {'at': '2026-09-20T14:05:00+00:00', 'nav': 0.8, 'peak': 1.0,
                                                                            'drawdown': -0.2, 'rule': 'sleeve_kill', 'kill_drawdown': -0.2}}})
        self.run_open(FakeAlpaca(), [trend])
        (r,) = self.records()
        self.assertEqual((r['decision']['reason_code'], r['decision']['symbol'], r['status']), ('killed', None, 'decided'))
        self.assertIn('latched since 2026-09-20', {c['rule']: c for c in r['constraints']}['sleeve_kill']['effect'])

    def test_reconcile_polls_that_send_nothing_write_nothing_and_its_orders_join_one_trace_per_day(self):
        api = FakeAlpaca(positions={'EFA': 127})
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {
            'etf-sma-trend': {'shares': {'SPY': 17, 'EFA': 127}}}})
        t = at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            for m in (0, 6, 12, 18):  # two attempts, then two polls that give up
                live.run(execute=True, now=t + timedelta(minutes=m))
        (r,) = self.records()
        self.assertEqual((r['sleeve'], r['decision']['reason_code'], r['decision']['symbol']), ('account', 'reconcile', 'SPY'))
        self.assertEqual(r['attempts'], 2)  # amendment 2: the retried order joined its trace
        self.assertEqual(r['orders'], ['lab-rec-2026-09-24-1030-SPY', 'lab-rec-2026-09-24-1036-SPY'])

    def test_reconcile_ids_split_when_the_target_changes_but_still_join_retries_of_one_target(self):
        """#177: a shared per-day reconcile id let an earlier order's evidence show a later decision."""
        api = FakeAlpaca(positions={'EFA': 127})
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {
            'etf-sma-trend': {'shares': {'SPY': 17, 'EFA': 127}}}})
        t = at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            live.run(execute=True, now=t)                        # attempt 1 at target 17
            live.run(execute=True, now=t + timedelta(minutes=6))  # attempt 2 at target 17: the limit; joins the same trace
            state = json.loads((self.dir / 'state.json').read_text())
            state['sleeves']['etf-sma-trend']['shares']['SPY'] = 30  # the sleeve's target changes mid-day
            (self.dir / 'state.json').write_text(json.dumps(state))
            live.run(execute=True, now=t + timedelta(minutes=12))  # attempt 1 at the new target 30: its own trace
            live.run(execute=True, now=t + timedelta(minutes=18))  # attempt 2 at the new target 30: joins that trace
        recs = sorted(self.records(), key=lambda r: r['decided_at'])
        self.assertEqual(len(recs), 2)  # two targets that day: two traces, not one
        old, new = recs
        self.assertNotEqual(old['trace_id'], new['trace_id'])
        self.assertEqual((old['decision']['target_qty'], old['attempts'], old['orders']),
                         (17, 2, ['lab-rec-2026-09-24-1030-SPY', 'lab-rec-2026-09-24-1036-SPY']))
        self.assertEqual((new['decision']['target_qty'], new['attempts'], new['orders']),
                         (30, 2, ['lab-rec-2026-09-24-1042-SPY', 'lab-rec-2026-09-24-1048-SPY']))


class Ids(Base):
    """Amendment 2: ids are deterministic from (run, session, sleeve, symbol); a retry joins its trace."""

    def rec(self, when, cid):
        return dt.make(run_id='2026-09-25-crypto', session='crypto', sleeve='crypto-trend', at=when,
                       decision={'symbol': 'BTC/USD', 'unit': 'USD', 'target_qty': 100.0, 'prior_qty': 0.0, 'delta': 100.0,
                                 'reason_code': 'enter'},
                       orders=[{'client_order_id': cid, 'result': 'accepted'}])

    def test_the_id_does_not_depend_on_the_attempt_time_and_retries_merge(self):
        a = self.rec('2026-09-25T00:10:00+00:00', 'lab-2026-09-25-crypto-0010-BTCUSD')
        b = self.rec('2026-09-25T00:26:00+00:00', 'lab-2026-09-25-crypto-0026-BTCUSD')
        self.assertEqual(a['trace_id'], b['trace_id'])
        self.assertTrue(ev.valid_id('decision', a['trace_id']))
        dt.queue(j := {}, [a, b])
        dt.flush(j, self.dir)
        (r,) = self.records()
        self.assertEqual(r['orders'], ['lab-2026-09-25-crypto-0010-BTCUSD', 'lab-2026-09-25-crypto-0026-BTCUSD'])
        self.assertEqual((r['attempts'], r['first_decided_at'], r['decided_at']),
                         (2, '2026-09-25T00:10:00+00:00', '2026-09-25T00:26:00+00:00'))

    def test_a_crypto_session_retried_after_stale_data_keeps_one_trace_per_sleeve_and_coin(self):
        api = FakeAlpaca()
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        late = datetime(2026, 9, 25, 10, 30, tzinfo=timezone.utc)
        stale = lambda symbols, refresh=False: {k: v.loc[:'2026-09-23'] for k, v in crypto_panel(symbols).items()}
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live, 'crypto_buy_holds', return_value={}):  # the price guard has its own tests (test_live)
            with patch.object(live.data, 'panel', stale):
                live.run(execute=True, now=late)
            with patch.object(live.data, 'panel', crypto_panel):
                live.run(execute=True, now=late.replace(minute=46))
        recs = self.records()
        btc = [r for r in recs if r['decision']['symbol'] == 'BTC/USD']
        self.assertEqual(len(btc), 1)
        self.assertEqual((btc[0]['status'], btc[0]['decision']['unit'], btc[0]['orders']),
                         ('sent', 'USD', ['lab-2026-09-25-crypto-1046-BTCUSD']))
        close = {i['name']: i for i in btc[0]['inputs']}['BTC/USD close']
        self.assertEqual((close['as_of'], close['unit']), ('2026-09-24', 'USD/coin'))
        self.assertEqual([r['decision']['reason_code'] for r in recs if r['decision']['symbol'] is None], ['stale_data'])


class TailCache(Base):
    """#185, Astra's P1: ``lab.desk.evidence._tail_traces`` trusted a cached offset whenever the file's size had not
    shrunk, so an in-place replacement by an equal-size or larger file was misread as a plain append: it seeked
    into unrelated bytes, dropped the replacement's own records, kept the stale ones, and could double-count
    attempts once combined with the rotated file's own copy of them. Identity (device+inode plus a content
    fingerprint) now gates reuse of the cached offset, not size alone."""

    def _rec(self, key, cid, symbol='SPY'):
        return dt.make(run_id='r', session='open', sleeve='s', at='2026-09-24T14:05:00+00:00', key=key,
                       decision={'symbol': symbol, 'unit': 'shares', 'target_qty': 1, 'prior_qty': 0, 'delta': 1,
                                 'reason_code': 'enter'},
                       orders=[{'client_order_id': cid, 'result': 'accepted'}])

    def test_plain_appends_are_tail_read_not_fully_reparsed(self):
        path = self.dir / dt.FILE
        r1 = self._rec('k1', 'cid-1')
        j = {}
        dt.queue(j, [r1])
        dt.flush(j, self.dir)
        by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r1['trace_id']})

        r2 = self._rec('k2', 'cid-2')
        dt.queue(j, [r2])
        dt.flush(j, self.dir)
        real_loads = json.loads
        calls = []
        with patch.object(ev, 'json') as mocked:
            mocked.loads.side_effect = lambda s, *a, **kw: (calls.append(s), real_loads(s))[1]
            by_id2, err2 = ev._tail_traces(path)
        self.assertIsNone(err2)
        self.assertEqual(len(calls), 1)  # only the newly appended line, not r1's again
        self.assertEqual(set(by_id2), {r1['trace_id'], r2['trace_id']})

    def test_a_same_size_replacement_is_reparsed_not_treated_as_an_append(self):
        path = self.dir / dt.FILE
        r1 = self._rec('k1', 'cid-1-padded-so-this-line-is-comfortably-the-longer-one')
        j = {}
        dt.queue(j, [r1])
        dt.flush(j, self.dir)
        ev._tail_traces(path)  # primes the cache at this file's current identity and offset
        old_bytes = path.read_bytes()

        r2 = self._rec('k2', 'cid-2')
        new_bytes = (json.dumps(r2) + '\n').encode()
        self.assertLess(len(new_bytes), len(old_bytes))
        new_bytes += b'\n' * (len(old_bytes) - len(new_bytes))  # pad with blank lines: same byte length, same inode
        path.write_bytes(new_bytes)
        self.assertEqual(path.stat().st_size, len(old_bytes))

        by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r2['trace_id']})  # reparsed from the start, not seeked into
        self.assertNotIn(r1['trace_id'], by_id)  # gone with the file it lived in, not double-counted

    def test_a_larger_replacement_is_reparsed_not_treated_as_an_append(self):
        path = self.dir / dt.FILE
        r1 = self._rec('k1', 'cid-1')
        j = {}
        dt.queue(j, [r1])
        dt.flush(j, self.dir)
        ev._tail_traces(path)
        old_size = path.stat().st_size

        r2, r3 = self._rec('k2', 'cid-2'), self._rec('k3', 'cid-3')
        new_bytes = (json.dumps(r2) + '\n' + json.dumps(r3) + '\n').encode()
        self.assertGreater(len(new_bytes), old_size)
        path.write_bytes(new_bytes)

        by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r2['trace_id'], r3['trace_id']})
        self.assertNotIn(r1['trace_id'], by_id)


    def test_a_rotation_between_opening_and_reading_gives_one_files_answer(self):
        """#190: size, identity and bytes come from the one open descriptor, so a rotation racing the call answers
        from the old file alone; the next call sees the fresh file and reparses it from the start."""
        path = self.dir / dt.FILE
        r1, r2 = self._rec('k1', 'cid-1'), self._rec('k2', 'cid-2')
        j = {}
        dt.queue(j, [r1])
        dt.flush(j, self.dir)
        real_open = open

        def rotating_open(p, *a, **kw):
            f = real_open(p, *a, **kw)
            os.rename(path, self.dir / 'rotated.jsonl')                       # the trader rotates right after we open
            path.write_bytes((json.dumps(r2) + '\n').encode())
            return f

        with patch.object(ev, 'open', rotating_open, create=True):
            by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r1['trace_id']})                         # the old file only, whole
        by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r2['trace_id']})                         # the fresh file, from its start

    def test_bytes_appended_after_fstat_wait_for_the_next_call(self):
        path = self.dir / dt.FILE
        r1, r2 = self._rec('k1', 'cid-1'), self._rec('k2', 'cid-2')
        j = {}
        dt.queue(j, [r1])
        dt.flush(j, self.dir)
        real_fstat = os.fstat

        def fstat_then_append(fd):
            st = real_fstat(fd)
            with open(path, 'ab') as w:                                        # a writer appends after our fstat
                w.write((json.dumps(r2) + '\n').encode())
            return st

        with patch.object(ev.os, 'fstat', fstat_then_append):
            by_id, err = ev._tail_traces(path)
        self.assertEqual(set(by_id), {r1['trace_id']})                         # read up to the size fstat gave
        by_id, err = ev._tail_traces(path)
        self.assertIsNone(err)
        self.assertEqual(set(by_id), {r1['trace_id'], r2['trace_id']})         # the append, tail-read next time


class Stops(Base):
    def test_a_fired_stop_records_the_trade_it_used_with_the_trade_time(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.3})
        api._call = lambda url, method='GET', body=None: {'trades': {'BTC/USD': {'p': 79000.0, 't': '2026-09-25T14:59:58.1Z'}}}
        journal = {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0},
                                                            'updated': '2026-09-25T00:10:00+00:00'}},
                   'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                          'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)
        live.check_intraday_stops(api, journal, now, execute=True)
        (r,) = self.records()
        self.assertEqual((r['session'], r['decision']['reason_code'], r['decision']['unit'], r['status']), ('stop', 'stop', 'coins', 'sent'))
        self.assertAlmostEqual(r['decision']['prior_qty'], 0.1)
        inputs = {i['name']: i for i in r['inputs']}
        self.assertEqual(inputs['BTC/USD last trade']['as_of'], '2026-09-25T14:59:58.1Z')  # the trade's time, not now
        self.assertEqual(inputs['BTC/USD mark']['as_of'], '2026-09-25T00:10:00+00:00')
        self.assertEqual({c['rule']: c['limit'] for c in r['constraints']}, {'exit_stop': 80000.0})
        self.assertEqual(r['orders'], [api.orders[0]['client_order_id']])


class Format(Base):
    def test_the_schema_is_versioned_and_unreadable_lines_are_skipped(self):
        rec = dt.make(run_id='r', session='open', sleeve='s', at='2026-09-24T14:05:00+00:00',
                      decision={'symbol': 'SPY', 'unit': 'shares', 'target_qty': 1, 'prior_qty': 0, 'delta': 1, 'reason_code': 'enter'})
        self.assertEqual(rec['schema'], dt.SCHEMA)
        self.assertEqual(dt.SCHEMA, 1)
        other = dict(rec, schema=2, trace_id='dt-future')
        (self.dir / dt.FILE).write_text(json.dumps(rec) + '\n{broken\n' + json.dumps(other) + '\n')
        self.assertEqual([r['trace_id'] for r in self.records()], [rec['trace_id']])
        with self.assertRaises(AssertionError):
            dt.make(run_id='r', session='open', sleeve='s', at='2026-09-24T14:05:00+00:00', decision={'reason_code': 'because'})

    def test_the_file_rotates_once_and_both_generations_are_read(self):
        recs = [dt.make(run_id=f'r{i}', session='open', sleeve='s', at='2026-09-24T14:05:00+00:00',
                        decision={'symbol': 'SPY', 'unit': 'shares', 'reason_code': 'hold'}) for i in range(3)]
        size = len(json.dumps(recs[0], separators=(',', ':'))) + 1
        with patch.object(dt, 'MAX_BYTES', int(size * 1.5)):
            for r in recs:
                dt.queue(j := {}, [r])
                dt.flush(j, self.dir)
        self.assertTrue((self.dir / dt.ROTATED).exists())
        self.assertEqual([r['trace_id'] for r in self.records()], [r['trace_id'] for r in recs[1:]])  # one generation kept

    def test_a_submission_keeps_no_upstream_error_text(self):
        refused = dt.submission({'client_order_id': 'c', 'result': 'error: HTTP Error 422: account PA3XYZ blocked'})
        self.assertEqual(refused, {'client_order_id': 'c', 'result': 'refused', 'http_status': 422, 'broker_status': None})
        self.assertEqual(dt.submission({'client_order_id': 'c', 'result': 'error: timed out'})['result'], 'unknown')


class Evidence(Base):
    """kind=decision and the trace on kind=order: fills joined by client_order_id, no reconstruction for old orders."""

    def setUp(self):
        super().setUp()
        self.api = FakeAlpaca()
        self.run_open(self.api, [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})])
        self.cid = 'lab-2026-09-24-open-SPY' if any(o['symbol'] == 'SPY' for o in self.api.orders) else 'lab-2026-09-24-open-GLD'
        self.traces, self.src = ev.traces(self.dir)
        self.journal, self.jsrc = ev.journal(self.dir / 'state.json')

    def orders(self, status='filled'):
        return [{'ref': self.cid, 'symbol': self.cid.rsplit('-', 1)[1], 'side': 'buy', 'qty': 3.0, 'status': status,
                 'submitted_at': '2026-09-24T14:05:01+00:00', 'filled_qty': 3.0, 'filled_avg_price': 571.0}]

    def test_a_decision_with_its_fill_joined_by_client_order_id(self):
        (tid,) = self.traces['by_order'][self.cid]
        journal = dict(self.journal, fills={'settled': {self.cid: {'status': 'filled', 'filled': 3.0, 'price': 570.9, 'fee': 0.0,
                                                                   'fee_basis': 'none'}}, 'pending': {}})
        body = ev.decision(tid, traces=self.traces, trace_src=self.src, journal_doc=journal, journal_src=ev.source('ok'),
                           account_src=ev.source('ok'), orders=self.orders(), valuations={}, valuations_src=ev.source('ok'))
        self.assertEqual((body['kind'], body['status'], body['route']), ('decision', 'ok', '#execution/alpaca'))
        self.assertEqual(body['trace']['schema'], 1)
        (fill,) = body['fills']
        self.assertEqual((fill['filled_qty'], fill['avg_price'], fill['source'], fill['meta']['basis']), (3.0, 570.9, 'fill ledger', 'broker-confirmed'))
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Target quantity']['meta']['basis'], by['Target quantity']['meta']['env']), ('modelled', 'paper'))
        self.assertEqual(by['Outcome: next valuation']['meta']['reason'], ev.REASONS['outcome_pending'])
        self.assertIn({'kind': 'order', 'id': self.cid, 'label': f'order {self.cid}', 'route': '#execution/alpaca'}, body['related'])
        self.assertIn('sleeve', {r['kind'] for r in body['related']})
        inputs = [f for f in body['facts'] if f['label'].startswith('Input:')]
        self.assertTrue(inputs and all(f['meta']['basis'] == 'observed' for f in inputs))
        # without a ledger settlement, the broker's own order row is the fill
        body = ev.decision(tid, traces=self.traces, trace_src=self.src, journal_doc=self.journal, journal_src=ev.source('ok'),
                           account_src=ev.source('ok'), orders=self.orders())
        self.assertEqual((body['fills'][0]['avg_price'], body['fills'][0]['source']), (571.0, 'account orders'))
        # and the outcome is the sleeve's first valuation after the decision
        vals = {'trend': [{'id': '2026-09-23-open:trend', 'at': '2026-09-23T14:05:00+00:00'},
                          {'id': '2026-09-25-open:trend', 'at': '2026-09-25T14:05:00+00:00', 'status': 'reconciled', 'fill_nav': 1.01,
                           'model_nav': 1.02, 'divergence': 0.01}]}
        body = ev.decision(tid, traces=self.traces, trace_src=self.src, journal_doc=self.journal, journal_src=ev.source('ok'),
                           account_src=ev.source('ok'), orders=[], valuations=vals, valuations_src=ev.source('ok'))
        self.assertEqual((body['outcome']['valuation_id'], body['outcome']['fill_nav']), ('2026-09-25-open:trend', 1.01))
        self.assertEqual(body['fills'][0]['meta']['reason'], ev.REASONS['fill_pending'])  # sent; the fill sync has not settled it
        body = ev.decision(tid, traces=self.traces, trace_src=self.src, journal_doc={}, journal_src=ev.source('ok'),
                           account_src=ev.source('ok'), orders=[])
        self.assertEqual((body['fills'][0]['filled_qty'], body['fills'][0]['meta']['reason']), (None, ev.REASONS['fill_not_found']))

    def test_an_order_links_its_decision(self):
        body = ev.order(self.cid, account_src=ev.source('ok'), orders=self.orders(), journal_doc=self.journal,
                        journal_src=self.jsrc, traces=self.traces, trace_src=self.src)
        self.assertEqual(body['trace']['status'], 'recorded')
        self.assertEqual(body['trace']['decisions'], self.traces['by_order'][self.cid])
        self.assertIn('decision', {r['kind'] for r in body['related']})
        self.assertNotIn('Rationale', {f['label'] for f in body['facts']})

    def test_an_order_sent_before_the_trace_stays_not_recorded(self):
        old = [{'ref': 'lab-2026-09-20-open-SPY', 'symbol': 'SPY', 'side': 'buy', 'qty': 3.0, 'status': 'filled',
                'submitted_at': '2026-09-20T14:05:01+00:00'}]
        body = ev.order('lab-2026-09-20-open-SPY', account_src=ev.source('ok'), orders=old, journal_doc=self.journal,
                        journal_src=self.jsrc, traces=self.traces, trace_src=self.src)
        by = {f['label']: f for f in body['facts']}
        self.assertEqual((by['Rationale']['value'], by['Rationale']['meta']['reason']), (None, ev.REASONS['not_recorded']))
        self.assertEqual(body['trace'], {'status': 'not_recorded', 'reason': ev.REASONS['not_recorded']})
        self.assertNotIn('lab-2026-09-20-open-SPY', self.traces['by_order'])  # nothing reconstructed
        self.assertEqual(ev.decision('dt-nope', traces=self.traces, trace_src=self.src, journal_doc={}, journal_src=ev.source('ok'),
                                     account_src=ev.source('ok'), orders=[])['status'], 'missing')
        empty = tempfile.TemporaryDirectory()
        self.addCleanup(empty.cleanup)
        traces, src = ev.traces(Path(empty.name))
        self.assertEqual((src['status'], src['reason']), ('missing', 'no_trace'))
        self.assertEqual(ev.decision('dt-x', traces=traces, trace_src=src, journal_doc={}, journal_src=ev.source('ok'),
                                     account_src=ev.source('ok'), orders=[])['reason'], ev.REASONS['no_trace'])

    def test_a_trace_that_failed_is_served_as_missing_with_its_time(self):
        """Amendment 4: never "not recorded" and never silence."""
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        api = FakeAlpaca()
        with patch.object(live, 'STATE_DIR', Path(other.name)), patch.object(dt, 'flush', side_effect=OSError('disk full')):
            self.run_open(api, exps)
        journal, jsrc = ev.journal(Path(other.name) / 'state.json')
        traces, src = ev.traces(Path(other.name))
        cid = api.orders[0]['client_order_id']
        body = ev.order(cid, account_src=ev.source('ok'), orders=[{'ref': cid, 'symbol': api.orders[0]['symbol'], 'side': 'buy',
                                                                     'qty': 1.0, 'status': 'new'}],
                        journal_doc=journal, journal_src=jsrc, traces=traces, trace_src=src)
        by = {f['label']: f for f in body['facts']}
        self.assertNotIn('Rationale', by)
        m = by['Decision trace']['meta']
        self.assertEqual((by['Decision trace']['value'], m['status'], m['reason']), (None, 'missing', ev.REASONS['trace_write_failed']))
        self.assertTrue(m['failed_at'])
        self.assertEqual((body['trace']['status'], body['trace']['failed_at']), ('missing', m['failed_at']))

    def test_a_repeated_call_tail_reads_only_what_the_file_grew_by(self):
        """#177: the terminal service re-read the whole (up to 32 MB) decision trace after every write. A call after
        one more record is appended must parse only that new line, and a call with nothing new must parse none."""
        real_loads = json.loads
        calls = []

        def counting_loads(s, *a, **kw):
            calls.append(s)
            return real_loads(s, *a, **kw)

        rec = dt.make(run_id='2026-09-24-extra', session='open', sleeve='trend', at='2026-09-24T14:10:00+00:00',
                      decision={'symbol': 'IWM', 'unit': 'shares', 'target_qty': 5, 'prior_qty': 0, 'delta': 5, 'reason_code': 'enter'})
        j = {}
        dt.queue(j, [rec])
        dt.flush(j, self.dir)  # one more line appended after setUp's own trace (already cached by self.traces)

        with patch.object(ev, 'json') as mocked:
            mocked.loads.side_effect = counting_loads
            by_id, src = ev.traces(self.dir)
        self.assertEqual(len(calls), 1)  # only the newly appended line, not the earlier records again
        self.assertIn(rec['trace_id'], by_id['by_id'])
        self.assertEqual(src['status'], 'ok')

        with patch.object(ev, 'json') as mocked2:
            mocked2.loads.side_effect = counting_loads
            ev.traces(self.dir)  # nothing written since: no line is re-parsed
        self.assertEqual(len(calls), 1)

    def test_a_failed_trace_read_and_a_pre_ship_not_recorded_order_are_distinct_facts(self):
        """#177 (Astra's comment on the issue): a failed trace read fell through to the same final gate as a
        genuinely pre-ship order, so a failed order carried both a failed ``Decision trace`` fact and a stale
        historical ``Rationale: not recorded`` fact alongside it. They must stay distinct: exactly one gap fact
        each, and it must say the true reason, not only ``trace.status``."""
        failed_src = ev.source('failed', None, 'source_failed')
        failed_body = ev.order(self.cid, account_src=ev.source('ok'), orders=self.orders(), journal_doc=self.journal,
                               journal_src=self.jsrc, traces=self.traces, trace_src=failed_src)
        labels = [f['label'] for f in failed_body['facts']]
        self.assertEqual(labels.count('Decision trace'), 1)
        self.assertNotIn('Rationale', labels)  # no stale "not recorded" alongside the read failure
        fm = next(f for f in failed_body['facts'] if f['label'] == 'Decision trace')['meta']
        self.assertEqual((fm['status'], fm['reason']), ('failed', ev.REASONS['source_failed']))
        self.assertEqual(failed_body['trace'], {'status': 'failed', 'reason': ev.REASONS['source_failed']})

        old_cid = 'lab-2026-09-20-open-SPY'  # sent before the trace shipped: a working trace, no record of it
        old_orders = [{'ref': old_cid, 'symbol': 'SPY', 'side': 'buy', 'qty': 1.0, 'status': 'filled'}]
        old_body = ev.order(old_cid, account_src=ev.source('ok'), orders=old_orders, journal_doc=self.journal,
                            journal_src=self.jsrc, traces=self.traces, trace_src=self.src)
        labels2 = [f['label'] for f in old_body['facts']]
        self.assertEqual(labels2.count('Rationale'), 1)
        self.assertNotIn('Decision trace', labels2)  # no failed-read fact for a working trace that simply has none
        rm = next(f for f in old_body['facts'] if f['label'] == 'Rationale')['meta']
        self.assertEqual((rm['status'], rm['reason']), ('missing', ev.REASONS['not_recorded']))
        self.assertEqual(old_body['trace'], {'status': 'not_recorded', 'reason': ev.REASONS['not_recorded']})


class AgedOut(unittest.TestCase):
    """An order whose trace record rotated out (``decision_trace.1.jsonl`` dropped at the next rotation) or fell past
    ``MAX_TRACES`` is ``aged_out``, never ``not_recorded``: that reason says it was sent before the trace shipped, which
    is false for it. An order sent before the trace shipped stays ``not_recorded``."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name, days):
        rows = [{'schema': dt.SCHEMA, 'trace_id': f'dt-2026-10-{d:02d}-open-aaaaaaaaaa', 'decided_at': f'2026-10-{d:02d}T13:35:00+00:00',
                 'sleeve': 'trend', 'status': 'sent', 'decision': {'symbol': 'SPY', 'reason_code': 'hold'},
                 'orders': [f'lab-2026-10-{d:02d}-open-SPY']} for d in days]
        (self.dir / name).write_text(''.join(json.dumps(r) + '\n' for r in rows))

    def answer(self, cid, submitted_at):
        traces, src = ev.traces(self.dir)
        orders = [{'ref': cid, 'symbol': 'SPY', 'side': 'buy', 'qty': 1.0, 'status': 'filled', 'submitted_at': submitted_at}]
        body = ev.order(cid, account_src=ev.source('ok'), orders=orders, journal_doc={}, journal_src=ev.source('ok'),
                        traces=traces, trace_src=src)
        rationale = next((f['meta']['reason'] for f in body['facts'] if f['label'] == 'Rationale'), None)
        return body['trace'], rationale

    def test_an_order_older_than_the_oldest_kept_trace_after_a_rotation_is_aged_out(self):
        self.write(dt.ROTATED, [5, 6])
        self.write(dt.FILE, [7])
        trace, rationale = self.answer('lab-2026-10-01-open-SPY', '2026-10-01T13:35:02Z')
        self.assertEqual(trace, {'status': 'aged_out', 'reason': ev.REASONS['aged_out'], 'oldest_trace': '2026-10-05T13:35:00+00:00'})
        self.assertEqual(rationale, ev.REASONS['aged_out'])
        # still indexed: recorded, as before
        self.assertEqual(self.answer('lab-2026-10-05-open-SPY', '2026-10-05T13:35:02Z')[0]['status'], 'recorded')
        # sent before the trace shipped: no trace ever existed, so the old reason is the true one
        trace, rationale = self.answer('lab-2026-09-20-open-SPY', '2026-09-20T14:05:01+00:00')
        self.assertEqual((trace['status'], rationale), ('not_recorded', ev.REASONS['not_recorded']))
        # no submission time: nothing to compare, so never claimed aged out
        self.assertEqual(self.answer('lab-x', None)[0]['status'], 'not_recorded')

    def test_an_order_cut_from_the_index_by_max_traces_is_aged_out(self):
        self.write(dt.FILE, [5, 6, 7])
        with patch.object(ev, 'MAX_TRACES', 2):
            trace, _ = self.answer('lab-2026-10-05-open-SPY', '2026-10-05T13:35:02Z')
        self.assertEqual((trace['status'], trace['oldest_trace']), ('aged_out', '2026-10-06T13:35:00+00:00'))

    def test_without_rotation_or_a_cut_nothing_has_aged_out(self):
        self.write(dt.FILE, [5, 6])
        trace, rationale = self.answer('lab-2026-10-01-open-SPY', '2026-10-01T13:35:02Z')
        self.assertEqual((trace['status'], rationale), ('not_recorded', ev.REASONS['not_recorded']))


class ReconcileIdsAtEvidenceLevel(Base):
    """#177 / #185: Astra's frontend concern was concrete — an order->decision drilldown through the evidence API,
    not just lab.trading.decision_trace.read(), must not show a later changed target as an earlier order's rationale."""

    def test_an_earlier_orders_evidence_still_shows_its_own_target_after_the_target_changes(self):
        api = FakeAlpaca(positions={'EFA': 127})
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {
            'etf-sma-trend': {'shares': {'SPY': 17, 'EFA': 127}}}})
        t = at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            live.run(execute=True, now=t)  # target 17
            state = json.loads((self.dir / 'state.json').read_text())
            state['sleeves']['etf-sma-trend']['shares']['SPY'] = 30  # the target changes mid-day
            (self.dir / 'state.json').write_text(json.dumps(state))
            live.run(execute=True, now=t + timedelta(minutes=6))  # target 30

        early_cid, late_cid = 'lab-rec-2026-09-24-1030-SPY', 'lab-rec-2026-09-24-1036-SPY'
        traces, src = ev.traces(self.dir)
        journal, jsrc = ev.journal(self.dir / 'state.json')
        orders = [{'ref': early_cid, 'symbol': 'SPY', 'side': 'buy', 'qty': 17.0, 'status': 'accepted'},
                  {'ref': late_cid, 'symbol': 'SPY', 'side': 'buy', 'qty': 30.0, 'status': 'accepted'}]
        early = ev.order(early_cid, account_src=ev.source('ok'), orders=orders, journal_doc=journal, journal_src=jsrc,
                        traces=traces, trace_src=src)
        late = ev.order(late_cid, account_src=ev.source('ok'), orders=orders, journal_doc=journal, journal_src=jsrc,
                       traces=traces, trace_src=src)
        early_decision = next(f for f in early['facts'] if f['label'].startswith('Decision:'))
        late_decision = next(f for f in late['facts'] if f['label'].startswith('Decision:'))
        self.assertIn('target 17', early_decision['value'])   # not silently relabelled to the later target
        self.assertIn('target 30', late_decision['value'])
        self.assertNotEqual(early['trace']['decisions'], late['trace']['decisions'])  # distinct trace ids, not merged
        early_decision_doc = ev.decision(early['trace']['decisions'][0], traces=traces, trace_src=src, journal_doc=journal,
                                         journal_src=jsrc, account_src=ev.source('ok'), orders=orders)
        by = {f['label']: f['value'] for f in early_decision_doc['facts']}
        self.assertEqual(by['Target quantity'], 17)  # the decision the earlier order actually carried, not the later one


if __name__ == '__main__':
    unittest.main()
