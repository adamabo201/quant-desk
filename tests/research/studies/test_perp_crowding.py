"""The crowded-leverage fade study (perp-crowding-funding-oi, #3254): point-in-time reads, z-scores, triggers, trades,
funding stress, the sleeve and the feasibility rule, on synthetic data. No network."""
import io
import unittest
import zipfile

import numpy as np
import pandas as pd

from lab.research import backtest
from lab.research.studies import perp_crowding as pc

T0 = pd.Timestamp('2022-03-02 00:05')


def zipped(text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        z.writestr('x.csv', text)
    return buf.getvalue()


def minute_bars(start: str, end: str, price=lambda i: 100.0 + i * 0.01) -> pd.DataFrame:
    t = pd.date_range(start, end, freq='min', inclusive='left')
    p = np.array([price(i) for i in range(len(t))], dtype=float)
    return pd.DataFrame({'t': t, 'open': p, 'close': p + 0.005})


class Archive(unittest.TestCase):
    def test_metrics_rows_drop_the_header_and_repeated_stamps(self):
        text = ('create_time,symbol,sum_open_interest,sum_open_interest_value\n'
                '2020-10-01 00:00:00,BTCUSDT,100,1\n2020-10-01 00:05:00,BTCUSDT,101,1\n'
                '2020-10-01 00:00:00,BTCUSDT,100,1\n2020-10-01 00:05:00,BTCUSDT,101,1\n')
        s = pc.oi_rows(zipped(text))
        self.assertEqual(s.tolist(), [100.0, 101.0])
        self.assertTrue(s.index.is_unique)

    def test_kline_and_funding_rows_skip_a_header(self):
        k = pc.kline_rows(zipped('open_time,open,high,low,close\n1646092800000,10,11,9,10.5\n'))
        self.assertEqual((k['t'][0], k['open'][0], k['close'][0]), (pd.Timestamp('2022-03-01'), 10.0, 10.5))
        f = pc.funding_rows(zipped('calc_time,funding_interval_hours,last_funding_rate\n1646092800002,8,0.0001\n'))
        self.assertAlmostEqual(f.iloc[0], 0.0001)

    def test_only_the_minutes_around_decision_times_are_kept(self):
        kept = pc.keep_minutes(minute_bars('2022-03-01', '2022-03-02'))
        self.assertEqual(len(kept), 3 * 29)
        tod = set((kept['t'] - kept['t'].dt.normalize()).dt.total_seconds() // 60)
        for m in (4, 6, 10, 20, 7 * 60 + 53, 8 * 60 + 21, 23 * 60 + 53):  # every read the study makes
            self.assertIn(m, tod)
        self.assertNotIn(12 * 60, tod)


class PointInTime(unittest.TestCase):
    def test_close_is_the_last_kline_that_ended_by_t(self):
        bars = minute_bars('2022-03-02', '2022-03-02 00:10')
        at = pd.DatetimeIndex([T0])
        self.assertAlmostEqual(pc.close_at(bars, at).iloc[0], bars.set_index('t')['close'][T0 - pd.Timedelta(minutes=1)])

    def test_entry_is_the_open_of_the_minute_after_t_and_missing_without_it(self):
        bars = minute_bars('2022-03-02', '2022-03-02 00:10')
        self.assertAlmostEqual(pc.open_at(bars, pd.DatetimeIndex([T0 + pc.LATENCY])).iloc[0],
                               bars.set_index('t')['open'][T0 + pd.Timedelta(minutes=1)])
        gap = bars[bars['t'] != T0 + pd.Timedelta(minutes=1)]
        self.assertTrue(np.isnan(pc.open_at(gap, pd.DatetimeIndex([T0 + pc.LATENCY])).iloc[0]))

    def test_oi_is_read_one_row_before_t_and_a_stale_value_is_missing(self):
        oi = pd.Series([1.0, 2.0, 3.0], index=pd.DatetimeIndex([T0 - pd.Timedelta(minutes=10), T0 - pd.Timedelta(minutes=5), T0]))
        self.assertEqual(pc.asof(oi, pd.DatetimeIndex([T0]) - pc.OI_LAG).iloc[0], 2.0)  # never the row stamped t
        zero = pd.Series([5.0, 0.0], index=pd.DatetimeIndex([T0 - pd.Timedelta(hours=24, minutes=5), T0 - pc.OI_LAG]))
        bars = minute_bars('2022-03-01', '2022-03-02 00:10')
        self.assertTrue(np.isnan(pc.features(zero, pd.Series(dtype=float), bars, pd.DatetimeIndex([T0]))['dOI'].iloc[0]))
        old = pd.Series([1.0], index=pd.DatetimeIndex([T0 - pd.Timedelta(hours=2)]))
        self.assertTrue(np.isnan(pc.asof(old, pd.DatetimeIndex([T0])).iloc[0]))

    def test_funding_counts_prints_in_the_24h_ending_at_t_only(self):
        prints = pd.Series([1.0, 2.0, 4.0, 8.0], index=pd.DatetimeIndex([
            T0 - pd.Timedelta(hours=24), T0 - pd.Timedelta(hours=23), T0, T0 + pd.Timedelta(seconds=1)]))
        self.assertEqual(pc.funding_sum(prints, pd.DatetimeIndex([T0])).iloc[0], 6.0)  # (t - 24h, t]

    def test_the_z_score_excludes_t(self):
        x = pd.Series([0.0] * pc.WINDOW + [10.0])
        z = pc.zscore(x, floor=1.0)
        self.assertEqual(z.iloc[-1], 10.0)  # history mean 0, sd 0 floored at 1: t's own value is not in it
        self.assertTrue(np.isnan(pc.zscore(pd.Series([1.0] * (pc.MIN_HISTORY - 1) + [5.0]), 1.0).iloc[-1]))

    def test_features_do_not_move_when_the_future_changes(self):
        at = pc.decision_times('2022-01-01', '2022-04-30')
        idx = pd.date_range('2021-12-30', '2022-05-02', freq='5min')
        rng = np.random.default_rng(1)
        oi = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0, 0.002, len(idx)))), index=idx)
        prints = pd.Series(rng.normal(1e-4, 1e-4, len(at)), index=at - pd.Timedelta(minutes=5))
        bars = pc.keep_minutes(minute_bars('2021-12-30', '2022-05-02', lambda i: 100 + np.sin(i / 500)))
        base = pc.features(oi, prints, bars, at)
        cut = at[200]
        oi2, prints2, bars2 = oi.copy(), prints.copy(), bars.copy()
        oi2[oi2.index > cut - pc.OI_LAG] *= 3
        prints2[prints2.index > cut] += 1
        bars2.loc[bars2['t'] >= cut, ['open', 'close']] *= 2
        moved = pc.features(oi2, prints2, bars2, at)
        self.assertTrue(base.index.equals(at))  # one row per decision time, every column on it
        self.assertGreater(base.loc[at[300]:].notna().all(axis=1).mean(), 0.99)
        pd.testing.assert_frame_equal(base.loc[:cut], moved.loc[:cut])


