"""Execution-timing calculator and the news/no-news strategy (offline, synthetic data).

The key properties: timing costs are signed by trade direction; a headline counts for a day
only if it was published before that day's 16:00 ET close; nothing after day t moves day t's
target.
"""
import csv
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.desk import intel
from lab.research.studies import execution_timing as et
from lab.strategies.news import (NEWS_DRIFT_CATEGORIES, classify_headlines, event_signals, hold_events,
                                 material_news_count, move_events, news_drift, vol_managed)


class CostVsOpen(unittest.TestCase):
    def test_sign_follows_trade_direction(self):
        self.assertAlmostEqual(et.signed_cost_bp(101.0, 100.0, 1), 100.0)    # bought 1% above the open
        self.assertAlmostEqual(et.signed_cost_bp(101.0, 100.0, -1), -100.0)  # sold 1% above the open: a gain
        self.assertAlmostEqual(et.signed_cost_bp(99.0, 100.0, -0.3), 100.0)  # only the sign of the size matters
        s = et.signed_cost_bp(pd.Series([100.5, 99.5]), pd.Series([100.0, 100.0]), pd.Series([1, -1]))
        self.assertEqual([round(x, 6) for x in s], [50.0, 50.0])

    def test_trades_from_target_next_open_and_min_trade(self):
        idx = pd.bdate_range('2024-01-01', periods=5)
        target = pd.DataFrame({'A': [0.0, 0.5, 0.5, 0.503, 0.0], 'B': [0.0, 0.0, 0.002, 0.006, 0.006]}, index=idx)
        tr = et.trades_from_target(target)
        # A bought on day 1's decision -> traded day 2; 0.003 change skipped; sold on day 4's decision -> no next day
        a = tr[tr['symbol'] == 'A']
        self.assertEqual(list(a['date']), [idx[2]])
        self.assertEqual(list(a['direction']), [1.0])
        # B: 0.002 is below the 0.5% threshold, so the held weight stays 0 and 0.006 is traded in full
        b = tr[tr['symbol'] == 'B']
        self.assertEqual(list(b['date']), [idx[4]])
        self.assertAlmostEqual(float(b['size'].iloc[0]), 0.006)

    def test_trades_from_target_close_execution_same_day(self):
        idx = pd.bdate_range('2024-01-01', periods=3)
        tr = et.trades_from_target(pd.DataFrame({'A': [0.0, -0.4, -0.4]}, index=idx), execution='close')
        self.assertEqual(list(tr['date']), [idx[1]])
        self.assertEqual(list(tr['direction']), [-1.0])

    def test_window_vwap_is_half_open_and_volume_weighted(self):
        t = pd.date_range('2024-03-05 09:58', periods=4, freq='1min', tz=et.NY)  # 09:58..10:01
        bars = pd.DataFrame({'vw': [1.0, 2.0, 3.0, 5.0], 'v': [10, 10, 30, 10]}, index=t)
        self.assertAlmostEqual(et.window_vwap(bars, '09:59', '10:01'), (2 * 10 + 3 * 30) / 40)
        self.assertTrue(np.isnan(et.window_vwap(bars, '12:00', '12:05')))

    def test_clustered_summary_weights_by_size_and_clusters_by_day(self):
        d1, d2, d3 = pd.Timestamp('2024-01-02'), pd.Timestamp('2024-01-03'), pd.Timestamp('2024-01-04')
        df = pd.DataFrame({'date': [d1, d1, d2, d3], 'size': [0.3, 0.1, 0.2, 0.2], 'cost_bp': [10.0, -10.0, 4.0, 6.0]})
        s = et.clustered_summary(df)
        self.assertEqual(s['days'], 3)
        self.assertEqual(s['trades'], 4)
        # day 1: (3 - 1) / 0.4 = 5 bp with weight 0.4; days 2, 3 weight 0.2 each
        self.assertAlmostEqual(s['mean_bp'], round((5 * 0.4 + 4 * 0.2 + 6 * 0.2) / 0.8, 2))

    def test_etf_points_take_previous_day_legs_from_the_previous_row(self):
        idx = pd.bdate_range('2024-01-02', periods=2)
        days = pd.DataFrame({'open': [100.0, 102.0], 'close': [101.0, 103.0]}, index=idx)
        for _, _, start, end, kind in et.ETF_POINTS:
            if kind == 'vwap':
                days[f'{start}-{end}'] = [100.5, 102.5]
        days['16:05-17:00'] = [101.2, 103.3]
        pts = et.point_prices(days)
        self.assertEqual(pts.at[idx[1], 'close d-1 (MOC, early signal)'], 101.0)
        self.assertEqual(pts.at[idx[1], 'after-hours d-1 16:05-17:00'], 101.2)
        self.assertEqual(pts.at[idx[1], 'open (backtest)'], 102.0)
        self.assertEqual(pts.at[idx[1], 'close d (MOC)'], 103.0)
        self.assertTrue(np.isnan(pts.at[idx[0], 'close d-1 (MOC, early signal)']))
        # a buy on day 2: the previous close was 1% cheaper than the open -> about -98 bp (a saving)
        tr = pd.DataFrame([{'date': idx[1], 'decided': idx[0], 'symbol': 'X', 'delta': 0.2, 'direction': 1.0, 'size': 0.2}])
        c = et.etf_costs(tr, {'X': days})
        self.assertAlmostEqual(c.at[0, 'close d-1 (MOC, early signal)'], 1e4 * (101 / 102 - 1))
        self.assertAlmostEqual(c.at[0, 'open (backtest)'], 0.0)

    def test_half_spread_ignores_crossed_and_empty_quotes(self):
        bid = pd.Series([99.99, 100.0, 0.0, 100.02])
        ask = pd.Series([100.01, 99.99, 100.0, 100.04])
        self.assertAlmostEqual(et.half_spread_bp(bid, ask), 1.0, places=2)

    def test_crypto_point_price_uses_bar_vwap_or_last_close(self):
        t = pd.date_range('2024-01-01 00:00', periods=3, freq='15min', tz='UTC')
        bars = pd.DataFrame({'o': [100, 101, 102], 'c': [101, 102, 103], 'v': [5, 0, 2], 'vw': [100.5, 0, 102.5]}, index=t)
        day = pd.Timestamp('2024-01-01')
        self.assertEqual(et.crypto_point_price(bars, day, '00:00'), 100.5)
        self.assertEqual(et.crypto_point_price(bars, day, '00:15'), 102.0)  # no trades: bar close
        self.assertEqual(et.crypto_point_price(bars, day, '01:00'), 103.0)  # missing bar: last close within 2h
        self.assertTrue(np.isnan(et.crypto_point_price(bars, day, '06:00')))


