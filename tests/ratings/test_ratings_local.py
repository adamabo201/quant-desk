"""The nightly PC rater (ops/pc/ratings_local.py, #2478), with a fake Ollama, fake bars and a fake route: no network."""
import json
import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ops' / 'pc'))
import ratings_local  # noqa: E402

from lab.ratings import crypto, rater, schema, universe  # noqa: E402

NOW = datetime(2026, 11, 13, 1, 30, tzinfo=timezone.utc)


def bars(symbol):
    n = 300
    closes = [100.0]
    for i in range(1, n):  # about 0.05% a day with a 1% wiggle, so the volatility is real
        closes.append(closes[-1] * (1.0005 + 0.01 * (-1) ** i))
    if symbol == 'SPIKE':
        closes[-1] *= 1.10
    return pd.DataFrame({'close': closes, 'volume': [1e6] * n},
                        index=pd.bdate_range(end='2026-11-12', periods=n))


def answer(**changes):
    doc = {'rating': 'OW', 'conviction': 0.5, 'target_pct': 12, 'thesis': 'Steady gains (px.ret_12m).',
           'bear_case': 'Momentum fades.', 'catalysts': ['Next earnings'], 'street_stance': 'no-coverage',
           'street_reason': '', 'refs': ['px.ret_12m']}
    doc.update(changes)
    return json.dumps(doc)


