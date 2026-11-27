"""#3009 item 3 step 1: each sleeve's dollar line from the ledger (``lab.accounting.sleeve_dollars``)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.accounting import ledger, sleeve_dollars as sd


def f(symbol, qty, price, fee=0.0):
    return {'symbol': symbol, 'qty': qty, 'price': price, 'fee': fee}


class DollarLine(unittest.TestCase):
    def test_buy_partial_sell_and_mark_tie_to_the_identity(self):
        # buy 10 @100, buy 10 @110 (avg 105), sell 5 @120 (+75 realized), mark 130 on 15 held (+375), fees 3
        line = sd.dollar_line([f('SPY', 10, 100, 1), f('SPY', 10, 110, 1), f('SPY', -5, 120, 1)], {'SPY': 130},
                              allocation=10_000)
        self.assertEqual((line['realized'], line['unrealized'], line['fees']), (75.0, 375.0, 3.0))
        self.assertEqual((line['nav_usd'], line['held'], line['status'], line['fills']), (10_447.0, {'SPY': 15.0}, 'ok', 3))

    def test_a_short_and_a_fill_that_crosses_zero(self):
        # short 10 @50, cover 4 @40 (+40), then buy 16 @45: covers 6 (+30) and opens long 10 @45; mark 47 (+20)
        line = sd.dollar_line([f('X', -10, 50), f('X', 4, 40), f('X', 16, 45)], {'X': 47}, allocation=1_000)
        self.assertEqual((line['realized'], line['unrealized'], line['held']), (70.0, 20.0, {'X': 10.0}))
        self.assertEqual(line['nav_usd'], 1_090.0)

    def test_a_held_symbol_without_a_mark_is_partial_never_zero(self):
        line = sd.dollar_line([f('A', 1, 10), f('B', 2, 20)], {'A': 11}, allocation=100)
        self.assertEqual((line['status'], line['unmarked'], line['nav_usd']), ('partial', ['B'], None))
        self.assertEqual(line['unrealized'], 1.0)

    def test_the_identity_gap_against_the_fill_book(self):
        line = sd.dollar_line([f('SPY', 10, 100)], {'SPY': 101}, allocation=10_000, capital=10_000, fill_nav=1.0009)
        self.assertEqual((line['nav_usd'], line['identity_gap']), (10_010.0, 1.0))
        self.assertIsNone(sd.dollar_line([], allocation=None)['nav_usd'])  # no allocation: P&L parts only
        self.assertEqual(sd.dollar_line([f('SPY', 'x', 1), {'qty': 1}], {})['fills'], 0)  # junk rows are skipped


class FromTheLedger(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = patch.object(ledger, 'DB', Path(tmp.name) / 'ledger.sqlite')
        p.start()
        self.addCleanup(p.stop)
        self.con = ledger._db()
        self.addCleanup(self.con.close)

    def fill(self, id_, symbol, side, qty, price, fee, at, allocs):
        self.con.execute(ledger.INSERT_FILL, (id_, 'alpaca', symbol, side, qty, price, fee, at, 'o' + id_, 'strategy',
                                              ledger.LEGACY['alpaca']))
        for name, frac, status in allocs:
            sign = 1 if side == 'buy' else -1
            self.con.execute('INSERT INTO fill_alloc(fill_id, strategy, frac, qty, status) VALUES(?,?,?,?,?)',
                             (id_, name, frac, sign * qty * frac, status))

    def test_each_sleeve_gets_its_share_of_a_shared_fill_and_its_fee(self):
        self.fill('1', 'SPY', 'buy', 10, 100.0, 2.0, '2026-11-02T15:00:00Z', [('trend', 0.7, 'split'), ('ai-ideas', 0.3, 'split')])
        self.fill('2', 'SPY', 'sell', 10, 110.0, 2.0, '2026-11-03T15:00:00Z', [('trend', 0.7, 'split')])  # 3 shares unattributed
        self.fill('3', 'QQQ', 'buy', 5, 400.0, 0.0, '2026-11-03T15:00:00Z', [('x', 1.0, 'unattributed')])  # not an owner
        got = sd.sleeve_fills(self.con, ledger._where(self.con, {'alpaca': ledger.STRATEGY}))
        self.assertEqual(set(got), {'trend', 'ai-ideas'})
        self.assertEqual([(r['qty'], r['fee']) for r in got['trend']], [(7.0, 1.4), (-7.0, 1.4)])
        line = sd.dollar_line(got['trend'], {}, allocation=1_000)
        self.assertEqual((line['realized'], line['fees'], line['nav_usd']), (70.0, 2.8, 1_067.2))


    def test_the_view_serves_each_fill_book_sleeve_and_what_no_sleeve_holds(self):
        self.fill('1', 'SPY', 'buy', 10, 100.0, 0.0, '2026-11-02T15:00:00Z', [('trend', 1.0, 'split')])
        self.fill('0', 'SPY', 'buy', 99, 1.0, 0.0, '2026-10-01T15:00:00Z', [('trend', 1.0, 'split')])  # an archived epoch
        book = {'sleeves': {'trend': {'kind': 'shares', 'capital': 5_000.0, 'nav': 1.02, 'marks': {'SPY': 110.0},
                                      'inception': '2026-11-01T14:05:00+00:00'},
                            'crypto-trend': {'kind': 'crypto', 'capital': 1.0, 'nav': 1.0}}}
        out = sd.view(self.con, ledger._where(self.con, {'alpaca': ledger.STRATEGY}), book, '96000', as_of='2026-11-21T15:00:00Z')
        self.assertEqual(set(out['sleeves']), {'trend'})  # crypto books trade on their own venue: not this account
        line = out['sleeves']['trend']
        self.assertEqual((line['fills'], line['unrealized'], line['nav_usd'], line['identity_gap']), (1, 100.0, 5_100.0, 0.0))
        self.assertEqual((out['nav_usd_sum'], out['equity'], out['not_in_sleeves']), (5_100.0, 96_000.0, 90_900.0))
        self.assertEqual(sd.view(None, None, None)['sleeves'], {})
        self.con.execute('DROP TABLE fill_alloc')
        self.assertIn('error', sd.view(self.con, ledger._where(self.con, {'alpaca': ledger.STRATEGY}), book))  # never an empty line


if __name__ == '__main__':
    unittest.main()
