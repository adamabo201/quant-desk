"""The read-only reconciliation (``lab.accounting.reconcile``, #372 items 1 and 2, ``docs/operations/reconciliation.md``) on synthetic
fixtures only: every fill, fee, order, activity and snapshot below is invented, every time is pinned, and nothing
reaches a broker (``tests.netguard``). One known answer (``BASE``) balances exactly; each test changes one thing and
states what the contract says must happen."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger, reconcile as R

S0, S1 = '2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z'


def fill(i, symbol, side, qty, price, at, order_id, basis='reported', **kw):
    return {'id': i, 'venue': 'alpaca', 'symbol': symbol, 'side': side, 'qty': qty, 'price': price, 'at': at,
            'order_id': order_id, 'account': ledger.STRATEGY, 'fee_basis': basis,
            'fee_estimated': kw.pop('fee_estimated', 0.0), 'fee_reported': kw.pop('fee_reported', None), **kw}


def source(rows, status='complete', as_of=S1, **kw):
    return {'source': 'fixture', 'as_of': as_of, 'status': status, 'reason': None, 'rows': rows, **kw}


def posting(f, **kw):
    """The broker's FILL activity of a fixture fill, in Alpaca's shape (the ledger stores a crypto buy net of the 25 bp
    coin fee, so its posting carries the gross quantity)."""
    qty = f['qty'] / (1 - ledger.CRYPTO_FEE) if f['side'] == 'buy' and ledger._is_crypto(f['symbol']) else f['qty']
    return {'id': f['id'], 'activity_type': 'FILL', 'transaction_time': f['at'], 'symbol': f['symbol'], 'side': f['side'],
            'qty': str(qty), 'price': str(f['price']), 'order_id': f['order_id'], **kw}


def fee_posting(r):
    """The broker's FEE/CFEE activity of a fixture fee row."""
    return {'id': r['id'], 'activity_type': r['activity_type'], 'date': r['at'][:10], 'order_id': r['order_id'],
            'symbol': r['symbol'], 'qty': r.get('qty'), 'net_amount': str(r['net_amount'])}


def base():
    """Opening 10000 cash, 10 SPY. In the window: buy 5 SPY @400 (fee none: a commission-free equity), sell 3 SPY @410 (fee reported 0.02),
    buy 2 + 3 AAPL on one partially filled then canceled order, a 1000 deposit, a 12.5 SPY dividend, an AAPL split
    adding 5 shares; a deposit dated after the window. Closing cash 9739.48, 12 SPY, 10 AAPL. Orders: four terminal
    (one rejected with nothing to tie), one open. The activity stream carries every fill and fee as its own posting,
    as the broker's does."""
    fills = [fill('f1', 'SPY', 'buy', 5, 400, '2026-10-01T10:00:00Z', 'o1', 'none'),
             fill('f2', 'SPY', 'sell', 3, 410, '2026-10-01T11:00:00Z', 'o2', fee_reported=0.02),
             fill('f4a', 'AAPL', 'buy', 2, 100, '2026-10-01T12:00:00Z', 'o4', 'none'),
             fill('f4b', 'AAPL', 'buy', 3, 101, '2026-10-01T12:00:01Z', 'o4', 'none')]
    fees = [{'id': 'fee1', 'activity_type': 'FEE', 'order_id': 'o2', 'symbol': 'SPY', 'qty': None, 'net_amount': -0.02,
             'cost_usd': 0.02, 'valuation': 'cash', 'at': '2026-10-01T11:00:01Z', 'observed_at': '2026-10-01T11:05:00Z'}]
    activities = [{'id': 'a1', 'activity_type': 'CSD', 'date': '2026-10-01', 'net_amount': '1000', 'status': 'executed'},
                  {'id': 'a2', 'activity_type': 'DIV', 'date': '2026-10-01', 'net_amount': '12.5', 'symbol': 'SPY',
                   'status': 'executed'},
                  {'id': 'a3', 'activity_type': 'SSP', 'date': '2026-10-01', 'net_amount': '0', 'symbol': 'AAPL', 'qty': '5',
                   'status': 'executed'},
                  {'id': 'a4', 'activity_type': 'CSD', 'date': '2026-10-03', 'net_amount': '5000', 'status': 'executed'}]
    activities += [posting(f) for f in fills] + [fee_posting(r) for r in fees]
    orders = [{'id': 'o1', 'symbol': 'SPY', 'side': 'buy', 'qty': 5, 'filled_qty': 5, 'status': 'filled'},
              {'id': 'o2', 'symbol': 'SPY', 'side': 'sell', 'qty': 3, 'filled_qty': 3, 'status': 'filled'},
              {'id': 'o4', 'symbol': 'AAPL', 'side': 'buy', 'qty': 8, 'filled_qty': 5, 'status': 'canceled'},
              {'id': 'o5', 'symbol': 'AAPL', 'side': 'buy', 'qty': 1, 'filled_qty': 0, 'status': 'rejected'},
              {'id': 'o6', 'symbol': 'SPY', 'side': 'buy', 'qty': 1, 'filled_qty': 0, 'status': 'new'}]
    return {'account': ledger.STRATEGY,
            'opening': {'source': 'fixture', 'as_of': S0, 'status': 'complete', 'reason': None, 'cash': 10000,
                        'positions': {'SPY': 10}, 'account': {'equity': '14000', 'accrued_fees': '0'}},
            'closing': {'source': 'fixture', 'as_of': S1, 'status': 'complete', 'reason': None, 'cash': '9739.48',
                        'positions': [{'symbol': 'SPY', 'qty': 12}, {'symbol': 'AAPL', 'qty': 10}],
                        'account': {'equity': '15689.48', 'accrued_fees': '0.02'}},
            'fills': source(fills), 'fees': source(fees), 'activities': source(activities), 'orders': source(orders),
            'allocations': source([])}


