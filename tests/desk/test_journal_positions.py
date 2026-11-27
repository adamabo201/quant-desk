"""lab/desk/journal_positions.py: closed positions with costs against the modelled cost. Synthetic records only."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk import journal_positions as jp
from lab.desk import pnl_calendar as pc


def cost_row(fid, venue='alpaca', symbol='SPY', qty=10.0, price=100.0, fee=0.0, impact=None, shortfall=None, fee_model=None):
    return {'id': fid, 'venue': venue, 'symbol': symbol, 'qty': qty, 'notional': qty * price, 'fee': fee, 'fee_model': fee_model,
            'impact': impact, 'shortfall': shortfall, 'owners': [('etf-sma-trend', 1.0)]}


def trade(**kw):
    t = {'account': 'alpaca:strategy', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': 'SPY', 'tag': 'strategy',
         'direction': 'long', 'qty': 10.0, 'entry_price': 100.0, 'exit_price': 101.0, 'opened_at': '2026-10-01T14:00:00Z',
         'closed_at': '2026-10-03T14:00:00Z', 'gross': 10.0, 'fees': 0.5, 'pnl': 9.5, 'exit': 'fill', 'sleeve': 'etf-sma-trend',
         'exit_path': 'equity_session',
         'legs': [{'id': 'e1', 'qty': 10.0, 'role': 'entry'}, {'id': 'x1', 'qty': 10.0, 'role': 'exit'}]}
    t.update(kw)
    return t


class Position(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        (Path(self.tmp.name) / 'etf-sma-trend.toml').write_text('cost_bps = 5.0\nstress_cost_bps = 10.0\n')

    def pos(self, t, rows, cache=None):
        return jp.position(t, {r['id']: r for r in rows}, {} if cache is None else cache, self.tmp.name)

    def test_cost_per_side_against_the_stressed_model(self):
        # entry 1000 + exit 1010 notional; fee 0.5 + spread 0.2 + 0.3 = 1.0 USD over 2,010 -> 4.98 bp a side; model 10 bp
        p = self.pos(trade(), [cost_row('e1', impact=0.2), cost_row('x1', price=101.0, impact=0.3)])
        self.assertEqual(p['basis'], 'measured')
        self.assertEqual((p['cost'], p['cost_bp'], p['model_bp']), (1.0, 4.98, 10.0))
        self.assertAlmostEqual(p['model_cost'], 2.01, places=2)
        self.assertEqual(p['hold_hours'], 48.0)
        self.assertEqual((p['reason'], p['reason_label']), ('session', 'Session order (signal or rebalance)'))

    def test_partial_fill_use_is_shared_by_quantity(self):
        # the exit fill sold 20 but this position used 10 of it: half its notional and half its spread
        p = self.pos(trade(), [cost_row('e1', impact=0.2), cost_row('x1', qty=20.0, price=101.0, impact=0.6)])
        self.assertAlmostEqual(p['notional'], 1000 + 1010)
        self.assertAlmostEqual(p['slippage'], 0.5)

    def test_close_executed_sleeve_pays_slippage_against_its_decision_price(self):
        cache = {'etf-sma-trend': {'base_bp': None, 'stress_bp': 10.0, 'execution': 'close'}}
        p = self.pos(trade(), [cost_row('e1', impact=0.1, shortfall=0.4), cost_row('x1', impact=0.1, shortfall=0.6)], cache)
        self.assertEqual(p['slippage'], 1.0)

    def test_no_measure_is_fee_only_and_says_so(self):
        p = self.pos(trade(), [cost_row('e1'), cost_row('x1')])
        self.assertEqual((p['basis'], p['slippage'], p['cost']), ('fee_only', None, 0.5))

    def test_unrecorded_legs_keep_the_fee_and_no_bp(self):
        p = self.pos(trade(legs=[]), [])
        self.assertEqual((p['cost'], p['cost_bp'], p['notional']), (0.5, None, None))

    def test_kalshi_model_is_its_own_fee_model(self):
        t = trade(venue='kalshi', account='kalshi:demo', account_label='Kalshi demo', symbol='KXBTCD', sleeve=None,
                  tag='crypto_fair', exit_path=None, exit='settlement', fees=0.20)
        rows = [cost_row('e1', 'kalshi', 'KXBTCD', 10.0, 0.4, fee=0.1, shortfall=0.05, fee_model=0.09),
                cost_row('x1', 'kalshi', 'KXBTCD', 10.0, 0.0)]
        p = self.pos(t, rows)
        self.assertEqual(p['reason_label'], 'Settled at expiry')
        self.assertEqual(p['model_bp'], round(0.09 / 4.0 * 1e4, 2))
        self.assertEqual(p['slippage'], 0.05)

    def test_alpaca_crypto_without_an_experiment_is_modelled_at_25_bp(self):
        t = trade(symbol='BTC/USD', sleeve=None, tag='x')
        p = self.pos(t, [cost_row('e1', symbol='BTC/USD'), cost_row('x1', symbol='BTC/USD')])
        self.assertEqual(p['model_bp'], 25.0)

    def test_stock_without_a_model_has_none(self):
        p = self.pos(trade(sleeve=None, tag='probe'), [cost_row('e1'), cost_row('x1')])
        self.assertIsNone(p['model_bp'])

    def test_reasons(self):
        self.assertEqual(jp.reason({'exit_path': 'intraday_stop'})[1], 'Stop hit')
        self.assertEqual(jp.reason({'exit_path': 'reconcile'})[1], 'Reconciled to the broker')
        self.assertEqual(jp.reason({'exit': 'settlement'})[1], 'Settled at expiry')
        self.assertEqual(jp.reason({})[1], 'Not recorded')


class CloseReasons(unittest.TestCase):
    """Why a position closed, from the closing order's split record (``exit`` as ``live._exit_capture`` writes it)."""
    def test_a_latched_kill_of_the_opening_sleeve_is_a_kill(self):
        rec = {'cid': 'c1', 'exit': {'kill': {'etf-sma-trend': {'at': '2026-10-03T13:00:00Z'}}}}
        self.assertEqual(jp.reason(trade(exit_cid='c1'), rec), ('kill', 'Sleeve kill (latched)'))

    def test_a_kill_of_another_sleeve_is_not_this_positions_reason(self):
        rec = {'cid': 'c1', 'exit': {'kill': {'crypto-trend': {'at': '2026-10-03T13:00:00Z'}}}}
        self.assertEqual(jp.reason(trade(exit_cid='c1'), rec)[0], 'session')

    def test_a_blocked_stop_is_a_stop_and_kill_wins_over_it(self):
        stop = {'stop': {'etf-sma-trend': {'blocked_at': '2026-10-03T13:00:00Z'}}}
        self.assertEqual(jp.reason(trade(), {'exit': stop}), ('stop', 'Stop hit'))
        both = dict(stop, kill={'etf-sma-trend': {'at': 'x'}})
        self.assertEqual(jp.reason(trade(exit_path='intraday_stop'), {'exit': both})[0], 'kill')

    def test_an_ai_idea_exit_names_its_own_reason(self):
        rec = {'exit': {'ai_ideas': [{'key': 'k1', 'exit_reason': 'target', 'side': 'long'}]}}
        self.assertEqual(jp.reason(trade(sleeve='ai-ideas'), rec), ('ai_exit', 'AI idea exit: target'))
        rec = {'exit': {'ai_ideas': [{'key': 'k1', 'exit_reason': 'analyst exit'}]}}
        self.assertEqual(jp.reason(trade(sleeve='ai-ideas'), rec)[1], 'AI idea exit: analyst exit')
        self.assertEqual(jp.reason(trade(sleeve='etf-sma-trend'), rec)[0], 'session')  # another sleeve's idea is not this close

    def test_a_session_close_without_evidence_is_not_called_a_signal_exit(self):
        self.assertEqual(jp.reason(trade()), ('session', 'Session order (signal or rebalance)'))
        self.assertEqual(jp.reason(trade(exit_path='crypto_session'), {'exit': None})[0], 'session')

    def test_a_reduction_under_the_daily_loss_limit_is_a_loss_limit_close(self):
        rec = {'exit': {'fence': {'kind': 'daily_loss'}, 'intent': {'etf-sma-trend': 'signal'}}}
        self.assertEqual(jp.reason(trade(), rec), ('loss_limit', 'Daily loss limit (reductions only)'))
        self.assertEqual(jp.reason(trade(), {'exit': {'fence': {'kind': 'restore'}, 'intent': {'etf-sma-trend': 'signal'}}}),
                         ('signal', 'Signal exit'))  # the restore fence is not the loss limit
        stop = {'exit': {'fence': {'kind': 'daily_loss'}, 'stop': {'etf-sma-trend': {'blocked_at': 'x'}}}}
        self.assertEqual(jp.reason(trade(), stop)[0], 'stop')  # a stop wins over the fence it went out under

    def test_the_opening_sleeves_intent_splits_signal_from_rebalance(self):
        self.assertEqual(jp.reason(trade(), {'exit': {'intent': {'etf-sma-trend': 'signal'}}}), ('signal', 'Signal exit'))
        self.assertEqual(jp.reason(trade(), {'exit': {'intent': {'etf-sma-trend': 'rebalance'}}}), ('rebalance', 'Rebalance'))
        other = {'exit': {'intent': {'crypto-trend': 'signal'}}}
        self.assertEqual(jp.reason(trade(), other)[0], 'session')  # another sleeve's intent is not this close
        self.assertEqual(jp.reason(trade(sleeve=None), other)[0], 'session')
        self.assertEqual(jp.reason(trade(), {'exit': {'intent': {'etf-sma-trend': 'junk'}}})[0], 'session')
        self.assertEqual(jp.reason(trade(exit_path='reconcile'), {'exit': {'intent': {'etf-sma-trend': 'rebalance'}}})[0],
                         'rebalance')

    def test_a_perps_trip_reads_its_closing_quotes_reason(self):
        perp = trade(venue='okx', sleeve=None, exit_path=None)
        self.assertEqual(jp.reason({**perp, 'perps_reason': 'unwind'}), ('unwind', 'Unwound: no bet or sleeve wants the coin'))
        self.assertEqual(jp.reason({**perp, 'perps_reason': 'kill'})[0], 'kill')
        self.assertEqual(jp.reason({**perp, 'perps_reason': 'gross_cut'})[0], 'gross_cut')
        self.assertEqual(jp.reason({**perp, 'perps_reason': 'hedge_mirror'})[0], 'hedge_mirror')
        self.assertEqual(jp.reason({**perp, 'perps_reason': None}), ('unknown', 'Not recorded'))
        self.assertEqual(jp.reason({**perp, 'perps_reason': 'junk'})[0], 'unknown')

    def test_settlement_wins_over_everything(self):
        rec = {'exit': {'kill': {'etf-sma-trend': {'at': 'x'}}}}
        self.assertEqual(jp.reason(trade(exit='settlement'), rec)[0], 'settled')


