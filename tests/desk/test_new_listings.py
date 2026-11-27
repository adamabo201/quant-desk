"""First-day listings in lab.desk.intel (#3054): on 2026-11-19 ANT, the largest IPO on record, traded all day and the
desk's intel had no row for it. It has no previous daily bar, so its screener row has no change and no volume history,
and ``liquid`` dropped it as thin; the morning's asset list predated it. ``new_listings`` serves it, measured against the
offer price (Nasdaq's IPO calendar) or today's open, never against a prior close. Every request is served by a fake
``_get``; the clock is pinned. The snapshot fixture is hand-built (see its ``_note``); the IPO calendar is recorded."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.calendars import ipos
from lab.core import activity
from lab.desk import intel

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
SNAPS = {k: v for k, v in json.loads((FIXTURES / 'alpaca' / 'snapshots_first_day_2026-11-19.json').read_text()).items()
         if not k.startswith('_')}
IPO_MONTH = json.loads((FIXTURES / 'ipos' / 'nasdaq_ipo_calendar_2026-11.json').read_text())
NOW = datetime(2026, 11, 19, 18, 0, tzinfo=timezone.utc)  # Thursday 13:00 ET, the time production was checked
KEYS = {'ALPACA_STRATEGY_KEY': 'PKTESTSTRAT', 'ALPACA_STRATEGY_SECRET': 'strat-secret', 'MASSIVE_API_KEY': 'm',
        'ALPACA_DATA_KEY': '', 'ALPACA_DATA_SECRET': ''}
ASSETS = [{'symbol': 'SPY', 'exchange': 'ARCA', 'status': 'active', 'tradable': True}]  # read at 10:04 UTC: no ANT yet
ACTIVES = {'most_actives': [{'symbol': 'ANT', 'volume': 2.1e8, 'trade_count': 1.9e6},
                            {'symbol': 'SPY', 'volume': 6.0e7, 'trade_count': 5e5}]}
NEWS = {'news': [{'id': 1, 'headline': 'Anthropic shares open at $111.50 in Nasdaq debut', 'symbols': ['ANT'],
                  'created_at': '2026-11-19T16:40:00Z', 'source': 'benzinga', 'url': 'https://example.test/ant-debut'}]}


class FirstDayListing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.snaps = SNAPS
        self.assets = ASSETS
        self.ipo_on = True
        ipos._CACHE.clear()
        self.addCleanup(ipos._CACHE.clear)
        # SPY has a full volume history; ANT has none (its first session)
        for p in (patch.dict(os.environ, KEYS), patch.object(intel, 'CACHE', Path(self.tmp.name)),
                  patch.dict(intel._ASSETS, clear=True), patch.dict(intel._IEX_AVG, clear=True), patch.dict(intel._STORIES, clear=True),
                  patch.object(intel, 'calendar', return_value=[]), patch.object(activity, 'LOG', Path(self.tmp.name) / 'a.jsonl'),
                  patch.object(intel, 'average_volumes', lambda syms, today, key, **k: {s: 8e7 for s in syms if s != 'ANT'}),
                  patch.object(intel, '_get', self.fake_get), patch.object(ipos, '_fetch', lambda month: IPO_MONTH),
                  patch.object(ipos, 'enabled', lambda: self.ipo_on)):
            p.start()
            self.addCleanup(p.stop)

    def fake_get(self, url, headers=None, timeout=20):
        self.calls.append(url)
        if url == intel.ASSETS_URL:
            return self.assets
        if 'movers' in url:
            return {'gainers': [], 'losers': []}
        if 'most-actives' in url:
            return ACTIVES
        if '/v2/stocks/snapshots' in url:
            syms = url.split('symbols=')[1].split('&')[0].split(',')
            return {s: self.snaps[s] for s in syms if s in self.snaps}
        if '/v2/stocks/bars' in url:
            return {'bars': {}}
        if 'crypto' in url:
            return {'snapshots': {}}
        if 'news' in url:
            return NEWS if 'symbols=ANT' in url or 'symbols=' not in url else {'news': []}
        raise AssertionError(url)

    def test_a_first_day_name_is_served_against_its_offer_price_never_a_prior_close(self):
        out = intel.run([], now=NOW)
        self.assertNotIn('ANT', [r['symbol'] for r in out['actives']])  # still no screener row: it has no history to pair
        self.assertEqual([r['symbol'] for r in out['new_listings']], ['ANT'])
        ant = out['new_listings'][0]
        self.assertNotIn('change_pct', ant)
        self.assertEqual((ant['move_basis'], ant['offer_price'], ant['open'], ant['price']), ('vs offer price', 83.0, 111.5, 118.2))
        self.assertAlmostEqual(ant['move_pct'], (118.2 / 83 - 1) * 100)
        self.assertAlmostEqual(ant['vs_open_pct'], (118.2 / 111.5 - 1) * 100)
        self.assertEqual((ant['name'], ant['exchange'], ant['listing']), ('Anthropic, PBC', 'NASDAQ Global Select', 'not_in_asset_list'))
        self.assertEqual((ant['volume'], ant['volume_basis']), (2.1e8, 'full market, Alpaca most-actives'))
        self.assertEqual((ant['session'], ant['price_at']), ('2026-11-19', '2026-11-19T17:59:41.200000+00:00'))
        self.assertEqual((ant['headline_status'], ant['headline']['url']), ('found', 'https://example.test/ant-debut'))
        self.assertEqual(ant['deal']['deal_usd'], 81.34e9)
        self.assertEqual(out['ipo_calendar']['status'], 'ok')

    def test_without_the_ipo_calendar_the_move_is_against_todays_open(self):
        self.ipo_on = False
        out = intel.run([], now=NOW)
        ant = out['new_listings'][0]
        self.assertEqual((ant['move_basis'], ant['offer_price'], ant['deal']), ("vs today's open", None, None))
        self.assertAlmostEqual(ant['move_pct'], (118.2 / 111.5 - 1) * 100)
        self.assertEqual(out['ipo_calendar']['status'], 'off')

    def test_a_calendar_deal_the_screener_misses_is_read_on_its_own(self):
        with patch.dict(ACTIVES, {'most_actives': [{'symbol': 'SPY', 'volume': 6.0e7, 'trade_count': 5e5}]}):
            out = intel.run([], now=NOW)
        ant = out['new_listings'][0]
        self.assertEqual((ant['symbol'], ant['volume'], ant['volume_basis']), ('ANT', 5200000, 'IEX only, a small share of the market'))
        self.assertTrue(any('symbols=ANT' in u and '/v2/stocks/snapshots' in u for u in self.calls))

    def test_a_name_with_a_prior_close_is_not_a_new_listing(self):
        out = intel.run([], now=NOW)
        self.assertNotIn('SPY', [r['symbol'] for r in out['new_listings']])
        self.assertIn('SPY', [r['symbol'] for r in out['actives']])

    def test_a_thin_unknown_first_day_name_stays_out(self):
        tiny = {'TINY': {**SNAPS['ANT'], 'latestTrade': {'p': 12.0, 't': '2026-11-19T17:59:41Z'}}}
        self.snaps = {**SNAPS, **tiny}
        self.ipo_on = False
        with patch.dict(ACTIVES, {'most_actives': [{'symbol': 'TINY', 'volume': 1e6, 'trade_count': 900}]}):
            out = intel.run([], now=NOW)
        self.assertEqual(out['new_listings'], [])  # $12M today, no deal on the calendar

    def test_before_the_first_trade_there_is_no_row_only_the_calendar(self):
        before = datetime(2026, 11, 19, 14, 0, tzinfo=timezone.utc)  # 09:00 ET
        self.snaps = {**SNAPS, 'ANT': {}}
        out = intel.run([], now=before)
        self.assertEqual(out['new_listings'], [])
        self.assertEqual([r['symbol'] for r in out['ipo_calendar']['rows']], ['ANT'])


    # #3054 follow-up: on production api.nasdaq.com answers 403, and the most-actives screener did not carry ANT, so the
    # asset list is the route that does not depend on either: a symbol new to it is a first-day candidate.
    def morning_then_listed(self):
        """The 10:04 UTC list without ANT, then the same list with ANT active and tradable on NASDAQ; Nasdaq refuses."""
        self.ipo_on = True
        later = ASSETS + [{'symbol': 'ANT', 'exchange': 'NASDAQ', 'status': 'active', 'tradable': True,
                           'name': 'Anthropic, PBC Class A Common Stock'}]
        return later

    def test_a_symbol_new_to_the_asset_list_is_served_the_same_day_without_nasdaq_or_the_screener(self):
        later = self.morning_then_listed()
        with patch.dict(ACTIVES, {'most_actives': [{'symbol': 'SPY', 'volume': 6.0e7, 'trade_count': 5e5}]}), \
                patch.object(ipos, '_fetch', side_effect=OSError('HTTP Error 403: Forbidden')):
            morning = intel.run([], now=datetime(2026, 11, 19, 10, 4, tzinfo=timezone.utc))
            self.assertEqual(morning['new_listings'], [])
            self.assets = later
            out = intel.run([], now=NOW)
        self.assertEqual(out['ipo_calendar']['status'], 'unavailable')
        self.assertEqual(out['listing']['as_of'], NOW.isoformat(timespec='seconds'))  # read again in the session
        ant = out['new_listings'][0]
        self.assertEqual((ant['symbol'], ant['found_by'], ant['move_basis'], ant['offer_price'], ant['listing'], ant['name']),
                         ('ANT', ['new to the asset list'], "vs today's open", None, 'listed', 'Anthropic, PBC'))
        self.assertAlmostEqual(ant['move_pct'], (118.2 / 111.5 - 1) * 100)
        self.assertNotIn('change_pct', ant)

    def test_the_new_symbol_survives_a_restart_and_a_name_with_history_is_not_one(self):
        later = self.morning_then_listed() + [{'symbol': 'OLD', 'exchange': 'NYSE', 'status': 'active', 'tradable': True}]
        self.snaps = {**SNAPS, 'OLD': SNAPS['SPY']}  # relisted under the asset list, but it has a prior close
        intel.run([], now=datetime(2026, 11, 19, 10, 4, tzinfo=timezone.utc))
        self.assets = later
        intel.run([], now=datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc))
        intel._ASSETS.clear()  # a restart: the added symbols come back from the file
        self.assertEqual(sorted(intel.recent_listings(NOW)), ['ANT', 'OLD'])
        out = intel.run([], now=NOW)
        self.assertEqual([r['symbol'] for r in out['new_listings']], ['ANT'])

    def test_the_first_read_records_nothing_and_a_reset_of_the_list_is_not_listings(self):
        self.assets = self.morning_then_listed()
        intel.run([], now=datetime(2026, 11, 19, 10, 4, tzinfo=timezone.utc))
        self.assertEqual(intel._ASSETS['added'], {})  # no earlier list: no difference to read
        self.assets = self.assets + [{'symbol': f'Z{i:03d}', 'exchange': 'NYSE', 'status': 'active', 'tradable': True}
                                     for i in range(intel.ADDED_MAX + 1)]
        intel.run([], now=datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc))
        self.assertEqual(intel._ASSETS['added'], {})

    def test_a_fund_new_to_the_asset_list_needs_the_volume_floor_unless_held(self):
        # #3080: Alpaca adds new ETFs most weeks; one at $111 with only IEX volume was served as a first-day listing.
        fund = [{**a, 'name': 'Anthropic Exposure ETF'} if a['symbol'] == 'ANT' else a for a in self.morning_then_listed()]
        self.snaps = {**SNAPS, 'ANT': {**SNAPS['ANT'], 'dailyBar': {**SNAPS['ANT']['dailyBar'], 'v': 4000}}}  # near-zero IEX volume
        with patch.dict(ACTIVES, {'most_actives': [{'symbol': 'SPY', 'volume': 6.0e7, 'trade_count': 5e5}]}), \
                patch.object(ipos, '_fetch', side_effect=OSError('HTTP Error 403: Forbidden')):
            intel.run([], now=datetime(2026, 11, 19, 10, 4, tzinfo=timezone.utc))
            self.assets = fund
            self.assertEqual(intel.run([], now=NOW)['new_listings'], [])
            held = intel.run(['ANT'], now=NOW)['new_listings']
        self.assertEqual([(r['symbol'], r['held']) for r in held], [('ANT', True)])

    def test_the_read_after_a_short_list_records_nothing(self):
        # #3080: a valid but short /v2/assets read, then a full one, recorded every name the short one lacked as added.
        full = ASSETS + [{'symbol': f'Z{i:03d}', 'exchange': 'NYSE', 'status': 'active', 'tradable': True} for i in range(200)]
        self.assets = full
        intel.run([], now=datetime(2026, 11, 19, 10, 4, tzinfo=timezone.utc))
        self.assets = full[:-(intel.ADDED_SHORT + 1)]
        intel.run([], now=datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc))
        self.assertTrue(intel._ASSETS['short'])
        self.assets = full + [{'symbol': 'NEWCO', 'exchange': 'NYSE', 'status': 'active', 'tradable': True}]
        intel.run([], now=datetime(2026, 11, 19, 16, 0, tzinfo=timezone.utc))
        self.assertEqual((intel._ASSETS['added'], intel._ASSETS['short']), ({}, False))
        self.assets = self.assets + [{'symbol': 'NEXT', 'exchange': 'NYSE', 'status': 'active', 'tradable': True}]
        intel.run([], now=datetime(2026, 11, 19, 17, 0, tzinfo=timezone.utc))   # a normal read records again
        self.assertEqual(list(intel._ASSETS['added']), ['NEXT'])

    def test_the_asset_list_is_read_hourly_in_the_session_and_daily_outside_it(self):
        reads = lambda: sum(u == intel.ASSETS_URL for u in self.calls)
        day = datetime(2026, 11, 19, 5, 0, tzinfo=timezone.utc)  # 00:00 ET
        for k in range(24 * 12):
            intel.listings({}, datetime.fromtimestamp(day.timestamp() + k * 300, timezone.utc))
        self.assertEqual(reads(), 13)  # 00:00 ET, then hourly 04:00 to 15:00 ET; nothing after the close

    def test_a_symbol_that_is_not_a_ticker_is_never_put_in_a_url(self):
        bad = 'ANT&feed=sip'
        intel._ASSETS.update(map={bad: {'exchange': 'NASDAQ', 'status': 'active', 'tradable': True}}, at=NOW.timestamp(),
                             added={bad: NOW.timestamp()})
        self.assertEqual(intel.recent_listings(NOW), [])
        with patch.dict(ACTIVES, {'most_actives': [{'symbol': bad, 'volume': 1e9}]}):
            intel.new_listings({}, NOW, ACTIVES['most_actives'], {}, {}, set(), None, [], [bad])
        self.assertFalse(any('feed=sip' in u for u in self.calls))


if __name__ == '__main__':
    unittest.main()