class Rules(unittest.TestCase):
    def frame(self, **cols):
        return pd.DataFrame({k: [v] for k, v in cols.items()}, index=pd.DatetimeIndex([T0]))

    def test_crowded_longs_are_shorted_and_crowded_shorts_bought(self):
        self.assertEqual(pc.triggers(self.frame(F24=0.003, zF=2.5, zOI=2.1, r24=0.05), 2.0).iloc[0], -1)
        self.assertEqual(pc.triggers(self.frame(F24=-0.003, zF=-2.5, zOI=2.1, r24=-0.05), 2.0).iloc[0], 1)

    def test_every_condition_is_needed(self):
        for cols in [dict(F24=0.003, zF=2.5, zOI=1.9, r24=0.05),    # OI not rising enough
                     dict(F24=0.003, zF=2.5, zOI=2.1, r24=-0.05),   # move against the crowded side
                     dict(F24=-0.001, zF=2.5, zOI=2.1, r24=0.05),   # extreme but shorts paying
                     dict(F24=0.003, zF=1.5, zOI=2.1, r24=0.05),    # funding not extreme
                     dict(F24=np.nan, zF=np.nan, zOI=2.1, r24=0.05)]:
            with self.subTest(cols=cols):
                self.assertEqual(pc.triggers(self.frame(**cols), 2.0).iloc[0], 0)
        self.assertEqual(pc.triggers(self.frame(F24=0.003, zF=2.5, zOI=1.0, r24=0.05), 2.0, 'funding').iloc[0], -1)

    def test_funding_is_stressed_by_side(self):
        s = backtest.FUNDING_STRESS
        self.assertAlmostEqual(pc.stressed_funding(1, 0.001), 0.001 * s['long_pay'])
        self.assertAlmostEqual(pc.stressed_funding(1, -0.001), -0.001 * s['long_receive'])
        self.assertAlmostEqual(pc.stressed_funding(-1, -0.001), 0.001 * s['short_pay'])
        self.assertAlmostEqual(pc.stressed_funding(-1, 0.001), -0.001 * s['short_receive'])