class KnownAnswer(unittest.TestCase):
    def test_base_balances_exactly(self):
        out = R.reconcile(base())
        self.assertEqual(out['status'], 'complete')
        self.assertEqual(out['contract'], R.CONTRACT)
        self.assertEqual(out['window'], {'start': S0, 'end': S1})
        cash = out['cash']
        self.assertEqual((cash['status'], cash['reason']), ('complete', None))
        self.assertEqual({k: v['amount'] for k, v in cash['lines'].items()},
                         {'external_flows': 1000.0, 'dividends_interest': 12.5, 'corporate_actions': 0.0,
                          'trades': -1273.0, 'fees_reported': 0.02})
        self.assertEqual((cash['expected_closing'], cash['residual'], cash['balanced']), (9739.48, 0.0, True))
        self.assertEqual((cash['account']['opening']['equity'], cash['account']['closing']['equity'], cash['account']['moved']['equity'],
                          cash['account']['moved']['accrued_fees'], cash['account']['moved']['buying_power']), (14000.0, 15689.48, 1689.48, 0.02, None))
        self.assertEqual(cash['fees'], {'reported': {'amount': 0.02, 'n': 1, 'in_coin': {'n': 0, 'usd': 0.0}},
                                        'estimated': {'amount': 0.0, 'n': 0}, 'none': {'amount': 0.0, 'n': 3}, 'omitted': {'amount': None, 'n': 0}})
        pos = out['positions']
        self.assertEqual(pos['status'], 'complete')
        self.assertEqual({s: (p['opening'], p['fills'], p['splits'], p['closing'], p['residual'], p['balanced'])
                          for s, p in pos['symbols'].items()},
                         {'SPY': (10.0, 2.0, 0.0, 12.0, 0.0, True), 'AAPL': (0.0, 5.0, 5.0, 10.0, 0.0, True)})
        orders = out['orders']
        self.assertEqual((orders['status'], orders['total'], orders['reconciled'], orders['open_at_snapshot'],
                          orders['mismatched'], orders['fills_without_order'], orders['balanced']),
                         ('complete', 5, 4, 1, [], 0, True))
        self.assertEqual(out['activity'], {'counted': 4, 'duplicates': 0, 'matched': {'fills': 4, 'fees': 1}, 'conflicts': {},
                                           'late': 0, 'out_of_window': 1, 'unclassified': []})
        self.assertEqual(out['sources']['fills'], {'source': 'fixture', 'as_of': S1, 'status': 'complete', 'reason': None, 'rows': 4})

    def test_residual_is_its_own_line_never_smoothed(self):
        rec = base()
        rec['closing']['cash'] = '9740'
        cash = R.reconcile(rec)['cash']
        self.assertEqual((cash['status'], cash['residual'], cash['balanced']), ('complete', 0.52, False))
        self.assertEqual(cash['expected_closing'], 9739.48)  # the sum is served as computed; nothing is adjusted to fit
        rec['closing']['positions'][0]['qty'] = 11
        spy = R.reconcile(rec)['positions']['symbols']['SPY']
        self.assertEqual((spy['residual'], spy['balanced'], spy['expected_closing']), (-1.0, False, 12.0))

    def test_deposit_and_withdrawal_are_flows_not_return(self):
        rec = base()
        rec['activities']['rows'].append({'id': 'a5', 'activity_type': 'CSW', 'date': '2026-10-01', 'net_amount': '-500',
                                          'status': 'executed'})
        rec['closing']['cash'] = '9239.48'
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['lines']['external_flows'], {'amount': 500.0, 'n': 2, 'status': 'complete', 'reason': None})
        self.assertEqual(out['cash']['lines']['trades']['amount'], -1273.0)  # flows never touch the trade line
        self.assertTrue(out['cash']['balanced'])

    def test_allocation_transfers_are_not_external_flows(self):
        rec = base()
        rec['allocations'] = source([{'sleeve': 'etf-sma-trend', 'usd': 500, 'at': '2026-10-01T09:00:00Z'},
                                     {'sleeve': 'etf-tsmom-ls', 'usd': -500, 'at': '2026-10-01T09:00:00Z'}])
        out = R.reconcile(rec)
        self.assertEqual(out['allocation'], {'status': 'complete', 'transfers': 2, 'usd': 0.0, 'note': R.ALLOCATION_NOTE})
        self.assertEqual(out['cash']['lines']['external_flows']['amount'], 1000.0)
        self.assertTrue(out['cash']['balanced'])

    def test_duplicate_activity_counts_once(self):
        rec = base()
        rec['activities']['rows'].append(copy.deepcopy(rec['activities']['rows'][1]))  # the dividend twice, same payload
        rec['fees']['rows'].append(copy.deepcopy(rec['fees']['rows'][0]))
        out = R.reconcile(rec)
        self.assertEqual(out['activity']['duplicates'], 2)
        self.assertEqual(out['cash']['lines']['dividends_interest']['n'], 1)
        self.assertEqual(out['cash']['fees']['reported']['n'], 1)
        self.assertTrue(out['cash']['balanced'])

    def test_late_activity_counts_by_effective_time_and_is_reported(self):
        rec = base()
        rec['activities']['rows'].append({'id': 'a6', 'activity_type': 'DIV', 'transaction_time': '2026-10-01T20:00:00Z',
                                          'net_amount': '1', 'symbol': 'AAPL', 'status': 'executed',
                                          'observed_at': '2026-10-03T02:00:00Z'})  # posted after the closing snapshot
        rec['closing']['cash'] = '9740.48'
        out = R.reconcile(rec)
        self.assertEqual(out['activity']['late'], 1)
        self.assertEqual(out['cash']['lines']['dividends_interest']['amount'], 13.5)
        self.assertTrue(out['cash']['balanced'])

    def test_conflicting_payload_makes_the_totals_unavailable(self):
        rec = base()
        twin = copy.deepcopy(rec['activities']['rows'][1])
        twin['net_amount'] = '13.5'  # one id, two payloads: a correction, kept apart, never newest-wins
        rec['activities']['rows'].append(twin)
        out = R.reconcile(rec)
        self.assertEqual(out['activity']['conflicts'], {'a2': ['activities']})
        self.assertEqual(out['cash']['status'], 'unavailable')
        self.assertIn('conflict:a2', out['cash']['reason'])
        self.assertIsNone(out['cash']['residual'])
        self.assertEqual(out['cash']['lines']['dividends_interest']['amount'], None)
        self.assertEqual(out['positions']['symbols']['SPY']['status'], 'unavailable')  # the symbol it names
        self.assertEqual(out['status'], 'unavailable')
        # across sources too: a fee row restated in the activity stream
        rec = base()
        rec['activities']['rows'].append({'id': 'fee1', 'activity_type': 'FEE', 'order_id': 'o2', 'net_amount': '-0.03'})
        self.assertEqual(R.reconcile(rec)['activity']['conflicts'], {'fee1': ['activities', 'fees']})

    def test_more_than_100_fee_rows_all_count(self):
        rec = base()
        rec['fees']['rows'] = [{'id': f'fee{i}', 'activity_type': 'FEE', 'order_id': 'o2', 'symbol': 'SPY', 'net_amount': -0.01,
                                'cost_usd': 0.01, 'valuation': 'cash', 'at': f'2026-10-01T11:{i // 60:02d}:{i % 60:02d}Z',
                                'observed_at': '2026-10-01T23:00:00Z'} for i in range(250)]
        rec['activities']['rows'] = [a for a in rec['activities']['rows'] if a['id'] != 'fee1'] + \
            [fee_posting(r) for r in rec['fees']['rows']]
        rec['closing']['cash'] = '9737.00'  # 9739.48 + 0.02 - 2.50
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['fees']['reported'], {'amount': 2.5, 'n': 250, 'in_coin': {'n': 0, 'usd': 0.0}})
        self.assertTrue(out['cash']['balanced'])
        # one page of 100 taken as the end is a partial source: the line is served, the residual is not
        rec['fees']['rows'] = rec['fees']['rows'][:100]
        rec['fees']['status'], rec['fees']['reason'] = 'partial', 'single page of 100'
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertIn('fees:partial', out['cash']['reason'])
        self.assertEqual(out['cash']['lines']['fees_reported'], {'amount': 1.0, 'n': 100, 'status': 'partial', 'reason': 'fees:partial'})
        self.assertIsNone(out['cash']['residual'])
        self.assertIsNone(out['cash']['balanced'])

    def test_partial_and_rejected_fills_reconcile_the_order_lifecycle(self):
        out = R.reconcile(base())
        self.assertEqual(out['orders']['reconciled'], 4)  # o4: 2 + 3 = filled_qty 5 after the cancel; o5 rejected, nothing to tie
        rec = base()
        rec['orders']['rows'][2]['filled_qty'] = 6  # the broker says 6, the ledger holds 5
        rec['fills']['rows'].append(fill('f9', 'SPY', 'buy', 1, 400, '2026-10-01T13:00:00Z', 'o9', 'omitted'))  # no such order
        rec['activities']['rows'].append(posting(rec['fills']['rows'][-1]))
        out = R.reconcile(rec)
        self.assertEqual((out['orders']['mismatched'], out['orders']['fills_without_order'], out['orders']['balanced']),
                         (['o4'], 1, False))
        self.assertEqual((out['orders']['mismatched_n'], out['orders']['mismatched_crypto']), (1, 0))
        self.assertEqual(out['orders']['unmatched_fills'], [{'id': 'f9', 'symbol': 'SPY', 'side': 'buy', 'qty': 1, 'at': '2026-10-01T13:00:00Z',
                                                             'order_id': 'o9'}])  # the fill no listed order carries, named
        self.assertEqual(out['orders']['status'], 'complete')  # a mismatch is a finding, not a missing source
        # a fill after the census was read cannot be in it: counted apart, never a fill without an order or a mismatch
        rec['fills']['rows'].append(fill('f10', 'SPY', 'buy', 1, 401, '2026-10-02T00:11:00Z', 'o10', 'none'))  # orders as_of is S1
        rec['fills']['rows'].append(fill('f4c', 'AAPL', 'buy', 1, 102, '2026-10-02T00:12:00Z', 'o4', 'none'))  # a late part of o4
        rec['activities']['rows'] += [posting(f) for f in rec['fills']['rows'][-2:]]
        rec['orders']['rows'][2]['filled_qty'] = 5
        out = R.reconcile(rec)
        self.assertEqual((out['orders']['fills_after_census'], out['orders']['fills_without_order'], out['orders']['mismatched'],
                          out['orders']['reconciled']), (2, 1, [], 4))  # o4 ties 2 + 3 to its 5 without the late part
        del rec['fills']['rows'][-2:], rec['activities']['rows'][-2:]
        rec['orders']['rows'][2]['filled_qty'] = 6
        # a crypto buy is compared gross (its posting's quantity), so the ledger's netted 0.09975 ties the order's 0.1
        rec['fills']['rows'].append(fill('f8', 'BTC/USD', 'buy', 0.09975, 50000, '2026-10-01T14:00:00Z', 'o8', 'estimated', fee_estimated=12.5))
        rec['activities']['rows'].append(posting(rec['fills']['rows'][-1]))
        rec['orders']['rows'].append({'id': 'o8', 'symbol': 'BTC/USD', 'side': 'buy', 'qty': 0.1, 'filled_qty': 0.1, 'status': 'filled'})
        out = R.reconcile(rec)['orders']
        self.assertEqual((out['mismatched'], out['mismatched_n'], out['mismatched_crypto'], out['reconciled']), (['o4'], 1, 0, 4))
        # a crypto mismatch is a real finding, counted apart and named after the equity ones when the list is cut
        rec['orders']['rows'][-1]['filled_qty'] = 0.2
        out = R.reconcile(rec)['orders']
        self.assertEqual((out['mismatched'], out['mismatched_n'], out['mismatched_crypto']), (['o4', 'o8'], 2, 1))
        with patch.object(R, 'FINDINGS_NAMED', 1):
            cut = R.reconcile(rec)['orders']
        self.assertEqual((cut['mismatched'], cut['mismatched_n'], cut['balanced']), (['o4'], 2, False))  # the count, not the list, judges
        # lifetime, not window: a fill before the window still belongs to its order
        rec = base()
        rec['fills']['rows'].append(fill('f0', 'SPY', 'buy', 0.4, 390, '2026-09-30T23:00:00Z', 'o7', 'omitted'))
        rec['fills']['rows'].append(fill('f0b', 'SPY', 'buy', 0.6, 390, '2026-10-01T01:00:00Z', 'o7', 'omitted'))
        rec['activities']['rows'] += [posting(f) for f in rec['fills']['rows'][-2:]]
        rec['orders']['rows'].append({'id': 'o7', 'symbol': 'SPY', 'side': 'buy', 'qty': 1, 'filled_qty': 1, 'status': 'filled'})
        out = R.reconcile(rec)
        self.assertEqual(out['orders']['mismatched'], [])
        self.assertEqual(out['activity']['out_of_window'], 2)  # f0 and the dated-after deposit
        self.assertEqual(out['cash']['lines']['trades']['n'], 5)  # only the window's 0.6 counts in cash
        # an order list that is only partial cannot prove a fill unplaced
        rec['orders']['status'] = 'partial'
        rec['fills']['rows'].append(fill('f9', 'SPY', 'buy', 1, 400, '2026-10-01T13:00:00Z', 'o9', 'omitted'))
        rec['activities']['rows'].append(posting(rec['fills']['rows'][-1]))
        out = R.reconcile(rec)
        self.assertEqual(out['orders']['status'], 'partial')
        self.assertIn('fills_without_order_unproven', out['orders']['reason'])
        self.assertIsNone(out['orders']['balanced'])

    def test_stock_dividend_and_split(self):
        out = R.reconcile(base())
        self.assertEqual(out['cash']['lines']['dividends_interest'], {'amount': 12.5, 'n': 1, 'status': 'complete', 'reason': None})
        self.assertEqual(out['positions']['symbols']['AAPL']['splits'], 5.0)
        rec = base()
        del rec['activities']['rows'][2]['qty']  # a split row without its quantity: that symbol is partial, not assumed
        out = R.reconcile(rec)
        aapl = out['positions']['symbols']['AAPL']
        self.assertEqual((aapl['status'], aapl['residual'], aapl['balanced']), ('partial', None, None))
        self.assertIn('split_qty_missing', aapl['reason'])
        self.assertEqual(out['positions']['symbols']['SPY']['status'], 'complete')
        self.assertEqual(out['cash']['status'], 'complete')  # the split's cash is still its own row
        self.assertEqual(out['status'], 'partial')
        # a stock journal (JNLS) moves the position by its own signed quantity, once
        rec = base()
        rec['activities']['rows'].append({'id': 'a7', 'activity_type': 'JNLS', 'date': '2026-10-01', 'net_amount': '0',
                                          'symbol': 'AAPL', 'qty': '2', 'status': 'executed'})
        rec['closing']['positions'][1]['qty'] = 12
        aapl = R.reconcile(rec)['positions']['symbols']['AAPL']
        self.assertEqual((aapl['journals'], aapl['balanced']), (2.0, True))

    def test_unavailable_source_makes_the_totals_unavailable(self):
        rec = base()
        rec['activities'] = {'source': 'none', 'as_of': None, 'status': 'unavailable', 'reason': 'not acquired', 'rows': []}
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'unavailable')
        self.assertIn('activities:unavailable', out['cash']['reason'])
        self.assertEqual((out['cash']['expected_closing'], out['cash']['residual'], out['cash']['balanced']), (None, None, None))
        self.assertEqual(out['cash']['lines']['trades']['amount'], -1273.0)  # what was acquired is still served
        self.assertEqual(out['cash']['lines']['external_flows']['amount'], None)
        self.assertEqual(out['positions']['symbols']['SPY']['status'], 'unavailable')
        self.assertEqual(out['orders']['status'], 'complete')  # the lifecycle question does not need the stream
        # a missing opening snapshot: the window start comes from the caller, nothing is solved for
        rec = base()
        del rec['opening']
        rec['window'] = {'start': S0}
        out = R.reconcile(rec)
        self.assertEqual(out['sources']['opening']['reason'], 'not_supplied')
        self.assertEqual(out['window'], {'start': S0, 'end': S1})
        self.assertEqual((out['cash']['status'], out['cash']['opening']), ('unavailable', None))
        self.assertEqual(out['positions']['symbols']['SPY']['opening'], None)
        # a snapshot without its cash is no snapshot
        rec = base()
        rec['closing']['cash'] = None
        self.assertEqual(R.reconcile(rec)['sources']['closing']['status'], 'unavailable')

    def test_unknown_activity_type_is_never_assumed_zero(self):
        rec = base()
        rec['activities']['rows'].append({'id': 'a8', 'activity_type': 'XYZ', 'date': '2026-10-01', 'net_amount': '7'})
        out = R.reconcile(rec)
        self.assertEqual(out['activity']['unclassified'], ['a8'])
        self.assertEqual(out['cash']['status'], 'unavailable')
        self.assertIn('unknown_activity_type', out['cash']['reason'])
        self.assertEqual(out['positions']['symbols']['SPY']['status'], 'unavailable')

    def test_partial_source_serves_lines_without_a_residual(self):
        rec = base()
        rec['fills']['status'], rec['fills']['reason'] = 'partial', 'MAX(at) resume'
        rec['activities']['status'], rec['activities']['reason'] = 'partial', 'observed through the read, not the window'
        out = R.reconcile(rec)
        self.assertEqual(out['sources']['fills'], {'source': 'fixture', 'as_of': S1, 'status': 'partial', 'reason': 'MAX(at) resume',
                                                   'rows': 4})  # a stream that is itself partial proves nothing
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertEqual(out['cash']['lines']['trades']['status'], 'partial')
        self.assertIsNone(out['cash']['residual'])
        self.assertEqual(out['positions']['symbols']['SPY']['status'], 'partial')
        self.assertEqual(out['orders']['status'], 'partial')
        self.assertEqual(out['status'], 'partial')

    def test_fee_classes_are_counted_apart(self):
        rec = base()
        rec['fills']['rows'].append(fill('f5', 'BTC/USD', 'buy', 0.09975, 50000, '2026-10-01T14:00:00Z', 'o8', 'estimated',
                                         fee_estimated=12.5))
        rec['fees']['rows'].append({'id': 'cfee1', 'activity_type': 'CFEE', 'order_id': 'o8', 'symbol': 'BTC/USD', 'qty': -0.00025,
                                    'net_amount': 0, 'cost_usd': 12.5, 'valuation': 'coins', 'at': '2026-10-01T14:00:01Z',
                                    'observed_at': '2026-10-02T03:00:00Z'})
        rec['activities']['rows'] += [posting(rec['fills']['rows'][-1]), fee_posting(rec['fees']['rows'][-1])]
        rec['closing']['cash'] = '4739.48'  # 9739.48 - 0.1 * 50000: the broker charged the gross; the coin fee never touches cash
        rec['closing']['positions'].append({'symbol': 'BTCUSD', 'qty': 0.09975})  # 0.1 bought less the 0.00025 coin fee
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['fees'], {'reported': {'amount': 0.02, 'n': 1, 'in_coin': {'n': 1, 'usd': 12.5}},
                                               'estimated': {'amount': 12.5, 'n': 1}, 'none': {'amount': 0.0, 'n': 3}, 'omitted': {'amount': None, 'n': 0}})
        self.assertEqual(out['cash']['lines']['fees_reported']['amount'], 0.02)  # only cash fees enter the identity
        self.assertEqual(out['cash']['lines']['trades']['amount'], -6273.0)  # the crypto buy at its gross 0.1, not the ledger's 0.09975
        self.assertTrue(out['cash']['balanced'])
        self.assertEqual(out['activity']['late'], 1)  # the coin fee posted after the closing read
        self.assertEqual(out['activity']['matched'], {'fills': 5, 'fees': 2})  # the net crypto quantity matches its gross posting
        btc = out['positions']['symbols']['BTCUSD']
        self.assertEqual((btc['status'], btc['fills'], btc['journals'], btc['residual'], btc['balanced']), ('complete', 0.1, -0.00025, 0.0, True))
        # without the fill's posting the gross is recovered from the ledger's netting: an estimate, so partial
        rec['activities']['rows'] = [a for a in rec['activities']['rows'] if a['id'] != 'f5']
        out = R.reconcile(rec)
        self.assertEqual((out['cash']['status'], out['cash']['lines']['trades']['amount']), ('partial', -6273.0))
        self.assertIn(R.CRYPTO_GROSS_ESTIMATED, out['cash']['reason'])
        self.assertEqual((out['positions']['symbols']['BTCUSD']['status'], out['positions']['symbols']['BTCUSD']['fills']), ('partial', 0.1))
        rec['activities']['rows'].append(posting(rec['fills']['rows'][-1]))
        rec['fees']['rows'][-1].update(cost_usd=None, valuation='unvalued')
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertIn('unvalued_fee_rows', out['cash']['reason'])

    def test_each_fill_moves_cash_by_its_notional_in_cents(self):
        rec = base()
        # two crypto sells whose notionals carry sub-cent digits: 0.123456789 * 81.11 = 10.01358... and
        # 0.2 * 33.333 = 6.6666; the broker credits 10.01 and 6.67, so 16.68 lands in cash, not 16.6802...
        rec['opening']['positions']['ETHUSD'] = 0.323456789
        rec['fills']['rows'] += [fill('c1', 'ETH/USD', 'sell', 0.123456789, 81.11, '2026-10-01T15:00:00Z', 'o9'),
                                 fill('c2', 'ETH/USD', 'sell', 0.2, 33.333, '2026-10-01T15:00:01Z', 'o9')]
        rec['activities']['rows'] += [posting(f) for f in rec['fills']['rows'][-2:]]
        rec['orders']['rows'].append({'id': 'o9', 'symbol': 'ETH/USD', 'side': 'sell', 'qty': 0.323456789,
                                      'filled_qty': 0.323456789, 'status': 'filled'})
        rec['closing']['cash'] = '9756.16'  # 9739.48 + 10.01 + 6.67
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['lines']['trades']['amount'], -1256.32)
        self.assertEqual((out['cash']['residual'], out['cash']['balanced']), (0.0, True))
        self.assertEqual(out['status'], 'complete')

    def test_an_estimated_gross_outside_the_window_leaves_the_day_complete(self):
        rec = base()
        # a crypto buy of an earlier day, its posting outside this day's stream: its gross is an estimate, which the
        # order check may use, but it moves neither this day's cash nor its positions
        rec['fills']['rows'].append(fill('old', 'BTC/USD', 'buy', 0.09975, 50000, '2026-09-28T00:10:00Z', 'o7'))
        rec['orders']['rows'].append({'id': 'o7', 'symbol': 'BTC/USD', 'side': 'buy', 'qty': 0.1, 'filled_qty': 0.1, 'status': 'filled'})
        out = R.reconcile(rec)
        self.assertEqual((out['status'], out['cash']['reason'], out['cash']['balanced']), ('complete', None, True))
        self.assertEqual((out['orders']['reconciled'], out['orders']['mismatched_n'], out['orders']['balanced']), (5, 0, True))

    def test_date_only_row_on_a_window_edge_is_partial(self):
        rec = base()
        rec['activities']['rows'].append({'id': 'a9', 'activity_type': 'DIV', 'date': '2026-10-02', 'net_amount': '3',
                                          'symbol': 'SPY', 'status': 'executed'})  # the day of the closing snapshot
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertIn('date_only_on_boundary', out['cash']['lines']['dividends_interest']['reason'])
        self.assertEqual(out['cash']['lines']['dividends_interest']['n'], 1)  # the straddling row is not counted
        self.assertIsNone(out['cash']['residual'])

    def test_other_accounts_are_refused_or_ignored(self):
        rec = base()
        rec['account'] = ledger.EXPLORE
        with self.assertRaises(ValueError):
            R.reconcile(rec)
        rec = base()
        rec['fills']['rows'].append(fill('x1', 'SPY', 'buy', 100, 400, '2026-10-01T10:00:00Z', 'ox', account=ledger.EXPLORE))
        out = R.reconcile(rec)
        self.assertEqual(out['cash']['lines']['trades']['n'], 4)
        self.assertIn('other_account_rows_ignored:1', out['cash']['reason'])

    def test_fill_activity_the_ledger_lacks_downgrades_the_fills_source(self):
        rec = base()
        rec['activities']['rows'].append({'id': 'f-missing', 'activity_type': 'FILL', 'transaction_time': '2026-10-01T15:00:00Z',
                                          'symbol': 'SPY', 'side': 'buy', 'qty': '1', 'price': '400', 'order_id': 'o1'})
        out = R.reconcile(rec)
        self.assertEqual(out['sources']['fills'], {'source': 'fixture', 'as_of': S1, 'status': 'partial',
                                                   'reason': 'fill_activity_missing_from_ledger', 'rows': 4})
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertEqual(out['activity']['counted'], 4)  # FILL and fee activities are the other questions', never counted twice

    def test_a_ledger_row_and_its_posting_are_one_row_in_two_shapes(self):
        """The ledger's fill and the broker's FILL activity share an id and differ in shape; that is a match, not a
        conflict. A field that disagrees (price, quantity, side, order, time; a fee's amount) is a conflict."""
        out = R.reconcile(base())
        self.assertEqual((out['activity']['conflicts'], out['activity']['duplicates']), ({}, 0))
        self.assertEqual(out['sources']['fills']['status'], 'complete')
        for field, value in (('price', '401'), ('qty', '6'), ('side', 'sell'), ('order_id', 'o9'),
                             ('transaction_time', '2026-10-01T10:00:01Z')):
            rec = base()
            twin = next(a for a in rec['activities']['rows'] if a['id'] == 'f1')
            twin[field] = value
            out = R.reconcile(rec)
            self.assertEqual(out['activity']['conflicts'], {'f1': ['activities', 'fills']}, field)
            self.assertEqual(out['positions']['symbols']['SPY']['status'], 'unavailable', field)
        rec = base()
        next(a for a in rec['activities']['rows'] if a['id'] == 'fee1')['net_amount'] = '-0.03'
        self.assertEqual(R.reconcile(rec)['activity']['conflicts'], {'fee1': ['activities', 'fees']})
        # a fill id the stream posts under another type is a conflict too, never silently a match
        rec = base()
        next(a for a in rec['activities']['rows'] if a['id'] == 'f1')['activity_type'] = 'DIV'
        self.assertEqual(R.reconcile(rec)['activity']['conflicts'], {'f1': ['activities', 'fills']})

    def test_a_complete_stream_proves_the_windows_fills_and_fees_both_ways(self):
        """The desk's ledger reads are time-cursor reads (``partial``). A complete stream that posts every ledger row
        of the window and nothing the ledger lacks proves them (``complete``, ``window_proven_by_activity_stream``);
        a ledger row the complete stream lacks shows the ledger short, whatever it claimed."""
        rec = base()
        rec['fills']['status'], rec['fills']['reason'] = 'partial', R.FILLS_PARTIAL
        rec['fees']['status'], rec['fees']['reason'] = 'partial', R.FEES_PARTIAL
        out = R.reconcile(rec)
        self.assertEqual((out['sources']['fills']['status'], out['sources']['fills']['reason']), ('complete', R.WINDOW_PROVEN))
        self.assertEqual((out['sources']['fees']['status'], out['sources']['fees']['reason']), ('complete', R.WINDOW_PROVEN))
        self.assertEqual((out['status'], out['cash']['balanced']), ('complete', True))
        # a posting the ledger lacks: not proven (the existing downgrade), never lifted
        rec['activities']['rows'].append({'id': 'f-missing', 'activity_type': 'FILL', 'transaction_time': '2026-10-01T15:00:00Z',
                                          'symbol': 'SPY', 'side': 'buy', 'qty': '1', 'price': '400', 'order_id': 'o1'})
        out = R.reconcile(rec)
        self.assertEqual((out['sources']['fills']['status'], out['sources']['fills']['reason']), ('partial', R.FILLS_PARTIAL))
        self.assertEqual(out['sources']['fees']['status'], 'complete')
        # a ledger fill of the window the complete stream never posted: the ledger is short of what it claims
        rec = base()
        rec['activities']['rows'] = [a for a in rec['activities']['rows'] if a['id'] != 'f2']
        out = R.reconcile(rec)
        self.assertEqual(out['sources']['fills'], {'source': 'fixture', 'as_of': S1, 'status': 'partial',
                                                   'reason': 'ledger_fill_not_in_activity_stream:1', 'rows': 4})
        self.assertEqual(out['cash']['status'], 'partial')
        self.assertIsNone(out['cash']['residual'])
        rec['activities']['rows'] = [a for a in rec['activities']['rows'] if a['id'] != 'fee1']
        self.assertEqual(R.reconcile(rec)['sources']['fees']['reason'], 'ledger_fee_not_in_activity_stream:1')
        # a ledger fee row with no time (#3547): never placed in the window, so the stream cannot prove it; it is named
        for claimed in ('complete', 'partial'):
            rec = base()
            rec['fees']['status'] = claimed
            rec['fees']['rows'][0]['at'] = None
            out = R.reconcile(rec)
            self.assertEqual((out['sources']['fees']['status'], out['sources']['fees']['reason']), ('partial', 'fee_untimed:1'), claimed)
            self.assertEqual(out['cash']['status'], 'partial')
            self.assertIn('fee_untimed:1', out['cash']['reason'])
            self.assertIsNone(out['cash']['residual'])
        # a ledger fill with no time (#3552): it was counted out of the window, silently; it is named like a fee
        outside = R.reconcile(base())['activity']['out_of_window']
        for claimed in ('complete', 'partial'):
            rec = base()
            rec['fills']['status'] = claimed
            rec['fills']['rows'][0]['at'] = 'pending'
            next(a for a in rec['activities']['rows'] if a['id'] == 'f1')['transaction_time'] = 'pending'  # one posting, not a conflict
            out = R.reconcile(rec)
            self.assertEqual((out['sources']['fills']['status'], out['sources']['fills']['reason']), ('partial', 'fill_untimed:1'), claimed)
            self.assertEqual((out['cash']['status'], out['cash']['residual'], out['activity']['out_of_window']), ('partial', None, outside))
            self.assertIn('fill_untimed:1', out['cash']['reason'])
        # a ledger fill outside the window is not the stream's to prove
        rec = base()
        rec['fills']['rows'].append(fill('f0', 'SPY', 'buy', 1, 390, '2026-09-30T23:00:00Z', 'o7', 'omitted'))
        rec['orders']['rows'].append({'id': 'o7', 'symbol': 'SPY', 'side': 'buy', 'qty': 1, 'filled_qty': 1, 'status': 'filled'})
        self.assertEqual(R.reconcile(rec)['sources']['fills']['status'], 'complete')

    def test_pure_over_its_input(self):
        rec = base()
        before = copy.deepcopy(rec)
        R.reconcile(rec)
        self.assertEqual(rec, before)