with open(Path(__file__).parent / 'fixtures' / 'news_mna_headlines.csv', newline='', encoding='utf-8') as _f:
    MNA_TABLE = list(csv.DictReader(_f))


def arts(rows):
    """rows of (UTC time, n tickers, headline)."""
    return pd.DataFrame({'t': pd.to_datetime([r[0] for r in rows], utc=True), 'n': [r[1] for r in rows],
                         'h': [r[2] for r in rows]})


class NewsClassification(unittest.TestCase):
    def test_vectorised_classifier_matches_intel(self):
        heads = ['Apple Q3 earnings beat', 'FDA approves new drug', 'Why Nvidia shares are falling today',
                 'Goldman downgrades Tesla, cuts price target', 'Company raises guidance and outlook', 'CEO steps down',
                 'Board authorizes buyback', 'Microsoft to buy gaming studio', '', 'Trading halted pending news']
        got = classify_headlines(pd.Series(heads))
        for h, (_, row) in zip(heads, got.iterrows()):
            cat, imp = intel.classify(h)
            self.assertEqual((row['category'] if isinstance(row['category'], str) else None, row['importance']), (cat, imp), h)

    def test_headline_categories_pin_real_shapes(self):
        # tests/fixtures/news_mna_headlines.csv (issue #9): real headline shapes, `mna` the hand label, `category` what
        # the classifier returns, `before` what it returned before the fix. Rows where `mna` and `category` disagree
        # are the known misses and false positives, pinned so that a change to them is deliberate.
        got = classify_headlines(pd.Series([r['headline'] for r in MNA_TABLE]))
        for r, (_, row) in zip(MNA_TABLE, got.iterrows()):
            h, want = r['headline'], r['category'] or None
            self.assertEqual(intel.classify(h)[0], want, h)
            self.assertEqual(row['category'] if isinstance(row['category'], str) else None, want, h)  # the backtest's copy agrees

    def test_to_buy_is_mna_with_precision_and_recall_on_the_labelled_headlines(self):
        def scores(rows, key):
            got = [(intel.classify(r['headline'])[0] if key == 'now' else r[key]) == 'M&A' for r in rows]
            tp = sum(1 for r, g in zip(rows, got) if r['mna'] == '1' and g)
            fp = sum(1 for r, g in zip(rows, got) if r['mna'] == '0' and g)
            fn = sum(1 for r, g in zip(rows, got) if r['mna'] == '1' and not g)
            return tp / (tp + fp), tp / (tp + fn)

        sample = [r for r in MNA_TABLE if r['random_sample'] == '1']  # 150 random cache headlines containing "to buy"
        self.assertEqual(len(sample), 150)
        for rows in (MNA_TABLE, sample):
            precision, recall = scores(rows, 'now')
            before_precision, before_recall = scores(rows, 'before')
            self.assertGreaterEqual(precision, 0.85)
            self.assertGreaterEqual(recall, 0.85)
            self.assertLess(before_recall, 0.3)  # what the fix was for: most "to buy" deals were missed
            self.assertGreater(precision, before_precision)  # without buying recall with rating changes filed as deals

    def test_rating_changes_advice_lists_and_buybacks_are_never_mna(self):
        # the earlier fix was reverted because "Citigroup Upgrades Bank of New York Mellon to Buy" became M&A
        for shape in ('rating', 'imbalance', 'government', 'buyback'):
            rows = [r for r in MNA_TABLE if r['shape'] == shape and r['mna'] == '0']
            self.assertTrue(rows, shape)
            for r in rows:
                self.assertNotEqual(intel.classify(r['headline'])[0], 'M&A', r['headline'])
        for h in ('Citigroup Upgrades Bank of New York Mellon to Buy', 'Upgrades Deere & Co From Hold To Buy',
                  'Loop Capital Raises Apple Inc to Buy', 'UBS Assumes Oracle to Buy'):
            self.assertEqual(intel.classify(h), ('analyst', 2), h)
        self.assertEqual(intel.classify('Apple to buy back $110 billion of its shares'), ('capital return', 1))
        self.assertEqual(intel.classify('Apple to buy Perplexity'), ('M&A', 3))

    def test_material_news_is_point_in_time(self):
        idx = pd.bdate_range('2024-03-04', '2024-03-12')  # EST (UTC-5) until Sun Mar 10, then EDT
        a = arts([
            ('2024-03-05 20:59:59', 1, 'X beats Q4 earnings'),          # 15:59:59 ET Tue -> Tue
            ('2024-03-05 21:00:00', 1, 'X cuts guidance'),              # 16:00:00 ET Tue -> Wed (after the close)
            ('2024-03-07 15:00:00', 5, 'X, Y, Z, W, V earnings roundup'),  # market wrap: dropped
            ('2024-03-07 16:00:00', 1, 'Why X shares are falling today'),  # reaction piece, no category: dropped
            ('2024-03-09 15:00:00', 2, 'Analyst upgrades X'),           # Saturday -> Monday
            ('2024-03-11 19:59:00', 1, 'X announces merger'),           # 15:59 EDT Mon -> Mon
            ('2024-03-12 20:01:00', 1, 'X earnings call'),              # 16:01 EDT Tue -> after the last day
        ])
        c = material_news_count({'X': a}, idx)['X']
        self.assertEqual(c[pd.Timestamp('2024-03-05')], 1)
        self.assertEqual(c[pd.Timestamp('2024-03-06')], 1)
        self.assertEqual(c[pd.Timestamp('2024-03-07')], 0)
        self.assertEqual(c[pd.Timestamp('2024-03-08')], 0)
        self.assertEqual(c[pd.Timestamp('2024-03-11')], 2)
        self.assertEqual(c[pd.Timestamp('2024-03-12')], 0)
        self.assertEqual(c.sum(), 4)

    def test_news_drift_reads_the_categories_it_was_registered_with(self):
        # #2028: news-drift-big-names ran on intel.CATEGORIES as of 298778f9; later intel changes must not move its book
        self.assertEqual(NEWS_DRIFT_CATEGORIES, (
            ('halt', 3, r'\bhalt(ed|s)?\b|trading paused'),
            ('bankruptcy', 3, r'bankrupt|chapter 11|delist'),
            ('M&A', 3, r'\bacquir|\bmerger\b|to buy\b|takeover|buyout|deal to'),
            ('FDA', 3, r'\bfda\b|approval|clinical|phase (1|2|3|i|ii|iii)'),
            ('guidance', 3, r'guidance|outlook|forecast (raise|cut)|raises .*forecast|cuts .*forecast'),
            ('earnings', 2, r'earnings|\beps\b|revenue|quarter(ly)? results|q[1-4] (results|sales)'),
            ('offering', 2, r'offering|dilut|convertible|share sale|priced .* shares'),
            ('analyst', 2, r'upgrade|downgrade|price target|initiat(es|ed) coverage'),
            ('legal', 2, r'\bsec\b|lawsuit|probe|investigation|settle(s|ment)|antitrust|doj\b'),
            ('management', 2, r'\bceo\b|\bcfo\b|resign|steps down|appoint'),
            ('capital return', 1, r'buyback|repurchase|dividend'),
        ))
        idx = pd.bdate_range('2024-03-04', periods=3)
        a = arts([('2024-03-04 15:00:00', 1, 'X beats Q4 earnings'), ('2024-03-05 15:00:00', 1, 'X investigates supplier')])
        self.assertEqual(intel.classify('X investigates supplier'), ('legal', 2))  # the live rule since #2022
        want = [1.0, 0.0, 0.0]  # the frozen 'legal' needs "investigation": no news on the 5th
        self.assertEqual(material_news_count({'X': a}, idx)['X'].tolist(), want)
        with patch.object(intel, 'CATEGORIES', [('anything', 3, r'.')]):
            self.assertEqual(material_news_count({'X': a}, idx)['X'].tolist(), want)


