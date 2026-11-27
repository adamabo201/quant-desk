import io
import unittest
import unittest.mock
import urllib.error
import zipfile
from datetime import date

import numpy as np
import pandas as pd

from lab.research.studies import crypto_intraday_momentum as cim


def _bars(days: int, drift_first=0.0, last_sign=None, start='2020-01-01') -> pd.DataFrame:
    """Synthetic 30-minute bars: flat price except the 00:00 bar (moves drift_first) and the 23:30 bar (moves 0.01
    in the sign of the 00:00 bar's move when last_sign == 'follow', -0.01 when 'against')."""
    rows, px = [], 100.0
    for d in pd.date_range(start, periods=days, freq='D'):
        for k in range(48):
            t = d + pd.Timedelta(minutes=30 * k)
            o = px
            if k == 0:
                move = drift_first if d.day % 2 else -drift_first
                first = move
            elif k == 47 and last_sign:
                move = 0.01 * np.sign(first) * (1 if last_sign == 'follow' else -1)
            else:
                move = 0.0
            px = o * (1 + move)
            rows.append((t, o, px))
    return pd.DataFrame(rows, columns=['t', 'open', 'close'])


class DayTable(unittest.TestCase):
    def test_signals_and_trade_use_the_right_bars(self):
        b = _bars(4, drift_first=0.02, last_sign='follow')
        tab = cim.day_table(b, '2020-01-02', '2020-01-03')
        d = tab.loc['2020-01-03']   # odd day: the 00:00 bar rises 2%
        self.assertAlmostEqual(d['first'], 0.02)
        self.assertAlmostEqual(d['day'], 0.02)          # flat 00:30..23:30
        self.assertAlmostEqual(d['trade'], 0.01)
        self.assertAlmostEqual(tab.loc['2020-01-02', 'first'], -0.02)

    def test_missing_bar_leaves_the_day_flat(self):
        b = _bars(3, drift_first=0.02, last_sign='follow')
        b = b[b['t'] != pd.Timestamp('2020-01-02 23:30')]
        tab = cim.day_table(b, '2020-01-02', '2020-01-02')
        sim = cim.simulate(tab, pd.Series(0.0, index=tab.index), 'first')
        self.assertEqual(sim['pos'].iloc[0], 0)
        self.assertEqual(sim['net'].iloc[0], 0)

    def test_no_lookahead_signal_day_ends_before_the_trade(self):
        # the 'day' signal is the 23:00 bar's close: changing the 23:30 bar never changes it
        b = _bars(3, drift_first=0.02, last_sign='follow')
        b2 = _bars(3, drift_first=0.02, last_sign='against')
        t1, t2 = cim.day_table(b, '2020-01-02', '2020-01-02'), cim.day_table(b2, '2020-01-02', '2020-01-02')
        self.assertEqual(t1['day'].iloc[0], t2['day'].iloc[0])
        self.assertNotEqual(t1['trade'].iloc[0], t2['trade'].iloc[0])


