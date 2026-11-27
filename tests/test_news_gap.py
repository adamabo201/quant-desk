"""The NVDA story of 2026-11-08 (#news-gap): a Sunday-evening governance story about a big name must reach the desk's
news, its ranked top news and the brief's sources on Monday morning, with no price move to carry it. Recorded Alpaca
headlines (tests/fixtures/alpaca/news_nvda_2026-11-08.json); no network."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk import intel, regime
from lab.core import activity
from ops.jobs import desk_brief

FIXTURE = json.loads((Path(__file__).parent / 'fixtures' / 'alpaca' / 'news_nvda_2026-11-08.json').read_text(encoding='utf-8'))
NVDA = FIXTURE['news']
AFFAIR = 'Nvidia’s Huang Admits Affair With Suspected Chinese Spy, Board Will Investigate'
SUNDAY_2200 = datetime(2026, 11, 8, 22, 0, tzinfo=timezone.utc)
MONDAY_0730 = datetime(2026, 11, 9, 7, 30, tzinfo=timezone.utc)   # the 07:30 brief, before the pre-market
MONDAY_1445 = datetime(2026, 11, 9, 14, 45, tzinfo=timezone.utc)  # desk_ideas, 09:45 ET
FRIDAY_CLOSE = datetime(2026, 11, 6, 21, 0, tzinfo=timezone.utc)  # 16:00 ET


def story(n: dict) -> dict:
    return {'headline': n['headline'], 'source': n['source'], 'at': n['created_at'], 'symbols': n['symbols'], 'url': n['url']}


def filler(k: int, at: str) -> dict:
    """A Monday story about a small name: the market-wide feed's volume."""
    return {'id': 900000 + k, 'created_at': at, 'headline': f'Smallco {k} Announces Product Update', 'source': 'benzinga',
            'symbols': [f'SMC{k}'], 'url': f'https://example.com/{k}'}


class Classifier(unittest.TestCase):
    def test_the_nvda_governance_headlines_are_market_moving(self):
        # before: (None, 1) for the affair and spy-scare headlines; the board statements only 'legal' 2
        for n in NVDA:
            if any(w in n['headline'] for w in ('Affair', 'Spy Scare', 'Independent Investigation')):
                self.assertEqual(intel.classify(n['headline']), ('governance', 3), n['headline'])

    def test_governance_words_need_their_event_not_a_bare_word(self):
        for h in ('SPY Sees Record Outflows As Investors Rotate', 'Visa Launches AI Fraud Detection Tool For Banks',
                  'Foreign Affairs Ministers Meet On Trade', 'NVIDIA, Rebellions And SK Telecom Collaborate On Korea’s '
                  'Sovereign AI Infrastructure', 'Spy Family Season 3 Tops Streaming Charts'):
            self.assertNotEqual(intel.classify(h)[0], 'governance', h)
        self.assertEqual(intel.classify('Regulators Investigate Bank Fees'), ('legal', 2))  # the verb, not only the noun

    def test_a_listicle_with_a_scandal_word_stays_below_the_floor(self):
        n = {'headline': '3 Stocks To Buy Despite The Nvidia Spy Scandal', 'source': 'benzinga', 'symbols': ['NVDA'],
             'at': '2026-11-09T06:00:00Z'}
        self.assertLess(regime.news_score(n, set(), {}, now=MONDAY_0730)[0], 4)

    def test_a_big_name_governance_story_clears_the_floor_without_a_move(self):
        n = story(next(x for x in NVDA if x['headline'] == AFFAIR))
        score, why = regime.news_score(n, set(), {}, now=SUNDAY_2200)
        self.assertGreaterEqual(score, 4)  # before: 1 (big name only), dropped by top_news
        self.assertIn('governance', why)
        rows = regime.top_news({'at': SUNDAY_2200.isoformat(), 'news': [n]}, set(), now=SUNDAY_2200)
        self.assertEqual([r['headline'] for r in rows], [AFFAIR])


