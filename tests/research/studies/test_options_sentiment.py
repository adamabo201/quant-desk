"""options-sentiment-timing (#632): the CBOE put/call loader, the trailing rank and the timing rule."""
import json
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from lab.research import backtest, registry
from lab.data import loaders as data, putcall as data_putcall
from lab.strategies.library import EXECUTION, STRATEGIES
from lab.strategies.optsent import options_sentiment, sentiment_state, trailing_rank
from lab.research.studies import options_sentiment as study

DENIED = (b'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>AccessDenied</Code>'
          b'<Message>Access Denied</Message></Error>')


def _page(call, put):
    return json.dumps({'ratios': [{'name': 'EQUITY PUT/CALL RATIO', 'value': '0.70'}],
                       'INDEX OPTIONS': [{'name': 'VOLUME', 'call': 9, 'put': 9, 'total': 18}],
                       'EQUITY OPTIONS': [{'name': 'VOLUME', 'call': call, 'put': put, 'total': call + put},
                                          {'name': 'OPEN INTEREST', 'call': 1, 'put': 1, 'total': 2}]}).encode()


ARCHIVE = ('Cboe Volume and Put/Call Ratio data is provided for informational purposes only.\xa0 Use at your own risk\n'
           'Equity P/C Ratios,,,,\n'
           'Date,Equity Call Volume,Equity Put Volume,Equity Total Volume,Equity P/C Ratio\n'
           '1/3/2006,100,50,150,0.5\n'
           '1/5/2006,100,70,170,0.7\n'
           '1/4/2006,100,60,160,0.6\n'        # out of order, as in the real archive
           '1/6/2006,0,10,10,0\n'             # a zero volume is dropped
           '1/9/2006,100,90,190,0.9\n')
NEWER = (' , PRODUCT: EQUITY,,EXCHANGE: Cboe,\n'
         'DATE,CALL,PUT,TOTAL,P/C Ratio\n'
         '1/5/2006, 200, 100, 300, 0.5\n'     # spaces after commas, as in equitypc.csv
         '1/9/2006, 200, 300, 500, 1.5\n'
         '1/10/2006, 200, 200, 400, 1\n'
         '1/10/2006, 400, 100, 500, 0.25\n')  # a repeated date keeps its last row


class PutCallCsv(unittest.TestCase):
    def test_parse_reads_dated_rows_only_sorted_and_cleaned(self):
        df = data_putcall.parse_csv(ARCHIVE)
        self.assertEqual(list(df.index.strftime('%Y-%m-%d')), ['2006-01-03', '2006-01-04', '2006-01-05', '2006-01-09'])
        self.assertEqual(df.loc['2006-01-04', 'put'], 60.0)
        self.assertEqual(df.index.name, 'date')
        newer = data_putcall.parse_csv(NEWER)
        self.assertEqual(newer.loc['2006-01-10'].tolist(), [400.0, 100.0])
        self.assertEqual(len(newer), 3)

    def test_newer_file_wins_from_its_first_day(self):
        out = data_putcall.splice([data_putcall.parse_csv(ARCHIVE), data_putcall.parse_csv(NEWER)])
        self.assertEqual(list(out.index.strftime('%Y-%m-%d')),
                         ['2006-01-03', '2006-01-04', '2006-01-05', '2006-01-09', '2006-01-10'])
        self.assertEqual(out.loc['2006-01-05', 'call'], 200.0)  # the archive's 100 is replaced
        self.assertEqual(out.loc['2006-01-04', 'call'], 100.0)  # before the newer file: the archive
        with self.assertRaises(ValueError):
            data_putcall.splice([data_putcall.parse_csv('no rows\n')])


