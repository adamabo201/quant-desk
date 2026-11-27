"""The options sleeve's served positions (``lab.quant.options_book``; ADR 0037, plan
``.claude/plans/2026-11-13-options-sleeve-order-path.md`` A2): structures with their max loss at expiry, each leg's
Greeks in position units at the newest recorded chain, and the reason when a Greek cannot be computed. Synthetic chain
rows in a temporary desk database; the option positions are the account job's shape (``live.options_view``)."""
import tempfile
import unittest
from pathlib import Path

from lab.core import desk_db
from lab.data import options_chain
from lab.quant import bsm, options_book
from lab.trading import options_fence

DAY, EXPIRY, SPOT = '2026-11-13', '2026-12-18', 595.0


def leg(symbol, qty, entry, mark=None):
    """One row of ``live.options_view``'s ``positions``."""
    occ = options_fence.occ(symbol)
    return {'symbol': symbol, 'asset_class': 'us_option', 'qty': float(qty), 'side': 'long' if qty > 0 else 'short',
            'avg_entry_price': entry, 'current_price': mark, 'market_value': None if mark is None else mark * qty * 100,
            'unrealized_pl': None if mark is None else (mark - entry) * qty * 100, 'sleeve': 'options',
            'multiplier': 100, **occ}


def quote(symbol, bid, ask, day=DAY):
    occ = options_fence.occ(symbol)
    row = dict.fromkeys(options_chain.COLUMNS)
    row.update(day=day, recorded_at=f'{day}T20:55:00+00:00', underlying=occ['underlying'], symbol=symbol,
               expiry=occ['expiry'], kind=occ['right'], strike=occ['strike'], bid=bid, ask=ask, spot=SPOT,
               spot_at=f'{day}T20:55:00Z', feed='indicative')
    return row


LONG, SHORT = 'SPY261218C00600000', 'SPY261218C00610000'
VERTICAL = {'label': options_fence.LABEL, 'positions': [leg(LONG, 1, 4.5, 4.7), leg(SHORT, -1, 2.1, 2.0)]}


class MaxLoss(unittest.TestCase):
    def test_a_debit_vertical_loses_at_most_its_debit(self):
        self.assertAlmostEqual(options_book.max_loss(VERTICAL['positions']), 240.0)  # (4.50 - 2.10) x 100

    def test_an_iron_condor_loses_at_most_its_width_less_the_credit(self):
        legs = [leg('SPY261218P00560000', 1, 1.0), leg('SPY261218P00570000', -1, 2.0),
                leg('SPY261218C00620000', -1, 2.2), leg('SPY261218C00630000', 1, 1.0)]
        self.assertAlmostEqual(options_book.max_loss(legs), 780.0)  # 10 wide x 100 less a 2.20 credit

    def test_a_cash_secured_put_loses_its_strike_less_the_premium(self):
        self.assertAlmostEqual(options_book.max_loss([leg('SPY261218P00500000', -1, 3.0)]), 49700.0)

    def test_net_short_calls_are_unbounded(self):
        self.assertIsNone(options_book.max_loss([leg(SHORT, -1, 2.1)]))
        self.assertIsNone(options_book.max_loss([{**leg(LONG, 1, 4.5), 'avg_entry_price': None}]))  # unknown, not 0


class Book(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / 'desk.sqlite'
        con = desk_db.connect(self.db)
        options_chain.store(con, [quote(LONG, 4.6, 4.8), quote(SHORT, 1.9, 2.1),
                                  quote(LONG, 9.0, 9.4, day='2026-11-12')])  # an older session, never read
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_the_vertical_with_its_greeks_at_the_newest_recorded_session(self):
        out = options_book.read(VERTICAL, self.db)
        self.assertEqual(out['label'], options_fence.LABEL)
        [s] = out['structures']
        self.assertEqual((s['underlying'], s['expiry'], s['legs'], s['max_loss'], s['defined_risk']),
                         ('SPY', EXPIRY, [LONG, SHORT], 240.0, True))
        self.assertAlmostEqual(s['market_value'], 270.0)
        self.assertAlmostEqual(s['unrealized_pl'], 30.0)
        long_leg, short_leg = out['positions']
        t = 35 / 365
        iv = bsm.implied_vol('call', 4.7, SPOT, 600.0, t)
        self.assertAlmostEqual(long_leg['greeks_basis']['iv'], iv)
        self.assertEqual({k: long_leg['greeks_basis'][k] for k in ('day', 'spot', 'spot_at', 'rate')},
                         {'day': DAY, 'spot': SPOT, 'spot_at': f'{DAY}T20:55:00Z', 'rate': 0.0})
        g = bsm.greeks('call', SPOT, 600.0, t, iv)
        self.assertAlmostEqual(long_leg['greeks']['delta'], g.delta * 100)
        self.assertAlmostEqual(long_leg['greeks']['vega'], g.vega)  # per vol point, 100 shares
        self.assertAlmostEqual(long_leg['greeks']['theta'], g.theta / 365 * 100)
        self.assertLess(short_leg['greeks']['delta'], 0)
        self.assertAlmostEqual(out['totals']['delta'], long_leg['greeks']['delta'] + short_leg['greeks']['delta'])
        self.assertEqual(out['totals']['max_loss'], 240.0)

    def test_a_leg_the_recording_does_not_hold_has_no_greeks_and_says_why(self):
        other = {'positions': [*VERTICAL['positions'], leg('SPY261218C00650000', 1, 0.5, 0.4)]}
        out = options_book.read(other, self.db)
        self.assertEqual((out['positions'][2]['greeks'], out['positions'][2]['greeks_reason']),
                         (None, 'leg_not_in_recorded_chain'))
        self.assertIsNone(out['totals']['delta'])  # an unknown part is never summed as 0
        self.assertIsNotNone(out['positions'][0]['greeks'])

    def test_no_database_no_greeks_and_nothing_created(self):
        missing = Path(self.tmp.name) / 'none.sqlite'
        out = options_book.read(VERTICAL, missing)
        self.assertEqual([p['greeks_reason'] for p in out['positions']], ['no_recorded_chain'] * 2)
        self.assertEqual(out['structures'][0]['max_loss'], 240.0)
        self.assertFalse(missing.exists())

    def test_no_option_position(self):
        self.assertEqual(options_book.read(None, self.db),
                         {'label': options_fence.LABEL, 'greeks_source': options_book.SOURCE, 'positions': [],
                          'structures': [], 'totals': None})


if __name__ == '__main__':
    unittest.main()
