"""Point-in-time tests for the three-pillar score (news, fundamentals, candles).

The most important property: nothing published or filed after a decision time can
move that day's score. All tests are offline (synthetic facts and headlines).
"""
import unittest

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.data import alt as data_alt
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.factor import factor_score, fundamental_features, news_features, top_quantile

DAYS = pd.bdate_range('2020-01-01', '2020-12-31')


def fact(val, end, filed, start=None, form='10-Q', accn=None):
    row = {'end': end, 'val': val, 'filed': filed, 'form': form, 'accn': accn or f'a-{filed}'}
    if start:
        row['start'] = start
    return row


def facts(**tags):
    """{'NetIncomeLoss': [fact...], ...} -> companyfacts-shaped dict (USD, us-gaap)."""
    return {'facts': {'us-gaap': {tag: {'units': {'USD': rows}} for tag, rows in tags.items()}}}


def headlines(rows):
    """rows of (UTC timestamp, sentiment, n_symbols)."""
    return pd.DataFrame({'id': range(len(rows)), 't': pd.to_datetime([r[0] for r in rows], utc=True),
                         'n': [r[2] for r in rows], 'h': '', 's': [r[1] for r in rows]})


class NewsPointInTime(unittest.TestCase):
    def test_headline_counts_only_before_the_close(self):
        idx = pd.bdate_range('2020-03-02', '2020-03-10')  # EST (UTC-5) until Mar 8
        arts = headlines([
            ('2020-03-03 20:59:59', 0.5, 1),   # 15:59:59 ET Tue -> Tue
            ('2020-03-03 21:00:00', -0.7, 1),  # 16:00:00 ET Tue -> Wed (not before the close)
            ('2020-03-04 01:00:00', 0.1, 2),   # 20:00 ET Tue -> Wed
            ('2020-03-07 15:00:00', 0.9, 1),   # Saturday -> Monday
            ('2020-03-09 19:59:00', 0.3, 1),   # 15:59 EDT Mon (DST started Mar 8) -> Mon
            ('2020-03-09 20:00:00', 0.2, 1),   # 16:00 EDT Mon -> Tue
            ('2020-03-11 12:00:00', 1.0, 1),   # after the last decision day: unusable
            ('2020-03-04 15:00:00', 0.8, 5),   # market wrap tagged with 5 tickers: dropped
        ])
        out = data_alt.news_daily({'A': arts}, idx)
        c, s = out['count']['A'], out['sentiment_sum']['A']
        self.assertEqual(c['2020-03-03'], 1)
        self.assertAlmostEqual(s['2020-03-03'], 0.5)
        self.assertEqual(c['2020-03-04'], 2)
        self.assertAlmostEqual(s['2020-03-04'], -0.6)
        self.assertEqual(c['2020-03-09'], 2)  # Saturday item + Monday 15:59
        self.assertEqual(c['2020-03-10'], 1)
        self.assertEqual(c.sum(), 6)

    def test_future_headlines_never_change_past_features(self):
        rng = np.random.default_rng(3)
        times = pd.Timestamp('2020-01-01', tz='UTC') + pd.to_timedelta(rng.uniform(0, 360, 400), unit='D')
        base = headlines([(t, float(rng.uniform(-1, 1)), 1) for t in times])
        cut = pd.Timestamp('2020-07-01 16:00', tz='America/New_York')
        later = base.copy()
        later.loc[later['t'] >= cut, 's'] = -1.0  # rewrite everything published after the cut
        f1 = news_features(data_alt.news_daily({'A': base}, DAYS))
        f2 = news_features(data_alt.news_daily({'A': later}, DAYS))
        for name in f1:
            pd.testing.assert_series_equal(f1[name]['A'].loc[:'2020-07-01'], f2[name]['A'].loc[:'2020-07-01'])
        self.assertFalse(f1['sent_20d']['A'].loc['2020-07-02':].equals(f2['sent_20d']['A'].loc['2020-07-02':]))


    def test_former_tickers_are_merged_without_duplicates(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, patch.object(data_alt, 'ALT', Path(tmp)):
            item = {'id': 1, 't': '2021-06-01T14:00:00Z', 'n': 2, 'h': 'x', 's': 0.5}
            data_alt._write_gz(data_alt._news_path('FB', '2021-06'), [item, {**item, 'id': 2}])
            data_alt._write_gz(data_alt._news_path('META', '2021-06'), [item])
            self.assertEqual(sorted(data_alt.load_news('META')['id']), [1, 2])


class FundamentalsPointInTime(unittest.TestCase):
    def setUp(self):
        self.f = facts(
            NetIncomeLoss=[
                fact(100, '2019-12-31', '2020-02-14', start='2019-01-01', form='10-K'),
                fact(20, '2019-03-31', '2019-05-01', start='2019-01-01'),
                fact(30, '2020-03-31', '2020-05-01', start='2020-01-01'),
                fact(20, '2019-03-31', '2020-05-01', start='2019-01-01'),  # comparative in the Q1 10-Q
                fact(90, '2019-12-31', '2020-08-03', start='2019-01-01', form='10-K/A'),  # restatement
            ],
            Assets=[fact(1000, '2019-12-31', '2020-02-14', form='10-K'),
                    fact(800, '2018-12-31', '2020-02-14', form='10-K'),
                    fact(1100, '2020-03-31', '2020-05-01')])

    def test_ttm_is_annual_plus_ytd_minus_prior_ytd(self):
        ni = data_alt.fact_table(self.f, ['NetIncomeLoss'])
        self.assertEqual(data_alt.ttm(ni, pd.Timestamp('2020-02-14'))[0], 100)
        self.assertEqual(data_alt.ttm(ni, pd.Timestamp('2020-05-01'))[0], 110)  # 100 + 30 - 20
        self.assertEqual(data_alt.ttm(ni, pd.Timestamp('2020-08-03'))[0], 100)  # 90 + 30 - 20
        self.assertTrue(np.isnan(data_alt.ttm(ni, pd.Timestamp('2020-02-13'))[0]))  # only a 2019 Q1 YTD known

    def test_filing_is_usable_only_after_its_filing_date(self):
        ev = {'A': data_alt.fundamental_events(self.f)}
        daily = data_alt.fundamentals_daily(ev, DAYS)
        ni, assets = daily['net_income']['A'], daily['assets']['A']
        self.assertTrue(np.isnan(ni['2020-02-14']))          # filed that day: not yet usable
        self.assertEqual(ni['2020-02-17'], 100)               # next trading day
        self.assertEqual(ni['2020-05-01'], 100)
        self.assertEqual(ni['2020-05-04'], 110)
        self.assertEqual(ni['2020-08-03'], 110)               # restatement filed that day
        self.assertEqual(ni['2020-08-04'], 100)
        self.assertEqual(assets['2020-05-04'], 1100)
        self.assertEqual(daily['assets_lag']['A']['2020-02-18'], 800)

    def test_later_filings_never_change_earlier_values(self):
        extra = facts(NetIncomeLoss=self.f['facts']['us-gaap']['NetIncomeLoss']['units']['USD'] + [
            fact(-999, '2019-12-31', '2020-06-15', start='2019-01-01', form='10-K/A'),
            fact(555, '2020-06-30', '2020-06-15', start='2020-01-01')],  # filed "early": still after the cut
            Assets=self.f['facts']['us-gaap']['Assets']['units']['USD'] + [fact(1, '2020-03-31', '2020-06-15')])
        a = data_alt.fundamentals_daily({'A': data_alt.fundamental_events(self.f)}, DAYS)
        b = data_alt.fundamentals_daily({'A': data_alt.fundamental_events(extra)}, DAYS)
        for field in a:
            pd.testing.assert_series_equal(a[field]['A'].loc[:'2020-06-15'], b[field]['A'].loc[:'2020-06-15'])
        self.assertNotEqual(a['net_income']['A']['2020-06-16'], b['net_income']['A']['2020-06-16'])

    def test_stale_fundamentals_expire(self):
        f = facts(NetIncomeLoss=[fact(100, '2018-12-31', '2019-02-14', start='2018-01-01', form='10-K')])
        idx = pd.bdate_range('2019-01-01', '2020-12-31')
        ni = data_alt.fundamentals_daily({'A': data_alt.fundamental_events(f)}, idx)['net_income']['A']
        self.assertEqual(ni['2020-03-02'], 100)
        self.assertTrue(np.isnan(ni['2020-04-01']))  # more than 400 days after the filing

    def test_share_counts_move_to_todays_split_basis(self):
        f = {'facts': {'dei': {'EntityCommonStockSharesOutstanding': {'units': {'shares': [
            {'end': '2020-01-20', 'val': 60, 'filed': '2020-02-01', 'accn': 'x'},   # class A
            {'end': '2020-01-20', 'val': 40, 'filed': '2020-02-01', 'accn': 'x'},   # class B
        ]}}}, 'us-gaap': {'NetIncomeLoss': {'units': {'USD': [
            fact(10, '2019-12-31', '2020-02-01', start='2019-01-01', form='10-K')]}}}}}
        splits = {'A': pd.Series({pd.Timestamp('2020-01-10'): 2.0, pd.Timestamp('2020-08-31'): 4.0})}
        daily = data_alt.fundamentals_daily({'A': data_alt.fundamental_events(f)}, DAYS, splits)
        self.assertEqual(daily['shares']['A']['2020-02-03'], 400)  # (60+40) x 4 (only the later split)

    def test_predecessor_facts_stop_at_successor_first_filing(self):
        new = facts(NetIncomeLoss=[fact(5, '2019-12-31', '2020-02-01', start='2019-01-01', form='10-K')])
        old = facts(NetIncomeLoss=[fact(4, '2018-12-31', '2019-02-01', start='2018-01-01', form='10-K'),
                                   fact(9, '2019-12-31', '2020-03-01', start='2019-01-01', form='10-K')])
        merged = data_alt.fact_table(data_alt.merge_facts(new, [old]), ['NetIncomeLoss'])
        self.assertEqual(sorted(merged['val']), [4, 5])


def market(n=600, cols=('A', 'B', 'C', 'D', 'E'), seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2019-01-01', periods=n)
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0, 0.01, (n, len(cols))), axis=0), idx, list(cols))
    close.iloc[:300, -1] = np.nan  # E lists later
    p = {'open': close.shift(1).fillna(close), 'close': close, 'high': close * 1.01, 'low': close * 0.99,
         'volume': pd.DataFrame(rng.uniform(1e6, 2e6, close.shape), idx, list(cols)).where(close.notna())}
    news = {'count': pd.DataFrame(rng.poisson(1, close.shape).astype(float), idx, list(cols)),
            'sentiment_sum': pd.DataFrame(rng.normal(0, 1, close.shape), idx, list(cols))}
    fund = {k: pd.DataFrame(rng.uniform(1, 2, close.shape), idx, list(cols))
            for k in ('net_income', 'gross_profit', 'ocf', 'assets', 'assets_lag', 'shares', 'close_split_adj')}
    return p, {'news': news, 'fund': fund}