class Costs(unittest.TestCase):
    def test_round_trip_is_fourteen_bp_and_funding_is_charged_absolute(self):
        self.assertAlmostEqual(cim.ROUND_TRIP, 0.0014)
        days = pd.date_range('2020-01-01', periods=3, freq='D')
        prints = pd.Series([-0.0003, 0.0002], index=[pd.Timestamp('2020-01-02 00:00:00.004'),
                                                     pd.Timestamp('2020-01-03')])
        f = cim.funding_charge(prints, days)
        self.assertEqual(list(f.round(6)), [0.0003, 0.0002, cim.FIX['no_print_funding']])

    def test_following_rule_earns_gross_and_pays_cost_each_trade(self):
        b = _bars(30, drift_first=0.02, last_sign='follow')
        tab = cim.day_table(b, '2020-01-02', '2020-01-29')
        sim = cim.simulate(tab, pd.Series(0.0001, index=tab.index), 'first')
        self.assertTrue((sim['gross'] > 0.0099).all())
        self.assertTrue(np.allclose(sim['cost'], 0.0015))

    def test_costs_stop_fires_when_gross_is_small(self):
        b = _bars(30, drift_first=0.02, last_sign=None)   # nothing happens in the last half-hour
        tab = cim.day_table(b, '2020-01-02', '2020-01-29')
        fund = pd.Series(0.0001, index=tab.index)
        stopped, detail = cim.costs_stop({k: cim.simulate(tab, fund, k) for k in ('first', 'day')})
        self.assertTrue(stopped)
        big = _bars(30, drift_first=0.02, last_sign='follow')
        tab = cim.day_table(big, '2020-01-02', '2020-01-29')
        stopped, _ = cim.costs_stop({k: cim.simulate(tab, fund, k) for k in ('first', 'day')})
        self.assertFalse(stopped)

    def test_calendar_stop_compares_with_always_long(self):
        tab = pd.DataFrame({'first': [1.0] * 10, 'day': [1.0] * 10, 'trade': [0.01] * 10, 'bench': 0.0},
                           index=pd.date_range('2020-01-01', periods=10, freq='D'))
        sim = cim.simulate(tab, pd.Series(0.0, index=tab.index), 'first')   # always long: identical to the drift
        self.assertTrue(cim.calendar_stop(sim, tab)[0])
        tab['first'] = [1.0, -1.0] * 5
        tab['trade'] = [0.01, -0.01] * 5   # alternating: always-long earns 0, the rule earns every day
        sim = cim.simulate(tab, pd.Series(0.0, index=tab.index), 'first')
        self.assertFalse(cim.calendar_stop(sim, tab)[0])


class Data(unittest.TestCase):
    def test_kline_rows_reads_microsecond_timestamps_and_skips_headers(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            z.writestr('k.csv', 'open_time,open,high,low,close,v,ct,qv,n,a,b,c\n'
                                '1735689600000000,100,0,0,101,1,0,0,5,0,0,0\n')
        df = cim.kline_rows(buf.getvalue())
        self.assertEqual(df['t'].iloc[0], pd.Timestamp('2025-01-01'))
        self.assertEqual((df['open'].iloc[0], df['close'].iloc[0]), (100.0, 101.0))

    def test_bars_fall_back_to_daily_files_and_never_read_past_the_window(self):
        seen = []

        def fake(url, body=None, raw=False, retries=6):
            seen.append(url)
            if '/monthly/' in url and '2026-10' in url:
                raise urllib.error.HTTPError(url, 404, 'nf', {}, None)
            name = url.rsplit('-30m-', 1)[1][:-4]
            return _zip_of(_bars(1, start=name) if len(name) == 10 else _bars(31, start=name + '-01'))

        with unittest.mock.patch.object(cim.xd, 'get', fake), \
             unittest.mock.patch.object(cim.xd, '_save', lambda p, df: None), \
             unittest.mock.patch.object(cim.xd, 'CACHE', cim.xd.CACHE / 'no-such-test-dir'):
            df = cim.bars(date(2026, 9, 30), date(2026, 10, 2))
        daily = [u for u in seen if '/daily/' in u]
        self.assertEqual([u.rsplit('-30m-', 1)[1] for u in daily], ['2026-10-01.zip', '2026-10-02.zip'])
        self.assertLess(df['t'].max(), pd.Timestamp('2026-10-03'))

    def test_windows_are_pinned_and_disjoint(self):
        self.assertEqual(cim.DEV, ('2017-09-01', '2026-10-22'))
        self.assertEqual(cim.HOLD, ('2026-10-24', '2027-10-23'))
        self.assertEqual(len(pd.date_range(*cim.HOLD, freq='D')), 365)
        self.assertEqual([c['signal'] for c in cim.configs()], ['first', 'day'])


def _zip_of(b: pd.DataFrame) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('k.csv', '\n'.join(f'{int(t.value // 10**6)},{o},0,0,{c},1,0,0,5,0,0,0'
                                      for t, o, c in b.itertuples(index=False)) + '\n')
    return buf.getvalue()


if __name__ == '__main__':
    unittest.main()
