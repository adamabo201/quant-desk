"""#3007: one rule names a fill's sleeve (``lab.accounting.ledger.fill_sleeve``) for Trades, the Journal and a strategy's
order list, and ``GET /api/journal?sleeve=`` is the Journal's own rows filtered to one strategy. Synthetic records only."""
import sqlite3
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.accounting import ledger
from lab.desk import journal_positions as jp
from lab.desk import pnl_calendar as pc

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)


class FillSleeve(unittest.TestCase):
    def test_the_largest_share_names_the_sleeve(self):
        got = ledger.fill_sleeve([('crypto-carry', 0.3, 'split'), ('crypto-trend', 0.7, 'split')])
        self.assertEqual(got, {'sleeve': 'crypto-trend', 'attribution': 'split', 'share': 0.7})
        self.assertEqual(ledger.fill_sleeve([('b', -0.5, 'split'), ('a', 0.5, 'split')])['sleeve'], 'a')  # a tie: by name
        self.assertEqual(ledger.fill_sleeve([('etf-sma-trend', 1.0, 'inferred')])['attribution'], 'inferred')

    def test_a_name_outside_the_sleeves_is_never_a_sleeve(self):
        for name in sorted(ledger.NOT_SLEEVES) + ['etf-sma-trend+crypto-trend', None]:
            got = ledger.fill_sleeve([(name, 1.0, 'split')])
            self.assertIsNone(got['sleeve'], name)
            self.assertIn(got['attribution'], ledger.UNOWNED)
        self.assertEqual(ledger.fill_sleeve([('unattributed', 0.9, 'split'), ('etf-sma-trend', 0.1, 'split')])['sleeve'],
                         'etf-sma-trend')

    def test_an_unowned_fill_is_labelled(self):
        self.assertEqual(ledger.fill_sleeve([], path='reconcile')['attribution'], 'reconcile')
        self.assertEqual(ledger.fill_sleeve(None, cid='lab-rec-20261118-AVGO')['attribution'], 'reconcile')
        self.assertEqual(ledger.fill_sleeve(None, tag='probe')['attribution'], 'probe')
        self.assertEqual(ledger.fill_sleeve(None, tag='strategy'), {'sleeve': None, 'attribution': 'unattributed', 'share': None})


def ledger_db() -> sqlite3.Connection:
    con = sqlite3.connect(':memory:')
    for sql in (*ledger.BASE_TABLES, *ledger.V3_TABLES):
        con.execute(sql)
    con.executemany('INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag) VALUES(?,?,?,?,?,?,?,?,?,?)', [
        ('f1', 'alpaca', 'SPY', 'buy', 10, 500, 0, '2026-11-02T14:30:00Z', 'o1', 'strategy'),
        ('f2', 'alpaca', 'AVGO', 'sell', 5, 300, 0, '2026-11-03T14:30:00Z', 'o2', 'strategy'),
        ('f3', 'alpaca', 'CSCO', 'sell', 5, 60, 0, '2026-11-03T14:31:00Z', 'o3', 'strategy')])
    con.execute("INSERT INTO fill_alloc VALUES('f1', 'etf-sma-trend', 1.0, 10, 'split')")
    con.execute("INSERT INTO fill_meta(fill_id, attribution_status, split_path, split_cid) VALUES('f2', 'unattributed', 'reconcile', 'lab-rec-1')")
    return con