def cut(obj, n):
    if isinstance(obj, pd.DataFrame):
        return obj.iloc[:n]
    return {k: cut(v, n) for k, v in obj.items()}


class Strategy(unittest.TestCase):
    def test_weights_depend_only_on_the_past(self):
        p, alt = market()
        for pillars in ('T', 'N', 'F', 'TNF'):
            full = factor_score(p, pillars=pillars, rebalance=5, quantile=0.4, alt=alt)
            for n in (320, 450):
                part = factor_score(cut(p, n), pillars=pillars, rebalance=5, quantile=0.4, alt=cut(alt, n))
                pd.testing.assert_frame_equal(full.iloc[:n], part)

    def test_long_only_top_quantile_equal_weight_and_listing(self):
        p, alt = market()
        w = factor_score(p, pillars='TNF', rebalance=1, quantile=0.4, alt=alt)
        live = w.loc[w.sum(axis=1) > 0]
        self.assertTrue((w >= 0).all().all())
        np.testing.assert_allclose(live.sum(axis=1), 1.0)
        self.assertTrue((w['E'].iloc[:300 + 252 - 1] == 0).all())  # needs 252 closes after listing
        self.assertEqual(int((w.iloc[-1] > 0).sum()), 2)            # ceil(0.4 x 5)

    def test_single_pillar_ignores_the_others(self):
        p, alt = market()
        alt2 = {'news': alt['news'], 'fund': {k: v * 0 + np.random.default_rng(9).uniform(1, 2, v.shape)
                                              for k, v in alt['fund'].items()}}
        a = factor_score(p, pillars='N', rebalance=1, alt=alt)
        b = factor_score(p, pillars='N', rebalance=1, alt=alt2)
        pd.testing.assert_frame_equal(a, b)

    def test_signs_follow_the_papers(self):
        idx = DAYS[:3]
        fund = {k: pd.DataFrame(1.0, idx, ['LO', 'HI']) for k in
                ('net_income', 'gross_profit', 'ocf', 'assets', 'assets_lag', 'shares', 'close_split_adj')}
        fund['net_income']['HI'] = 2.0  # higher E/P and higher accruals for HI
        f = fundamental_features(fund)
        self.assertGreater(f['earnings_yield']['HI'].iloc[0], f['earnings_yield']['LO'].iloc[0])
        score = pd.DataFrame({'LO': [0.1], 'HI': [0.4]})
        self.assertEqual(top_quantile(score, 0.5).iloc[0].to_dict(), {'LO': 0.0, 'HI': 1.0})

    def test_registered_and_backtestable(self):
        self.assertIn('factor_score', STRATEGIES)
        self.assertEqual(EXECUTION['factor_score'], 'next_open')
        p, alt = market()
        r = backtest.run(p, factor_score(p, pillars='TF', rebalance=5, alt=alt), 'next_open', 10)
        self.assertTrue(np.isfinite(r.net).all())


class EqualWeightBenchmark(unittest.TestCase):
    def test_equal_weight_universe_returns(self):
        exp = registry.Experiment(name='x', hypothesis='', strategy='factor_score', universe=['A', 'B'],
                                  benchmark=registry.EQUAL_WEIGHT, dev=('2020', '2020'), holdout=('2021', None))
        close = pd.DataFrame({'A': [100, 110, 121], 'B': [np.nan, 50, 45]}, index=DAYS[:3])
        r = exp.benchmark_returns({'close': close})
        self.assertAlmostEqual(r.iloc[1], 0.10)                 # B has no return on its first day
        self.assertAlmostEqual(r.iloc[2], (0.10 - 0.10) / 2)


if __name__ == '__main__':
    unittest.main()
