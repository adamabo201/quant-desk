"""QA (PR #86, issue #9): the M&A classifier on headlines its author never saw, and what it feeds.

tests/fixtures/news_mna_oos_headlines.csv holds 200 headlines drawn at random (seed 20260926) from the local
Benzinga cache, 50 per stratum ("to buy", "acquir", "merg", "stake"; first match wins), none of them in
tests/fixtures/news_mna_headlines.csv. QA labelled `mna` blind, before running the classifier: 1 = the headline
reports a concrete deal (a company buying, merging with, taking a strategic stake in or selling a business, including
bids, talks, rumours, regulatory steps, votes and terminations); 0 = ratings, advice, orders for goods, fund 13F/13G
positions, generic commentary and speculation without a deal. `borderline` marks the calls a second reader could make
the other way. At review time (head 412744a) the classifier scored 0.86 precision and 0.87 recall on all 200 rows,
and on the "to buy" stratum 1.00 precision (none of its 30 rating changes, advice lines or imbalances) and 8 of 9 deals.
"""
import csv
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from lab.desk import intel, regime
from lab.strategies.news import classify_headlines

with open(Path(__file__).parent / 'fixtures' / 'news_mna_oos_headlines.csv', newline='', encoding='utf-8') as _f:
    OOS = list(csv.DictReader(_f))


def _scores(rows):
    got = [intel.classify(r['headline'])[0] == 'M&A' for r in rows]
    tp = sum(1 for r, g in zip(rows, got) if r['mna'] == '1' and g)
    fp = sum(1 for r, g in zip(rows, got) if r['mna'] == '0' and g)
    fn = sum(1 for r, g in zip(rows, got) if r['mna'] == '1' and not g)
    return tp, fp, fn


class OutOfSampleMna(unittest.TestCase):
    def test_the_fixture_is_the_blind_sample(self):
        self.assertEqual(len(OOS), 200)
        self.assertEqual({s: sum(r['stratum'] == s for r in OOS) for s in ('to buy', 'acquire', 'merge', 'stake')},
                         {'to buy': 50, 'acquire': 50, 'merge': 50, 'stake': 50})
        with open(Path(__file__).parent / 'fixtures' / 'news_mna_headlines.csv', newline='', encoding='utf-8') as f:
            in_sample = {r['headline'].strip().lower() for r in csv.DictReader(f)}
        self.assertFalse([r['headline'] for r in OOS if r['headline'].strip().lower() in in_sample])

    def test_precision_and_recall_hold_out_of_sample(self):
        tp, fp, fn = _scores(OOS)
        self.assertGreaterEqual(tp / (tp + fp), 0.80, (tp, fp, fn))
        self.assertGreaterEqual(tp / (tp + fn), 0.80, (tp, fp, fn))

    def test_to_buy_never_files_a_rating_change_advice_or_imbalance_as_a_deal(self):
        rows = [r for r in OOS if r['stratum'] == 'to buy']
        false_deals = [r['headline'] for r in rows if r['mna'] == '0' and intel.classify(r['headline'])[0] == 'M&A']
        self.assertEqual(false_deals, [])
        tp, fp, fn = _scores(rows)
        self.assertLessEqual(fn, 1, 'the to-buy deals the old rule missed are found')  # 8 of 9 at review

    def test_the_backtests_vectorised_copy_agrees_on_every_row(self):
        got = classify_headlines(pd.Series([r['headline'] for r in OOS]))
        for r, (_, row) in zip(OOS, got.iterrows()):
            want = intel.classify(r['headline'])
            self.assertEqual((row['category'] if isinstance(row['category'], str) else None, row['importance']), want, r['headline'])

    def test_rating_changes_on_names_holding_a_government_word_are_analyst(self):
        # "fed" and "china" are government cues for "to buy"; FedEx and Bank of China ratings must not fall through
        for h in ('Citigroup Upgrades FedEx to Buy, Raises Price Target to $240', 'Stifel Nicolaus Upgrades FedEx to Buy',
                  'Nomura Upgrades Capital One Financial to Buy, Lowers Price Target to $105',
                  'Goldman Sachs upgraded the stock from Neutral to Buy and raised its price target'):
            self.assertEqual(intel.classify(h), ('analyst', 2), h)

    def test_classify_stays_fast_on_long_adversarial_headlines(self):
        for h in ('raises x ' * 300 + 'to ' * 300, 'to buy $1 $2 $3 ' * 200 + 'worth', 'upgrades ' * 100 + 'to buy ' * 100,
                  'x to buy y ' + '1 2 3 4 5 ' * 300):
            t = time.perf_counter()
            intel.classify(h)
            self.assertLess(time.perf_counter() - t, 1.0, h[:40])  # ~50 ms at review; catastrophic backtracking is seconds


class NewsScoreWeights(unittest.TestCase):
    """regime.news_score: M&A still outranks an upgrade, and a kept rating still counts nothing (weights unchanged)."""

    def score(self, headline):
        return regime.news_score({'headline': headline, 'symbols': [], 'source': None}, set(), {})

    def test_mna_three_upgrade_two_kept_rating_zero(self):
        self.assertEqual(self.score('Microsoft To Buy Activision Blizzard For $68.7 Billion'), (3, ['M&A']))
        self.assertEqual(self.score('Pfizer In Talks To Buy Seagen'), (3, ['M&A']))
        self.assertEqual(self.score('Citigroup Upgrades Bank of New York Mellon to Buy'), (2, ['analyst']))
        self.assertEqual(self.score('Loop Capital Raises Apple Inc to Buy'), (2, ['analyst']))
        self.assertEqual(self.score('Morgan Stanley Maintains Buy on Apple'), (0, []))
        self.assertEqual(self.score('Apple to buy back $110 billion of its shares'), (1, ['capital return']))


class HeldNameMnaAlerts(unittest.TestCase):
    def run_intel(self, headline):
        from lab.core import activity
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        news = {'news': [{'id': 1, 'created_at': '2026-09-25T12:00:00Z', 'headline': headline, 'symbols': ['MSFT'],
                          'source': 'benzinga', 'url': 'https://x'}]}

        def fake_get(url, headers=None, timeout=20):
            if 'movers' in url:
                return {'gainers': [], 'losers': []}
            if 'most-actives' in url:
                return {'most_actives': []}
            if 'news' in url:
                return news
            return {}
        with patch.object(intel, '_get', fake_get), patch.object(activity, 'LOG', Path(tmp.name) / 'a.jsonl'), \
                patch.object(intel, 'calendar', return_value=[]), \
                patch.dict('os.environ', {'ALPACA_STRATEGY_KEY': 'k', 'ALPACA_STRATEGY_SECRET': 's'}):
            return intel.run(['MSFT'], seen=lambda key: True)

    def test_a_held_buyer_raises_an_mna_alert_and_top_news(self):
        out = self.run_intel('Microsoft To Buy Activision Blizzard For $68.7 Billion')
        self.assertEqual([a['kind'] for a in out['alerts']], ['M&A'])
        self.assertEqual((out['news'][0]['category'], out['news'][0]['importance']), ('M&A', 3))
        self.assertEqual(len(out['top_news']), 1)

    def test_a_held_name_upgraded_to_buy_alerts_as_analyst_not_mna(self):
        out = self.run_intel('Citigroup Upgrades Microsoft Corporation to Buy')
        self.assertEqual([a['kind'] for a in out['alerts']], ['analyst'])
        self.assertEqual(out['news'][0]['category'], 'analyst')


if __name__ == '__main__':
    unittest.main()
