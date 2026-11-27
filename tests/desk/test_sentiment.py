"""The sentiment analyst (lab.desk.sentiment): readings ranked in their own past year, moods in words, the tension between
readings, base rates and the background history loader. The network is never touched."""
import json
import threading
import time
import unittest
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from lab.desk import sentiment

NOW = datetime(2026, 10, 14, 15, 0, tzinfo=timezone.utc)


def vix(last, ratio_last, n=300):
    xs = [15 + 3 * np.sin(i / 9) for i in range(n - 1)] + [last]
    ts = [0.9 + 0.04 * np.sin(i / 7) for i in range(n - 1)] + [ratio_last]
    return {'series': xs, 'term_series': ts, 'as_of': '2026-10-13 close'}


def daily(values, start='2024-01-01'):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq='D'))


COMPS = [{'key': 'credit', 'z': 1.2, 'value': 1.4, 'why': 'HYG outperformed IEF by 1.4% over 20 days: high yield bid'},
         {'key': 'breadth', 'z': 0.1, 'value': 0.2, 'why': 'RSP outperformed SPY by 0.2% over 20 days: broad'},
         {'key': 'crypto', 'z': 1.5, 'value': 9.0, 'why': 'BTC +9.0% over 20 days: speculative appetite'}]


class Readings(unittest.TestCase):
    def test_a_low_vix_reads_greed_with_its_rank_in_words(self):
        r = sentiment.vix_readings(vix(10.0, 0.82))
        level, term = r
        self.assertEqual((level['lean'], level['status'], level['tier']), ('greed', 'ok', 1))
        self.assertGreaterEqual(level['greed'], 0.99)
        self.assertIn('the lowest of the past year', level['why'])
        mid = sentiment.vix_readings(vix(13.0, 0.9))[0]
        self.assertRegex(mid['why'], r'(lower|higher) than on \d+% of past-year days')
        self.assertIn('protection is cheap', level['why'])
        self.assertEqual(term['lean'], 'greed')

    def test_backwardation_reads_fear_whatever_the_past_year(self):
        term = sentiment.vix_readings(vix(15.0, 1.05))[1]
        self.assertEqual(term['lean'], 'fear')
        self.assertIn('backwardation', term['why'])

    def test_no_vix_reads_missing_not_neutral(self):
        self.assertEqual([r['status'] for r in sentiment.vix_readings(None)], ['missing', 'missing'])

    def test_put_call_uses_the_ten_session_average(self):
        s = daily([0.7 + 0.05 * np.sin(i / 5) for i in range(299)] + [0.2] * 10)
        r = sentiment.putcall_reading(s)
        self.assertEqual(r['lean'], 'greed')
        self.assertIn('buying calls', r['why'])
        self.assertAlmostEqual(r['value'], 0.2, places=3)
        self.assertEqual(sentiment.putcall_reading(None)['status'], 'missing')

    def test_high_funding_reads_crowded_longs(self):
        s = daily([0.0001 * 3 * (1 + np.sin(i / 11)) for i in range(400)] + [0.002] * 7)
        r = sentiment.funding_reading(s, 'BTC')
        self.assertEqual((r['key'], r['lean'], r['tier']), ('btc_funding', 'greed', 2))
        self.assertIn('longs pay shorts', r['why'])
        self.assertAlmostEqual(r['value'], 0.002 * 365 * 100, places=1)

    def test_a_component_maps_its_z_to_a_share(self):
        r = sentiment.component_reading(COMPS, 'credit', 'Credit', 'bid', 'lagging')
        self.assertAlmostEqual(r['greed'], 0.885, places=3)
        self.assertEqual(r['why'], 'HYG outperformed IEF by 1.4% over 20 days: bid')
        self.assertEqual(sentiment.component_reading([], 'credit', 'Credit', 'a', 'b')['status'], 'missing')


