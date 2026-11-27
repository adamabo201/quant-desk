"""spy-putwrite-vrp: the CBOE index loader, the roll cost, the strategy and the study helpers."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import backtest
from lab.data import loaders as data
from lab.strategies.library import STRATEGIES, monthly_expirations, putwrite_index
from lab.research.studies import putwrite_vrp


def _csv(dates, values, header='DATE,PUT'):
    return header + '\n' + '\n'.join(f'{d:%m/%d/%Y},{v}' for d, v in zip(dates, values)) + '\n'


class CboeLoader(unittest.TestCase):
    def test_drops_sparse_early_prints_and_keeps_the_daily_record(self):
        days = pd.bdate_range('2007-01-03', periods=40)
        text = _csv([pd.Timestamp('1991-03-04'), pd.Timestamp('2004-03-16'), *days],
                    [153.5, 694.5, *range(900, 940)])
        df = data.parse_cboe_index(text)
        self.assertEqual(df.index[0], days[0])
        self.assertEqual(len(df), 40)
        self.assertTrue((df['open'] == df['close']).all() and (df['high'] == df['close']).all())
        self.assertEqual(df.index.name, 'date')

    def test_ohlc_file_uses_the_close_and_drops_bad_values(self):
        days = pd.bdate_range('2020-01-01', periods=30)
        rows = [f'{d:%m/%d/%Y},1,2,0.5,{10 + i}' for i, d in enumerate(days)]
        rows[5] = f'{days[5]:%m/%d/%Y},1,2,0.5,0'      # non-positive
        rows[6] = f'{days[6]:%m/%d/%Y},1,2,0.5,n/a'    # unparsable
        df = data.parse_cboe_index('DATE,OPEN,HIGH,LOW,CLOSE\n' + '\n'.join(rows))
        self.assertEqual(len(df), 28)
        self.assertEqual(df['close'].iloc[0], 10.0)
        self.assertNotIn(days[5], df.index)

    def test_no_continuous_record_is_an_error(self):
        dates = pd.date_range('2000-01-01', periods=30, freq='30D')
        with self.assertRaises(ValueError):
            data.parse_cboe_index(_csv(dates, range(1, 31)))

    def test_bars_routes_cboe_symbols_and_caches_without_a_colon(self):
        frame = data.parse_cboe_index(_csv(pd.bdate_range('2010-01-01', periods=25), range(100, 125)))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(data, 'CACHE', Path(tmp)), \
                mock.patch.object(data, '_cboe', return_value=frame) as cboe, \
                mock.patch.object(data, '_yahoo', side_effect=AssertionError('not yahoo')):
            out = data.bars('cboe:PUT', refresh=True)
            cboe.assert_called_once_with('PUT')
            self.assertTrue((Path(tmp) / 'cboe-PUT.parquet').exists())
            self.assertEqual(len(out), 25)

    def test_cboe_failure_has_no_alpaca_fallback(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(data, 'CACHE', Path(tmp)), \
                mock.patch.object(data, '_cboe', side_effect=OSError('down')), \
                mock.patch.object(data, '_alpaca', side_effect=AssertionError('no fallback')):
            with self.assertRaises(OSError):
                data.bars('cboe:PUT', refresh=True)


class Expirations(unittest.TestCase):
    def test_third_friday(self):
        idx = pd.bdate_range('2024-01-01', '2024-03-31')
        self.assertEqual(list(monthly_expirations(idx).strftime('%Y-%m-%d')),
                         ['2024-01-19', '2024-02-16', '2024-03-15'])

    def test_holiday_friday_moves_to_the_previous_trading_day(self):
        idx = pd.bdate_range('2008-03-01', '2008-03-31').drop(pd.Timestamp('2008-03-21'))  # Good Friday
        self.assertEqual(list(monthly_expirations(idx)), [pd.Timestamp('2008-03-20')])

    def test_truncated_data_ending_on_the_good_friday_expiration_still_rolls(self):
        # Data ending 2008-03-20: the nominal third Friday (03-21, Good Friday) is past the last
        # row, but the calendar expiration is 03-20, so the roll is charged there.
        idx = pd.bdate_range('2008-03-01', '2008-03-20')
        self.assertEqual(list(monthly_expirations(idx)), [pd.Timestamp('2008-03-20')])
        full = pd.bdate_range('2008-03-01', '2008-04-30').drop(pd.Timestamp('2008-03-21'))
        self.assertEqual(monthly_expirations(idx)[0], monthly_expirations(full)[0])

    def test_calendar_not_rows_decides_the_date(self):
        # A missing row on an ordinary third Friday is a data gap, not a holiday: the roll is
        # charged on the next row, never moved back to the Thursday.
        idx = pd.bdate_range('2024-01-01', '2024-01-31').drop(pd.Timestamp('2024-01-19'))
        self.assertEqual(list(monthly_expirations(idx)), [pd.Timestamp('2024-01-22')])
        # Data ending on the Thursday before an ordinary expiration: not charged yet.
        self.assertEqual(len(monthly_expirations(pd.bdate_range('2024-01-01', '2024-01-18'))), 0)

    def test_exchange_calendar(self):
        from lab.strategies.library import _easter, expiration_date
        for year, easter in ((2008, '2008-03-23'), (2019, '2019-04-21'), (2024, '2024-03-31'), (2025, '2025-04-20')):
            self.assertEqual(_easter(year), pd.Timestamp(easter))
        self.assertEqual(expiration_date(pd.Period('2008-03', 'M')), pd.Timestamp('2008-03-20'))
        self.assertEqual(expiration_date(pd.Period('2025-04', 'M')), pd.Timestamp('2025-04-17'))
        self.assertEqual(expiration_date(pd.Period('2026-06', 'M')), pd.Timestamp('2026-06-18'))  # Juneteenth
        self.assertEqual(expiration_date(pd.Period('2027-06', 'M')), pd.Timestamp('2027-06-17'))  # observed Fri 06-18
        self.assertEqual(expiration_date(pd.Period('2020-06', 'M')), pd.Timestamp('2020-06-19'))  # before 2022
        self.assertEqual(expiration_date(pd.Period('2024-01', 'M')), pd.Timestamp('2024-01-19'))

    def test_partial_months_outside_the_index_are_skipped(self):
        idx = pd.bdate_range('2024-01-22', '2024-02-10')  # after Jan's and before Feb's expiration
        self.assertEqual(len(monthly_expirations(idx)), 0)


def _prices(closes, start='2015-01-01', col='cboe:PUT'):
    idx = pd.bdate_range(start, periods=len(closes))
    c = pd.DataFrame({col: np.asarray(closes, float)}, index=idx)
    return {'open': c, 'high': c, 'low': c, 'close': c, 'volume': c * 0}


class RollCost(unittest.TestCase):
    def test_roll_is_charged_as_turnover_without_moving_the_position(self):
        p = _prices([100, 101, 102, 103, 104])
        held = pd.DataFrame(1.0, index=p['close'].index, columns=['cboe:PUT'])
        plain = backtest.run(p, backtest.Legs(held, held), cost_bps=10).daily
        roll = held * 0
        roll.iloc[2] = 1.0
        rolled = backtest.run(p, backtest.Legs(held, held, roll=roll), cost_bps=10).daily
        pd.testing.assert_series_equal(plain['gross'], rolled['gross'])
        self.assertAlmostEqual(rolled['cost'].iloc[2] - plain['cost'].iloc[2], 10 / 1e4)
        self.assertAlmostEqual(rolled['turnover'].sum() - plain['turnover'].sum(), 1.0)

    def test_no_roll_charge_on_a_day_without_a_price(self):
        p = _prices([100, 101, np.nan, 103])
        held = pd.DataFrame(1.0, index=p['close'].index, columns=['cboe:PUT'])
        roll = held * 0
        roll.iloc[2] = 1.0
        plain = backtest.run(p, backtest.Legs(held, held), cost_bps=10).daily
        rolled = backtest.run(p, backtest.Legs(held, held, roll=roll), cost_bps=10).daily
        pd.testing.assert_series_equal(plain['cost'], rolled['cost'])


class PutwriteStrategy(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(3)
        self.p = _prices(100 * np.cumprod(1 + rng.normal(0.0003, 0.008, 1300)), start='2010-01-01')

    def test_registered_as_legs(self):
        self.assertIs(STRATEGIES['putwrite_index'], putwrite_index)
        self.assertEqual(putwrite_index.execution, 'legs')

    def test_holds_the_index_and_charges_twelve_rolls_a_year(self):
        legs = putwrite_index(self.p)
        res = backtest.run(self.p, legs, cost_bps=10)
        close = self.p['close']['cboe:PUT']
        after = res.daily.index[3:]
        pd.testing.assert_series_equal(res.daily['gross'].loc[after], close.pct_change().loc[after],
                                       check_names=False)
        rolls = legs.roll['cboe:PUT']
        self.assertEqual(set(rolls.index[rolls > 0]), set(monthly_expirations(close.index)) - {close.index[0]})
        years = (close.index[-1] - close.index[0]).days / 365.25
        self.assertAlmostEqual((rolls > 0).sum() / years, 12, delta=0.3)

    def test_no_lookahead(self):
        # Legs decided on data to day t equal the legs decided with the full history.
        full = putwrite_index(self.p)
        cut = self.p['close'].index[700]
        short = putwrite_index({k: v.loc[:cut] for k, v in self.p.items()})
        for field in ('overnight', 'intraday', 'roll'):
            pd.testing.assert_frame_equal(getattr(short, field), getattr(full, field).loc[:cut])
        # Scrambling the future leaves the past unchanged.
        noisy = {k: v.copy() for k, v in self.p.items()}
        for k in ('open', 'high', 'low', 'close'):
            noisy[k].iloc[701:] = noisy[k].iloc[701:].to_numpy()[::-1]
        pd.testing.assert_frame_equal(putwrite_index(noisy).roll.loc[:cut], full.roll.loc[:cut])


class StudyHelpers(unittest.TestCase):
    def test_check_rules(self):
        spy_days = pd.bdate_range('2007-01-03', '2019-12-31')
        spy = pd.Series(np.linspace(100, 200, len(spy_days)), index=spy_days)
        put = spy.copy()
        out = putwrite_vrp.check(put, spy, ('2007-01-03', '2017-12-31'), ('2018-01-01', None))
        self.assertTrue(out['usable'])
        gappy = put.drop(spy_days[3000:3010])  # a ten-day hole in the holdout
        out = putwrite_vrp.check(gappy, spy, ('2007-01-03', '2017-12-31'), ('2018-01-01', None))
        self.assertFalse(out['windows']['holdout']['usable'])
        self.assertEqual(out['windows']['holdout']['longest_missing_run'], 10)
        spiked = put.copy()
        spiked.iloc[100] *= 1.5  # a bad print: +50% while SPY rose ~0.03%
        spiked.iloc[101:] *= 1.5
        spy_down = spy.copy()
        spy_down.iloc[100] = spy.iloc[99] * 0.99
        out = putwrite_vrp.check(spiked, spy_down, ('2007-01-03', '2017-12-31'), ('2018-01-01', None))
        self.assertEqual(out['windows']['dev']['sign_mismatch_days'], [str(spy_days[100].date())])
        self.assertFalse(out['usable'])
        late = put.loc['2007-03-01':]
        self.assertFalse(putwrite_vrp.check(late, spy, ('2007-01-03', '2017-12-31'), ('2018-01-01', None))['usable'])

    def test_break_even(self):
        state = {'stress_cost_bps': 10,
                 'dev_stats': {'sharpe': 0.8, 'vol': 0.10, 'turnover_per_year': 12.0},
                 'dev_benchmark': {'sharpe': 0.5},
                 'holdout': {'stress': {'sharpe': 0.6, 'vol': 0.12, 'turnover_per_year': 12.0, 'alpha_ann': 0.006},
                             'benchmark': {'sharpe': 0.7}}}
        out = putwrite_vrp.break_even(state)
        # dev: mu 8%, SPY-Sharpe mean at this vol 5% -> 3%/yr headroom = 25 bp/roll on top of 10
        self.assertAlmostEqual(out['dev']['breakeven_bp_sharpe_equals_spy'], 35.0)
        # holdout: already below SPY's Sharpe -> break-even below the stress cost
        self.assertAlmostEqual(out['holdout']['breakeven_bp_sharpe_equals_spy'], 0.0)
        self.assertAlmostEqual(out['holdout']['breakeven_bp_alpha_zero'], 15.0)


if __name__ == '__main__':
    unittest.main()
