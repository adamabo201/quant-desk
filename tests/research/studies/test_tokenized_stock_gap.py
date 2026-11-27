"""The tokenized-stock gap scorecard (tokenized-stock-gap-scorecard, #3518): the minute join of a 24/7 token with SIP
session bars (UTC, DST, early closes), the event, entry, exit and fill timing, no look-ahead (truncation and mutation),
both legs' stressed costs, the feasibility stop before any trial, split days and the one-look refusals. Synthetic
minutes and a recorded 15-minute fixture; no network."""
import json
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.research.studies import tokenized_stock_gap as m

MIN = pd.Timedelta(minutes=1)
FIXTURE = Path(__file__).resolve().parents[2] / 'fixtures' / 'tokenized_stock_gap' / 'aapl_2025-07-15.json'
DAY = date(2025, 7, 15)                                     # a Tuesday in EDT: the open is 13:30 UTC


def et(d: date, hhmm: str) -> pd.Timestamp:
    """The UTC instant of a New York wall-clock minute end."""
    return pd.Timestamp(f'{d} {hhmm}', tz=m.NY).tz_convert('UTC')


def legs(d: date, token: dict | None = None, stock: dict | None = None, base: float = 100.0,
         drop_token: tuple = (), drop_stock: tuple = (), extended: bool = False):
    """(token, stock) traded-minute frames for one session: every minute end from 09:31 to the close at ``base`` (and
    04:01-09:30 and the four after-hours hours with ``extended``), with prices set by ET minute and minutes dropped."""
    o, c = m.session_bounds(d)
    lo, hi = (o - pd.Timedelta(hours=5, minutes=29), c + pd.Timedelta(hours=4)) if extended else (o + MIN, c)
    idx = pd.date_range(lo, hi, freq='min')

    def frame(prices, drop):
        s = pd.Series(base, index=idx)
        for k, v in (prices or {}).items():
            s[et(d, k)] = v
        s = s.drop([et(d, k) for k in drop])
        return pd.DataFrame({'close': s, 'dv': s * 10.0})
    return frame(token, drop_token), frame(stock, drop_stock)


def one_pair(d=DAY, **kw) -> pd.DataFrame:
    return m.pair(*legs(d, **kw))


def trades(f, d=DAY, venue='bybit', threshold=1.0, hold=5, latency=m.LATENCY, splits=()):
    return m.pair_trades(f, [d], m.ROUND_TRIP[venue], threshold, hold, latency, list(splits))