class BuildReasons(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.splits = Path(self.tmp.name) / 'fill_splits.jsonl'

    def build(self, trades):
        with patch('lab.accounting.costs.fill_costs', return_value=([], {'ledger': 'read'})):
            return jp.build(trades, [], root=self.tmp.name, splits_path=self.splits)

    def test_build_joins_the_closing_order_by_client_id(self):
        import json
        rows = [{'cid': 'k1', 'exit': {'kill': {'etf-sma-trend': {'at': 'x'}}}},
                {'cid': 's1', 'exit': {'stop': {'etf-sma-trend': {'blocked_at': 'x'}}}},
                {'cid': 'a1', 'exit': {'ai_ideas': [{'key': 'i', 'exit_reason': 'horizon'}]}}]
        self.splits.write_text(''.join(json.dumps(r) + '\n' for r in rows) + '{torn\n')
        v = self.build([trade(exit_cid='k1', closed_at='2026-10-03T14:00:00Z'),
                        trade(exit_cid='s1', closed_at='2026-10-04T14:00:00Z'),
                        trade(exit_cid='a1', sleeve='ai-ideas', closed_at='2026-10-05T14:00:00Z'),
                        trade(exit_cid='none', closed_at='2026-10-06T14:00:00Z')])
        self.assertEqual([p['reason'] for p in v['positions']], ['session', 'ai_exit', 'stop', 'kill'])
        self.assertEqual(next(s for s in v['sources'] if s['name'] == 'fill splits')['status'], 'ok')

    def test_a_missing_split_file_leaves_reasons_unread_and_says_so(self):
        v = self.build([trade(exit_cid='k1')])
        self.assertEqual(v['positions'][0]['reason'], 'session')
        src = next(s for s in v['sources'] if s['name'] == 'fill splits')
        self.assertEqual(src['status'], 'unavailable')
        self.assertIn('not read', src['reason'])

    def test_an_unreadable_split_file_is_named_not_raised(self):
        with patch('lab.accounting.ledger.split_records', side_effect=OSError('locked')):
            self.splits.write_text('')
            v = self.build([trade(exit_cid='k1', exit_path='intraday_stop')])
        self.assertEqual(v['positions'][0]['reason'], 'stop')  # the ledger's path still answers
        src = next(s for s in v['sources'] if s['name'] == 'fill splits')
        self.assertEqual((src['status'], src['reason'][:7]), ('failed', 'OSError'))


class Summary(unittest.TestCase):
    def p(self, sleeve, cost, bp_model, notional=1000.0, venue='alpaca', symbol='SPY'):
        return {'sleeve': sleeve, 'tag': None, 'venue': venue, 'symbol': symbol, 'account_label': 'Alpaca paper',
                'notional': notional, 'fees': cost, 'slippage': None, 'cost': cost, 'model_bp': bp_model,
                'model_cost': bp_model * notional / 1e4 if bp_model is not None else None, 'basis': 'measured'}

    def test_total_compares_only_positions_that_have_a_model(self):
        s = jp.summary([self.p('a', 1.0, 10.0), self.p('a', 3.0, 10.0), self.p('b', 50.0, None)])
        a = next(r for r in s['sleeves'] if r['label'] == 'a')
        self.assertEqual((a['compared_bp'], a['model_bp'], a['gap_bp']), (20.0, 10.0, 10.0))
        self.assertEqual(s['total']['compared'], 2)
        self.assertEqual(s['total']['cost'], 54.0)
        self.assertEqual(s['total']['gap_bp'], 10.0)

    def test_verdict_words(self):
        self.assertEqual(jp.verdict(3.0, 9), 'above')
        self.assertEqual(jp.verdict(-3.0, 9), 'below')
        self.assertEqual(jp.verdict(0.4, 9), 'about')
        self.assertEqual(jp.verdict(3.0, 2), 'too_few')
        self.assertIsNone(jp.verdict(None, 9))

    def test_perps_funding_is_named_as_not_measured(self):
        s = jp.summary([self.p('a', 1.0, None, venue='okx', symbol='BTC-USDT-SWAP')])
        self.assertIn('funding', s['not_measured'][0])


class Merge(unittest.TestCase):
    def test_lots_one_order_closed_join_with_their_fills(self):
        a = trade(legs=[{'id': 'e1', 'qty': 4.0, 'role': 'entry'}, {'id': 'x1', 'qty': 4.0, 'role': 'exit'}], qty=4.0)
        b = trade(legs=[{'id': 'e2', 'qty': 6.0, 'role': 'entry'}, {'id': 'x1', 'qty': 6.0, 'role': 'exit'}], qty=6.0)
        (g,) = pc.by_closing_order([a, b])
        self.assertEqual(sorted((x['id'], x['qty'], x['role']) for x in g['legs']),
                         [('e1', 4.0, 'entry'), ('e2', 6.0, 'entry'), ('x1', 10.0, 'exit')])
        self.assertEqual(a['legs'][1]['qty'], 4.0)  # the inputs are not mutated


class Build(unittest.TestCase):
    FILLS = [{'id': 'e1', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': 'SPY', 'side': 'buy', 'qty': 10,
              'price': 100, 'fee': 0, 'at': '2026-10-01T14:00:00Z', 'tag': 'strategy'},
             {'id': 'o9', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': 'QQQ', 'side': 'buy', 'qty': 1,
              'price': 1, 'fee': 0, 'at': '2026-10-04T14:00:00Z', 'tag': 'strategy'}]

    def test_build_attaches_costs_and_roles(self):
        rows = [cost_row('e1', impact=0.2, shortfall=0.1), cost_row('x1', price=101.0, impact=0.3)]
        with patch('lab.accounting.costs.fill_costs', return_value=(rows, {'ledger': 'read'})), tempfile.TemporaryDirectory() as d:
            (Path(d) / 'etf-sma-trend.toml').write_text('stress_cost_bps = 10.0\n')
            v = jp.build([trade()], self.FILLS, root=d)
        self.assertEqual(v['positions_total'], 1)
        self.assertEqual([t['id'] for t in v['trades']], ['o9', 'e1'])  # newest first
        self.assertEqual({t['id']: t['role'] for t in v['trades']}, {'o9': None, 'e1': 'entry'})
        self.assertEqual(v['trades'][1]['shortfall'], 0.1)
        self.assertEqual(v['costs']['total']['positions'], 1)
        self.assertEqual(v['sources'][0]['status'], 'ok')

    def test_an_unreadable_cost_ledger_keeps_positions_with_their_fees(self):
        with patch('lab.accounting.costs.fill_costs', side_effect=OSError('locked')):
            v = jp.build([trade()], self.FILLS)
        self.assertEqual(v['sources'][0]['status'], 'unavailable')
        self.assertEqual(v['positions'][0]['cost'], 0.5)

    def test_month_view_carries_the_journal_and_a_failure_is_named_not_raised(self):
        now = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)
        rec = {'trades': [trade()], 'unmatched': [], 'fills': [], 'sources': []}
        with patch('lab.accounting.costs.fill_costs', return_value=([], {'ledger': 'read'})):
            self.assertEqual(pc.month_view('2026-10', now, rec)['journal']['positions_total'], 1)
        with patch('lab.desk.journal_positions.build', side_effect=RuntimeError('boom')):
            v = pc.month_view('2026-10', now, rec)
        self.assertEqual(v['journal']['sources'][0]['status'], 'failed')
        self.assertEqual(v['totals']['trades'], 1)


if __name__ == '__main__':
    unittest.main()