class Read(unittest.TestCase):
    def test_the_read_names_a_mood_drivers_and_never_a_bare_score(self):
        hist = {'putcall': daily([0.7 + 0.05 * np.sin(i / 5) for i in range(299)] + [0.2] * 10)}
        out = sentiment.read(COMPS, vix(10.0, 0.82), {'stocks': {'value': 70, 'label': 'Greed'}}, hist, NOW)
        json.dumps(out)
        st = out['stocks']
        self.assertEqual(st['mood'], 'Complacent')
        self.assertTrue(st['headline'].startswith('Stocks are calm and crowded'))
        self.assertIn('vix', st['drivers'])
        self.assertEqual(st['coverage'], {'have': 5, 'need': 5})
        self.assertIn('VIX/VIX3M over 1', st['watch'])
        self.assertFalse(out['order_input'])
        self.assertEqual(out['cross_check']['stocks']['counted'], False)
        self.assertEqual(out['crypto']['mood'], 'Unknown')  # funding missing: one reading is not a read

    def test_opposite_extremes_read_split_with_the_tension_named(self):
        rows = [sentiment.reading('a', 'stocks', 'VIX', 1, '1', 0.95, 'VIX low: calm', 'cboe_vix'),
                sentiment.reading('b', 'stocks', 'Put/call', 1, '1', 0.05, 'Put/call high: hedging', 'cboe_putcall'),
                sentiment.reading('c', 'stocks', 'Credit', 1, '1', 0.5, 'Credit flat', 'alpaca_bars')]
        m = sentiment.market_read('stocks', rows, None)
        self.assertEqual(m['mood'], 'Split')
        self.assertEqual(len(m['tension']), 1)
        self.assertIn('shows', m['tension'][0])

    def test_brief_keeps_only_current_readings(self):
        out = sentiment.read(COMPS, vix(10.0, 0.82), {}, None, NOW)
        b = sentiment.brief(out)
        self.assertEqual({r['name'] for r in b['stocks']['readings']}, {'VIX', 'VIX term structure', 'Credit (HYG vs IEF)',
                                                                        'Breadth (RSP vs SPY)'})
        self.assertIsNone(sentiment.brief(None))


class BaseRates(unittest.TestCase):
    def test_base_rate_compares_the_bucket_with_every_day(self):
        rng = np.random.default_rng(7)
        n = 2000
        sig = daily(rng.normal(0, 1, n).cumsum())
        price = daily(100 * np.exp(rng.normal(0.0003, 0.01, n).cumsum()))
        b = sentiment.base_rate(sig, price, 21, 0.9, invert=False)
        self.assertEqual(b['bucket'], [0.8, 1.0])
        self.assertGreaterEqual(b['n'], 30)
        self.assertLessEqual(b['p10_pct'], b['median_pct'])
        self.assertLessEqual(b['median_pct'], b['p90_pct'])
        self.assertGreater(b['all']['n'], b['n'])
        text = sentiment.base_text(b, 'SPY', 'the VIX', 'sessions')
        self.assertIn('not a forecast', text)
        self.assertIsNone(sentiment.base_rate(sig[:100], price[:100], 21, 0.9, invert=False))
        self.assertIsNone(sentiment.base_rate(sig, price, 21, None, invert=False))


class History(unittest.TestCase):
    def setUp(self):
        sentiment._HISTORY.update(value=None, at=0.0, busy=False)

    def test_history_never_blocks_and_refreshes_in_the_background(self):
        gate = threading.Event()

        def slow():
            gate.wait(5)
            return {'loaded_at': 'x'}
        self.assertIsNone(sentiment.history(slow, enabled=True))  # first call: nothing yet, a load started
        self.assertTrue(sentiment._HISTORY['busy'])
        self.assertIsNone(sentiment.history(slow, enabled=True))  # a second call does not start another load
        gate.set()
        for _ in range(100):
            if not sentiment._HISTORY['busy']:
                break
            time.sleep(0.01)
        self.assertEqual(sentiment.history(slow, enabled=True), {'loaded_at': 'x'})

    def test_nothing_loads_outside_the_served_process(self):
        from unittest.mock import patch
        with patch.dict('os.environ', {'DESK_COMMIT_SHA': '', 'DESK_SENTIMENT_LOAD': ''}):
            self.assertFalse(sentiment.loads())
            self.assertIsNone(sentiment.history(lambda: self.fail('loaded')))
        self.assertFalse(sentiment._HISTORY['busy'])

    def test_a_failed_load_keeps_the_last_value(self):
        sentiment._HISTORY.update(value={'putcall': 1}, at=0.0)

        def boom():
            raise OSError('down')
        sentiment.history(boom, enabled=True)
        for _ in range(100):
            if not sentiment._HISTORY['busy']:
                break
            time.sleep(0.01)
        self.assertEqual(sentiment._HISTORY['value'], {'putcall': 1, 'errors': {'load': 'OSError'}})


if __name__ == '__main__':
    unittest.main()


