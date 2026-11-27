"""The ADR 0026 Polymarket studies: maker-side and favourite P&L on synthetic tapes (no network)."""
import unittest
from unittest import mock

import pandas as pd

from lab.research.studies import polymarket_favourite as fav, polymarket_maker as mk, polymarket_tape as tape

DAY = 86400
END = 1_780_000_000


def market(**kw):
    return {'cid': '0xabc', 'event_id': 'e1', 'winner': 0, 'end_ts': END, 'start_ts': END - 30 * DAY,
            'closed_ts': END + 3600, 'fees_enabled': True, 'fee_type': 'politics_fees', 'fee_rate': 0.04,
            'rebate_rate': 0.25, 'taker_only': True, 'segment': 'other'} | kw


def tapes(*rows):
    return pd.DataFrame(list(rows), columns=tape.TCOLS)


class MakerSide(unittest.TestCase):
    def test_maker_holds_the_other_side_and_counts_half_the_rebate(self):
        # taker bought outcome 1 (the loser) at 0.10: the maker is long outcome 0 at 0.90 and wins
        # taker sold outcome 0 (the winner) at 0.95: the maker bought outcome 0 at 0.95 and wins
        t = tapes([END - DAY, 1, 1, 0.10, 50.0], [END - 2 * DAY, -1, 0, 0.95, 500.0])
        with mock.patch.object(tape, 'taker_trades', return_value=t) as tt:
            f = mk.market_fills(market())
        lo, hi = tt.call_args.args[1:]
        self.assertEqual((lo, hi), (END - 7 * DAY, END - 1))      # never past the scheduled end
        self.assertEqual(list(f['taker_price'].round(4)), [0.10, 0.05])
        self.assertEqual(list(f['maker_price'].round(4)), [0.90, 0.95])
        self.assertEqual(list(f['maker_wins']), [1.0, 1.0])
        self.assertEqual(list(f['w']), [50.0, 100.0])
        x = mk.pnl(f, 0.01)
        self.assertAlmostEqual(x[0], 1 - 0.90 - 0.01 + 0.5 * 0.25 * 0.04 * 0.10 * 0.90)
        self.assertAlmostEqual(x[1], 1 - 0.95 - 0.01 + 0.5 * 0.25 * 0.04 * 0.95 * 0.05)

    def test_fee_free_market_has_no_rebate_and_a_maker_fee_when_not_taker_only(self):
        t = tapes([END - DAY, 1, 0, 0.40, 10.0])
        with mock.patch.object(tape, 'taker_trades', return_value=t):
            free = mk.market_fills(market(fees_enabled=False))
            both = mk.market_fills(market(taker_only=False))
        self.assertEqual(free['rebate_full'].iloc[0], 0.0)
        self.assertAlmostEqual(both['maker_fee'].iloc[0], 0.04 * 0.4 * 0.6)
        self.assertEqual(free['maker_wins'].iloc[0], 0.0)   # taker bought the winner: the maker loses

    def test_window_stops_at_an_early_close(self):
        with mock.patch.object(tape, 'taker_trades', return_value=tapes()) as tt:
            mk.market_fills(market(closed_ts=END - 3 * DAY))
        self.assertEqual(tt.call_args.args[2], END - 3 * DAY - 1)

    def test_segment(self):
        self.assertEqual([mk.segment(x) for x in ('crypto_fees', 'sports_fees_v3', 'politics_fees', '')],
                         ['crypto', 'sports', 'other', 'other'])


class Favourite(unittest.TestCase):
    def test_entry_uses_the_scheduled_end_and_skips_closed_or_short_markets(self):
        t = tapes([END - DAY + 60, 1, 1, 0.08, 5.0])
        with mock.patch.object(tape, 'taker_trades', return_value=t) as tt:
            p = fav.first_print(market(), 1)
            self.assertEqual(tt.call_args.args[1], END - DAY)
            self.assertIsNone(fav.first_print(market(closed_ts=END - 2 * DAY), 1))
            self.assertIsNone(fav.first_print(market(start_ts=END - 5 * DAY), 7))
        self.assertEqual((p['outcome'], p['price']), (1, 0.08))

    def test_the_favourite_is_the_side_priced_above_the_bar(self):
        prints = pd.DataFrame([
            {'cid': 'a', 'event_id': 'e1', 'lead': 1, 'ts': END, 'outcome': 1, 'price': 0.08, 'winner': 0,
             'closed_ts': END + DAY, 'fee_type': 'x', 'own_fee_rate': 0.0},     # outcome 0 at 0.92 is the favourite
            {'cid': 'b', 'event_id': 'e2', 'lead': 1, 'ts': END, 'outcome': 0, 'price': 0.50, 'winner': 0,
             'closed_ts': END + DAY, 'fee_type': 'x', 'own_fee_rate': 0.0},     # no favourite at 0.90
            {'cid': 'c', 'event_id': 'e3', 'lead': 1, 'ts': END, 'outcome': 0, 'price': 0.985, 'winner': 0,
             'closed_ts': END + DAY, 'fee_type': 'x', 'own_fee_rate': 0.0},     # 0.985 + 1c > 0.99: skipped
        ])
        tr = fav.trades(prints, 0.90, 1)
        self.assertEqual(list(tr['cid']), ['a'])
        self.assertAlmostEqual(tr['pnl'].iloc[0], 1 - 0.93 - 0.07 * 0.92 * 0.08)
        self.assertAlmostEqual(fav.trades(prints, 0.90, 1, own_fee=True)['pnl'].iloc[0], 1 - 0.93)


if __name__ == '__main__':
    unittest.main()
