"""lab/research/drift.py: the daily check of each live sleeve's fill record against its backtest's range, above T-bills."""
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.research import drift
from lab.desk import alphas

NOW = datetime(2026, 10, 24, 6, 0, tzinfo=timezone.utc)
SPECS = {'etf-sma-trend': {'tier': 'promoted'}, 'crypto-trend': {'tier': 'incubation'}, 'treasury': {'tier': 'treasury'}}


def curve(n=400):
    # A holdout that gains 1% a week with a -3% week every fifth, weekly points from 2018-01-01.
    out, v, t0 = [], 1.0, date(2018, 1, 1).toordinal()
    for i in range(n):
        out.append((t0 + 7 * i, v))
        v *= 0.97 if i % 5 == 4 else 1.01
    return tuple(out)


def fred(rate_pct=4.0, start='2017-12-01', end='2026-10-23'):
    d, e, lines = date.fromisoformat(start), date.fromisoformat(end), ['observation_date,DTB3']
    while d <= e:
        lines.append(f'{d.isoformat()},{rate_pct}')
        d += timedelta(days=1)
    return lambda series, start: '\n'.join(lines)


def valuation(pnl, since='2026-09-25T20:10:00+00:00', at='2026-10-23T20:10:00+00:00'):
    return {'fill': [[since, 1.0], [at, 1 + pnl]], 'inception': since, 'status': 'reconciled'}


class DriftTests(unittest.TestCase):
    def setUp(self):
        drift._RF.clear()
        self.dir = Path(tempfile.mkdtemp())

    def run_check(self, pnl, now=NOW, rate=4.0, **kw):
        return drift.refresh(self.dir, now, fetch=fred(rate), rows=[{'experiment': 'etf-sma-trend', 'holdout_curve': curve()}],
                             specs=SPECS, valuations={'etf-sma-trend': valuation(pnl, **kw)})

    def test_cash_accrues_simple_interest_and_refuses_dates_outside_the_series(self):
        cash = drift.accrual([('2026-01-01', 0.0365), ('2026-01-11', 0.073)])
        a = date(2026, 1, 1).toordinal()
        self.assertAlmostEqual(cash(a, a + 10), 0.001)                # 10 days at 3.65%
        self.assertAlmostEqual(cash(a + 10, a + 20), 0.002)           # the new rate carried past the last print
        self.assertIsNone(cash(a - 1, a + 5))
        self.assertIsNone(cash(a, a + 10 + 1 + drift.cash_hurdle.EDGE_DAYS))

    def test_pace_range_nets_each_window_of_its_own_t_bills(self):
        c = curve()
        raw = alphas.pace_range(c, -0.005, 28)
        net = alphas.pace_range(c, -0.005, 28, cash=lambda a, b: 0.01)  # every window less 1%: the same record ranks higher
        self.assertEqual(raw['windows'], net['windows'])
        self.assertGreater(net['percentile'], raw['percentile'])
        self.assertAlmostEqual(net['p50'], raw['p50'] - 0.01, places=6)
        self.assertEqual(alphas.pace_range(c, 0.0, 28, cash=lambda a, b: None)['verdict'], 'too_early')  # no window priced

    def test_a_record_under_the_fifth_percentile_is_flagged_from_its_first_day(self):
        out = self.run_check(-0.05)['sleeves']
        self.assertEqual(set(out), {'etf-sma-trend', 'crypto-trend'})  # live tiers only; the T-bill sweep is not checked
        r = out['etf-sma-trend']
        self.assertEqual((r['verdict'], r['flag'], r['since'], r['checked']), ('below', True, '2026-10-24', '2026-10-24'))
        self.assertAlmostEqual(r['cash_return'], 0.04 * 28 / 365, places=5)
        self.assertAlmostEqual(r['excess'], -0.05 - r['cash_return'], places=6)
        self.assertEqual(out['crypto-trend']['verdict'], 'unavailable')
        self.assertIn('no reconciled fill record', out['crypto-trend']['reason'])
        # The next day still below: the flag keeps its first day.
        r = self.run_check(-0.06, now=NOW + timedelta(days=1), at='2026-10-24T20:10:00+00:00')['sleeves']['etf-sma-trend']
        self.assertEqual((r['flag'], r['since'], r['checked']), (True, '2026-10-24', '2026-10-25'))

    def test_a_record_back_in_range_clears_the_flag(self):
        self.run_check(-0.05)
        r = self.run_check(0.03, now=NOW + timedelta(days=1), at='2026-10-24T20:10:00+00:00')['sleeves']['etf-sma-trend']
        self.assertEqual((r['verdict'], r['flag'], r['since']), ('in_range', False, None))

    def test_one_record_per_sleeve_and_day_unless_a_new_valuation_lands(self):
        self.assertEqual(self.run_check(-0.05)['appended'], 2)
        self.assertEqual(self.run_check(-0.05, now=NOW + timedelta(hours=1))['appended'], 0)
        self.assertEqual(self.run_check(0.03, now=NOW + timedelta(hours=2), at='2026-10-24T00:10:00+00:00')['appended'], 1)
        self.assertEqual(drift.view(drift.read(self.dir))['etf-sma-trend']['verdict'], 'in_range')  # the day's last wins
        self.assertEqual(len(drift.read(self.dir)), 3)

    def test_unreadable_t_bills_are_unavailable_never_a_guess(self):
        def down(series, start):
            raise OSError('FRED down')
        out = drift.refresh(self.dir, NOW, fetch=down, rows=[{'experiment': 'etf-sma-trend', 'holdout_curve': curve()}],
                            specs=SPECS, valuations={'etf-sma-trend': valuation(-0.05)})['sleeves']['etf-sma-trend']
        self.assertEqual((out['verdict'], out['flag'], out['excess']), ('unavailable', False, None))
        self.assertIn('FRED down', out['reason'])

    def test_an_unavailable_day_neither_breaks_nor_starts_a_run(self):
        rec = lambda d, v: {'sleeve': 's', 'date': d, 'verdict': v}
        out = drift.view([rec('2026-10-20', 'in_range'), rec('2026-10-21', 'below'), rec('2026-10-22', 'unavailable'),
                          rec('2026-10-23', 'below'), rec('2026-10-24', 'unavailable')])['s']
        self.assertEqual((out['flag'], out['since'], out['date'], out['checked']), (True, '2026-10-21', '2026-10-23', '2026-10-24'))

    def test_served_view_rereads_only_a_changed_log(self):
        self.assertEqual(drift.served(self.dir), {})
        self.run_check(-0.05)
        self.assertTrue(drift.served(self.dir)['etf-sma-trend']['flag'])


if __name__ == '__main__':
    unittest.main()