class Trades(unittest.TestCase):
    def setUp(self):
        self.bars = minute_bars('2022-03-02', '2022-03-05', lambda i: 100.0 + i * 0.001)
        self.px = self.bars.set_index('t')['open']

    def test_a_trade_enters_after_latency_exits_after_h_and_pays_costs_and_funding(self):
        sig = pd.Series([-1], index=pd.DatetimeIndex([T0]))
        prints = pd.Series([0.001, 0.002], index=pd.DatetimeIndex([T0 + pd.Timedelta(hours=8), T0 + pd.Timedelta(hours=9)]))
        b = pc.trades(sig, self.bars, prints, 8)
        e = T0 + pd.Timedelta(minutes=1)
        x = e + pd.Timedelta(hours=8)
        self.assertEqual((b['entry'][0], b['exit'][0]), (e, x))
        gross = -(self.px[x] / self.px[e] - 1)
        fund = pc.stressed_funding(-1, 0.001)  # the 09:05 print is after the exit
        self.assertAlmostEqual(b['net'][0], gross - 2 * pc.SIDE_COST - fund)

    def test_a_trigger_while_open_is_ignored_and_a_missing_minute_skipped(self):
        # H = 24h: the position entered at t + 1 min is still open at t + 8h and at t + 24h (it exits at t + 24h + 1 min)
        times = pd.DatetimeIndex([T0 + pd.Timedelta(hours=h) for h in (0, 8, 24, 32)])
        b = pc.trades(pd.Series([1, -1, 1, -1], index=times), self.bars, pd.Series(dtype=float), 24)
        self.assertEqual(list(b['t']), [times[0], times[3]])
        self.assertEqual(b.attrs['ignored'], 2)
        gap = self.bars[self.bars['t'] != T0 + pd.Timedelta(minutes=1)]
        b = pc.trades(pd.Series([1], index=pd.DatetimeIndex([T0])), gap, pd.Series(dtype=float), 8)
        self.assertEqual((len(b), b.attrs['no_price']), (0, 1))

    def test_the_sleeve_books_each_trade_on_its_exit_date_at_one_eleventh(self):
        book = pd.DataFrame({'exit': pd.DatetimeIndex(['2022-03-02 08:06', '2022-03-03 00:06']), 'net': [0.011, -0.022]})
        r = pc.sleeve(book, '2022-03-01', '2022-03-02')
        self.assertEqual(list(r.index.strftime('%m-%d')), ['03-01', '03-02', '03-03'])  # a last-day exit is kept
        self.assertAlmostEqual(r['2022-03-02'], 0.001)
        self.assertAlmostEqual(r['2022-03-03'], -0.002)

    def test_date_clustered_t(self):
        v = pd.Series([1.0, 1.0, 2.0, 3.0])
        c = pd.Series(['a', 'a', 'b', 'c'])
        sums = np.array([2.0, 2.0, 3.0])  # per-date totals
        self.assertAlmostEqual(pc.clustered_t(v, c), sums.mean() / (sums.std(ddof=1) / np.sqrt(3)), places=3)


