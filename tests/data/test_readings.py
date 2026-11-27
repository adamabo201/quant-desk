"""The readings registry (#1648 A5): canonical ids, the real source, and the provenance fields. No network."""
import unittest
from datetime import date

import numpy as np
import pandas as pd

from lab.data import readings
from lab.desk import regime, sentiment
from lab.desk.markets import drivers, stats

from tests.desk.test_sentiment import COMPS, NOW, vix

TODAY = date(2026, 10, 14)


def funding(source=None, why=None, n=400):
    s = pd.Series([0.0003 * (1 + np.sin(i / 11)) for i in range(n)],
                  index=pd.date_range(end=pd.Timestamp.now().normalize(), periods=n, freq='D'))
    if source:
        s.attrs = {'source': source, **({'fallback_for': why} if why else {})}
    return s


def hist(**kw):
    return {'putcall': pd.Series([0.7 + 0.05 * np.sin(i / 5) for i in range(309)], index=pd.date_range(end=pd.Timestamp.now().normalize(), periods=309, freq='D')),
            'funding_btc': funding(), 'funding_eth': funding(), **kw}


class Registry(unittest.TestCase):
    def test_a_mood_payload_has_no_duplicate_canonical_ids(self):
        out = sentiment.read(COMPS, vix(14.0, 0.9), None, hist(), NOW)
        rows = out['stocks']['readings'] + out['crypto']['readings']
        ids = [r['id'] for r in rows]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(out['duplicate_ids'], [])
        self.assertIn('funding.btc', ids)
        self.assertIn('vix.level', ids)

    def test_both_pipelines_share_one_canonical_id_per_reading(self):
        pairs = {('vix', 'vix'), ('vix_term', 'vix_term'), ('putcall', 'putcall'), ('funding_btc', 'btc_funding'),
                 ('funding_eth', 'eth_funding')}
        for d, s in pairs:
            self.assertEqual(readings.DRIVER_IDS[d], readings.SENTIMENT_IDS[s])
        self.assertEqual(len(set(readings.DRIVER_IDS.values())), len(readings.DRIVER_IDS))

    def test_funding_is_labelled_with_the_venue_that_served_it(self):
        okx = sentiment.funding_reading(funding('okx', 'HTTP 451'), 'BTC')
        self.assertEqual(okx['source'], 'okx_funding')
        self.assertEqual((okx['source_info']['key'], okx['source_info']['tier']), ('okx_funding', 2))
        self.assertIn('OKX', okx['source_info']['name'])
        self.assertEqual((okx['state'], okx['fallback_for']), ('fallback', 'HTTP 451'))
        binance = sentiment.funding_reading(funding('binance'), 'BTC')
        self.assertEqual((binance['source'], binance['fallback_for']), ('binance_funding', None))
        self.assertEqual(sentiment.funding_reading(funding('okx', 'x', n=10), 'BTC')['source'], 'okx_funding')  # missing keeps it

    def test_the_driver_board_labels_funding_with_its_real_source(self):
        series = drivers.Loaded()
        series['funding_btc'] = [('2026-10-13', 5.0)] * 5
        series.meta['funding_btc'] = {'source': 'okx_funding', 'fallback_for': 'HTTP 451'}
        row = next(r for r in drivers.compute(series, {}, None, TODAY)['components'] if r['key'] == 'funding_btc')
        self.assertEqual((row['id'], row['source']['key'], row['state'], row['fallback_for']),
                         ('funding.btc', 'okx_funding', 'fallback', 'HTTP 451'))
        self.assertEqual(row['status'], 'ok')  # the legacy status, and so the composite, do not change

    def test_every_reading_has_source_as_of_and_state(self):
        out = sentiment.read(COMPS, vix(14.0, 0.9), None, hist(), NOW)
        for r in out['stocks']['readings'] + out['crypto']['readings']:
            self.assertEqual(set(r['source_info']), {'key', 'name', 'tier', 'url'}, r['id'])
            self.assertIn(r['state'], ('ok', 'stale', 'missing', 'fallback'))
            self.assertIn(r['served_from'], ('live', 'cache', 'snapshot'))
            self.assertIn('as_of', r)
            if r['state'] != 'missing':
                self.assertTrue(r['as_of'], r['id'])
        board = drivers.compute({'vix': [('2026-10-13', 15.0)] * 3}, {'usd': 'boom'}, None, TODAY)
        self.assertEqual(drivers.readings.duplicates(board['components']), [])
        for r in board['components']:
            self.assertTrue(r['source']['key'] and r['source']['tier'])
            self.assertIn(r['state'], ('ok', 'stale', 'missing', 'fallback'))
            self.assertIn('as_of', r)
            self.assertIn('served_from', r)
        by = {r['key']: r for r in board['components']}
        self.assertEqual((by['usd']['state'], by['usd']['status']), ('missing', 'error'))

    def test_a_missing_reading_is_missing_not_ok(self):
        r = sentiment.putcall_reading(None)
        self.assertEqual((r['state'], r['as_of']), ('missing', None))

    def test_mood_drivers_and_sources_carry_the_registry_fields(self):
        out = sentiment.read(COMPS, vix(10.0, 0.82), None, hist(), NOW)
        m = sentiment.mood(out)
        self.assertTrue(m['drivers'] and all(d['canonical_id'] and d['source_info']['key'] for d in m['drivers']))
        self.assertTrue(all({'key', 'name', 'tier', 'url'} <= set(s) for s in m['sources']))


class Conviction(unittest.TestCase):
    def comps(self):
        return [{'key': k, 'z': z, 'scored': True} for k, z in (('a', 1.0), ('b', 2.0), ('c', -0.5))]

    def test_conviction_and_the_signed_distance_to_each_threshold(self):
        comps = self.comps()
        r = regime.reconcile(comps, 10)
        self.assertEqual(r['conviction'], r['dispersion'])  # the old key is an alias
        self.assertIsNotNone(r['conviction'])
        self.assertEqual(r['threshold_distance'], {'risk_on': {'threshold': 25, 'pts': 15},
                                                   'risk_off': {'threshold': -25, 'pts': -35}})
        self.assertEqual((r['distance_to_risk_on'], r['distance_to_risk_off']), (15, 35))  # unchanged legacy fields
        self.assertEqual(regime.reconcile(self.comps(), 40)['threshold_distance']['risk_on']['pts'], -15)

    def test_no_score_has_no_distance(self):
        r = regime.reconcile(self.comps(), None)
        self.assertEqual((r['conviction'], r['dispersion'], r['threshold_distance']), (None, None, None))
        self.assertEqual(r['thresholds'], {'risk_on': 25, 'risk_off': -25})


if __name__ == '__main__':
    unittest.main()