class DailyPages(unittest.TestCase):
    def test_parse_daily_reads_equity_volume_only(self):
        self.assertEqual(data_putcall.parse_daily(json.loads(_page(500, 350))), (500.0, 350.0))
        self.assertIsNone(data_putcall.parse_daily({'INDEX OPTIONS': [{'name': 'VOLUME', 'call': 1, 'put': 1}]}))
        self.assertIsNone(data_putcall.parse_daily(json.loads(_page(0, 0))))

    def _getter(self, pages, calls):
        def get(url):
            calls.append(url)
            for day, body in pages.items():
                if day in url:
                    return body
            return 403, DENIED
        return get

    def test_pages_are_cached_and_never_fetched_twice(self):
        pages = {'2019-10-07': (200, _page(100, 70)), '2019-10-08': (200, _page(100, 80)),
                 '2019-10-10': (200, _page(100, 50))}  # 10-09 has no page (denied)
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            df = data_putcall.daily_volumes(Path(tmp), date(2019, 10, 4), self._getter(pages, calls),
                                            today=date(2019, 10, 20), pause=0)
            self.assertEqual(list(df.index.strftime('%Y-%m-%d')), ['2019-10-07', '2019-10-08', '2019-10-10'])
            self.assertEqual(df.loc['2019-10-08', 'put'], 80.0)
            self.assertEqual(len(calls), 10)  # weekdays 10-07 .. 10-18
            cached = json.loads((Path(tmp) / data_putcall.DAILY_CACHE).read_text())
            self.assertIsNone(cached['2019-10-09'])  # old enough: cached as missing
            self.assertNotIn('2019-10-17', cached)   # still recent: asked again next time
            calls.clear()
            again = data_putcall.daily_volumes(Path(tmp), date(2019, 10, 4), self._getter(pages, calls),
                                               today=date(2019, 10, 20), pause=0)
            pd.testing.assert_frame_equal(df, again)
            self.assertEqual(sorted(re.search(r'\d{4}-\d{2}-\d{2}', u).group() for u in calls),
                             ['2019-10-16', '2019-10-17', '2019-10-18'])

    def test_a_block_or_outage_raises_and_is_not_cached_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            get = lambda url: (403, b'<html>Cloudflare: blocked</html>')
            with self.assertRaises(RuntimeError):
                data_putcall.daily_volumes(Path(tmp), date(2019, 10, 4), get, today=date(2019, 10, 20), pause=0)
            self.assertFalse((Path(tmp) / data_putcall.DAILY_CACHE).exists())

    def test_progress_before_a_failure_is_kept(self):
        def get(url):
            return (200, _page(100, 60)) if '2019-10-07' in url else (500, b'')
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                data_putcall.daily_volumes(Path(tmp), date(2019, 10, 4), get, today=date(2019, 10, 20), pause=0)
            cached = json.loads((Path(tmp) / data_putcall.DAILY_CACHE).read_text())
            self.assertEqual(cached, {'2019-10-07': [100.0, 60.0]})

    def test_history_splices_csv_then_daily_and_computes_put_over_call(self):
        def get(url):
            if url.endswith('equitypcarchive.csv'):
                return 200, ARCHIVE.encode('latin-1')
            if url.endswith('equitypc.csv'):
                return 200, NEWER.encode()
            if '2006-01-11' in url:
                return 200, _page(100, 40)
            return 403, DENIED
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(data_putcall, 'DAILY_FROM', date(2006, 1, 1)):
            df = data_putcall.history('EQUITYPC', Path(tmp), get, today=date(2006, 1, 20), pause=0)
        self.assertEqual(df.loc['2006-01-03', 'close'], 0.5)
        self.assertEqual(df.loc['2006-01-05', 'close'], 0.5)    # the newer file's 100/200
        self.assertEqual(df.loc['2006-01-09', 'close'], 1.5)
        self.assertEqual(df.loc['2006-01-11', 'close'], 0.4)    # the daily page after the last CSV day
        self.assertTrue((df[['open', 'high', 'low']].eq(df['close'], axis=0)).all().all())
        self.assertEqual(df.index[-1], pd.Timestamp('2006-01-11'))
        with self.assertRaises(ValueError):
            data_putcall.history('TOTALPC', Path('.'), get)

    def test_data_routes_equitypc_to_the_put_call_loader(self):
        frame = pd.DataFrame({'open': [1.0], 'high': [1.0], 'low': [1.0], 'close': [1.0], 'volume': [0.0]},
                             index=pd.DatetimeIndex(['2020-01-02'], name='date'))
        with mock.patch.object(data_putcall, 'history', return_value=frame) as hist:
            self.assertIs(data._cboe('EQUITYPC'), frame)
            hist.assert_called_once_with('EQUITYPC', data.CACHE)