class OrdersInTheDayVerdict(unittest.TestCase):
    """``_record`` and ``day_blockers``: a day whose orders do not tie is not clean, even when the cash and every position
    balance (ADR 0025 counts clean weeks; a false clean day would inflate ``clean_weeks_in_a_row``)."""
    NOW = datetime(2026, 10, 2, 0, 5, tzinfo=timezone.utc)

    def test_an_order_that_does_not_tie_makes_the_day_unclean(self):
        rec = base()
        rec['orders']['rows'][0]['filled_qty'] = 6  # the broker filled 6 SPY on o1; the ledger's fills of o1 sum to 5
        out = R.reconcile(rec)
        # the other share filled before the window, so the day's cash and positions still balance
        self.assertEqual((out['status'], out['cash']['balanced'], out['positions']['symbols']['SPY']['balanced']),
                         ('complete', True, True))
        self.assertEqual((out['orders']['status'], out['orders']['balanced'], out['orders']['mismatched']), ('complete', False, ['o1']))
        day = R._record(out, self.NOW)
        self.assertFalse(day['clean'])
        self.assertEqual((day['orders']['balanced'], day['orders']['mismatched_ids']), (False, ['o1']))
        self.assertEqual(R.day_blockers(day), ['order_unbalanced:o1'])
        self.assertTrue(R._record(R.reconcile(base()), self.NOW)['clean'])  # the day that ties stays clean

    def test_a_fill_without_its_order_makes_the_day_unclean(self):
        rec = base()
        rec['fills']['rows'].append(fill('f9', 'SPY', 'buy', 1, 400, '2026-10-01T13:00:00Z', 'o9', 'none'))  # no such order
        rec['activities']['rows'].append(posting(rec['fills']['rows'][-1]))
        rec['closing']['cash'] = '9339.48'
        rec['closing']['positions'][0]['qty'] = 13
        out = R.reconcile(rec)
        self.assertEqual((out['status'], out['cash']['balanced'], out['orders']['balanced']), ('complete', True, False))
        day = R._record(out, self.NOW)
        self.assertFalse(day['clean'])
        self.assertEqual(R.day_blockers(day), ['order_fill_without_order'])

    def test_unnamed_mismatches_are_counted_and_unknown_is_never_clean(self):
        rec = base()
        rec['orders']['rows'][0]['filled_qty'] = 6
        rec['orders']['rows'][1]['filled_qty'] = 4
        with patch.object(R, 'FINDINGS_NAMED', 1):
            day = R._record(R.reconcile(rec), self.NOW)
        self.assertEqual(R.day_blockers(day), ['order_unbalanced:o1', 'order_unbalanced_unnamed'])
        # a record kept before the ids were stored names its count only
        old = {k: v for k, v in day['orders'].items() if k not in ('balanced', 'mismatched_ids')}
        self.assertEqual(R.day_blockers({**day, 'orders': old}), ['order_unbalanced_unnamed'])
        self.assertEqual(R._reason_key('order_unbalanced:o1'), 'order_unbalanced')
        # unknown is not balanced: an order check that proves nothing never makes a day clean
        out = R.reconcile(base())
        out['orders']['balanced'] = None
        self.assertFalse(R._record(out, self.NOW)['clean'])


