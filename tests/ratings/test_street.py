"""Street rating calls parsed from headlines (lab.ratings.street, #2478).

The fixture holds 31 headlines: 23 recorded real ones from the desk's news fixtures (upgrades, a passive upgrade, a
maintain, a reiterate, an assume, "to buy" deals, advice and order imbalances that are not calls) and 8 written in
Benzinga's house format for the shapes those fixtures lack (downgrades to Sell and Hold, initiations, a firm word the
desk does not know). Each row carries its ``origin`` and the call it must give (``expect``; null = no call)."""
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.ratings import street

FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures' / 'ratings' / 'street_headlines.json'


class Changes(unittest.TestCase):
    def setUp(self):
        self.rows = json.loads(FIXTURE.read_text(encoding='utf-8'))

    def test_each_recorded_headline_gives_its_call(self):
        self.assertGreaterEqual(len(self.rows), 30)
        for row in self.rows:
            with self.subTest(headline=row['headline']):
                calls = street.changes([row])
                if row['expect'] is None:
                    self.assertEqual(calls, [])
                    continue
                self.assertEqual(len(calls), len(row['symbols']))
                for call, symbol in zip(sorted(calls, key=lambda c: c['symbol']), sorted(row['symbols'])):
                    self.assertEqual(call['symbol'], symbol)
                    self.assertEqual(call['source_id'], row['id'])
                    self.assertEqual(call['at'], row['at'])
                    self.assertEqual({k: call[k] for k in ('firm', 'action', 'from', 'to', 'bucket')}, row['expect'])

    def test_symbols_may_come_as_the_stored_json(self):
        row = dict(self.rows[0], symbols=json.dumps(self.rows[0]['symbols']))
        self.assertEqual(street.changes([row])[0]['symbol'], 'AAPL')

    def test_buy_the_dip_and_stocks_to_buy_are_not_calls(self):
        for text in ('Time To Buy The Dip?', '3 AI Stocks to Buy Now', 'Jim Cramer On CNBC Says To Buy FAANG Stocks'):
            self.assertIsNone(street.parse(text))


class Consensus(unittest.TestCase):
    def call(self, firm, bucket, at, symbol='AAPL'):
        return {'symbol': symbol, 'firm': firm, 'action': 'change', 'from': None, 'to': bucket.lower(),
                'bucket': bucket, 'at': at, 'source_id': at}

    def test_newest_call_per_firm_within_twelve_months(self):
        asof = datetime(2026, 11, 13, tzinfo=timezone.utc)
        calls = [self.call('UBS', 'Sell', '2026-01-02T12:00:00Z'), self.call('UBS', 'Buy', '2026-09-01T12:00:00Z'),
                 self.call('ubs', 'Hold', '2026-10-01T12:00:00Z'),  # the same bank in another case: newest wins
                 self.call('Jefferies', 'Buy', '2025-10-01T12:00:00Z'),  # older than 12 months: dropped
                 self.call('Mizuho', 'Sell', '2026-12-01T12:00:00Z'),  # after asof: not known yet
                 self.call('', 'Buy', '2026-10-05T12:00:00Z'),  # no firm: not counted
                 self.call('Citigroup', 'Buy', '2026-10-05T12:00:00Z', symbol='MSFT')]
        got = street.consensus(calls, 'AAPL', asof)
        self.assertEqual(got['counts'], {'Buy': 0, 'Hold': 1, 'Sell': 0})
        self.assertEqual(got['firms'], 1)
        self.assertEqual(got['coverage'], 'headlines')


if __name__ == '__main__':
    unittest.main()