def _panel(series: dict, n: int, start='2010-01-04') -> dict:
    idx = pd.bdate_range(start, periods=n)
    close = pd.DataFrame({'SPY': np.linspace(100, 120, n), **{k: v for k, v in series.items()}}, index=idx)
    return {f: close.copy() for f in ('open', 'high', 'low', 'close')} | {'volume': close * 0}


class Rank(unittest.TestCase):
    def test_known_answers(self):
        r = trailing_rank(pd.Series([1.0, 2, 3, 2, 1, 5]), 3)
        self.assertTrue(r.iloc[:2].isna().all())
        np.testing.assert_allclose(r.iloc[2:].to_numpy(), [1.0, 2 / 3, 1 / 3, 1.0])
        self.assertTrue(trailing_rank(pd.Series([1.0, np.nan, 3, 4]), 2).iloc[:3].isna().all())

    def test_state_holds_for_hold_sessions_and_needs_a_full_window(self):
        x = pd.Series([1.0, 1, 1, 1, 9, 1, 1, 1, 1, 1])
        state = sentiment_state(x, smooth=1, window=4, q=0.9, hold=3)
        # 4 is the spike. A window of equal values (3, and 8 once the spike has left it) ranks 1.0: "at or
        # below today's" counts ties, as pre-registered; 5-day means of volume ratios rarely tie.
        self.assertEqual(state.astype(int).tolist(), [0, 0, 0, 1, 1, 1, 1, 0, 1, 1])


class Strategy(unittest.TestCase):
    def setUp(self):
        n = 40
        self.pc = pd.Series(1.0 - np.arange(n) * 1e-4)                  # slowly falling: never a trailing high
        self.pc[25] = 3.0                                                # one fear spike on day 25
        self.skew = pd.Series(np.linspace(130, 120, n))                  # falling: never a trailing high
        self.skew[30] = 160.0
        self.p = _panel({'cboe:EQUITYPC': self.pc.to_numpy(), 'cboe:SKEW': self.skew.to_numpy()}, n)

    def test_registered_next_open(self):
        self.assertIs(STRATEGIES['options_sentiment'], options_sentiment)
        self.assertEqual(EXECUTION['options_sentiment'], 'next_open')

    def test_pc_fear_is_long_for_hold_sessions_after_a_fear_spike(self):
        w = options_sentiment(self.p, rule='pc_fear', hold=3, smooth=1, window=10, q=0.9)
        spy = w['SPY']
        self.assertTrue(((spy == 0) | (spy == 1)).all())
        self.assertEqual(spy.iloc[25:28].tolist(), [1.0, 1.0, 1.0])
        self.assertEqual(spy.iloc[28], 0.0)
        self.assertEqual(spy.iloc[:9].sum(), 0.0)          # warm-up: flat
        self.assertTrue((w.drop(columns='SPY') == 0).all().all())
        self.assertEqual(spy.sum(), 3.0)
        legs = backtest.to_legs(w, 'next_open')            # bought at the open after the signal close
        self.assertEqual(legs.intraday['SPY'].iloc[25], 0.0)
        self.assertEqual(legs.intraday['SPY'].iloc[26:29].tolist(), [1.0, 1.0, 1.0])
        self.assertEqual(legs.overnight['SPY'].iloc[26], 0.0)  # the gap into the first day is not held

    def test_skew_cut_is_flat_for_hold_sessions_after_a_skew_spike(self):
        w = options_sentiment(self.p, rule='skew_cut', hold=2, smooth=1, window=10, q=0.9)
        spy = w['SPY']
        self.assertEqual(spy.iloc[30:32].tolist(), [0.0, 0.0])
        self.assertEqual(spy.drop(spy.index[30:32]).unique().tolist(), [1.0])  # warm-up included: long

    def test_smoothing_spreads_a_spike(self):
        w = options_sentiment(self.p, rule='pc_fear', hold=1, smooth=5, window=10, q=0.9)
        self.assertEqual(w['SPY'].iloc[25], 1.0)

    def test_no_lookahead(self):
        full = {rule: options_sentiment(self.p, rule=rule, hold=3, smooth=2, window=8, q=0.8) for rule in ('pc_fear', 'skew_cut')}
        for t in (12, 24, 25, 29, 30, 35):
            cut = {k: v.iloc[:t + 1] for k, v in self.p.items()}
            shocked = {k: v.copy() for k, v in self.p.items()}
            shocked['close'].iloc[t + 1:, 1:] *= 5.0       # a later shock to both signal series
            for rule, w in full.items():
                pd.testing.assert_frame_equal(options_sentiment(cut, rule=rule, hold=3, smooth=2, window=8, q=0.8), w.iloc[:t + 1])
                pd.testing.assert_series_equal(
                    options_sentiment(shocked, rule=rule, hold=3, smooth=2, window=8, q=0.8)['SPY'].iloc[:t + 1],
                    w['SPY'].iloc[:t + 1])

    def test_missing_asset_price_gets_no_weight_and_unknown_rule_fails(self):
        p = {k: v.copy() for k, v in self.p.items()}
        p['close'].iloc[:5, 0] = np.nan
        w = options_sentiment(p, rule='skew_cut', hold=2, smooth=1, window=10, q=0.9)
        self.assertEqual(w['SPY'].iloc[:5].sum(), 0.0)
        with self.assertRaises(ValueError):
            options_sentiment(self.p, rule='pc_greed')

    def test_experiment_configs_run_through_the_registry(self):
        exp = registry.Experiment.load('options-sentiment-timing')
        self.assertEqual(len(exp.configs()), 4)
        n = 600
        rng = np.random.default_rng(0)
        p = _panel({'cboe:EQUITYPC': 0.7 + 0.1 * rng.standard_normal(n), 'cboe:SKEW': 125 + 5 * rng.standard_normal(n)}, n)
        for config in exp.configs():
            result = registry.simulate(exp, p, config, exp.stress_cost_bps)
            self.assertTrue(result.weights['SPY'].isin([0.0, 1.0]).all())
            self.assertEqual(list(result.weights.columns), ['SPY'])
            self.assertGreater(result.daily['turnover'].sum(), 0)