class OrderQuantitiesBeyondFloat(unittest.TestCase):
    """#3560: the seven Alpaca paper meme-coin orders that failed the order check on every settled day since 2026-10-28,
    with production's own figures (order id prefix, symbol, side, the broker's ``filled_qty``, the ledger's fill
    quantities). The ledger stores a quantity as a float64 (~16 significant digits) while the broker's carry up to 18,
    and a crypto buy's gross is recovered from the float netting; each sum sits within ~1e-16 of ``filled_qty``. The
    check allows that representation and nothing more: a one-in-a-million shortfall is still a mismatch."""
    ORDERS = [('176e9ee0', 'PEPE/USD', 'buy', '64889509.779019558', [55070371.00005, 9656915.00452201]),
              ('9fd65f08', 'PEPE/USD', 'buy', '12870561.282932416', [12838384.879725086]),
              ('c84120cc', 'PEPE/USD', 'buy', '48316918.36288028', [27606889.301250003, 20589236.76572308]),
              ('d5f79d29', 'BONK/USD', 'buy', '65118921.77589852', [64956124.47145878]),
              ('8d050bd3', 'SHIB/USD', 'sell', '73785930.578734875', [556290.214, 1117841.346, 72111799.01873487]),
              ('dc9db09b', 'BONK/USD', 'sell', '64956124.471458773', [64956124.47145877]),
              ('e542dfdb', 'PEPE/USD', 'sell', '64727286.004572009', [27566010.9, 37161275.104572006])]

    def records(self, filled=lambda q: q):
        rec = base()
        rec['orders']['as_of'] = '2026-11-24T00:01:00Z'  # the census read after every one of these fills
        for oid, sym, side, qty, ledger_qty in self.ORDERS:
            for i, q in enumerate(ledger_qty):  # fills of earlier days: no posting in this day's stream, so the
                rec['fills']['rows'].append(fill(f'{oid}-{i}', sym, side, q, 0.00001,  # buy's gross is the estimate
                                                 f'2026-09-25T10:25:{i:02d}Z', oid))
            rec['orders']['rows'].append({'id': oid, 'symbol': sym, 'side': side, 'qty': filled(qty),
                                          'filled_qty': filled(qty), 'status': 'filled'})
        return rec

    def test_the_seven_production_orders_tie(self):
        out = R.reconcile(self.records())
        self.assertEqual((out['orders']['mismatched'], out['orders']['balanced']), ([], True))
        self.assertEqual(out['orders']['reconciled'], 4 + len(self.ORDERS))
        day = R._record(out, datetime(2026, 10, 2, 0, 5, tzinfo=timezone.utc))
        self.assertEqual((R.day_blockers(day), day['clean']), ([], True))

    def test_a_one_in_a_million_shortfall_is_still_a_mismatch(self):
        from decimal import Decimal
        over = lambda q: str(Decimal(q) * (1 + Decimal('1e-6')))  # the broker filled a millionth more than the ledger holds
        out = R.reconcile(self.records(over))
        self.assertEqual(out['orders']['mismatched_n'], len(self.ORDERS))
        self.assertFalse(out['orders']['balanced'])

    def test_a_small_order_short_by_one_nine_decimal_unit_is_a_mismatch(self):
        rec = base()
        rec['fills']['rows'].append(fill('old', 'BTC/USD', 'buy', 0.0009975, 50000, '2026-09-28T00:10:00Z', 'o7'))
        rec['orders']['rows'].append({'id': 'o7', 'symbol': 'BTC/USD', 'side': 'buy', 'qty': '0.001000001',
                                      'filled_qty': '0.001000001', 'status': 'filled'})
        self.assertEqual(R.reconcile(rec)['orders']['mismatched'], ['o7'])
        rec['orders']['rows'][-1]['filled_qty'] = '0.001'
        self.assertEqual(R.reconcile(rec)['orders']['mismatched'], [])