class Feasibility(unittest.TestCase):
    def oi(self, start, end, drop_every=None):
        idx = pd.date_range(start, end, freq='5min', inclusive='left')
        s = pd.Series(1.0, index=idx)
        return s[np.arange(len(s)) % drop_every != 0] if drop_every else s

    def coin(self, start, end='2024-06-01'):
        return {'oi': self.oi(start, end), 'funding': pd.Series(1e-4, index=pd.date_range(start, end, freq='8h'))}

    def test_coverage_counts_stamps_per_month_and_not_zero_rows(self):
        cv = pc.coverage(self.oi('2022-03-01', '2022-04-01', drop_every=5), '2022-03-01', '2022-04-30')
        self.assertAlmostEqual(cv[pd.Period('2022-03')], 0.8, places=3)
        self.assertEqual(cv[pd.Period('2022-04')], 0.0)
        zeros = self.oi('2022-03-01', '2022-04-01') * 0
        self.assertEqual(pc.coverage(zeros, '2022-03-01', '2022-03-31')[pd.Period('2022-03')], 0.0)

    def test_a_coin_counts_only_after_its_lookback_and_the_start_needs_five(self):
        late = {c: self.coin('2021-12-01') for c in 'ABCDE'}
        ok, start, rep = pc.eligible({'BTC': self.coin('2020-09-01'), **late}, ('2020-10-01', '2024-05-31'))
        self.assertEqual(start, '2022-03-01')  # 2021-12-01 + 90 days: the toml's expected effective start
        self.assertNotIn(pd.Period('2020-11'), ok['BTC'])  # BTC's own 90 days end 2020-11-30
        self.assertIn(pd.Period('2020-12'), ok['BTC'])
        self.assertEqual(rep['coin_first_month']['A'], '2022-03')
        _, start, _ = pc.eligible({'BTC': self.coin('2020-09-01'), **{c: self.coin('2023-01-01') for c in 'ABCDE'}},
                                  ('2020-10-01', '2024-05-31'))
        self.assertIsNone(start)  # 14 months with five coins: inconclusive

    def test_no_z_score_before_the_lookback_even_with_80_percent_of_it(self):
        at = pc.decision_times('2021-12-01', '2022-04-30')
        idx = pd.date_range('2021-12-01', '2022-05-01', freq='5min')
        rng = np.random.default_rng(3)
        oi = pd.Series(1000 * np.exp(np.cumsum(rng.normal(0, 0.002, len(idx)))), index=idx)
        prints = pd.Series(rng.normal(1e-4, 1e-4, len(at)), index=at - pd.Timedelta(minutes=5))
        bars = pc.keep_minutes(minute_bars('2021-12-01', '2022-05-01'))
        f = pc.features(oi, prints, bars, at)
        first = f['zOI'].first_valid_index()
        self.assertGreaterEqual(first, pd.Timestamp('2021-12-01') + pd.Timedelta(days=90))


