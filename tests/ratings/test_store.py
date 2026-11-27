"""Ratings in the desk database (lab.ratings.store, #2478): ingest validates and keeps each rating once; the view is
the newest per name, marks stale ones and measures agreement with the Street."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.core import desk_db
from lab.ratings import store

NOW = datetime(2026, 11, 20, tzinfo=timezone.utc)


def rating(symbol='MSFT', at='2026-11-13T01:30:00Z', **changes):
    doc = {'symbol': symbol, 'asset': 'stock', 'asof': '2026-11-12', 'at': at, 'model': 'qwen3:14b',
           'prompt_version': 'a1b2c3d4e5', 'sheet_sha': 'ab' * 32,
           'street': {'counts': {'Buy': 2, 'Hold': 0, 'Sell': 0}, 'newest': None}, 'rating': 'OW', 'conviction': 0.6,
           'target_pct': 15, 'thesis': 'Ahead of SPY.', 'bear_case': 'Cloud slows.', 'catalysts': [],
           'street_stance': 'agree', 'street_reason': 'The banks are Buy too.', 'refs': ['px.rel_spy_12m']}
    doc.update(changes)
    return doc


class Store(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = desk_db.connect(Path(self.tmp.name) / 'desk.sqlite')

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_ingest_lists_refusals_and_keeps_each_rating_once(self):
        code, answer = store.ingest(self.con, {'ratings': [rating(), rating(rating='UW', target_pct=3)]}, NOW)
        self.assertEqual((code, answer['stored']), (200, 1))
        self.assertEqual(answer['refused'][0]['index'], 1)
        self.assertIn('an UW needs a target', answer['refused'][0]['reason'])
        self.assertEqual(store.ingest(self.con, {'ratings': [rating()]}, NOW), (200, {'stored': 0, 'already_held': 1,
                                                                                       'refused': []}))
        self.assertEqual(store.ingest(self.con, {'ratings': [rating(thesis='$900 a share')]}, NOW)[0], 422)
        self.assertEqual(store.ingest(self.con, {'nope': 1}, NOW)[0], 422)
        self.assertEqual(store.ingest(self.con, {'ratings': [{}] * (store.MAX_BATCH + 1)}, NOW)[0], 422)

    def test_view_is_newest_per_name_with_staleness_and_agreement(self):
        store.ingest(self.con, {'ratings': [
            rating(at='2026-11-06T01:30:00Z', rating='UW', target_pct=-10),
            rating(at='2026-11-13T01:30:00Z'),
            rating('XOM', at='2026-11-13T00:30:00Z', rating='N', target_pct=0, street_stance='disagree',
                   street_reason='Banks are too bullish.'),
            rating('ETH/USD', asset='crypto', at='2026-11-01T01:30:00Z', rating='N', target_pct=0,
                   street_stance='no-coverage', street_reason='')]}, NOW)
        view = store.view(self.con, NOW)
        self.assertEqual(view['count'], 3)
        self.assertEqual([r['symbol'] for r in view['ratings']], ['ETH/USD', 'MSFT', 'XOM'])
        self.assertEqual(view['by_rating'], {'OW': 1, 'N': 2, 'UW': 0})
        self.assertEqual(view['stale'], 1)  # ETH rated 19 days ago
        self.assertEqual(view['street']['covered'], 2)
        self.assertEqual(view['street']['agreement'], 0.5)
        self.assertFalse(view['street']['copying'])
        self.assertEqual(view['label'], store.LABEL)

    def test_empty_book(self):
        view = store.view(self.con, NOW)
        self.assertEqual((view['count'], view['as_of'], view['street']['agreement']), (0, None, None))


if __name__ == '__main__':
    unittest.main()
