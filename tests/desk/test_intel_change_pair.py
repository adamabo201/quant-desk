"""What a mover's ``change_pct`` measures (#230, movers freshness): ``lab.desk.intel.change_pair`` names the reference bar and
its session, the price observation and its session, the pair's basis and whether it is the pair the collection time's
NY session phase calls for. Snapshots are synthetic Alpaca shapes (``latestTrade``, ``prevDailyBar``); dates are 2026
sessions from ``lab.calendars.nyse`` (Labor Day 2026-09-07, Thanksgiving 2026-11-26, the 13:00 close on 2026-11-27)."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.desk import intel


def ny(stamp: str) -> datetime:
    """A New York wall-clock time ('YYYY-MM-DD HH:MM[:SS]') as an aware UTC datetime."""
    return datetime.fromisoformat(stamp).replace(tzinfo=intel.NY).astimezone(timezone.utc)


def z(stamp: str) -> str:
    """The same time as Alpaca writes it (RFC 3339, UTC, nanoseconds)."""
    return ny(stamp).strftime('%Y-%m-%dT%H:%M:%S.123456789Z')


def bar(day: str) -> str:
    """A daily bar's timestamp: Alpaca stamps 00:00 New York."""
    return ny(day + ' 00:00').strftime('%Y-%m-%dT%H:%M:%SZ')


def snap(trade_at: str | None, ref_day: str | None, price=101.0, close=100.0) -> dict:
    out = {}
    if trade_at is not None:
        out['latestTrade'] = {'p': price, 't': z(trade_at)}
    if ref_day is not None:
        out['prevDailyBar'] = {'c': close, 't': bar(ref_day)}
    return out


