"""LLM news labels (lab/data/news_labels.py) and the llm_news_tone strategy: label parsing fails closed, the run resumes
without relabelling, and a headline counts only from the first close after it was published (no look-ahead)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.data import news_labels
from lab.strategies.news import llm_news_tone, llm_tone_daily

ITEMS = [{'id': 1, 'sym': 'AAPL', 'h': 'Apple beats'}, {'id': 2, 'sym': 'MSFT', 'h': 'Microsoft misses'}]


class ParseTest(unittest.TestCase):
    def test_keeps_valid_labels_and_drops_malformed_ones(self):
        raw = json.dumps({'labels': [{'i': 1, 'event': 'earnings', 'dir': 1, 'mat': 3},
                                     {'i': 2, 'event': 'nonsense', 'dir': -1, 'mat': 2},
                                     {'i': 9, 'event': 'other', 'dir': 0, 'mat': 0}]})
        self.assertEqual(news_labels.parse(raw, ITEMS), [{'id': 1, 'event': 'earnings', 'dir': 1, 'mat': 3}])

    def test_prompt_numbers_headlines_with_their_ticker(self):
        self.assertEqual(news_labels.prompt(ITEMS), '1. [AAPL] Apple beats\n2. [MSFT] Microsoft misses')

    def test_label_set_names_the_model_and_prompt_hash(self):
        self.assertEqual(news_labels.label_set('qwen3:14b'), f'qwen3-14b-{news_labels.PROMPT_HASH}')


class RunTest(unittest.TestCase):
    def test_run_labels_once_and_resumes(self):
        news = pd.DataFrame({'id': [1, 2, 3], 't': pd.to_datetime(['2024-01-02T15:00Z'] * 3, utc=True),
                             'n': [1, 1, 2], 'h': ['a', 'b', 'c'], 's': [0.0] * 3})
        calls = []

        def fake(items):
            calls.append([i['id'] for i in items])
            return [{'id': i['id'], 'event': 'other', 'dir': 1, 'mat': 2} for i in items]

        with tempfile.TemporaryDirectory() as tmp, patch.object(news_labels.data_alt, 'ALT', Path(tmp)), \
                patch.object(news_labels.data_alt, 'load_news', return_value=news):
            news_labels.run(['AAPL'], '2024-01', '2024-01', label=fake, workers=1, log=lambda m: None)
            news_labels.run(['AAPL'], '2024-01', '2024-01', label=fake, workers=1, log=lambda m: None)
            labels = news_labels.load_labels(news_labels.label_set())
            manifest = json.loads((news_labels.folder(news_labels.label_set()) / 'manifest.json').read_text())
        self.assertEqual(calls, [[1, 2]])            # id 3 has two tickers; the second run labels nothing
        self.assertEqual(sorted(labels['id']), [1, 2])
        self.assertEqual(manifest['prompt_hash'], news_labels.PROMPT_HASH)
        self.assertEqual(manifest['total'], 2)

    def test_a_failing_batch_is_skipped_and_counted_then_relabelled(self):
        news = pd.DataFrame({'id': [1], 't': pd.to_datetime(['2024-01-02T15:00Z'], utc=True), 'n': [1], 'h': ['a'],
                             's': [0.0]})
        ok = lambda items: [{'id': i['id'], 'event': 'other', 'dir': 1, 'mat': 2} for i in items]  # noqa: E731

        def down(items):
            raise OSError('ollama restarting')

        with tempfile.TemporaryDirectory() as tmp, patch.object(news_labels.data_alt, 'ALT', Path(tmp)),                 patch.object(news_labels.data_alt, 'load_news', return_value=news):
            first = news_labels.run(['AAPL'], '2024-01', '2024-01', label=down, workers=1, log=lambda m: None, pause=0)
            second = news_labels.run(['AAPL'], '2024-01', '2024-01', label=ok, workers=1, log=lambda m: None, pause=0)
        self.assertEqual((first['failed_batches'], first['labelled_now']), (1, 0))
        self.assertEqual((second['failed_batches'], second['labelled_now']), (0, 1))

    def test_a_torn_last_line_from_a_killed_run_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(news_labels.data_alt, 'ALT', Path(tmp)):
            news_labels.folder('s').mkdir(parents=True)
            (news_labels.folder('s') / 'labels.jsonl').write_bytes(
                b'{"id": 1, "event": "other", "dir": 1, "mat": 2}\n{"id": 2, "ev')
            self.assertEqual(news_labels.load_labels('s')['id'].tolist(), [1])

    def test_missing_labels_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(news_labels.data_alt, 'ALT', Path(tmp)):
            with self.assertRaises(FileNotFoundError):
                news_labels.load_labels('none')


class ToneTest(unittest.TestCase):
    def test_headline_counts_from_the_first_close_after_it(self):
        index = pd.DatetimeIndex(['2024-01-02', '2024-01-03', '2024-01-04'])
        art = {'AAPL': pd.DataFrame({'id': [1, 2, 3], 'n': [1, 1, 1],
                                     't': pd.to_datetime(['2024-01-02T20:59Z',    # 15:59 ET: day 1
                                                          '2024-01-02T21:00Z',    # 16:00 ET exactly: day 2
                                                          '2024-01-03T22:00Z'], utc=True)})}  # after close: day 3
        labels = pd.DataFrame({'id': [1, 2, 3], 'event': ['other'] * 3, 'dir': [1, -1, 1], 'mat': [3, 2, 1]})
        tone = llm_tone_daily(art, labels, index, min_materiality=2)
        self.assertEqual(tone['AAPL'].tolist(), [1.0, -1.0, 0.0])  # id 3 is below the materiality cut

    def test_long_only_positions_held_for_hold_days(self):
        index = pd.bdate_range('2024-01-01', periods=6)
        close = pd.DataFrame({'AAPL': 1.0, 'MSFT': 1.0, 'SPY': 1.0}, index=index)
        tone = pd.DataFrame(0.0, index=index, columns=['AAPL', 'MSFT'])
        tone.iloc[1] = [2.0, -1.0]
        w = llm_news_tone({'close': close}, hold=2, max_positions=4, tone=tone)
        np.testing.assert_allclose(w['AAPL'].to_numpy(), [0, .25, .25, 0, 0, 0])
        self.assertEqual(w['MSFT'].abs().sum(), 0.0)


if __name__ == '__main__':
    unittest.main()