class InTheMarketRead(unittest.TestCase):
    def test_the_market_read_serves_the_sentiment_read_and_the_brief_carries_it(self):
        from unittest.mock import patch
        from lab.desk import regime
        from tests.desk import test_regime as tr
        inp = {**tr.inputs(), 'sentiment_history': {'putcall': daily([0.7 + 0.05 * np.sin(i / 5) for i in range(309)])}}
        with patch.object(regime, 'rules', return_value=tr.RULES), \
                patch.object(sentiment, 'history', side_effect=AssertionError('a read from given inputs never loads')):
            r = regime.build(tr.INTEL, tr.ACCOUNT, tr.PLAN, {}, tr.HEDGE, tr.CARDS, inputs=inp, now=tr.NOW)
        self.assertNotIn('errors', r)
        s = r['sentiment']
        self.assertIn(s['stocks']['mood'], ('Fearful', 'Cautious', 'Balanced', 'Confident', 'Complacent', 'Split'))
        self.assertEqual(next(x for x in s['stocks']['readings'] if x['key'] == 'putcall')['status'], 'ok')
        self.assertFalse(s['order_input'])
        self.assertEqual(regime.brief_facts(r)['sentiment']['stocks']['mood'], s['stocks']['mood'])


class Mood(unittest.TestCase):
    def test_the_mood_projection_fits_the_terminal_contract(self):
        hist = {'putcall': daily([0.7 + 0.05 * np.sin(i / 5) for i in range(299)] + [0.2] * 10),
                'funding_btc': daily([0.0003 * (1 + np.sin(i / 11)) for i in range(400)] + [0.002] * 7)}
        s = sentiment.read(COMPS, vix(10.0, 0.82), {}, hist, NOW)
        account = {'positions': [{'symbol': 'SPY', 'qty': '10', 'side': 'long', 'current_price': 500},
                                 {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': '9000', 'side': 'long'},
                                 {'symbol': 'X', 'qty': 'bad'}]}
        m = sentiment.mood(s, account)
        json.dumps(m)
        self.assertEqual(m['stance'], 'risk_on')
        self.assertLessEqual(len(m['headline']), 80)
        self.assertTrue(m['headline'].startswith('Stocks complacent, crypto euphoric'))
        self.assertLessEqual(len(m['drivers']), 5)
        for d in m['drivers']:
            self.assertLessEqual(len(d['why']), 90)
            self.assertIn(d['direction'], ('supports_risk_on', 'supports_risk_off', 'neutral'))
        self.assertEqual([r['symbol'] for r in m['for_us']], ['BTCUSD', 'SPY', 'X'])  # largest first; an unpriced holding last
        self.assertTrue(all(len(r['text']) <= 120 for r in m['for_us']))
        self.assertFalse(any(r['text'].endswith('…') for r in m['for_us']))  # every reading fits whole; none ends mid-sentence
        self.assertNotIn('score', m)
        self.assertIsNone(sentiment.mood(None))
        self.assertEqual(sentiment.mood({'stocks': {}, 'crypto': {}})['drivers'], [])
        self.assertTrue(m['since']['stocks'].startswith('Complacent for '))
        self.assertNotIn('(on ', m['since']['stocks'])


class Path(unittest.TestCase):
    def test_the_path_reads_each_past_day_like_today_and_says_how_long_it_held(self):
        calm = [15 + 3 * np.sin(i / 9) for i in range(280)]
        stress = calm + [30.0] * 5  # five sessions of a VIX at its year's high
        p = sentiment.path([('VIX', stress, 252, True, False), ('VIX/VIX3M', [0.9] * 280 + [1.05] * 5, 252, True, True)],
                           'stocks')
        self.assertEqual(len(p['moods']), sentiment.PATH_DAYS)
        self.assertEqual(p['moods'][-5:], ['Fearful'] * 5)
        self.assertEqual(p['run'], 5)
        self.assertTrue(p['text'].startswith('Fearful for 5 sessions, '))
        self.assertTrue(p['text'].endswith('(on VIX, VIX/VIX3M)'))
        turned = sentiment.path([('VIX', calm + [30.0], 252, True, False), ('VIX/VIX3M', [0.9] * 280 + [1.05], 252, True, True)],
                                'stocks')
        self.assertRegex(turned['text'], r'^Fearful today, \w+ before')
        self.assertIsNone(sentiment.path([('VIX', stress, 252, True, False), ('put/call', None, 252, True, False)], 'stocks'))

    def test_the_read_and_the_brief_carry_the_path(self):
        out = sentiment.read(COMPS, vix(10.0, 0.82), {}, None, NOW)
        self.assertEqual(out['stocks']['path']['basis'], ['VIX', 'VIX/VIX3M'])
        self.assertIsNone(out['crypto']['path'])  # no funding history loaded
        self.assertEqual(sentiment.brief(out)['stocks']['since'], out['stocks']['path']['text'])
        json.dumps(out)