class NewsDrift(unittest.TestCase):
    def setUp(self):
        idx = pd.bdate_range('2023-01-02', periods=120)
        rng = np.random.default_rng(0)
        r = pd.DataFrame(rng.normal(0, 0.01, (120, 3)), index=idx, columns=['A', 'B', 'SPY'])
        r.loc[idx[80], 'A'] = 0.08    # big up move with news
        r.loc[idx[90], 'B'] = -0.08   # big down move without news
        self.close = 100 * (1 + r).cumprod()
        self.news = pd.DataFrame(0.0, index=idx, columns=['A', 'B'])
        self.news.loc[idx[80], 'A'] = 1
        self.idx = idx

    def p(self, close):
        return {'close': close, 'open': close, 'high': close, 'low': close}

    def test_news_continues_and_no_news_reverses(self):
        ev = move_events(self.close[['A', 'B']], self.close['SPY'])
        self.assertEqual(ev.at[self.idx[80], 'A'], 1.0)
        self.assertEqual(ev.at[self.idx[90], 'B'], -1.0)
        sig = event_signals(ev, self.news, 'both')
        self.assertEqual(sig.at[self.idx[80], 'A'], 1.0)   # continuation
        self.assertEqual(sig.at[self.idx[90], 'B'], 1.0)   # reversal of a no-news drop: buy
        self.assertEqual(event_signals(ev, self.news, 'news').at[self.idx[90], 'B'], 0.0)
        self.assertEqual(event_signals(ev, self.news, 'nonews').at[self.idx[80], 'A'], 0.0)
        down = ev.copy()
        down.loc[self.idx[80], 'A'] = -1.0
        self.assertEqual(event_signals(down, self.news, 'news', long_only=True).at[self.idx[80], 'A'], 0.0)

    def test_hold_and_gross_cap(self):
        sig = pd.DataFrame(0.0, index=self.idx[:10], columns=list('ABCDE'))
        sig.iloc[2] = 1.0
        w = hold_events(sig, hold=3, max_positions=2)
        self.assertEqual(list(w['A'].iloc[:6]), [0, 0, 0.2, 0.2, 0.2, 0])  # 5 events > 2 slots: gross capped at 1
        w = hold_events(sig[['A']], hold=3, max_positions=20)
        self.assertAlmostEqual(w['A'].iloc[3], 0.05)

    def test_no_lookahead(self):
        full = news_drift(self.p(self.close), news=self.news, hold=5)
        cut = self.idx[85]
        changed = self.close.copy()
        changed.loc[cut + pd.Timedelta(days=1):] *= 1.5
        news2 = self.news.copy()
        news2.loc[cut + pd.Timedelta(days=1):, 'B'] = 1
        other = news_drift(self.p(changed), news=news2, hold=5)
        pd.testing.assert_frame_equal(full.loc[:cut], other.loc[:cut])
        self.assertGreater(full.loc[self.idx[80]:self.idx[84], 'A'].min(), 0)


class VolManaged(unittest.TestCase):
    def test_scale_never_levers_and_cuts_in_high_vol(self):
        idx = pd.bdate_range('2020-01-01', periods=400)
        rng = np.random.default_rng(1)
        vol = np.where(np.arange(400) < 300, 0.003, 0.03)
        close = pd.DataFrame({'A': 100 * np.cumprod(1 + rng.normal(0.001, vol))}, index=idx)
        p = {'close': close, 'open': close, 'high': close, 'low': close}
        w = vol_managed(p, target_vol=0.10, vol_window=21, window=50, band=0.0, rebalance=1)
        self.assertTrue((w['A'] <= 1 + 1e-12).all())
        self.assertAlmostEqual(w['A'].iloc[250], 1.0)
        self.assertLess(w['A'].iloc[-1], 0.3)


if __name__ == '__main__':
    unittest.main()