class Clock(unittest.TestCase):
    def test_a_bar_labelled_by_its_start_is_the_close_at_its_end_and_zero_volume_is_no_bar(self):
        bars = pd.DataFrame({'close': [10.0, 11.0], 'volume': [2.0, 0.0]},
                            index=pd.DatetimeIndex([pd.Timestamp('2025-07-15 13:30'), pd.Timestamp('2025-07-15 13:31')]))
        out = m.minute_ends(bars)
        self.assertEqual(list(out.index), [pd.Timestamp('2025-07-15 13:31', tz='UTC')])
        self.assertEqual(out['dv'].iloc[0], 20.0)

    def test_session_bounds_follow_dst_and_the_early_close(self):
        self.assertEqual(m.session_bounds(date(2025, 7, 15)),
                         (pd.Timestamp('2025-07-15 13:30', tz='UTC'), pd.Timestamp('2025-07-15 20:00', tz='UTC')))
        self.assertEqual(m.session_bounds(date(2025, 10, 31))[0], pd.Timestamp('2025-10-31 13:30', tz='UTC'))  # EDT
        self.assertEqual(m.session_bounds(date(2025, 11, 3))[0], pd.Timestamp('2025-11-03 14:30', tz='UTC'))   # EST
        self.assertEqual(m.session_bounds(date(2026, 3, 9))[0], pd.Timestamp('2026-03-09 13:30', tz='UTC'))    # EDT again
        self.assertEqual(m.session_bounds(date(2025, 11, 28))[1], pd.Timestamp('2025-11-28 18:00', tz='UTC'))  # 13:00 ET

    def test_sessions_skip_weekends_and_holidays(self):
        days = m.sessions('2025-07-01', '2025-07-08')
        self.assertEqual(days, [date(2025, 7, d) for d in (1, 2, 3, 7, 8)])  # 07-04 closed, 05-06 a weekend

    def test_a_token_enters_on_the_first_session_opening_after_its_first_bar(self):
        days = m.sessions('2025-07-01', '2025-07-08')
        self.assertEqual(m.entry_session(pd.Timestamp('2025-07-01 14:30', tz='UTC'), days), date(2025, 7, 2))
        self.assertEqual(m.entry_session(pd.Timestamp('2025-07-01 12:00', tz='UTC'), days), date(2025, 7, 1))
        self.assertIsNone(m.entry_session(None, days))

    def test_the_window_runs_open_plus_5_to_close_minus_5_and_events_to_close_minus_7(self):
        for d, last in ((DAY, '15:55'), (date(2025, 11, 28), '12:55')):
            grid, _, _ = m.day_grid(one_pair(d), d)
            self.assertEqual(grid[m.OPEN_OFFSET - 1], et(d, '09:35'))
            self.assertEqual(grid[len(grid) - 1 - m.CLOSE_OFFSET], et(d, last))
        gap = np.full(len(grid), 0.05)
        ev = m.session_events(grid, gap, 0.01, 1.0)
        self.assertEqual(grid[ev[0]], et(d, '09:35'))
        self.assertEqual(grid[ev[-1]], et(d, '12:35'))      # 09:35 + 6 x 30 minutes, the last at or before 12:53
        late = np.zeros(len(grid))
        late[[len(grid) - 1 - m.CLOSE_OFFSET - 2, len(grid) - 1 - m.CLOSE_OFFSET - 1]] = 0.05   # 12:53 and 12:54
        self.assertEqual([grid[i] for i in m.session_events(grid, late, 0.01, 1.0)], [et(d, '12:53')])

    def test_the_recorded_fixture_joins_token_and_share_on_the_same_utc_minute(self):
        rec = json.loads(FIXTURE.read_text())
        tok = pd.DataFrame({'close': [float(r[4]) for r in rec['bybit_kline_AAPLXUSDT']],
                            'volume': [float(r[5]) for r in rec['bybit_kline_AAPLXUSDT']]},
                           index=pd.to_datetime([int(r[0]) for r in rec['bybit_kline_AAPLXUSDT']], unit='ms'))
        stk = m.alpaca_frame(rec['alpaca_sip_raw_AAPL'])
        f = m.pair(m.minute_ends(tok.sort_index()), m.minute_ends(stk))
        self.assertEqual(f.index[0], et(DAY, '09:31'))       # the SIP bar starting 09:30 ET is the close at 09:31
        traded = tok[tok['volume'] > 0]
        self.assertEqual(int(f['tok'].notna().sum()), len(traded))
        self.assertEqual(int(f['stk'].notna().sum()), len(rec['alpaca_sip_raw_AAPL']))
        g = (f['tok'] / f['stk'] - 1).dropna()
        self.assertGreater(len(g), 0)
        self.assertTrue((g.abs() < 0.05).all())              # the same claim, one dollar price each