class Gate(unittest.TestCase):
    def test_the_develop_bar_needs_every_check(self):
        good = {'mean_net_bp': 5.0, 't_date': 2.5, 'trades': 150, 'excess_over_cash': 0.03}
        self.assertTrue(pc.dev_bar(0.95, good)[0])
        for change in [dict(), dict(t_date=1.9), dict(mean_net_bp=-1.0), dict(trades=99), dict(excess_over_cash=0.01)]:
            with self.subTest(change=change):
                self.assertEqual(pc.dev_bar(0.95 if change else 0.89, {**good, **change})[0], False)

    def test_the_holdout_is_refused_without_a_passed_develop_or_before_its_date(self):
        with self.assertRaises(SystemExit):
            pc.holdout(None)
        with self.assertRaises(SystemExit):
            pc.holdout({'dev_bar_passed': False})
        with self.assertRaises(SystemExit):
            pc.holdout({'dev_bar_passed': True, 'selected': {'z_entry': 2.0, 'hold_hours': 8}},
                       today=pc.LOOK_FROM - pd.Timedelta(days=1))

    def test_a_forced_early_look_fails_and_is_contaminated(self):
        from unittest.mock import patch
        import tempfile
        from pathlib import Path
        empty = {c: {'oi': pd.Series(dtype=float), 'funding': pd.Series(dtype=float),
                     'bars': pd.DataFrame({'t': pd.DatetimeIndex([]), 'open': [], 'close': []})} for c in pc.COINS}
        with tempfile.TemporaryDirectory() as tmp, patch.object(pc, 'OUT', Path(tmp) / 'out.json'), \
                patch.object(pc, 'load', return_value=empty) as load, patch.object(pc.xc, 'cash_rate', return_value=0.04), \
                patch.object(pc.registry, 'trial_srs', return_value=[0.01, 0.02, 0.03]):
            pc.holdout({'dev_bar_passed': True, 'selected': {'z_entry': 2.0, 'hold_hours': 8}}, force=True,
                       today=pc.LOOK_FROM - pd.Timedelta(days=1))
            import json
            res = json.loads((Path(tmp) / 'out.json').read_text())
        load.assert_called_once_with((pc.HOLD[0], pc.HOLD[1]))
        self.assertEqual(res['verdict'], 'FAIL')
        self.assertTrue(res['contaminated'] and res['holdout']['early_look'])

    def test_develop_appends_every_trial_before_it_selects_and_deflates_with_the_family(self):
        from unittest.mock import patch
        import tempfile
        from pathlib import Path
        rng = np.random.default_rng(7)
        idx = pd.date_range('2021-11-25', '2022-05-03', freq='5min')
        at = pc.decision_times('2021-11-25', '2022-05-02')
        data = {c: {'oi': pd.Series(1000 * np.exp(np.cumsum(rng.normal(0, 0.004, len(idx)))), index=idx),
                    'funding': pd.Series(rng.normal(1e-4, 3e-4, len(at)), index=at - pd.Timedelta(minutes=5)),
                    'bars': pc.keep_minutes(minute_bars('2021-11-25', '2022-05-03',
                                                        lambda i, k=k: 100 * np.exp(0.02 * np.sin(i / (300 + k)))))}
                for k, c in enumerate(pc.COINS)}
        ok = {c: set(pd.period_range('2022-03', '2022-04', freq='M')) for c in data}
        order = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(pc, 'OUT', Path(tmp) / 'out.json'), \
                patch.object(pc, 'DEV', ('2022-03-01', '2022-04-30')), patch.object(pc, 'load', return_value=data), \
                patch.object(pc, 'eligible', return_value=(ok, '2022-03-01', {})), \
                patch.object(pc.xc, 'cash_rate', return_value=0.04), \
                patch.object(pc.registry, 'provenance_start', return_value=(None, 'dirty')), \
                patch.object(pc.xc, 'append_trials', side_effect=lambda *a, **k: order.append(('append', a[1]))), \
                patch.object(pc.registry, 'trial_srs',
                             side_effect=lambda name, family=None: order.append(('srs', family)) or [0.01] * 12):
            pc.main([])
            import json
            res = json.loads((Path(tmp) / 'out.json').read_text())
        self.assertEqual(order[0][0], 'append')
        self.assertEqual([r['config'] for r in order[0][1]], pc.configs())  # all four, before any selection
        self.assertIn(('srs', ['crypto-funding-contrarian']), order[1:])
        self.assertIn(res['selected'], pc.configs())
        self.assertEqual(res['trials']['deflation'], 12)

    def test_the_dev_load_ends_two_days_after_the_dev_window(self):
        from unittest.mock import patch
        seen = []
        stub = pd.Series(dtype=float)
        with patch.object(pc, 'load_oi', side_effect=lambda c, lo, hi: seen.append(hi) or stub), \
                patch.object(pc, 'load_klines', return_value=pd.DataFrame({'t': [], 'open': [], 'close': []})), \
                patch.object(pc, 'load_funding', return_value=stub):
            pc.load(pc.DEV)
        self.assertEqual(max(seen), pd.Timestamp(pc.DEV[1]).date() + pd.Timedelta(days=2))
        self.assertLess(max(seen), pd.Timestamp(pc.HOLD[0]).date())


if __name__ == '__main__':
    unittest.main()