class Night(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.pushed = []

    def tearDown(self):
        self.tmp.cleanup()

    def run_night(self, chat, **kw):
        defaults = dict(now=NOW, chat=chat, bars=bars, news=lambda symbols, now: [], dates=lambda symbols, now: {},
                        pusher=lambda ratings: self.pushed.extend(ratings) or {'stored': len(ratings)},
                        model='qwen3:14b', folder=self.folder)
        defaults.update(kw)
        return ratings_local.run(**defaults)

    def test_rates_validates_logs_and_pushes(self):
        prompts = []

        def chat(system, user, fmt):
            prompts.append(user)
            self.assertEqual(set(fmt['required']), set(schema.GRAMMAR['required']))
            self.assertIn('px.ret_12m', fmt['properties']['refs']['items']['enum'])  # only this sheet's ids
            return answer()

        summary = self.run_night(chat, only=['AAPL', 'MSFT', 'ETH/USD'])
        self.assertEqual(summary['kept'], 3)
        self.assertEqual({r['symbol'] for r in self.pushed}, {'AAPL', 'MSFT', 'ETH/USD'})
        eth = next(r for r in self.pushed if r['symbol'] == 'ETH/USD')
        self.assertEqual(eth['asset'], 'crypto')
        self.assertEqual(eth['prompt_version'], rater.PROMPT_VERSION)
        for text in prompts:  # the Street block comes after the facts
            self.assertLess(text.index('Facts:'), text.index('Street block'))
        raw = (self.folder / 'ratings_raw.jsonl').read_text().splitlines()
        self.assertEqual([json.loads(line)['status'] for line in raw], ['kept'] * 3)
        self.assertTrue((self.folder / 'state.json').exists())

    def test_refused_and_failed_answers_are_logged_not_pushed(self):
        answers = iter([answer(refs=['px.made_up']), answer(rating='OW', target_pct=1), 'not json'])

        def chat(system, user, fmt):
            text = next(answers, None)
            if text is None:
                raise TimeoutError('ollama')
            return text

        summary = self.run_night(chat, only=['AAPL', 'MSFT', 'NVDA', 'AMZN'])
        self.assertEqual((summary['kept'], summary['refused'], summary['failed']), (0, 3, 1))
        self.assertEqual(self.pushed, [])
        rows = [json.loads(line) for line in (self.folder / 'ratings_raw.jsonl').read_text().splitlines()]
        self.assertIn('not on the fact sheet', rows[0]['reason'])
        self.assertIn('an OW needs a target', rows[1]['reason'])

    def test_dry_run_pushes_nothing(self):
        summary = self.run_night(lambda s, u, f: answer(), only=['AAPL'], dry_run=True)
        self.assertEqual(summary['kept'], 1)
        self.assertEqual(self.pushed, [])
        self.assertFalse((self.folder / 'state.json').exists())

    def test_rotation_covers_the_book_once_a_week(self):
        book = sorted([r['symbol'] for r in universe.load()] + list(crypto.SYMBOLS))
        week = [ratings_local.rotation(book, date(2026, 11, 9 + d)) for d in range(7)]
        self.assertEqual(sorted(s for night in week for s in night), book)
        self.assertLess(max(map(len, week)), 160)

    def test_event_names_join_the_rotation(self):
        rows = [{'symbol': 'SPIKE', 'name': 'Spike', 'sector': '', 'sector_etf': 'SPY'},
                {'symbol': 'CALM', 'name': 'Calm', 'sector': '', 'sector_etf': 'SPY'}]
        since = datetime(2026, 11, 12, tzinfo=timezone.utc)
        spike = rater.sheet_for(rows[0], date(2026, 11, 12), bars, [], [], {})
        calm = rater.sheet_for(rows[1], date(2026, 11, 12), bars, [], [], {})
        self.assertTrue(ratings_local.is_event(spike, since))
        self.assertFalse(ratings_local.is_event(calm, since))
        reported = rater.sheet_for(rows[1], date(2026, 11, 12), bars, [], [],
                                           {'CALM': {'last': '2026-11-12', 'next': None}})
        self.assertTrue(ratings_local.is_event(reported, since))


class Push(unittest.TestCase):
    def test_batches_with_the_bearer_token(self):
        seen = []

        def post(url, body, headers):
            seen.append((url, json.loads(body), headers))
            return {'stored': len(json.loads(body)['ratings']), 'refused': []}

        total = ratings_local.push([{'symbol': f'S{i}'} for i in range(120)], url='https://desk/api/ingest/ratings',
                                   token='t' * 40, post=post)
        self.assertEqual(total, {'stored': 120, 'refused': 0, 'batches': 3})
        self.assertEqual(seen[0][2]['Authorization'], 'Bearer ' + 't' * 40)

    def test_names_its_user_agent(self):
        # The edge answers urllib's default agent with 403, which left production without ratings for days (#3053).
        seen = []
        ratings_local.push([{'symbol': 'S'}], url='https://desk/api/ingest/ratings', token='t' * 40,
                           post=lambda url, body, headers: seen.append(headers) or {'stored': 1, 'refused': []})
        self.assertEqual(seen[0]['User-Agent'], ratings_local.USER_AGENT)
        self.assertNotIn('urllib', ratings_local.USER_AGENT.lower())

    def test_token_from_env_then_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'ingest_token'
            self.assertEqual(ratings_local.ingest_token({}, path), '')
            path.write_text('f' * 40 + '\n')
            self.assertEqual(ratings_local.ingest_token({}, path), 'f' * 40)
            self.assertEqual(ratings_local.ingest_token({'DESK_INGEST_TOKEN': 'e' * 40}, path), 'e' * 40)

    def test_no_token_no_push(self):
        with self.assertRaisesRegex(RuntimeError, 'DESK_INGEST_TOKEN'):
            ratings_local.push([{'symbol': 'A'}], url='https://desk', token='')


class News(unittest.TestCase):
    def test_alpaca_news_rows_and_headline_store(self):
        from unittest import mock
        pages = [{'news': [{'id': 1, 'created_at': '2026-11-12T13:00:00Z', 'headline': 'UBS Upgrades Apple to Buy',
                            'symbols': ['AAPL']}], 'next_page_token': None}]
        with mock.patch('lab.trading.safety.market_data_headers', return_value={'k': 'v'}):
            rows = ratings_local.fetch_news(['AAPL'], NOW, get=lambda url, headers: pages[0])
        self.assertEqual(rows, [{'id': '1', 'at': '2026-11-12T13:00:00Z', 'headline': 'UBS Upgrades Apple to Buy',
                                 'symbols': ['AAPL']}])
        with mock.patch('lab.trading.safety.market_data_headers', return_value=None):
            self.assertEqual(ratings_local.fetch_news(['AAPL'], NOW), [])
        with tempfile.TemporaryDirectory() as tmp:
            old = {'id': '0', 'at': '2025-01-01T00:00:00Z', 'headline': 'old', 'symbols': ['AAPL']}
            kept = ratings_local.store_headlines(rows + [old], Path(tmp), NOW)
            self.assertEqual([r['id'] for r in kept], ['1'])
            again = ratings_local.store_headlines(rows, Path(tmp), NOW)
            self.assertEqual(len(again), 1)


if __name__ == '__main__':
    unittest.main()