class Window(unittest.TestCase):
    def test_the_window_reaches_back_to_the_last_close(self):
        # before: now - 6 h, so a Sunday 21:20 story was gone by the Monday 07:30 brief
        for now in (SUNDAY_2200, MONDAY_0730, MONDAY_1445):
            self.assertEqual(intel.news_since(now), FRIDAY_CLOSE, now)
        tue_1500 = datetime(2026, 11, 10, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(intel.news_since(tue_1500), datetime(2026, 11, 9, 21, 0, tzinfo=timezone.utc))
        tue_2300 = datetime(2026, 11, 10, 23, 0, tzinfo=timezone.utc)  # two hours after the close: the 6 h floor
        self.assertEqual(intel.news_since(tue_2300), datetime(2026, 11, 10, 17, 0, tzinfo=timezone.utc))
        after_thanksgiving = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)  # Fri 27th closed at 13:00 ET
        self.assertEqual(intel.news_since(after_thanksgiving), datetime(2026, 11, 27, 18, 0, tzinfo=timezone.utc))

    def test_pages_follow_the_token_up_to_the_cap_and_say_when_cut(self):
        pages = [{'news': [filler(1, 'x')], 'next_page_token': 'a'}, {'news': [filler(2, 'x')], 'next_page_token': 'b'},
                 {'news': [filler(3, 'x')], 'next_page_token': None}]
        calls = []

        def fake(url, headers=None, timeout=20):
            calls.append(url)
            return pages[len(calls) - 1]
        with patch.object(intel, '_get', fake):
            items, cut = intel.news_pages({}, FRIDAY_CLOSE, 2, ['NVDA', 'AAPL'])
        self.assertEqual(([n['id'] for n in items], cut), ([900001, 900002], True))
        self.assertIn('symbols=NVDA%2CAAPL', calls[0])
        self.assertIn('page_token=a', calls[1])
        calls.clear()
        with patch.object(intel, '_get', fake):
            calls.append('skip')  # serve pages[1:]
            items, cut = intel.news_pages({}, FRIDAY_CLOSE, 4)
        self.assertEqual(([n['id'] for n in items], cut), ([900002, 900003], False))

    def test_a_failed_read_raises_never_an_empty_list(self):
        with patch.object(intel, '_get', side_effect=OSError('down')), self.assertRaises(OSError):
            intel.news_pages({}, FRIDAY_CLOSE, 2)