class HoldoutChecks(unittest.TestCase):
    """The pre-registered holdout data checks read dates and P/C levels only."""

    def _bars(self, pc_after):
        days = pd.bdate_range('2017-06-01', '2020-06-30')
        frame = lambda values: pd.DataFrame({'close': pd.Series(values, index=days)})
        split = days < pd.Timestamp('2019-10-07')
        pc = np.where(split, 0.70, pc_after)
        return {'SPY': frame(np.ones(len(days))), 'cboe:EQUITYPC': frame(pc), 'cboe:SKEW': frame(np.full(len(days), 130.0))}

    def _run(self, bars):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(study, 'CHECKS', Path(tmp) / 'c.json'), \
                mock.patch.object(study.data, 'bars', side_effect=lambda s: bars[s]):
            return study.holdout_checks()

    def test_clean_series_pass(self):
        out = self._run(self._bars(0.72))
        self.assertTrue(out['splice']['usable'])
        self.assertEqual(out['splice']['gap'], 0.02)
        self.assertTrue(all(s['usable'] for s in out['series'].values()))

    def test_a_level_break_at_the_splice_fails_the_put_call_series(self):
        out = self._run(self._bars(1.05))
        self.assertFalse(out['splice']['usable'])
        self.assertFalse(out['series']['cboe:EQUITYPC']['usable'])
        self.assertTrue(out['series']['cboe:SKEW']['usable'])

    def test_a_long_gap_fails_coverage(self):
        gap = pd.bdate_range('2019-01-07', periods=6)
        bars = self._bars(0.70)
        bars['cboe:SKEW'] = bars['cboe:SKEW'].drop(gap)
        out = self._run(bars)
        self.assertEqual(out['series']['cboe:SKEW']['longest_missing_run'], 6)
        self.assertFalse(out['series']['cboe:SKEW']['usable'])


if __name__ == '__main__':
    unittest.main()