class Fields(unittest.TestCase):
    def test_ledger_and_perps_rows(self):
        con = ledger_db()
        rows = ledger.sleeve_fields([{'id': 'f1', 'venue': 'alpaca', 'alpha': 'reconcile'}, {'id': 'f2', 'venue': 'alpaca'},
                                     {'id': 'f3', 'venue': 'alpaca', 'alpha': 'reconcile'},
                                     {'id': 'p1', 'venue': 'okx', 'alpha': 'kalshi-hedge'},
                                     {'id': 'p2', 'venue': 'okx', 'alpha': None, 'owners': ['crypto-trend', 'crypto-carry']}], con)
        named = [(r['sleeve'], r['attribution']) for r in rows]
        self.assertEqual(named, [('etf-sma-trend', 'split'), (None, 'reconcile'), (None, 'unattributed'),
                                 ('kalshi-hedge', 'direct'), ('crypto-carry', 'direct')])
        self.assertEqual(rows[1]['order_id'], 'o2')  # a row without its order id gets the ledger's
        self.assertEqual(rows[4]['share'], 0.5)

    def test_an_unattributed_fill_says_why(self):  # #3007 plan step 2
        con = ledger_db()
        con.execute("INSERT INTO fill_meta(fill_id, attribution_status, attribution_basis) VALUES('f3', 'unattributed', ?)",
                    ('placed before split records (SPLITS_SINCE); its placer is not beyond doubt',))
        con.execute("INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag) "
                    "VALUES('f4', 'alpaca', 'QQQ', 'buy', 1, 400, 0, '2026-11-04T14:30:00Z', 'o4', 'strategy')")
        rows = ledger.sleeve_fields([{'id': 'f1', 'venue': 'alpaca'}, {'id': 'f3', 'venue': 'alpaca'},
                                     {'id': 'f4', 'venue': 'alpaca'}, {'id': 'p3', 'venue': 'okx', 'alpha': None}], con)
        self.assertNotIn('attribution_basis', rows[0])  # a named sleeve needs no reason
        self.assertEqual([r.get('attribution_basis') for r in rows[1:]],
                         ['placed before split records (SPLITS_SINCE); its placer is not beyond doubt',
                          'not attributed yet', 'the perps fill log recorded no owner (alpha) for this fill'])

    def test_a_bybit_spot_fill_reads_its_orders_split_record(self):
        """Bybit demo spot is not attributed into fill_alloc (#3016); the same rule reads its order's split record."""
        con = ledger_db()
        con.execute("INSERT INTO fills(id, venue, symbol, side, qty, price, fee, at, order_id, tag) VALUES"
                    "('bybit:demo/f9', 'bybit', 'BTC/USDT', 'buy', 0.5, 1e5, 12.5, '2026-11-16T00:10:30Z', 'bybit:demo/o9', 'strategy')")
        recs = [{'order_id': 'o9', 'split': {'crypto-trend': 0.7, 'crypto-trend-basket': 0.3}, 'path': 'crypto_session', 'cid': 'lab-f9'}]
        with patch.object(ledger, 'split_records', return_value=recs):
            row, perp = ledger.sleeve_fields([{'id': 'bybit:demo/f9', 'venue': 'bybit', 'account': 'bybit:demo'},
                                              {'id': 'x1', 'venue': 'bybit', 'account': 'bybit', 'alpha': 'kalshi-hedge'}], con)
            why = ledger.fill_sleeves(con, ['bybit:demo/f9'])['bybit:demo/f9']
        self.assertEqual((row['sleeve'], row['attribution'], row['share']), ('crypto-trend', 'split', 0.7))
        self.assertEqual((why['path'], why['client_order_id']), ('crypto_session', 'lab-f9'))
        self.assertEqual(perp['sleeve'], 'kalshi-hedge')  # a perps fill-log row on the same venue keeps its own alpha

    def test_an_unread_ledger_is_said(self):
        with patch.object(ledger, '_ro', return_value=None):
            row, = ledger.sleeve_fields([{'id': 'f1', 'venue': 'alpaca', 'tag': 'strategy'}])
        self.assertEqual((row['sleeve'], row['attribution'], row['attribution_error']), (None, 'unattributed', 'the ledger does not exist'))

    def test_journal_trade_rows_carry_the_fills_own_sleeve(self):
        fill = {'id': 'f1', 'order_id': 'o1', 'venue': 'alpaca', 'sleeve': 'etf-sma-trend', 'attribution': 'split'}
        row, = jp.trade_rows([fill], {'f1': {'owners': [('unattributed', 1.0)]}}, {})
        self.assertEqual((row['sleeve'], row['attribution'], row['order_id']), ('etf-sma-trend', 'split', 'o1'))

    def test_the_cost_rollup_keys_a_label_never_a_tag(self):
        p = {'sleeve': None, 'attribution': 'reconcile', 'tag': 'strategy', 'venue': 'alpaca', 'symbol': 'AVGO',
             'account_label': 'Alpaca paper', 'notional': 100.0, 'fees': 0.0, 'slippage': None, 'cost': 0.0,
             'model_cost': None, 'basis': 'fee_only'}
        self.assertEqual([r['label'] for r in jp.summary([p])['sleeves']], ['reconcile'])


def trade(sleeve, pnl, fees, closed, symbol='SPY', attribution='split', exit_order='o-x'):
    return {'account': 'alpaca:strategy', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': symbol, 'tag': 'strategy',
            'direction': 'long', 'qty': 1.0, 'entry_price': 100.0, 'exit_price': 100.0 + pnl, 'opened_at': '2026-10-01T14:00:00Z',
            'closed_at': closed, 'gross': pnl + fees, 'fees': fees, 'pnl': pnl, 'exit': 'fill', 'sleeve': sleeve,
            'attribution': attribution if sleeve else 'unattributed', 'entry_order': 'o-in', 'exit_order': exit_order,
            'exit_path': None, 'exit_cid': None, 'legs': [{'id': f'{closed}-x', 'qty': 1.0, 'role': 'exit'}]}


def fill(fid, sleeve, at, fee=0.25):
    return {'account': 'alpaca:strategy', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': 'SPY', 'side': 'sell',
            'qty': 1, 'price': 101, 'fee': fee, 'at': at, 'tag': 'strategy', 'id': fid, 'order_id': f'o-{fid}',
            'sleeve': sleeve, 'attribution': 'split' if sleeve else 'unattributed', 'share': 1.0 if sleeve else None}