class Run(unittest.TestCase):
    """``intel.run`` on Monday 07:30 UTC: 50 market-wide Monday stories fill the old single page; NVDA's own stories come
    from the held-and-big-names feed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.urls = []
        for p in (patch.object(intel, '_alpaca_headers', return_value={'k': 'v'}), patch.object(intel, 'CACHE', Path(tmp.name)),
                  patch.object(intel, 'listings', return_value=(None, None)), patch.object(intel, 'calendar', return_value=[]),
                  patch.object(intel, 'average_volumes', lambda syms, today, key, **k: {}),
                  patch.object(intel, 'big_names', return_value=[]), patch.object(activity, 'LOG', Path(tmp.name) / 'a.jsonl'),
                  patch.object(intel, '_get', self.fake_get)):
            p.start()
            self.addCleanup(p.stop)
        self.watch_down = False

    def fake_get(self, url, headers=None, timeout=20):
        self.urls.append(url)
        if '/v1beta1/news' not in url:
            raise OSError('not served in this test')
        if 'symbols=' in url:
            if self.watch_down:
                raise OSError('down')
            return {'news': [n for n in NVDA if n['created_at'] <= '2026-11-09T07:30:00Z'], 'next_page_token': None}
        if 'page_token=' in url:
            return {'news': [filler(50 + k, '2026-11-09T05:00:00Z') for k in range(50)], 'next_page_token': None}
        return {'news': [filler(k, '2026-11-09T07:00:00Z') for k in range(50)], 'next_page_token': 'p2'}

    def test_monday_morning_serves_the_sunday_story(self):
        out = intel.run([], now=MONDAY_0730)
        self.assertIn('start=2026-11-06T21%3A00%3A00Z', next(u for u in self.urls if '/news' in u))
        affair = next(r for r in out['news'] if r['headline'] == AFFAIR)
        self.assertEqual((affair['category'], affair['importance']), ('governance', 3))
        self.assertEqual(out['news_window'], {'start': FRIDAY_CLOSE.isoformat(timespec='seconds'), 'market_items': 100,
                                              'market_truncated': False, 'watch_items': 6, 'watch_truncated': False,
                                              'mover_items': None, 'mover_truncated': None})
        self.assertLessEqual(len(out['news']), intel.NEWS_KEEP + intel.NEWS_KEEP_OLDER)
        top = regime.top_news(out, set(), now=MONDAY_0730)
        self.assertIn(AFFAIR, [r['headline'] for r in top])
        sources = desk_brief.digest({'intel': out}, None, MONDAY_0730)['sources']
        self.assertIn(AFFAIR, [s['headline'] for s in sources])  # the brief and desk_ideas cite it

    def test_a_failed_watch_feed_is_named_and_the_market_feed_still_serves(self):
        self.watch_down = True
        out = intel.run([], now=MONDAY_0730)
        self.assertEqual(out['news_watch_error'], 'OSError')
        self.assertEqual(out['news_window']['watch_items'], None)
        self.assertEqual(len(out['news']), intel.NEWS_KEEP)


class MoverNews(unittest.TestCase):
    """#3060: the market-wide feed is cut at ``NEWS_PAGES`` pages in every window (42 of 42 replayed, 2026-11). A replay
    of such a window: 200 newer small-name stories crowd out the morning story of the day's most-active name, which is
    neither held nor a big name, so only the movers' own feed brings it."""
    STORY = {'id': 777, 'created_at': '2026-11-09T12:10:00Z', 'headline': 'Moverco Wins FDA Approval For Lead Drug',
             'source': 'benzinga', 'symbols': ['MOVR'], 'url': 'https://example.com/movr'}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.urls = []
        self.movers_down = False
        for p in (patch.object(intel, '_alpaca_headers', return_value={'k': 'v'}), patch.object(intel, 'CACHE', Path(tmp.name)),
                  patch.object(intel, 'listings', return_value=(None, None)), patch.object(intel, 'calendar', return_value=[]),
                  patch.object(intel, 'average_volumes', lambda syms, today, key, **k: {s: 5e7 for s in syms}),
                  patch.object(intel, 'big_names', return_value=[]), patch.object(activity, 'LOG', Path(tmp.name) / 'a.jsonl'),
                  patch.object(intel, '_get', self.fake_get)):
            p.start()
            self.addCleanup(p.stop)

    def fake_get(self, url, headers=None, timeout=20):
        self.urls.append(url)
        if 'screener/stocks/movers' in url:
            return {'gainers': [], 'losers': []}
        if 'most-actives' in url:
            return {'most_actives': [{'symbol': 'MOVR', 'volume': 9e7, 'trade_count': 4e5}]}
        if '/v2/stocks/snapshots' in url:
            return {'MOVR': {'latestTrade': {'p': 42.0, 't': '2026-11-09T14:44:00Z'}, 'prevDailyBar': {'c': 30.0},
                             'dailyBar': {'o': 38.0, 'c': 42.0, 'v': 9e6, 't': '2026-11-09T05:00:00Z'}}}
        if '/v1beta1/news' not in url:
            raise OSError('not served in this test')
        if 'symbols=MOVR' in url:
            if self.movers_down:
                raise OSError('down')
            return {'news': [self.STORY], 'next_page_token': None}
        if 'symbols=' in url:
            return {'news': [], 'next_page_token': None}
        page = len([u for u in self.urls if '/v1beta1/news' in u and 'symbols=' not in u])
        return {'news': [filler(100 * page + k, '2026-11-09T14:30:00Z') for k in range(50)], 'next_page_token': f'p{page}'}

    def test_the_most_active_names_story_is_served_from_a_cut_window(self):
        out = intel.run([], now=MONDAY_1445)
        self.assertEqual([r['symbol'] for r in out['actives']], ['MOVR'])
        self.assertEqual((out['news_window']['market_items'], out['news_window']['market_truncated']), (200, True))
        self.assertEqual((out['news_window']['mover_items'], out['news_window']['mover_truncated']), (1, False))
        self.assertIn(self.STORY['headline'], [r['headline'] for r in out['news']])  # before: crowded out
        self.assertEqual(sum('/v1beta1/news' in u and 'symbols=MOVR' in u for u in self.urls), 1)

    def test_a_failed_movers_feed_is_named_and_the_rest_still_serves(self):
        self.movers_down = True
        out = intel.run([], now=MONDAY_1445)
        self.assertEqual((out['news_movers_error'], out['news_window']['mover_items']), ('OSError', None))
        self.assertEqual(len(out['news']), intel.NEWS_KEEP)

    def test_keep_news_keeps_each_movers_newest_story_once(self):
        rows = [{'headline': f'f{k}', 'symbols': [f'SMC{k}'], 'importance': 1} for k in range(intel.NEWS_KEEP)]
        rows += [{'headline': 'movr new', 'symbols': ['MOVR'], 'importance': 1},
                 {'headline': 'movr old', 'symbols': ['MOVR'], 'importance': 1},
                 {'headline': 'other', 'symbols': ['ZZZ'], 'importance': 1}]
        kept = intel._keep_news(rows, {'MOVR'})
        self.assertEqual([r['headline'] for r in kept[intel.NEWS_KEEP:]], ['movr new'])
        self.assertEqual(len(intel._keep_news(rows)), intel.NEWS_KEEP)


class RankNews(unittest.TestCase):
    def test_a_notable_big_name_story_outranks_newer_routine_ones(self):
        rows = [{'headline': f'Apple story {k}', 'symbols': ['AAPL'], 'importance': 1} for k in range(20)]
        rows.append({'headline': AFFAIR, 'symbols': ['NVDA'], 'importance': 3})
        self.assertEqual(desk_brief.rank_news(rows, set())[0]['headline'], AFFAIR)
        held = [{'headline': 'we hold this', 'symbols': ['SPY'], 'importance': 1}]
        self.assertEqual(desk_brief.rank_news(rows + held, {'SPY'})[0]['headline'], 'we hold this')  # held stays first


if __name__ == '__main__':
    unittest.main()