class DeskRecords(unittest.TestCase):
    """``from_ledger``: the desk's stored state as records, read-only, every unacquired source unavailable."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.db = Path(self.dir.name) / 'ledger.sqlite'

    def ledger(self):
        with patch.object(ledger, 'DB', self.db):
            con = ledger._db()
        con.execute(ledger.INSERT_FILL, ('af1', 'alpaca', 'SPY', 'buy', 2.0, 400.0, 0.0, '2026-10-01T10:00:00Z', 'ao1', 'strategy',
                                         ledger.STRATEGY))
        con.execute(ledger.INSERT_FILL, ('af2', 'alpaca', 'BTC/USD', 'buy', 0.09975, 50000.0, 12.5, '2026-10-01T11:00:00Z', 'ao2',
                                         'strategy', ledger.STRATEGY))
        con.execute(ledger.INSERT_FILL, ('k1', 'kalshi', 'KXBTC-1', 'buy', 1.0, 0.5, 0.01, '2026-10-01T10:00:00Z', 'ko1', 'probe',
                                         ledger.KALSHI_DEMO))
        con.execute(ledger.INSERT_FEE, (ledger.STRATEGY, 'cfee1', 'CFEE', 'ao2', 'BTC/USD', -0.00025, 50000.0, 0.0, 12.5, 'coins',
                                        '2026-10-01T11:00:01Z', '2026-10-01T11:10:00Z', '{}'))
        con.execute(ledger.INSERT_FEE, (ledger.STRATEGY, 'fee1', 'FEE', 'ao1', 'SPY', None, None, -0.02, 0.02, 'cash',
                                        '2026-10-01T10:00:01Z', '2026-10-01T10:10:00Z', '{}'))
        con.commit()
        with patch.object(ledger, 'DB', self.db):
            ledger.attach_fees(con, now=datetime(2026, 10, 1, 12, tzinfo=timezone.utc))
        con.commit()
        con.close()

    def account(self):
        return {'account': {'status': 'current', 'asOf': '2026-10-02T00:00:00+00:00', 'cash': 4000.0, 'equity': 9000.0},
                'positions': [{'symbol': 'SPY', 'qty': 2.0}, {'symbol': 'BTCUSD', 'qty': 0.0995}]}

    def test_stored_state_is_partial_and_unavailable_honestly(self):
        self.ledger()
        size = self.db.stat().st_size
        rec = R.from_ledger(self.account(), path=self.db)
        self.assertEqual({k: v['status'] for k, v in rec.items() if k in R.SOURCES},
                         {'opening': 'unavailable', 'closing': 'complete', 'fills': 'partial', 'fees': 'partial',
                          'orders': 'unavailable', 'activities': 'unavailable', 'allocations': 'unavailable'})
        self.assertEqual([f['id'] for f in rec['fills']['rows']], ['af1', 'af2'])  # the strategy account's only
        self.assertEqual([f['fee_basis'] for f in rec['fills']['rows']], ['reported', 'reported'])
        self.assertEqual(rec['fills']['as_of'], '2026-10-01T11:00:00.000000Z')  # the ledger's stored form (v7)
        self.assertEqual([f['valuation'] for f in rec['fees']['rows']], ['cash', 'coins'])
        self.assertEqual(rec['window'], {'start': ledger.START, 'end': '2026-10-02T00:00:00+00:00'})
        out = R.reconcile(rec)
        self.assertEqual(out['status'], 'unavailable')
        self.assertEqual(out['cash']['status'], 'unavailable')
        self.assertIn('opening:unavailable', out['cash']['reason'])
        self.assertEqual(out['cash']['lines']['trades'], {'amount': -5800.0, 'n': 2, 'status': 'partial',  # the crypto buy at its gross 0.1
                                                          'reason': f'fills:partial; {R.CRYPTO_GROSS_ESTIMATED}'})
        self.assertEqual(out['cash']['fees']['reported'], {'amount': 0.02, 'n': 1, 'in_coin': {'n': 1, 'usd': 12.5}})
        self.assertEqual(out['positions']['symbols']['BTCUSD']['journals'], -0.00025)
        self.assertEqual(out['orders']['status'], 'unavailable')
        self.assertEqual(self.db.stat().st_size, size)  # read-only: the ledger is untouched
        con = sqlite3.connect(self.db)
        try:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM fills').fetchone()[0], 3)
        finally:
            con.close()

    def test_the_order_page_is_a_partial_source_once_rows_carry_ids(self):
        self.ledger()
        page = [{'id': 'ao1', 'ref': 'r1', 'symbol': 'SPY', 'side': 'buy', 'qty': 2.0, 'filled_qty': 2.0, 'status': 'filled',
                 'submitted_at': '2026-10-01T09:59:00Z', 'limit_price': None},
                {'id': 'ao3', 'symbol': 'QQQ', 'side': 'buy', 'qty': 1.0, 'filled_qty': 0.0, 'status': 'new',
                 'submitted_at': '2026-10-01T15:00:00Z'}]
        rec = R.from_ledger({**self.account(), 'orders': page}, path=self.db)
        self.assertEqual((rec['orders']['status'], rec['orders']['reason'], rec['orders']['as_of']),
                         ('partial', R.ORDERS_PARTIAL, '2026-10-02T00:00:00+00:00'))
        self.assertEqual(rec['orders']['rows'][0], {'id': 'ao1', 'symbol': 'SPY', 'side': 'buy', 'qty': 2.0, 'filled_qty': 2.0,
                                                    'status': 'filled', 'submitted_at': '2026-10-01T09:59:00Z'})  # the contract's columns only
        out = R.reconcile(rec)['orders']
        self.assertEqual((out['status'], out['total'], out['reconciled'], out['open_at_snapshot'], out['mismatched']),
                         ('partial', 2, 1, 1, []))
        self.assertEqual(out['fills_without_order'], 1)  # ao2's fill: not on the page, and the page is no proof it is missing
        self.assertIsNone(out['balanced'])
        # rows saved before order_row carried the id (a restored payload) stay unavailable, as does a read with no rows
        old = R.from_ledger({**self.account(), 'orders': [{'ref': 'r1', 'symbol': 'SPY', 'status': 'filled'}]}, path=self.db)
        self.assertEqual((old['orders']['status'], old['orders']['reason']), ('unavailable', R.ORDERS_UNAVAILABLE))
        none = R.from_ledger(self.account(), path=self.db)
        self.assertEqual((none['orders']['status'], none['orders']['reason']), ('unavailable', R.ORDERS_NOT_READ))

    def test_order_attempts_are_read_from_the_split_records(self):
        from lab.accounting import fill_nav
        self.assertEqual(R.ATTEMPTS_FILE, fill_nav.SPLITS)
        path = Path(self.dir.name) / R.ATTEMPTS_FILE
        start, end = '2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z'
        self.assertEqual(R.local_attempts(start, end, path), (None, None))  # no file: absent, never declared empty
        rec = lambda cid, at, **kw: json.dumps({'schema': 1, 'cid': cid, 'submitted_at': at, 'order_id': 'x', **kw})
        lines = [rec('lab-r1-SPY', '2026-10-01T09:30:00+00:00'),
                 rec('lab-r1-SPY', '2026-10-01T09:30:00+00:00'),  # a batch appended twice: one attempt
                 rec('lab-r1-SPY', '2026-10-01T09:31:00+00:00'),  # the same cid sent again: one attempt, first time kept
                 rec('lab-r0-QQQ', '2026-09-30T23:59:59Z'),  # before the window
                 rec('lab-r2-QQQ', '2026-10-02T00:00:00Z'),  # at the end: outside [start, end)
                 rec('lab-rej-SPY', '2026-10-01T10:00:00Z', order_id=None, submit_error='HTTPError: HTTP Error 422: Unprocessable'),
                 rec('lab-raised-SPY', '2026-10-01T10:05:00Z', order_id=None, submit_error='TimeoutError: timed out'),
                 rec('lab-untimed', 'not a time'),
                 json.dumps({'schema': 1, 'cid': None, 'submitted_at': '2026-10-01T11:00:00Z'}),
                 'not json']
        path.write_text('\n'.join(lines) + '\n')
        attempts, why = R.local_attempts(start, end, path)
        self.assertEqual(attempts, {'lab-r1-SPY': '2026-10-01T09:30:00+00:00', 'lab-raised-SPY': '2026-10-01T10:05:00Z',
                                    'lab-untimed': 'not a time'})  # refused by HTTP 4xx left out; raised and untimed kept
        self.assertIn('no lab.live order attempt (fill_splits.jsonl', why)
        self.assertIn(f'[{start}, {end})', why)
        self.assertIn('probe orders', why)
        # a window that starts before the record existed: the attempts found still count, an empty set proves nothing
        before = R.local_attempts('2026-09-01T00:00:00Z', end, path)
        self.assertEqual((sorted(before[0]), before[1]), (['lab-r0-QQQ', 'lab-r1-SPY', 'lab-raised-SPY', 'lab-untimed'], None))
        self.assertEqual(R.local_attempts(None, end, path), (None, None))
        self.assertEqual(R.local_attempts(start, 'soon', path), (None, None))
        path.write_bytes(b'')  # an existing, empty record: no attempts, declared
        self.assertEqual(R.local_attempts(start, end, path)[0], {})
        self.assertIsNotNone(R.local_attempts(start, end, path)[1])
        # from_ledger reads the record beside the ledger it was given and the census is checked against it
        with patch.object(R.orders_census, 'latest', return_value=None) as latest:
            R.from_ledger(self.account(), path=self.db)
        self.assertEqual(latest.call_args.kwargs['local_cids'], {})
        self.assertIsNone(latest.call_args.kwargs['local_cids_empty_reason'])  # no opening: the window starts at the
        self.assertLess(ledger.START, ledger.SPLITS_SINCE)  # ledger's START, before the record existed: never declared empty
        with patch.object(R.orders_census, 'latest', return_value=None) as latest:
            R.from_ledger(self.account(), path=self.db, splits=Path(self.dir.name) / 'elsewhere.jsonl')
        self.assertEqual((latest.call_args.kwargs['local_cids'], latest.call_args.kwargs['local_cids_empty_reason']), (None, None))

    def test_order_attempts_leave_out_orders_another_venue_answered(self):
        """#2827: a numeric order id (Bybit or OKX demo) is another venue's order; a UUID, no id or any other shape
        stays an Alpaca attempt the census must find."""
        path = Path(self.dir.name) / R.ATTEMPTS_FILE
        rec = lambda cid, oid, **kw: json.dumps({'schema': 1, 'cid': cid, 'submitted_at': '2026-11-06T00:10:28Z', 'order_id': oid, **kw})
        path.write_text('\n'.join([
            rec('lab-2026-11-06-equity-SPY', '0a000000-0000-4000-8000-000000000001'),
            rec('lab-2026-11-06-crypto-0010-BATUSD', '2341997688452812032', kind='crypto'),
            rec('lab-okx-int', 2341997691430767872),
            rec('lab-raised', None, submit_error='TimeoutError: timed out'),
            rec('lab-odd-id', 'x'),
            rec('lab-flag', True)]) + '\n')
        attempts, _ = R.local_attempts('2026-11-06T00:00:00Z', '2026-11-07T00:00:00Z', path)
        self.assertEqual(sorted(attempts), ['lab-2026-11-06-equity-SPY', 'lab-flag', 'lab-odd-id', 'lab-raised'])

    def test_a_line_that_names_its_venue_is_split_by_it_not_by_the_ids_shape(self):
        """#2839: a Bybit request that raised has no order id; its line names ``venue: bybit``, so it is not an Alpaca
        attempt the Alpaca census must find. A line naming ``alpaca`` stays one whatever its id looks like."""
        path = Path(self.dir.name) / R.ATTEMPTS_FILE
        rec = lambda cid, oid, **kw: json.dumps({'schema': 1, 'cid': cid, 'submitted_at': '2026-11-06T00:10:28Z', 'order_id': oid, **kw})
        path.write_text('\n'.join([
            rec('lab-bybit-raised', None, venue='bybit', submit_error='RequestTimeout: bybit timed out'),
            rec('lab-bybit-ok', '2341997688452812032', venue='bybit'),
            rec('lab-alpaca-raised', None, venue='alpaca', submit_error='TimeoutError: timed out'),
            rec('lab-alpaca-digits', '123', venue='alpaca')]) + '\n')
        attempts, _ = R.local_attempts('2026-11-06T00:00:00Z', '2026-11-07T00:00:00Z', path)
        self.assertEqual(sorted(attempts), ['lab-alpaca-digits', 'lab-alpaca-raised'])

    def test_the_last_settled_day_runs_from_one_opening_snapshot_to_the_next(self):
        """``closed_day``: the window is the third-newest opening to the second-newest, a day before the newest, so
        late postings are in; the newest day's activity stream (read right after the newest opening, from three days
        before it) covers it, so the ledger's rows are proven and the cash identity closes with a residual; without
        three snapshots nothing is solved for."""
        from lab.accounting import activities, snapshot
        from tests.accounting.test_activities import Api as StreamApi
        self.ledger()
        snaps, acts = Path(self.dir.name) / 'snapshots', Path(self.dir.name) / 'activities'
        self.assertEqual(R.closed_day(path=self.db, snapshots=snaps, activity_dir=acts)['closing']['reason'], R.NO_CLOSED_DAY)

        class SnapApi:
            configured = True

            def __init__(self, cash, positions):
                self.bodies = {'/v2/account': json.dumps({'id': 'a1', 'cash': cash}).encode(),
                               '/v2/positions': json.dumps([{'asset_id': f'p{i}', 'symbol': s, 'qty': q} for i, (s, q) in enumerate(positions)]).encode()}

            def get_bytes(self, path):
                return 200, self.bodies[path]
        snapshot.daily(SnapApi('10000', []), datetime(2026, 10, 1, 0, 1, tzinfo=timezone.utc), snaps)
        one = R.closed_day(path=self.db, snapshots=snaps, activity_dir=acts)
        self.assertEqual((one['opening']['as_of'], one['closing']['status'], one['closing']['reason']),
                         ('2026-10-01T00:01:00.000Z', 'unavailable', R.NO_CLOSED_DAY))
        # 10000 - 800 (SPY) - 5000 (BTC: the broker charged the gross 0.1 at 50000) - 0.02 (the cash fee) = 4199.98;
        # 0.1 bought less the 0.00025 coin fee = 0.09975 held
        snapshot.daily(SnapApi('4199.98', [('SPY', '2'), ('BTCUSD', '0.09975')]), datetime(2026, 10, 2, 0, 1, tzinfo=timezone.utc), snaps)
        two = R.closed_day(path=self.db, snapshots=snaps, activity_dir=acts)
        self.assertEqual((two['opening']['as_of'], two['closing']['reason']), ('2026-10-01T00:01:00.000Z', R.NO_CLOSED_DAY))
        snapshot.daily(SnapApi('4199.98', [('SPY', '2'), ('BTCUSD', '0.09975')]), datetime(2026, 10, 3, 0, 1, tzinfo=timezone.utc), snaps)
        stream = [{'id': 'af1', 'activity_type': 'FILL', 'transaction_time': '2026-10-01T10:00:00Z', 'symbol': 'SPY', 'side': 'buy',
                   'qty': '2', 'price': '400', 'order_id': 'ao1'},
                  {'id': 'fee1', 'activity_type': 'FEE', 'date': '2026-10-01', 'order_id': 'ao1', 'symbol': 'SPY', 'net_amount': '-0.02'},
                  {'id': 'af2', 'activity_type': 'FILL', 'transaction_time': '2026-10-01T11:00:00Z', 'symbol': 'BTC/USD', 'side': 'buy',
                   'qty': '0.1', 'price': '50000', 'order_id': 'ao2'},
                  {'id': 'cfee1', 'activity_type': 'CFEE', 'date': '2026-10-01', 'order_id': 'ao2', 'symbol': 'BTC/USD',
                   'qty': '-0.00025', 'price': '50000', 'net_amount': '0'}]
        activities.daily(StreamApi(stream), datetime(2026, 10, 3, 0, 2, tzinfo=timezone.utc), acts, opening={'as_of': '2026-10-03T00:01:00.000Z'})
        rec = R.closed_day(path=self.db, snapshots=snaps, activity_dir=acts)
        self.assertEqual(rec['window'], {'start': '2026-10-01T00:01:00.000Z', 'end': '2026-10-02T00:01:00.000Z'})
        self.assertEqual((rec['activities']['status'], rec['activities']['after']), ('complete', '2026-09-30T00:01:00.000Z'))
        out = R.reconcile(rec)
        self.assertEqual({k: (v['status'], v['reason']) for k, v in out['sources'].items() if k in ('fills', 'fees', 'activities')},
                         {'fills': ('complete', R.WINDOW_PROVEN), 'fees': ('complete', R.WINDOW_PROVEN), 'activities': ('complete', None)})
        self.assertEqual(out['activity']['matched'], {'fills': 2, 'fees': 2})
        cash = out['cash']
        self.assertEqual((cash['status'], cash['opening'], cash['expected_closing'], cash['closing'], cash['residual'], cash['balanced']),
                         ('complete', 10000.0, 4199.98, 4199.98, 0.0, True))
        spy, btc = out['positions']['symbols']['SPY'], out['positions']['symbols']['BTCUSD']
        self.assertEqual((spy['status'], spy['balanced']), ('complete', True))
        self.assertEqual((btc['status'], btc['fills'], btc['journals'], btc['balanced']), ('complete', 0.1, -0.00025, True))  # gross less the coin fee
        self.assertEqual(out['orders']['status'], 'unavailable')  # no order census stored for the day
        self.assertEqual(out['status'], 'unavailable')
        self.assertEqual(R.view_closed_day(path=self.db, snapshots=snaps, activity_dir=acts)['cash']['balanced'], True)

    def test_the_settled_day_is_recorded_once_and_re_judged_while_unsolved(self):
        """``record_settled_day``: nothing is written without a settled day; the verdict is one compact file per day,
        kept as it is while fresh, re-judged after ``RECORD_REFRESH`` while not complete, and left alone once
        complete; a failing read is logged, never raised."""
        from lab.accounting import snapshot
        self.ledger()
        snaps, acts, root = Path(self.dir.name) / 'snapshots', Path(self.dir.name) / 'activities', Path(self.dir.name) / 'rec'
        kw = {'path': self.db, 'snapshots': snaps, 'activity_dir': acts}
        t0 = datetime(2026, 10, 3, 0, 5, tzinfo=timezone.utc)
        self.assertIsNone(R.record_settled_day(now=t0, root=root, **kw))
        self.assertFalse(root.exists())

        class SnapApi:
            configured = True

            def __init__(self, cash):
                self.bodies = {'/v2/account': json.dumps({'id': 'a1', 'cash': cash, 'equity': cash, 'accrued_fees': '0'}).encode(),
                               '/v2/positions': b'[]'}

            def get_bytes(self, path):
                return 200, self.bodies[path]
        for day in (1, 2, 3):
            snapshot.daily(SnapApi('10000'), datetime(2026, 10, day, 0, 1, tzinfo=timezone.utc), snaps)
        rec = R.record_settled_day(now=t0, root=root, **kw)
        self.assertEqual((rec['day'], rec['status'], rec['clean'], rec['recorded_at']), ('2026-10-01', 'unavailable', False, R._iso(t0)))
        self.assertEqual(rec['window'], {'start': '2026-10-01T00:01:00Z', 'end': '2026-10-02T00:01:00Z'})
        self.assertEqual(set(rec), {'contract', 'account', 'day', 'window', 'recorded_at', 'status', 'clean', 'cash', 'positions',
                                    'orders', 'sources'})
        self.assertEqual(rec['sources']['activities']['status'], 'unavailable')
        self.assertTrue(rec['sources']['activities']['reason'].startswith('no activity stream is stored yet'))
        self.assertEqual(rec['positions'], {'status': 'unavailable', 'symbols': 2, 'unbalanced': [], 'residuals': {},
                                            'unsolved': ['BTCUSD', 'SPY']})
        self.assertEqual(rec['cash']['account_moved'], {})  # the balances that moved between the snapshots; nothing moved here
        self.assertEqual(json.loads((root / '2026-10-01.json').read_text()), rec)
        self.assertEqual([p.name for p in root.iterdir()], ['2026-10-01.json'])  # no .tmp left behind
        # fresh: not re-judged; stale and not complete: re-judged and replaced
        self.assertIsNone(R.record_settled_day(now=t0.replace(minute=30), root=root, **kw))
        later = t0.replace(hour=2)
        self.assertEqual(R.record_settled_day(now=later, root=root, **kw)['recorded_at'], R._iso(later))
        self.assertEqual(json.loads((root / '2026-10-01.json').read_text())['recorded_at'], R._iso(later))
        # complete: left alone for good
        (root / '2026-10-01.json').write_text(json.dumps({'day': '2026-10-01', 'status': 'complete', 'recorded_at': R._iso(t0)}))
        self.assertIsNone(R.record_settled_day(now=later.replace(day=9), root=root, **kw))
        self.assertEqual(json.loads((root / '2026-10-01.json').read_text())['status'], 'complete')
        # an unreadable record is replaced; a failing read never raises
        (root / '2026-10-01.json').write_text('{not json')
        self.assertEqual(R.record_settled_day(now=later, root=root, **kw)['day'], '2026-10-01')
        with patch.object(R, 'view_closed_day', side_effect=RuntimeError('boom')), self.assertLogs(R.log, 'WARNING') as logged:
            self.assertIsNone(R.record_settled_day(now=later, root=root, **kw))
        self.assertIn('RuntimeError: boom', logged.output[0])

    def test_the_record_history_counts_whole_clean_weeks_before_today(self):
        """``record_history``: the newest records first, each ISO week clean only when all seven days are recorded
        and clean, and the streak is the consecutive clean weeks ending the Sunday before today."""
        root = Path(self.dir.name) / 'rec'
        root.mkdir()

        def put(day, clean=True, status='complete'):
            (root / f'{day}.json').write_text(json.dumps({'day': day, 'status': status, 'clean': clean, 'recorded_at': '2026-10-23T00:05:00Z'}))
        now = datetime(2026, 10, 23, 1, tzinfo=timezone.utc)  # a Friday; the newest whole week is W42 (Oct 12-18)
        self.assertEqual(R.record_history(root=root, now=now),
                         {'days': [], 'weeks': [], 'clean_weeks_in_a_row': 0, 'target': R.CLEAN_WEEKS_TARGET, 'recorded': 0,
                          'directory': R.RECORD_DIR})
        from datetime import date, timedelta
        for i in range(21):  # W40, W41, W42 whole; W43 Mon-Thu so far
            put((date(2026, 9, 28) + timedelta(days=i)).isoformat())
        for i in range(4):
            put((date(2026, 10, 19) + timedelta(days=i)).isoformat())
        put('2026-09-27', clean=False, status='partial')  # the Sunday of W39, the rest of that week unrecorded
        (root / '2026-09-26.json').write_text('garbage')
        (root / 'notes.json').write_text('{}')
        h = R.record_history(root=root, now=now)
        self.assertEqual([d['day'] for d in h['days']][:3], ['2026-10-22', '2026-10-21', '2026-10-20'])
        self.assertEqual((h['recorded'], len(h['days']), h['days'][-1]['day']), (26, 26, '2026-09-27'))
        self.assertEqual([(w['week'], w['days'], w['clean']) for w in h['weeks']],
                         [('2026-W43', 4, False), ('2026-W42', 7, True), ('2026-W41', 7, True), ('2026-W40', 7, True), ('2026-W39', 1, False)])
        self.assertEqual(h['clean_weeks_in_a_row'], 3)
        put('2026-10-15', clean=False, status='partial')  # one unclean day breaks W42 and the streak
        h = R.record_history(root=root, now=now)
        self.assertEqual(([w for w in h['weeks'] if w['week'] == '2026-W42'][0]['clean_days'], h['clean_weeks_in_a_row']), (6, 0))
        self.assertEqual(R.record_history(root=root, now=now, days=3)['recorded'], 3)
        self.assertEqual(R.record_history(root=root / 'missing', now=now)['days'], [])

    def test_the_last_clean_day_is_the_newest_clean_complete_verdict_kept(self):
        """``last_clean_day`` (#3263): newer unclean, partial or unreadable records are passed over, a file whose
        ``day`` is not its name never counts, and none clean (or no directory) is None."""
        root = Path(self.dir.name) / 'rec'
        root.mkdir()
        self.assertIsNone(R.last_clean_day(root=root))
        self.assertIsNone(R.last_clean_day(root=root / 'missing'))

        def put(day, clean=True, status='complete', name=None):
            (root / f'{name or day}.json').write_text(json.dumps({'day': day, 'status': status, 'clean': clean}))
        put('2026-01-05')
        put('2026-01-06', clean=False, status='partial')
        put('2026-01-07', clean=True, status='partial')  # never clean without complete
        (root / '2026-01-08.json').write_text('garbage')
        put('2026-01-01', name='2026-01-09')  # a misnamed file
        self.assertEqual(R.last_clean_day(root=root), '2026-01-05')
        put('2026-01-10')
        self.assertEqual(R.last_clean_day(root=root), '2026-01-10')
        (root / '2026-01-10.json').chmod(0)  # the disk refuses the newest file: raised, never read as "none clean"
        try:
            if os.access(root / '2026-01-10.json', os.R_OK):
                self.skipTest('running as a user that reads mode-0 files')
            with self.assertRaises(OSError):
                R.last_clean_day(root=root)
        finally:
            (root / '2026-01-10.json').chmod(0o644)
        root.chmod(0)  # an unreadable directory raises too
        try:
            with self.assertRaises(OSError):
                R.last_clean_day(root=root)
        finally:
            root.chmod(0o755)

    def test_without_a_ledger_or_an_account_read(self):
        rec = R.from_ledger(None, now=datetime(2026, 10, 2, tzinfo=timezone.utc), path=self.db)
        self.assertEqual((rec['fills']['status'], rec['fills']['reason']), ('unavailable', 'ledger_not_found'))
        self.assertEqual((rec['closing']['status'], rec['closing']['reason']), ('unavailable', 'not_read_yet'))
        self.assertEqual(rec['window']['end'], '2026-10-02T00:00:00Z')
        self.assertFalse(self.db.exists())  # never created
        failed = {'account': {'status': 'failed', 'error': 'HTTP 503'}}
        self.assertEqual(R.from_ledger(failed, path=self.db)['closing']['reason'], 'account read failed: HTTP 503')
        out = R.reconcile(rec)
        self.assertEqual(out['status'], 'unavailable')
        self.assertEqual(out['positions'], {'status': 'unavailable', 'symbols': {}})


class WeekendFeePublishedLate(unittest.TestCase):
    """#3560, production's rows: the daily execution probe's sell fee leaves cash on Saturday and Sunday (its CFEE's
    ``at``), but Alpaca publishes it with Monday's activities (id prefix 20261116) and the desk first reads it on
    Tuesday 07:57Z, after both days' verdicts were kept with a -0.25 residual. A kept day is settled only by those
    rows, to exactly zero, with its first verdict kept; until they arrive it stays unclean."""
    SAT_FEES = [  # (id, valuation, qty, price, net_amount, cost_usd, at, observed_at)
        ('20261116-a7b1', 'cash', None, None, -0.25, 0.25, '2026-11-14T13:00:08Z', '2026-11-17T07:57:00Z'),
        ('20261116-a7b1c', 'coins', -0.0000025, 98080.0, 0.0, 0.2452, '2026-11-14T13:00:08Z', '2026-11-17T07:57:00Z')]
    SUN_FEES = [('20261116-c95e', 'cash', None, None, -0.25, 0.25, '2026-11-15T13:00:15Z', '2026-11-17T07:57:00Z'),
                ('20261116-c95ec', 'coins', -0.0000025, 98080.0, 0.0, 0.2452, '2026-11-15T13:00:15Z', '2026-11-17T07:57:00Z')]
    MON_FEES = [('20261116-907b', 'cash', None, None, -0.25, 0.25, '2026-11-16T13:00:49Z', '2026-11-17T07:57:00Z')]
    NOW = datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)

    @staticmethod
    def kept(day, start, end, recorded_at, fees_reported, trades, residual=-0.25, unbalanced=('BTCUSD',), residuals=None):
        """A kept verdict as ``_record`` writes it: every source complete, orders balanced, the cash residual -0.25
        and BTC's expected closing over by the buy's coin fee (its CFEE coin journal was published late too)."""
        return {'contract': R.CONTRACT, 'account': ledger.STRATEGY, 'day': day, 'window': {'start': start, 'end': end},
                'recorded_at': recorded_at, 'status': 'complete', 'clean': False,
                'cash': {'status': 'complete', 'reason': None, 'residual': residual, 'balanced': residual == 0,
                         'lines': {'external_flows': 0.0, 'dividends_interest': 0.0, 'corporate_actions': 0.0,
                                   'trades': trades, 'fees_reported': fees_reported}, 'account_moved': {},
                         'broker_cashflow': {'status': 'complete', 'by_type': {'CFEE': -0.26, 'FEE': -0.26},
                                             'not_in_stream': {'CFEE': -0.26, 'FEE': -0.26}, 'explained_by': []}},
                'positions': {'status': 'complete', 'symbols': 3, 'unbalanced': list(unbalanced),
                              'residuals': {'BTCUSD': -0.0000025} if residuals is None else residuals, 'unsolved': []},
                'orders': {'status': 'complete', 'reason': None, 'balanced': True, 'mismatched': 0, 'mismatched_ids': [],
                           'mismatched_crypto': 0, 'fills_without_order': 0},
                'sources': {}}

    def sat(self, **kw):
        return self.kept('2026-11-14', '2026-11-14T00:00:03Z', '2026-11-15T00:00:44Z', '2026-11-16T00:05:00Z', 0.26, -0.31, **kw)

    def sun(self, **kw):
        return self.kept('2026-11-15', '2026-11-15T00:00:44Z', '2026-11-16T00:00:02Z', '2026-11-17T00:05:00Z', 0.0, -0.31, **kw)

    @staticmethod
    def rows(*fees):
        return [{'id': i, 'activity_type': 'CFEE', 'order_id': None, 'symbol': 'BTC/USD', 'qty': q, 'price': p,
                 'net_amount': n, 'cost_usd': c, 'valuation': v, 'at': at, 'observed_at': seen}
                for i, v, q, p, n, c, at, seen in fees]

    def test_a_weekend_day_is_settled_by_its_late_fee_rows_with_its_first_verdict_kept(self):
        rows = self.rows(*self.SAT_FEES, *self.SUN_FEES, *self.MON_FEES)
        for rec, ids in ((self.sat(), ['20261116-a7b1', '20261116-a7b1c']), (self.sun(), ['20261116-c95e', '20261116-c95ec'])):
            out = R._settle(rec, rows, self.NOW)
            self.assertEqual((out['clean'], out['cash']['residual'], out['cash']['balanced'], out['positions']['unbalanced']),
                             (True, 0.0, True, []))
            self.assertEqual(out['settled'], {'reason': R.FEE_PUBLISHED_LATE, 'at': '2026-11-17T08:00:00Z', 'rows': ids,
                                              'fees_usd': 0.25, 'coins': {'BTCUSD': -0.0000025}})
            self.assertEqual(out['original'], rec)  # the first verdict, verbatim
            self.assertEqual(out['cash']['lines']['fees_reported'], round(rec['cash']['lines']['fees_reported'] + 0.25, 2))
            self.assertEqual(R.day_blockers(out), [])
            self.assertIsNone(R._settle(out, rows, self.NOW))  # settled once

    def test_no_row_yet_or_a_row_that_does_not_net_to_zero_settles_nothing(self):
        self.assertIsNone(R._settle(self.sat(), [], self.NOW))
        seen_before = [(*r[:7], '2026-11-15T23:00:00Z') for r in self.SAT_FEES]  # already read when the day was judged
        self.assertIsNone(R._settle(self.sat(), self.rows(*seen_before), self.NOW))
        short = [('20261116-a7b1', 'cash', None, None, -0.24, 0.24, *self.SAT_FEES[0][6:]), self.SAT_FEES[1]]
        self.assertIsNone(R._settle(self.sat(), self.rows(*short), self.NOW))  # -0.01 left: no tolerance
        self.assertIsNone(R._settle(self.sat(), self.rows(self.SAT_FEES[0]), self.NOW))  # BTC still short its journal
        self.assertIsNone(R._settle(self.sat(residuals={}), self.rows(*self.SAT_FEES), self.NOW))  # no stored residual
        self.assertIsNone(R._settle(self.sat(unbalanced=(), residuals={}), self.rows(*self.SAT_FEES), self.NOW))  # coin on a balanced symbol
        unvalued = [('20261116-a7b1', 'unvalued', None, None, -0.25, None, *self.SAT_FEES[0][6:]), self.SAT_FEES[1]]
        self.assertIsNone(R._settle(self.sat(), self.rows(*unvalued), self.NOW))
        orders_off = self.sat()
        orders_off['orders']['balanced'] = False
        self.assertIsNone(R._settle(orders_off, self.rows(*self.SAT_FEES), self.NOW))

    def test_the_kept_days_settle_and_then_count_toward_clean_weeks(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root, db = Path(tmp.name) / 'rec', Path(tmp.name) / 'ledger.db'
        root.mkdir()
        from datetime import date, timedelta
        for i in range(7):  # ISO week 46: Mon 11-09 .. Sun 11-15, the weekdays clean
            d = (date(2026, 11, 9) + timedelta(days=i)).isoformat()
            (root / f'{d}.json').write_text(json.dumps({'day': d, 'status': 'complete', 'clean': True,
                                                        'recorded_at': '2026-11-12T00:05:00Z'}))
        sat, sun = self.sat(), self.sun()
        (root / '2026-11-14.json').write_text(json.dumps(sat))
        (root / '2026-11-15.json').write_text(json.dumps(sun))
        self.assertEqual(R.record_history(root=root, now=self.NOW)['clean_weeks_in_a_row'], 0)
        self.assertEqual(R.settle_kept_days(now=self.NOW, root=root, path=db), [])  # no ledger yet: nothing settles
        with patch.object(ledger, 'DB', db):
            con = ledger._db()
        for r in self.rows(*self.SAT_FEES, *self.SUN_FEES, *self.MON_FEES):
            con.execute(ledger.INSERT_FEE, (ledger.STRATEGY, r['id'], 'CFEE', None, 'BTC/USD', r['qty'], r['price'],
                                            r['net_amount'], r['cost_usd'], r['valuation'], r['at'], r['observed_at'], '{}'))
        con.commit()
        con.close()
        soon, later = self.NOW + timedelta(minutes=1), self.NOW + R.RECORD_REFRESH
        self.assertEqual(R.settle_kept_days(now=soon, root=root, path=db), [])  # one pass per RECORD_REFRESH, not every minute
        self.assertEqual(sorted(R.settle_kept_days(now=later, root=root, path=db)), ['2026-11-14', '2026-11-15'])
        kept = json.loads((root / '2026-11-14.json').read_text())
        self.assertEqual((kept['clean'], kept['original'], kept['settled']['reason']), (True, sat, R.FEE_PUBLISHED_LATE))
        h = R.record_history(root=root, now=self.NOW)
        self.assertEqual(h['clean_weeks_in_a_row'], 1)  # the settled verdict is the day's, the first one kept inside
        self.assertEqual([(w['week'], w['clean'], w['settled']) for w in h['weeks']], [('2026-W46', True, True)])
        self.assertEqual([(d['day'], d['clean'], d['original']['clean']) for d in h['days'] if d.get('settled')],
                         [('2026-11-15', True, False), ('2026-11-14', True, False)])
        self.assertEqual(R.settle_kept_days(now=later + R.RECORD_REFRESH, root=root, path=db), [])  # idempotent

    def test_an_old_or_unsettleable_unclean_day_costs_no_ledger_read(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / 'rec'
        root.mkdir()
        old = self.kept('2026-11-01', '2026-11-01T00:00:03Z', '2026-11-02T00:00:44Z', '2026-11-03T00:05:00Z', 0.26, -0.31)
        (root / '2026-11-01.json').write_text(json.dumps(old))  # 16 days before NOW: past SETTLE_DAYS
        orders_off = self.sat()
        orders_off['orders']['balanced'] = False
        (root / '2026-11-14.json').write_text(json.dumps(orders_off))  # recent, but its orders did not tie
        no_cash = self.sun(residual=0.0)
        (root / '2026-11-15.json').write_text(json.dumps(no_cash))  # recent, unclean, but no cash residual
        with patch.object(R, '_fee_rows_between', side_effect=AssertionError('ledger read')) as read, \
                patch.object(ledger, '_ro', side_effect=AssertionError('ledger read')):
            self.assertEqual(R.settle_kept_days(now=self.NOW, root=root, path=Path(tmp.name) / 'ledger.db'), [])
        read.assert_not_called()
        self.assertEqual(R.SETTLE_DAYS, 7)

    def test_a_kept_verdict_stores_each_unbalanced_symbols_residual(self):
        rec = base()
        rec['closing']['positions'][0]['qty'] = 13  # one SPY more than the fills explain
        day = R._record(R.reconcile(rec), datetime(2026, 10, 2, 0, 5, tzinfo=timezone.utc))
        self.assertEqual((day['positions']['unbalanced'], day['positions']['residuals']), (['SPY'], {'SPY': 1.0}))


if __name__ == '__main__':
    unittest.main()