class ChangePair(unittest.TestCase):
    def pair(self, now: str, trade_at: str | None, ref_day: str | None, **kw) -> dict:
        row = intel.change_pair(snap(trade_at, ref_day, **kw), ny(now))
        self.assertEqual(tuple(row), intel.CHANGE_PAIR_FIELDS)
        self.assertIn(row['change_basis'], intel.CHANGE_BASES)
        self.assertIn(row['pair_status'], intel.PAIR_STATUSES)
        return row

    def verdict(self, now, trade_at, ref_day, **kw):
        row = self.pair(now, trade_at, ref_day, **kw)
        return row['session_phase'], row['expected_session'], row['change_basis'], row['pair_status']

    def test_regular_session_against_the_prior_days_close(self):
        row = self.pair('2026-09-25 12:30', '2026-09-25 12:29:58', '2026-09-24')
        self.assertEqual(row, {
            'ref_at': '2026-09-24T04:00:00+00:00', 'ref_session': '2026-09-24', 'ref_close': 100.0,
            'price_at': '2026-09-25T16:29:58.123456+00:00', 'price_session': '2026-09-25', 'price_segment': 'regular',
            'change_basis': 'session_vs_prior_close', 'pair_status': 'valid', 'session_phase': 'regular',
            'expected_session': '2026-09-25', 'collected_at': '2026-09-25T16:30:00+00:00'})
        # the reported bug: a reference two sessions back is yesterday's move plus today's, never today's alone
        self.assertEqual(self.verdict('2026-09-25 12:30', '2026-09-25 12:29', '2026-09-23'),
                         ('regular', '2026-09-25', 'stale', 'stale_reference'))
        # no trade since the open: a coherent pair, but it is yesterday's session move
        row = self.pair('2026-09-25 12:30', '2026-09-24 15:59', '2026-09-23')
        self.assertEqual((row['change_basis'], row['pair_status'], row['price_session']),
                         ('session_vs_prior_close', 'stale_price', '2026-09-24'))
        # a pre-market trade is not the session's move once the session is open
        self.assertEqual(self.verdict('2026-09-25 12:30', '2026-09-25 09:10', '2026-09-24')[2:],
                         ('premarket_vs_prior_close', 'stale_price'))

    def test_pre_market(self):
        self.assertEqual(self.verdict('2026-09-25 08:00', '2026-09-25 07:55', '2026-09-24'),
                         ('pre', '2026-09-25', 'premarket_vs_prior_close', 'valid'))
        # the snapshot's daily bar has not rolled: prevDailyBar is Wednesday's, so the pair holds Thursday's move
        self.assertEqual(self.verdict('2026-09-25 08:00', '2026-09-25 07:55', '2026-09-23')[2:], ('stale', 'stale_reference'))
        # no pre-market trade yet: last night's after-hours trade against Wednesday is Thursday's move, not Friday's
        row = self.pair('2026-09-25 08:00', '2026-09-24 19:30', '2026-09-23')
        self.assertEqual((row['change_basis'], row['pair_status'], row['price_session'], row['price_segment']),
                         ('postmarket_vs_prior_close', 'stale_price', '2026-09-24', 'after'))
        self.assertEqual(self.verdict('2026-09-25 08:00', '2026-09-24 19:30', '2026-09-24')[2:],
                         ('postmarket_vs_session_close', 'stale_price'))
        # before 04:00 the market is closed and Thursday is the last session: the same pair is current
        self.assertEqual(self.verdict('2026-09-25 03:00', '2026-09-24 19:30', '2026-09-23'),
                         ('closed', '2026-09-24', 'postmarket_vs_prior_close', 'valid'))

    def test_post_market(self):
        self.assertEqual(self.verdict('2026-09-25 17:00', '2026-09-25 16:45', '2026-09-24'),
                         ('after', '2026-09-25', 'postmarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-25 17:00', '2026-09-25 15:59:59', '2026-09-24')[2:],
                         ('session_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-25 17:00', '2026-09-25 16:45', '2026-09-25')[2:],
                         ('postmarket_vs_session_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-25 21:00', '2026-09-25 19:59', '2026-09-24'),
                         ('closed', '2026-09-25', 'postmarket_vs_prior_close', 'valid'))

    def test_weekend(self):
        sunday = '2026-09-27 09:26'  # the last session is Friday 2026-09-25
        self.assertEqual(self.verdict(sunday, '2026-09-25 19:59', '2026-09-24'),
                         ('closed', '2026-09-25', 'postmarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict(sunday, '2026-09-25 15:59', '2026-09-24')[2:], ('session_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict(sunday, '2026-09-25 19:59', '2026-09-23')[2:], ('stale', 'stale_reference'))
        # Monday pre-market: Friday's move is not Monday's, whichever pair the snapshot still holds
        monday = '2026-09-28 08:00'
        self.assertEqual(self.verdict(monday, '2026-09-28 07:50', '2026-09-25'),
                         ('pre', '2026-09-28', 'premarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict(monday, '2026-09-28 07:50', '2026-09-24')[2:], ('stale', 'stale_reference'))
        self.assertEqual(self.verdict(monday, '2026-09-25 19:59', '2026-09-24')[2:], ('postmarket_vs_prior_close', 'stale_price'))
        # a trade stamped on a weekend belongs to no session
        self.assertEqual(self.verdict(sunday, '2026-09-26 11:00', '2026-09-24')[2:], ('unknown', 'invalid_price'))

    def test_nyse_holiday(self):
        labor_day = '2026-09-07 12:30'  # closed all day; the last session is Friday 2026-09-04
        self.assertEqual(self.verdict(labor_day, '2026-09-04 15:59', '2026-09-03'),
                         ('closed', '2026-09-04', 'session_vs_prior_close', 'valid'))
        # Tuesday's prior close is Friday's, not the holiday's
        self.assertEqual(self.verdict('2026-09-08 08:00', '2026-09-08 07:50', '2026-09-04'),
                         ('pre', '2026-09-08', 'premarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-08 10:00', '2026-09-08 09:59', '2026-09-03')[2:], ('stale', 'stale_reference'))
        # a daily bar dated on the holiday is not a session's close
        self.assertEqual(self.verdict('2026-09-08 10:00', '2026-09-08 09:59', '2026-09-07')[2:], ('unknown', 'invalid_reference'))

    def test_early_close(self):
        # 2026-11-27 closes at 13:00 ET after Thanksgiving (2026-11-26): 14:00 is after hours, 13:30 is an after-hours
        # trade, and the prior close is Wednesday 2026-11-25
        self.assertEqual(self.verdict('2026-11-27 14:00', '2026-11-27 12:59', '2026-11-25'),
                         ('after', '2026-11-27', 'session_vs_prior_close', 'valid'))
        row = self.pair('2026-11-27 14:00', '2026-11-27 13:30', '2026-11-25')
        self.assertEqual((row['price_segment'], row['change_basis'], row['pair_status']), ('after', 'postmarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-11-27 12:00', '2026-11-27 11:59', '2026-11-25')[0], 'regular')
        self.assertEqual(self.verdict('2026-11-27 17:30', '2026-11-27 16:59', '2026-11-25'),
                         ('closed', '2026-11-27', 'postmarket_vs_prior_close', 'valid'))
        # an after-hours pair against the early close itself: the close is 13:00, so 12:59 predates it
        self.assertEqual(self.verdict('2026-11-27 14:00', '2026-11-27 13:30', '2026-11-27')[2:], ('postmarket_vs_session_close', 'valid'))
        self.assertEqual(self.verdict('2026-11-27 14:00', '2026-11-27 12:59', '2026-11-27')[2:], ('stale', 'price_before_reference'))

    def test_missing_prev_daily_bar(self):
        row = self.pair('2026-09-25 12:30', '2026-09-25 12:29', None)
        self.assertEqual((row['ref_at'], row['ref_session'], row['ref_close'], row['change_basis'], row['pair_status']),
                         (None, None, None, 'unknown', 'missing_reference'))
        self.assertEqual(row['price_session'], '2026-09-25')  # what is known is still served
        # a close without a timestamp computes a change_pct (unchanged) that nothing can place in a session
        undated = intel.change_pair({'latestTrade': {'p': 101.0, 't': z('2026-09-25 12:29')}, 'prevDailyBar': {'c': 100.0}},
                                    ny('2026-09-25 12:30'))
        self.assertEqual((undated['ref_close'], undated['pair_status']), (100.0, 'missing_reference'))
        self.assertEqual(self.verdict('2026-09-25 12:30', '2026-09-25 12:29', '2026-09-24', close=0)[3], 'missing_reference')
        # and no latest trade (or one without a time): nothing observed
        self.assertEqual(self.verdict('2026-09-25 12:30', None, '2026-09-24')[2:], ('unknown', 'missing_price'))
        nameless = intel.change_pair({'latestTrade': {'p': 101.0}, 'prevDailyBar': {'c': 100.0, 't': bar('2026-09-24')}},
                                     ny('2026-09-25 12:30'))
        self.assertEqual(nameless['pair_status'], 'missing_price')
        self.assertEqual(intel.change_pair({}, ny('2026-09-25 12:30'))['pair_status'], 'missing_price')

    def test_observation_older_than_the_reference(self):
        row = self.pair('2026-09-25 12:30', '2026-09-22 15:00', '2026-09-24')
        self.assertEqual((row['price_session'], row['ref_session'], row['change_basis'], row['pair_status']),
                         ('2026-09-22', '2026-09-24', 'stale', 'price_before_reference'))
        # a trade in the reference session's own regular hours predates its close
        self.assertEqual(self.verdict('2026-09-25 12:30', '2026-09-24 15:00', '2026-09-24')[3], 'price_before_reference')

    def test_clock_and_calendar_edges(self):
        # a trade a few seconds past the collection clock (the snapshot is read after the clock is taken) is current
        self.assertEqual(self.verdict('2026-09-25 09:29:58', '2026-09-25 09:30:01', '2026-09-24')[2:],
                         ('session_vs_prior_close', 'valid'))
        # one stamped well past it is not a real observation
        self.assertEqual(self.verdict('2026-09-25 12:30', '2026-09-25 13:30', '2026-09-24')[2:], ('unknown', 'invalid_price'))
        # outside the calendar's years no session can be checked
        self.assertEqual(self.verdict('2028-03-01 12:30', '2028-03-01 12:29', '2028-02-29')[2:], ('unknown', 'outside_calendar'))
        for bad in ('yesterday', '2026-09-25T12:29:00', 12345, '0001-01-01T00:00:00Z'):  # unparseable, naive, not text, overflow
            row = intel.change_pair({'latestTrade': {'p': 1.0, 't': bad}, 'prevDailyBar': {'c': 1.0, 't': bar('2026-09-24')}},
                                    ny('2026-09-25 12:30'))
            self.assertEqual((row['price_at'], row['pair_status']), (None, 'missing_price'))

    def test_a_price_from_a_later_session_is_never_valid_for_the_expected_one(self):
        """Astra's RISK BLOCK on #499 (comment 5875117826): the clock tolerance reaches across a session boundary. A trade
        that belongs to a session after ``expected_session`` is that later session's move, not the expected one's."""
        # the exact case: collected Monday 03:59 ET (closed; Friday is the last session), a trade at 04:01 ET
        row = self.pair('2026-09-28 03:59', '2026-09-28 04:01', '2026-09-25')
        self.assertEqual((row['session_phase'], row['expected_session'], row['price_session'], row['change_basis'],
                          row['pair_status']), ('closed', '2026-09-25', '2026-09-28', 'premarket_vs_prior_close',
                                                'price_after_expected'))
        # mid-week, and after a holiday (Labor Day 2026-09-07; Thanksgiving 2026-11-26)
        self.assertEqual(self.verdict('2026-09-23 03:59', '2026-09-23 04:01', '2026-09-22'),
                         ('closed', '2026-09-22', 'premarket_vs_prior_close', 'price_after_expected'))
        self.assertEqual(self.verdict('2026-09-08 03:59', '2026-09-08 04:01', '2026-09-04'),
                         ('closed', '2026-09-04', 'premarket_vs_prior_close', 'price_after_expected'))
        self.assertEqual(self.verdict('2026-11-27 03:59', '2026-11-27 04:01', '2026-11-25'),
                         ('closed', '2026-11-25', 'premarket_vs_prior_close', 'price_after_expected'))
        # across midnight: a session's evening against the next session's first trade
        self.assertEqual(self.verdict('2026-09-24 23:58', '2026-09-25 00:01', '2026-09-24'),
                         ('closed', '2026-09-24', 'premarket_vs_prior_close', 'price_after_expected'))
        # the mirror into a weekend or a holiday: a trade stamped on a closed day belongs to no session at all
        self.assertEqual(self.verdict('2026-09-25 23:58', '2026-09-26 00:01', '2026-09-24')[2:], ('unknown', 'invalid_price'))
        self.assertEqual(self.verdict('2026-11-25 23:58', '2026-11-26 00:01', '2026-11-24')[2:], ('unknown', 'invalid_price'))
        # once the clock reaches 04:00 the same trade is the current session's pre-market move
        self.assertEqual(self.verdict('2026-09-28 04:00', '2026-09-28 04:01', '2026-09-25'),
                         ('pre', '2026-09-28', 'premarket_vs_prior_close', 'valid'))
        # the tolerance within one session still holds: pre-market clock, regular-session trade, both Friday's
        self.assertEqual(self.verdict('2026-09-25 09:29:58', '2026-09-25 09:30:01', '2026-09-24'),
                         ('pre', '2026-09-25', 'session_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-25 15:58', '2026-09-25 16:02', '2026-09-24'),  # regular clock, after-hours trade
                         ('regular', '2026-09-25', 'postmarket_vs_prior_close', 'valid'))
        self.assertEqual(self.verdict('2026-09-25 03:57', '2026-09-24 23:59', '2026-09-23'),  # same session, before midnight
                         ('closed', '2026-09-24', 'postmarket_vs_prior_close', 'valid'))
        # and the original change is served as it is: the helper never touches change_pct
        self.assertNotIn('change_pct', row)

    def test_screener_rows_are_unverifiable(self):
        row = intel.unverified_pair(ny('2026-09-25 08:00'))
        self.assertEqual(tuple(row), intel.CHANGE_PAIR_FIELDS)
        self.assertEqual({k: v for k, v in row.items() if v is not None},
                         {'change_basis': 'unknown', 'pair_status': 'unverifiable', 'session_phase': 'pre',
                          'expected_session': '2026-09-25', 'collected_at': '2026-09-25T12:00:00+00:00'})

    def test_session_phase_follows_the_nyse_calendar(self):
        cases = {'2026-09-25 03:59': ('closed', '2026-09-24'), '2026-09-25 04:00': ('pre', '2026-09-25'),
                 '2026-09-25 09:30': ('regular', '2026-09-25'), '2026-09-25 16:00': ('after', '2026-09-25'),
                 '2026-09-25 20:00': ('closed', '2026-09-25'), '2026-09-26 12:00': ('closed', '2026-09-25'),
                 '2026-09-07 12:00': ('closed', '2026-09-04'), '2026-11-27 13:00': ('after', '2026-11-27'),
                 '2026-11-27 17:00': ('closed', '2026-11-27'), '2026-11-26 10:00': ('closed', '2026-11-25')}
        for now, want in cases.items():
            phase, d = intel.session_phase(ny(now))
            self.assertEqual((phase, d.isoformat()), want, now)


# ------------------------------------------------------------------ the story beside a mover (critique round 1, rank 23)
COLLECTED = '2026-10-07 16:28'  # the reviewed payload's collection time (20:28Z), the evening of the 2026-10-07 session


def mover(symbol: str, change: float, trade_at: str = '2026-10-07 15:59:55', ref_day: str | None = '2026-10-06') -> dict:
    """A big_names row as ``intel.big_names`` serves it: the reviewed change, with the pair its snapshot times give."""
    pair = intel.change_pair(snap(trade_at, ref_day, price=100 * (1 + change / 100), close=100.0), ny(COLLECTED))
    return {'symbol': symbol, 'price': 100 * (1 + change / 100), 'change_pct': change, 'volume_pace': None,
            'pace_basis': None, 'bar_date': '2026-10-07', 'as_of': None, **pair}


def story(headline: str, symbols: list[str], at: str) -> dict:
    """A news item as ``intel.run`` serves it (``at`` = Alpaca's created_at; ``at`` here is New York time)."""
    return {'id': 1, 'at': ny(at).strftime('%Y-%m-%dT%H:%M:%SZ'), 'headline': headline, 'symbols': symbols,
            'source': 'benzinga', 'url': 'https://example.com/' + symbols[0].lower()}


class MoverStories(unittest.TestCase):
    def setUp(self):
        self.fetched, self.calls = {}, []
        for p in (patch.dict(intel._STORIES, clear=True), patch.object(intel, '_get', self.fake_get)):
            p.start()
            self.addCleanup(p.stop)

    def fake_get(self, url, headers=None, timeout=20):
        self.assertIn('/v1beta1/news?', url)
        self.calls.append(url)
        symbol = url.split('symbols=')[1].split('&')[0]
        if isinstance(self.fetched.get(symbol), Exception):
            raise self.fetched[symbol]
        return {'news': [{**n, 'created_at': n['at']} for n in self.fetched.get(symbol, [])]}

    def served(self, rows: list[dict], news: list[dict]) -> dict:
        out = {r['symbol']: r for r in intel.standouts({}, ny(COLLECTED), set(), news, rows)}
        for r in out.values():
            self.assertIn(r['story_status'], intel.STORY_STATUSES)
            self.assertEqual(r['story'] is None, r['story_status'] != intel.STORY_FOUND)
            self.assertEqual((r['headline'], r['headline_url']),
                             (r['story']['headline'], r['story']['url']) if r['story'] else (None, None))
        return out

    def test_the_reviewed_stories_that_contradict_or_explain_nothing_are_refused(self):
        rows = [mover('CRWD', -4.84), mover('PANW', -3.44), mover('MU', 3.95, trade_at='2026-10-07 16:27:15'),
                mover('LLY', 2.68), mover('CAT', -5.78), mover('SMCI', 3.43)]
        news = [story("Palo Alto Networks Stock Reaches New Highs: What's Happening?", ['PANW', 'CRWD'], '2026-10-07 11:00'),
                story('Micron Stock Falls Amid Chip-Sector Slump as Taiwan Union Votes 99% for Strike Authorization', ['MU'],
                      '2026-10-07 10:30'),
                story('Morgan Stanley Maintains Overweight on Eli Lilly, Raises Price Target to $1430', ['LLY'], '2026-10-07 09:00'),
                story('Caterpillar Stock Drops as FTC and USDA Seek Comments', ['CAT'], '2026-10-07 12:00'),
                story('Why Is Super Micro Computer Stock Trading Higher Today?', ['SMCI'], '2026-10-07 13:00')]
        out = self.served(rows, news)
        for s in ('CRWD', 'PANW', 'MU', 'LLY'):  # a fall beside "New Highs", a rise beside "Falls", a kept rating
            self.assertEqual((out[s]['story'], out[s]['story_status'], out[s]['headline']), (None, 'no causal headline found', None), s)
        self.assertEqual(out['CAT']['story'], {'headline': 'Caterpillar Stock Drops as FTC and USDA Seek Comments',
                                               'url': 'https://example.com/cat', 'at': '2026-10-07T16:00:00+00:00',
                                               'source': 'benzinga', 'symbols': ['CAT']})
        self.assertEqual((out['CAT']['story_status'], out['SMCI']['story_status']), ('causal headline', 'causal headline'))
        self.assertEqual(out['SMCI']['headline'], 'Why Is Super Micro Computer Stock Trading Higher Today?')
        # nothing in the run's news explained the four, so each name's own news was read once, from its reference close
        self.assertEqual(sorted(u.split('symbols=')[1].split('&')[0] for u in self.calls), ['CRWD', 'LLY', 'MU', 'PANW'])
        self.assertTrue(all('start=2026-10-06T20%3A00%3A00Z' in u for u in self.calls))  # 16:00 ET on 2026-10-06

    def test_a_story_must_be_published_inside_the_move(self):
        cases = {'2026-10-06 15:00': None,  # before the reference close: an earlier move's news
                 '2026-10-06 16:30': 'causal headline',  # after that close, the evening before the session
                 '2026-10-07 16:05': None}  # after the price's own time (15:59:55)
        for at, want in cases.items():
            intel._STORIES.clear()
            out = self.served([mover('CAT', -5.78)], [story('Caterpillar Stock Drops as FTC and USDA Seek Comments', ['CAT'], at)])
            self.assertEqual(out['CAT']['story_status'], want or 'no causal headline found', at)

    def test_a_story_must_be_about_the_name(self):
        roundup = story('Caterpillar Stock Drops as FTC and USDA Seek Comments', ['CAT', 'DE', 'AGCO', 'CNH'], '2026-10-07 12:00')
        self.assertIsNone(self.served([mover('CAT', -5.78)], [roundup])['CAT']['story'])  # a four-ticker roundup
        other = story('Deere Stock Drops on Farm Outlook', ['DE'], '2026-10-07 12:00')
        self.assertIsNone(self.served([mover('CAT', -5.78)], [other])['CAT']['story'])  # does not tag the name

    def test_the_names_own_news_replaces_a_refused_story(self):
        self.fetched['MU'] = [story('Micron Stock Falls Amid Chip-Sector Slump', ['MU'], '2026-10-07 10:30'),
                              story('Micron Shares Jump After Samsung Memory Price Hike Report', ['MU'], '2026-10-07 09:45')]
        out = self.served([mover('MU', 3.95, trade_at='2026-10-07 16:27:15')],
                          [story('Micron Stock Falls Amid Chip-Sector Slump', ['MU'], '2026-10-07 10:30')])
        self.assertEqual((out['MU']['headline'], out['MU']['story_status']),
                         ('Micron Shares Jump After Samsung Memory Price Hike Report', 'causal headline'))

    def test_a_row_without_its_move_window_gets_no_story_and_no_read(self):
        rows = [mover('CAT', -5.78, ref_day=None)]  # no reference bar: the window cannot be placed
        out = self.served(rows, [story('Caterpillar Stock Drops as FTC and USDA Seek Comments', ['CAT'], '2026-10-07 12:00')])
        # nothing was searched, so the row does not claim a search came back empty (critic round 2, minor 3)
        self.assertEqual((out['CAT']['story'], out['CAT']['story_status']), (None, 'move window unknown'))
        self.assertEqual(self.calls, [])

    def test_every_maintains_or_reiterates_note_is_routine(self):
        # critic round 2, major 1: Benzinga's kept-rating notes, whatever the rating is called (LLY +2.68%)
        notes = ['Morgan Stanley Maintains Overweight on Eli Lilly, Raises Price Target to $1430',
                 'Keybanc Maintains Sector Weight on Eli Lilly',
                 'Susquehanna Maintains Positive on Eli Lilly, Raises Price Target to $1200',
                 'Evercore ISI Group Maintains In-Line on Eli Lilly, Raises Price Target to $1000',
                 'Scotiabank Maintains Sector Outperform on Eli Lilly, Raises Price Target to $1100',
                 'Citizens Maintains Market Outperform on Eli Lilly, Maintains $1200 Price Target',
                 'Oppenheimer Maintains Perform on Eli Lilly',
                 'Benchmark Reiterates Speculative Buy on Eli Lilly',
                 'Leerink Partners Maintains Outperform on Eli Lilly, Raises Price Target to $1100']
        for headline in notes:
            intel._STORIES.clear()
            out = self.served([mover('LLY', 2.68)], [story(headline, ['LLY'], '2026-10-07 09:00')])
            self.assertEqual((out['LLY']['story'], out['LLY']['story_status']), (None, 'no causal headline found'), headline)
        out = self.served([mover('LLY', 2.68)], [story('Eli Lilly Shares Jump After Obesity Pill Trial Data', ['LLY'], '2026-10-07 09:00')])
        self.assertEqual(out['LLY']['story_status'], 'causal headline')  # a story that explains the rise still passes

    def test_a_headline_pointing_against_the_move_is_refused(self):
        # critic round 2, minor 2: move verbs and rating changes the first word list missed
        against = [('MU', 3.95, 'Micron Shares Slip As Memory Prices Cool'),
                   ('MU', 3.95, 'Micron Down 4% After Taiwan Union Vote'),
                   ('MU', 3.95, 'Micron Down 12% From Its High'),
                   ('MU', 3.95, 'Micron Dips Ahead Of Earnings'),
                   ('MU', 3.95, 'Micron Sheds 3% As Chip Stocks Cool'),
                   ('MU', 3.95, 'Micron Sags On Memory Glut Worry'),
                   ('MU', 3.95, 'Micron Edges Down In Premarket'),
                   ('MU', 3.95, 'Morgan Stanley Downgrades Micron to Underweight'),
                   ('CRWD', -4.84, 'CrowdStrike Pops On Pentagon Contract'),
                   ('CRWD', -4.84, 'CrowdStrike Up 3% Premarket'),
                   ('CRWD', -4.84, 'CrowdStrike Up 15% This Year'),
                   ('CRWD', -4.84, 'Goldman Sachs Upgrades CrowdStrike to Buy'),
                   ('CRWD', -4.84, 'CrowdStrike Advances As Cyber Names Bid'),
                   ('CRWD', -4.84, 'CrowdStrike Ticks Up After Guidance')]
        for symbol, change, headline in against:
            intel._STORIES.clear()
            out = self.served([mover(symbol, change)], [story(headline, [symbol], '2026-10-07 11:00')])
            self.assertEqual((out[symbol]['story'], out[symbol]['story_status']), (None, 'no causal headline found'), headline)
        along = [('MU', 3.95, 'Morgan Stanley Upgrades Micron to Overweight'),
                 ('MU', 3.95, 'Micron Shares Jump As Investors Buy The Dip'),  # "the dip" is not a move
                 ('CRWD', -4.84, 'CrowdStrike Slips In Advance Of Earnings'),  # "in advance of" is not a move
                 ('CRWD', -4.84, 'Goldman Sachs Downgrades CrowdStrike to Neutral'),
                 ('CRWD', -4.84, 'CrowdStrike Down 5% After Outage Report')]
        for symbol, change, headline in along:
            intel._STORIES.clear()
            out = self.served([mover(symbol, change)], [story(headline, [symbol], '2026-10-07 11:00')])
            self.assertEqual(out[symbol]['story_status'], 'causal headline', headline)

    def test_a_headline_that_names_the_stock_but_neither_a_move_nor_a_cause_is_unexplained(self):
        # the desk analyst, 2026-10-23 07:30: another company's launch, a results-date notice and an app story were
        # served as the causes of INTC, AMAT, MU and META's moves
        weak = [('INTC', -3.1, 'SUNMI Unveils New Smart Terminal Powered by Intel Core Ultra'),
                ('META', 2.2, 'Meta Platforms to Announce Third Quarter 2026 Results'),
                ('META', 2.2, "Meta's Threads Passes 500 Million Monthly Users"),
                ('AMAT', 2.9, 'Applied Materials Schedules Fiscal Fourth Quarter Earnings Call'),
                ('MU', 3.95, 'Micron Technology to Present at the Barclays Global Technology Conference')]
        for symbol, change, headline in weak:
            intel._STORIES.clear()
            out = self.served([mover(symbol, change)], [story(headline, [symbol], '2026-10-07 11:00')])
            self.assertEqual((out[symbol]['story'], out[symbol]['story_status']), (None, 'no causal headline found'), headline)
        causes = [('AMAT', 2.9, 'Applied Materials Wins Large Order From TSMC'),
                  ('INTC', -3.1, 'Intel Faces EU Antitrust Probe Over Chip Rebates'),
                  ('META', 2.2, 'Meta Beats Revenue Estimates on Ad Strength')]
        for symbol, change, headline in causes:
            intel._STORIES.clear()
            out = self.served([mover(symbol, change)], [story(headline, [symbol], '2026-10-07 11:00')])
            self.assertEqual(out[symbol]['story_status'], 'causal headline', headline)

    def test_a_failed_news_read_is_not_an_empty_search(self):
        # critic round 2, minor 3: the name's own news could not be read, so the row says so; the failure is not cached
        self.fetched = {'CAT': TimeoutError('alpaca news read timed out'), 'PANW': TimeoutError('same outage')}
        rows = [mover('CAT', -5.78), mover('PANW', -3.44), mover('SMCI', 3.43)]
        news = [story('Why Is Super Micro Computer Stock Trading Higher Today?', ['SMCI'], '2026-10-07 13:00')]
        out = self.served(rows, news)
        self.assertEqual({s: (r['story'], r['story_status']) for s, r in out.items() if s != 'SMCI'},
                         {'CAT': (None, 'news unavailable'), 'PANW': (None, 'news unavailable')})
        self.assertEqual(out['SMCI']['story_status'], 'causal headline')  # the run's own news still explains its row
        self.assertEqual(len(self.calls), 1)  # after one failed read the cycle reads no further names (one timeout)
        self.fetched = {'CAT': [story('Caterpillar Stock Drops as FTC and USDA Seek Comments', ['CAT'], '2026-10-07 12:00')]}
        again = self.served([mover('CAT', -5.78)], [])  # the next cycle reads again: the failure was not cached
        self.assertEqual((again['CAT']['story_status'], again['CAT']['headline']),
                         ('causal headline', 'Caterpillar Stock Drops as FTC and USDA Seek Comments'))
        self.assertEqual(len(self.calls), 2)
        self.fetched = {}
        empty = self.served([mover('PANW', -3.44)], [])  # a read that works and finds nothing is an empty search
        self.assertEqual(empty['PANW']['story_status'], 'no causal headline found')


if __name__ == '__main__':
    unittest.main()