REC = {'trades': [trade('etf-sma-trend', 12.345, 0.5, '2026-11-03T15:00:00Z'), trade('etf-sma-trend', -4.111, 0.25, '2026-10-20T15:00:00Z'),
                  trade('crypto-trend', 7.0, 1.0, '2026-11-04T15:00:00Z', 'BTC/USD'),
                  trade(None, -30.0, 0.0, '2026-11-05T15:00:00Z', 'AVGO')],
       'unmatched': [],
       'fills': [fill('a', 'etf-sma-trend', '2026-11-03T15:00:00Z'), fill('b', 'etf-sma-trend', '2026-10-20T15:00:00Z'),
                 fill('c', 'crypto-trend', '2026-11-04T15:00:00Z'), fill('d', None, '2026-11-05T15:00:00Z')],
       'sources': [{'name': 'Alpaca paper', 'status': 'ok'}]}


def view(sleeve, month=None):
    with patch.object(jp.costs, 'fill_costs', return_value=([], {'ledger': 'read'})), \
            patch.object(jp, 'split_index', return_value=({}, {'name': 'fill splits', 'status': 'ok'})):
        return pc.sleeve_view(sleeve, month, NOW, REC)


class SleeveView(unittest.TestCase):
    def test_the_rows_sum_to_the_total(self):
        v = view('etf-sma-trend')
        self.assertEqual([p['pnl'] for p in v['positions']], [12.35, -4.11])  # newest first, in cents as served
        self.assertEqual(v['totals']['realized'], round(sum(p['pnl'] for p in v['positions']), 2))
        self.assertEqual(v['totals']['fees'], round(sum(p['fees'] for p in v['positions']), 2))
        self.assertEqual((v['totals']['positions'], v['totals']['fills'], v['totals']['fill_fees']), (2, 2, 0.5))
        self.assertEqual((v['positions'][0]['exit_order'], v['fills'][0]['order_id']), ('o-x', 'o-a'))
        self.assertEqual(set(v['positions'][0]), set(pc.SLEEVE_POSITION_FIELDS))

    def test_one_month(self):
        v = view('etf-sma-trend', '2026-11')
        self.assertEqual((v['totals']['positions'], v['totals']['realized'], v['totals']['fills']), (1, 12.35, 1))

    def test_the_rows_past_the_cap_stay_in_the_totals(self):
        with patch.object(pc, 'SLEEVE_ROWS', 1):
            v = view('etf-sma-trend')
        self.assertEqual((len(v['positions']), v['positions_total'], v['totals']['realized']), (1, 2, 8.24))

    def test_an_unattributed_fill_is_in_no_strategys_list(self):
        for sleeve in ('etf-sma-trend', 'crypto-trend'):
            v = view(sleeve)
            self.assertNotIn('AVGO', [p['symbol'] for p in v['positions']])
            self.assertNotIn('o-d', [f['order_id'] for f in v['fills']])
        for label in ('unattributed', 'reconcile', 'strategy', 'a+b', 'Bad Name', ''):
            with self.assertRaises(ValueError):
                view(label)

    def test_a_live_answer_is_kept_until_a_source_changes(self):
        stamp = [('ledger', 1, 1)]
        with patch.object(pc, 'records', return_value=REC) as read, patch.object(pc, '_stamp', side_effect=lambda: tuple(stamp)), \
                patch.dict(pc._SLEEVES, clear=True), patch.object(jp.costs, 'fill_costs', return_value=([], {'ledger': 'read'})), \
                patch.object(jp, 'split_index', return_value=({}, {'name': 'fill splits', 'status': 'ok'})):
            first = pc.sleeve_view('etf-sma-trend', now=NOW)
            self.assertIs(pc.sleeve_view('etf-sma-trend', now=NOW), first)
            stamp.append(('ledger', 2, 2))
            pc.sleeve_view('etf-sma-trend', now=NOW)
        self.assertEqual(read.call_count, 2)

    def test_the_journal_and_the_strategy_list_show_the_same_rows(self):
        with patch.object(jp.costs, 'fill_costs', return_value=([], {'ledger': 'read'})), \
                patch.object(jp, 'split_index', return_value=({}, {'name': 'fill splits', 'status': 'ok'})):
            month = pc.month_view('2026-11', NOW, REC)
        journal = [(p['symbol'], p['closed_at'], p['exit_order']) for p in month['journal']['positions'] if p['sleeve'] == 'crypto-trend']
        mine = [(p['symbol'], p['closed_at'], p['exit_order']) for p in view('crypto-trend', '2026-11')['positions']]
        self.assertEqual(journal, mine)


if __name__ == '__main__':
    unittest.main()
