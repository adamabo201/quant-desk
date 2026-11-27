"""The rating contract (lab.ratings.schema, #2478): a good rating passes, and each rule refuses its case."""
import unittest
from datetime import datetime, timedelta, timezone

from lab.ratings import schema


def good(**changes):
    doc = {'symbol': 'MSFT', 'asset': 'stock', 'asof': '2026-11-13', 'at': '2026-11-13T02:40:00Z',
           'model': 'qwen3:14b', 'prompt_version': 'a1b2c3d4', 'sheet_sha': 'ab' * 32,
           'street': {'counts': {'Buy': 3, 'Hold': 1, 'Sell': 0},
                      'newest': {'firm': 'UBS', 'to': 'buy', 'at': '2026-11-01T12:00:00Z'}},
           'rating': 'OW', 'conviction': 0.6, 'target_pct': 18, 'thesis': 'Ahead of SPY over 12 months (px.rel_spy_12m).',
           'bear_case': 'A cloud slowdown.', 'catalysts': ['Earnings in January'], 'street_stance': 'agree',
           'street_reason': 'Most banks are Buy too.', 'refs': ['px.rel_spy_12m', 'street.consensus']}
    doc.update(changes)
    return doc


class Contract(unittest.TestCase):
    def test_good_rating_passes_and_is_normalised(self):
        out = schema.validate(good(refs=['px.ret_1m', 'px.ret_1m']), {'px.ret_1m'})
        self.assertEqual(out['refs'], ['px.ret_1m'])
        self.assertEqual(out['target_pct'], 18.0)
        self.assertEqual(set(out), set(schema.PROVENANCE_KEYS) | set(schema.ANSWER_KEYS) | {'street'})

    def test_each_rule_refuses(self):
        future = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
        cases = {
            'rating must be one of': good(rating='BUY'),
            'conviction must be': good(conviction=0.05),
            'target_pct must be': good(target_pct=200),
            'an OW needs a target': good(target_pct=3),
            'an UW needs a target': good(rating='UW', target_pct=-2),
            'thesis types a price': good(thesis='Worth $500 a share.'),
            'thesis must be text': good(thesis=''),
            'catalysts must be a list': good(catalysts=['a', 'b', 'c', 'd']),
            'street_reason must be text': good(street_reason=''),
            'refs must cite': good(refs=[]),
            'is not a fact id': good(refs=['my own research']),
            'symbol is not': good(symbol='msft'),
            'asset must be': good(asset='crypto'),
            'asof must be a date': good(asof='yesterday'),
            'at is in the future': good(at=future),
            'at needs a time zone': good(at='2026-11-13T02:40:00'),
            'model is missing': good(model=''),
            'prompt_version must be': good(prompt_version='v1'),
            'sheet_sha must be': good(sheet_sha='abc'),
            'street.counts must': good(street={'counts': {'Buy': 1}}),
        }
        for message, doc in cases.items():
            with self.subTest(message):
                with self.assertRaises(schema.Refused) as caught:
                    schema.validate(doc)
                self.assertIn(message, str(caught.exception))

    def test_ref_must_be_on_the_sheet_when_known(self):
        with self.assertRaisesRegex(schema.Refused, 'not on the fact sheet'):
            schema.validate(good(), {'px.close'})
        schema.validate(good())  # the route has no sheet: the id shape is checked only

    def test_no_coverage_needs_no_reason_and_coins_pass(self):
        out = schema.validate(good(symbol='ETH/USD', asset='crypto', street_stance='no-coverage', street_reason='',
                                   street={'counts': {'Buy': 0, 'Hold': 0, 'Sell': 0}, 'newest': None},
                                   rating='N', target_pct=2))
        self.assertEqual(out['street']['newest'], None)

    def test_grammar_requires_every_answer_key(self):
        self.assertEqual(set(schema.GRAMMAR['required']), set(schema.GRAMMAR['properties']))
        self.assertEqual(schema.GRAMMAR['properties']['rating']['enum'], list(schema.RATINGS))


if __name__ == '__main__':
    unittest.main()