class Trade(unittest.TestCase):
    def test_a_rich_token_is_sold_against_the_share_and_costs_both_legs_stressed(self):
        f = one_pair(token={'10:00': 102.0, '10:01': 102.0, '10:02': 101.5, '10:03': 100.5, '10:04': 100.4})
        for venue, rt in (('bybit', 0.01), ('okx', 0.006)):
            rows, counts = trades(f, venue=venue)
            self.assertEqual(counts, {'events': 1, 'skipped': 0, 'unfilled': 0})
            r = rows[0]
            self.assertEqual((r['t'], r['entry'], r['exit_signal'], r['fill'], r['kind']),
                             (et(DAY, '10:00'), et(DAY, '10:01'), et(DAY, '10:03'), et(DAY, '10:04'), 'half_way'))
            self.assertEqual(r['side'], 1)
            self.assertAlmostEqual(r['gross'], -(100.4 / 102.0 - 1))
            self.assertAlmostEqual(r['net'], r['gross'] - rt)
        self.assertAlmostEqual(m.ROUND_TRIP['bybit'], 2 * (0.004 + 0.001))   # 20 bp and 5 bp a side, stressed 2x

    def test_a_rich_share_is_sold_against_the_token(self):
        f = one_pair(stock={'10:00': 102.0, '10:01': 102.0, '10:02': 101.0, '10:03': 100.2, '10:04': 100.0})
        r = trades(f)[0][0]
        self.assertEqual(r['side'], -1)
        self.assertAlmostEqual(r['gross'], 0 + -(100.0 / 102.0 - 1))
        self.assertAlmostEqual(r['net'], r['gross'] - 0.01)

    def test_the_time_stop_is_t_plus_1_plus_h_and_the_close_stop_close_minus_5(self):
        f = one_pair(token={f'10:{k:02d}': 103.0 for k in range(0, 40)})
        for hold, sig in ((5, '10:06'), (30, '10:31')):
            r = trades(f, hold=hold)[0][0]
            self.assertEqual((r['exit_signal'], r['fill'], r['kind']), (et(DAY, sig), et(DAY, sig) + MIN, 'hold'))
        f = one_pair(token={f'15:{k:02d}': 103.0 for k in range(40, 60)})
        rows, _ = trades(f, hold=30)
        self.assertEqual((rows[0]['t'], rows[0]['exit_signal'], rows[0]['kind']),
                         (et(DAY, '15:40'), et(DAY, '15:55'), 'close'))

    def test_one_event_per_token_per_30_minutes_counting_a_skipped_trade(self):
        f = one_pair(token={'10:00': 103.0, '10:10': 103.0, '10:30': 103.0}, drop_token=('10:01',))
        rows, counts = trades(f)
        self.assertEqual(counts['events'], 2)                # 10:00 (skipped: no token bar at 10:01) and 10:30
        self.assertEqual(counts['skipped'], 1)
        self.assertEqual([r['t'] for r in rows], [et(DAY, '10:30')])

    def test_a_missing_fill_bar_fills_at_the_first_later_minute_both_legs_traded(self):
        f = one_pair(token={'10:00': 102.0, '10:01': 102.0, '10:02': 100.0, '10:04': 100.2},
                     drop_stock=('10:03',))
        r = trades(f)[0][0]
        self.assertEqual((r['exit_signal'], r['fill'], r['late_minutes']), (et(DAY, '10:02'), et(DAY, '10:04'), 1))

    def test_the_fill_search_runs_into_the_after_hours_and_stops_at_the_data(self):
        tok, stk = legs(DAY, token={f'15:{k:02d}': 103.0 for k in range(40, 60)}, extended=True)
        stk = stk[stk.index < et(DAY, '15:56')]
        stk = pd.concat([stk, pd.DataFrame({'close': [100.0], 'dv': [0.0]}, index=[et(DAY, '17:00')])])
        r = trades(m.pair(tok, stk), hold=30)[0][0]
        self.assertEqual(r['fill'], et(DAY, '17:00'))
        f = m.pair(tok, stk[stk.index < et(DAY, '15:56')])
        self.assertEqual(trades(f, hold=30)[1]['unfilled'], 1)

    def test_a_fill_after_a_split_day_is_unfilled(self):
        d2 = date(2025, 7, 16)
        a, b = legs(DAY, token={f'15:{k:02d}': 103.0 for k in range(40, 60)})
        a2, b2 = legs(d2)
        f = m.pair(pd.concat([a[a.index < et(DAY, '15:56')], a2]), pd.concat([b[b.index < et(DAY, '15:56')], b2]))
        self.assertEqual(trades(f, hold=30)[0][0]['fill'], et(d2, '09:31'))
        self.assertEqual(trades(f, hold=30, splits=[d2])[1]['unfilled'], 1)

    def test_zero_latency_enters_at_the_signal_closes(self):
        f = one_pair(token={'10:00': 102.0, '10:01': 101.8, '10:02': 100.4})
        r = trades(f, latency=0)[0][0]
        self.assertEqual((r['entry'], r['exit_signal'], r['fill']), (et(DAY, '10:00'), et(DAY, '10:02'), et(DAY, '10:03')))
        self.assertAlmostEqual(r['gross'], -(100.0 / 102.0 - 1))

    def test_dollar_volume_is_the_token_bars_ending_t_minus_29_to_t(self):
        f = one_pair()
        self.assertEqual(f.at[et(DAY, '10:30'), 'dv30'], 30 * 100.0 * 10.0)
        self.assertEqual(f.at[et(DAY, '09:35'), 'dv30'], 5 * 100.0 * 10.0)


