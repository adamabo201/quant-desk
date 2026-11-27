"""The Polymarket tape readers on data-api ``/v2/trades`` (#2949: v1 ``/trades`` was retired on 2026-11-15), against a
recorded two-page walk of one market (tests/fixtures/polymarket/trades_v2_2026-11-23.json)."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.research.studies import polymarket_smart_money as sm
from lab.research.studies import polymarket_tape as tape

PAGES = json.loads((Path(__file__).resolve().parents[2] / 'fixtures' / 'polymarket' / 'trades_v2_2026-11-23.json').read_text())['pages']
NEWEST, OLDEST = PAGES[0]['data'][0]['timestamp'], PAGES[1]['data'][-1]['timestamp']
NOW = NEWEST + 3600


class Served:
    """Stands in for ``get``: the recorded pages by cursor, every call kept."""

    def __init__(self, pages=PAGES, expire_once=False):
        self.pages, self.calls, self.expire = copy.deepcopy(pages), [], expire_once

    def __call__(self, url, params):
        self.calls.append((url, dict(params)))
        if 'cursor' not in params:
            return self.pages[0]
        if self.expire:
            self.expire = False
            return {'error': 'invalid cursor'}
        return self.pages[1]


class MarketTrades(unittest.TestCase):
    def test_the_walk_follows_the_cursor_on_the_v2_condition_shape(self):
        served = Served()
        with patch.object(sm, 'get', served):
            rows = sm.market_trades('0xc1d', True)
        self.assertEqual([c[0] for c in served.calls], ['https://data-api.polymarket.com/v2/trades'] * 2)
        self.assertEqual(served.calls[0][1], {'condition': '0xc1d', 'limit': 1000, 'taker_only': 'true'})
        self.assertEqual(served.calls[1][1]['cursor'], 'recorded-cursor-1')
        for old in ('market', 'offset', 'takerOnly', 'start', 'end'):   # v1's parameters, which v2 refuses or ignores
            self.assertNotIn(old, served.calls[0][1])
        first = PAGES[0]['data'][0]
        self.assertEqual(rows[0], [first['timestamp'], first['proxy_wallet'], 1, 1, 0.13, first['size']])  # 0.1299999905 served
        self.assertEqual([r[0] for r in rows], [r['timestamp'] for p in PAGES for r in p['data']])
        self.assertEqual(rows[3][2:4], [-1, 0])   # a SELL of outcome 0

    def test_an_expired_cursor_restarts_the_walk_once_and_an_error_page_is_no_tape(self):
        served = Served(expire_once=True)
        with patch.object(sm, 'get', served):
            self.assertEqual(len(sm.market_trades('0xc1d', True)), 6)
        self.assertEqual(len(served.calls), 4)
        with patch.object(sm, 'get', return_value={'error': 'Data API v1 has been retired'}):
            self.assertIsNone(sm.market_trades('0xc1d', True))
        with patch.object(sm, 'get', lambda url, params: PAGES[0] if 'cursor' not in params else {'error': 'invalid cursor'}):
            self.assertIsNone(sm.market_trades('0xc1d', True))

    def test_an_outcome_the_venue_could_not_label_is_no_tape(self):
        pages = copy.deepcopy(PAGES)
        pages[1]['data'][0]['outcome_index'] = 999
        with patch.object(sm, 'get', Served(pages)):
            self.assertIsNone(sm.market_trades('0xc1d', True))

    def test_the_wallet_tape_reads_both_sides_and_keeps_its_completeness_rule(self):
        served = Served()
        size = sum(r['size'] for p in PAGES for r in p['data'])
        with patch.object(sm, 'get', served), tempfile.TemporaryDirectory() as tmp, patch.object(sm, 'CACHE', Path(tmp)):
            whole = sm.tape({'conditionId': '0xc1d', 'volumeNum': size / 2, 'month': '2026-11'})
            n = len(served.calls)
            self.assertEqual(sm.tape({'conditionId': '0xc1d', 'volumeNum': size / 2, 'month': '2026-11'}), whole)
            self.assertEqual(len(served.calls), n)   # read once, then from its cache
            short = sm.tape({'conditionId': '0xshort', 'volumeNum': size, 'month': '2026-11'})
            self.assertEqual(list(sm.frame('0xc1d')['wallet']), [r['proxy_wallet'] for p in PAGES for r in p['data']])
        self.assertEqual(served.calls[0][1]['taker_only'], 'false')
        self.assertEqual((whole['complete'], whole['rows']), (True, 6))
        self.assertFalse(short['complete'])   # rows that sum to less than 2 x volumeNum are an incomplete tape


class TakerWindow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (patch.object(tape, 'CACHE', Path(self.tmp.name)), patch.object(tape.time, 'time', return_value=NOW)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_window_is_cut_from_the_market_tape_read_once(self):
        served = Served()
        with patch.object(sm, 'get', served):
            df = tape.taker_trades('0xc1d', OLDEST + 1, NEWEST - 1)
            n = len(served.calls)
            again = tape.taker_trades('0xc1d', OLDEST, NEWEST)
        self.assertEqual(list(df.columns), tape.TCOLS)
        inside = sorted(r['timestamp'] for p in PAGES for r in p['data'] if OLDEST + 1 <= r['timestamp'] <= NEWEST - 1)
        self.assertEqual(list(df['ts']), inside)
        self.assertEqual(len(again), 6)
        self.assertEqual(len(served.calls), n)   # the second window came from the cached market tape

    def test_a_window_cached_before_the_retirement_reads_as_it_was(self):
        old = [[5, 1, 0, 0.4, 10.0]]
        tape._write(Path(self.tmp.name) / 'taker' / '0xc1d' / '1_9.json.gz', old)
        with patch.object(sm, 'get', side_effect=AssertionError('a cached window makes no request')):
            df = tape.taker_trades('0xc1d', 1, 9)
        self.assertEqual(df.values.tolist(), [[5, 1, 0, 0.4, 10.0]])

    def test_a_window_older_than_v2_serves_is_unreadable_not_short(self):
        with patch.object(sm, 'get', side_effect=AssertionError('no request for a window v2 cannot serve')):
            self.assertIsNone(tape.taker_trades('0xc1d', NOW - sm.SERVED + tape.EDGE - 10, NOW))

    def test_an_unreadable_tape_is_none_and_is_not_cached(self):
        with patch.object(sm, 'get', return_value={'error': 'x'}):
            self.assertIsNone(tape.taker_trades('0xc1d', OLDEST, NEWEST))
        served = Served()
        with patch.object(sm, 'get', served):
            self.assertEqual(len(tape.taker_trades('0xc1d', OLDEST, NEWEST)), 6)


if __name__ == '__main__':
    unittest.main()