class NoLookahead(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(7)
        grid = pd.date_range(et(DAY, '09:31'), et(DAY, '16:00'), freq='min')
        stock = 100 * np.exp(np.cumsum(rng.normal(0, 4e-4, len(grid))))
        token = stock * (1 + rng.normal(0, 6e-3, len(grid)))
        self.prices = {'tok': token, 'stk': stock, 'grid': grid}

    def frame(self, cut=None, bump=None):
        p = {k: np.array(v, copy=True) for k, v in self.prices.items() if k != 'grid'}
        grid = self.prices['grid']
        if bump is not None:
            p['tok'][grid > bump] *= 1.07                    # every token close after ``bump``
        keep = np.ones(len(grid), bool) if cut is None else np.asarray(grid <= cut)
        tok = pd.DataFrame({'close': p['tok'][keep], 'dv': p['tok'][keep]}, index=grid[keep])
        stk = pd.DataFrame({'close': p['stk'][keep], 'dv': p['stk'][keep]}, index=grid[keep])
        return m.pair(tok, stk)

    def events(self, f):
        grid, tok, stk = m.day_grid(f, DAY)
        return [(grid[i], (tok / stk - 1)[i]) for i in m.session_events(grid, tok / stk - 1, 0.006, 1.0)]

    def test_events_do_not_move_when_later_bars_are_removed(self):
        full = self.events(self.frame())
        self.assertGreater(len(full), 3)
        for t, g in full:
            cut = self.events(self.frame(cut=t))
            self.assertEqual([x for x in full if x[0] <= t], cut)   # the same events, the same gaps, up to t

    def test_events_do_not_move_when_later_prices_change(self):
        full = self.events(self.frame())
        for t, _ in full[:4]:
            self.assertEqual([x for x in self.events(self.frame(bump=t)) if x[0] <= t], [x for x in full if x[0] <= t])

    def test_entry_and_fill_read_later_bars_than_the_decision(self):
        rows, _ = trades(self.frame(), venue='okx', hold=30)
        self.assertTrue(rows)
        for r in rows:
            self.assertEqual(r['entry'], r['t'] + MIN)
            self.assertGreaterEqual(r['exit_signal'], r['entry'] + MIN)
            self.assertGreater(r['fill'], r['exit_signal'])  # the close that triggers the exit is never the fill
        r = rows[0]
        moved, _ = trades(self.frame(bump=r['t']), venue='okx', hold=30)
        self.assertEqual(moved[0]['t'], r['t'])              # the decision stands; only the P&L after t can move
        self.assertNotAlmostEqual(moved[0]['gross'], r['gross'])


def synthetic_ds(n_days: int, gap_days: int) -> dict:
    """Bybit and OKX pairs over ``n_days`` sessions, ``gap_days`` of them with one 2% token gap at 10:00 that converges
    by 10:02; the fill at 10:03 is 100.00 to 100.20 (so the net varies by date)."""
    days = m.sessions('2025-07-07', '2025-12-31')[:n_days]
    ds = {'days': days, 'pairs': {}, 'entry': {}, 'splits_d': {}, 'splits': {}, 'coverage': {},
          'usdt': pd.Series(dtype=float)}
    for v in m.VENUES:
        for s in m.UNIVERSE[v]:
            parts = [legs(d, token={'10:00': 102.0, '10:01': 102.0, '10:02': 100.0, '10:03': 100.0 + 0.05 * (k % 5)}
                          if s == 'AAPL' and k < gap_days else None) for k, d in enumerate(days)]
            ds['pairs'][f'{v}:{s}'] = m.pair(pd.concat([p[0] for p in parts]), pd.concat([p[1] for p in parts]))
            ds['entry'][f'{v}:{s}'] = days[0]
            ds['splits_d'][s], ds['splits'][s] = [], []
    return ds


class Develop(unittest.TestCase):
    def run_develop(self, ds):
        with patch.object(m, 'load', return_value=ds), patch.object(m.xc, 'cash_rate', return_value=0.04), \
                patch.object(m.xc, 'append_trials') as app, patch.object(m.registry, 'family_rows', return_value=[]), \
                patch.object(m.registry, 'provenance_start', return_value=(None, 'test')):
            res = m.develop()
        return res, app

    def test_a_venue_under_30_events_stops_before_any_trial_is_appended(self):
        res, app = self.run_develop(synthetic_ds(12, 12))
        app.assert_not_called()
        self.assertEqual((res['verdict'], res['scorecard']), ('no edge', 'stop'))
        for v in m.VENUES:
            self.assertTrue(res['venues'][v]['feasibility']['stop'])
            self.assertEqual(res['venues'][v]['feasibility']['events_at_1'], 12)
            self.assertNotIn('all', res['venues'][v])

    def test_a_feasible_venue_appends_its_four_trials_and_is_judged_on_the_dev_bar(self):
        res, app = self.run_develop(synthetic_ds(60, 55))
        rows = app.call_args.args[1]
        self.assertEqual(sorted(json.dumps(r['config'], sort_keys=True) for r in rows),
                         sorted(json.dumps(c, sort_keys=True) for v in m.VENUES for c in m.configs(v)))
        b = res['venues']['bybit']
        self.assertEqual(b['all']['bybit/k1.0/h5']['events'], 55)
        nets = [-((100 + 0.05 * (k % 5)) / 102 - 1) - 0.01 for k in range(55)]
        self.assertAlmostEqual(b['all']['bybit/k1.0/h5']['mean_net_bp'], np.mean(nets) * 1e4, places=1)
        self.assertEqual(b['all']['bybit/k1.5/h5']['events'], 55)  # 2% >= 1.5 x 100 bp
        self.assertTrue(b['cleared_develop_bar'])          # about +90 bp net per event on 55 dates
        self.assertEqual(res['verdict'], 'in-progress')
        self.assertIsNone(res['holdout'])

    def test_selection_takes_the_highest_date_t_and_ties_the_first(self):
        stats = {'a': {'t_date': 1.0}, 'b': {'t_date': 3.0}, 'c': {'t_date': 3.0}, 'd': {'t_date': None}}
        self.assertEqual(m.select(stats), 'b')
        self.assertEqual(m.select({'a': {'t_date': None}, 'b': {'t_date': None}}), 'a')

    def test_the_dev_bar_needs_net_above_zero_t_2_and_50_events(self):
        self.assertTrue(m.dev_bar({'mean_net_bp': 1.0, 't_date': 2.0, 'events': 50})[0])
        for s in ({'mean_net_bp': 0.0, 't_date': 3.0, 'events': 90}, {'mean_net_bp': 5.0, 't_date': 1.99, 'events': 90},
                  {'mean_net_bp': 5.0, 't_date': 3.0, 'events': 49}):
            self.assertFalse(m.dev_bar(s)[0])


class BybitAnswers(unittest.TestCase):
    """The dev fetch died on a Bybit answer with no ``result.list`` (HTTP 200 carrying a nonzero retCode)."""

    def test_an_answer_without_a_list_is_retried_then_raised(self):
        good = {'retCode': 0, 'result': {'list': [['1752586920000', '1', '1', '1', '210.88', '2.67', '563']]}}
        bad = {'retCode': 10006, 'retMsg': 'Too many visits!', 'result': {}}
        with patch.object(m.xd, 'get', side_effect=[bad, good]), patch.object(m.xd.time, 'sleep'):
            self.assertEqual(m.xd._klines_bybit('spot', 'AAPLXUSDT', '1', 0, 1752600000000),
                             [(1752586920000, 210.88, 2.67)])
        with patch.object(m.xd, 'get', return_value=bad), patch.object(m.xd.time, 'sleep'), \
                self.assertRaisesRegex(RuntimeError, '10006'):
            m.xd._klines_bybit('spot', 'AAPLXUSDT', '1', 0, 1752600000000)


class SplitsAndLooks(unittest.TestCase):
    def test_a_split_day_is_where_raw_over_split_adjusted_closes_steps(self):
        idx = pd.DatetimeIndex(['2025-07-08', '2025-07-09', '2025-07-10', '2025-07-11'])
        frames = iter([pd.DataFrame({'close': [400.0, 410.0, 103.0, 104.0]}, index=idx),
                       pd.DataFrame({'close': [100.0, 102.5, 103.0, 104.0]}, index=idx)])
        with patch.object(m, '_cached', side_effect=lambda name, build: next(frames)):
            self.assertEqual(m.split_days('X', '2025-07-01', '2025-07-31'), [date(2025, 7, 10)])

    def test_the_forward_window_is_refused_without_a_cleared_venue_or_before_its_date(self):
        with self.assertRaises(SystemExit):
            m.holdout({'venues': {'bybit': {'cleared_develop_bar': False}}})
        with self.assertRaises(SystemExit):
            m.holdout({'venues': {'bybit': {'cleared_develop_bar': True}}}, today=date(2027, 2, 28))
        with patch.object(m, 'load', side_effect=AssertionError('no data may be read')), self.assertRaises(SystemExit):
            m.holdout(None)

    def test_the_holdout_flag_needs_its_review_before_anything_loads(self):
        with patch.dict('os.environ', {'HOLDOUT_REVIEW': ''}), patch.object(m, 'load') as load, \
                self.assertRaises(SystemExit):
            m.main(['--holdout'])
        load.assert_not_called()


if __name__ == '__main__':
    unittest.main()
