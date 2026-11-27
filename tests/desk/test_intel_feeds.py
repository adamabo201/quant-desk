"""Markets feeds from lab.desk.intel (#230): listed-only screeners joined to Alpaca's asset list, and the major-stocks table
(``big_names``) from the snapshots the standouts already fetch. Every request is served by a fake ``_get``; the clock is
pinned; the asset cache lives in a temporary directory. Key values are test fixtures."""
import json
import os
import resource
import signal
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from lab.analyst import documents as analyst
from lab.desk import intel
from lab.core import activity

NOW = datetime(2026, 9, 25, 16, 30, tzinfo=timezone.utc)  # Friday 12:30 ET, regular session
KEYS = {'ALPACA_STRATEGY_KEY': 'PKTESTSTRAT', 'ALPACA_STRATEGY_SECRET': 'strat-secret', 'MASSIVE_API_KEY': 'm', 'ALPACA_DATA_KEY': '',
        'ALPACA_DATA_SECRET': ''}
ASSETS = [{'symbol': 'NVDA', 'exchange': 'NASDAQ', 'status': 'active', 'tradable': True},
          {'symbol': 'XOM', 'exchange': 'NYSE', 'status': 'active', 'tradable': True},
          {'symbol': 'SPY', 'exchange': 'ARCA', 'status': 'active', 'tradable': True},
          {'symbol': 'OTCX', 'exchange': 'OTC', 'status': 'active', 'tradable': True},
          {'symbol': 'DEAD', 'exchange': 'NYSE', 'status': 'inactive', 'tradable': False},
          {'symbol': 'HELDO', 'exchange': 'OTC', 'status': 'active', 'tradable': True}]
MOVERS = {'gainers': [{'symbol': s, 'price': 50.0, 'percent_change': 9.0} for s in ('NVDA', 'OTCX', 'GONE', 'DEAD', 'HELDO')],
          'losers': [{'symbol': 'XOM', 'price': 110.0, 'percent_change': -4.0}]}
ACTIVES = {'most_actives': [{'symbol': s, 'volume': 3e9, 'trade_count': 1000} for s in ('SPY', 'OTCX')]}


def midnight(day):
    return datetime.fromisoformat(day).replace(tzinfo=intel.NY).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')  # Alpaca stamps 00:00 ET


def snap(price, prev, vol=None, t='2026-09-25T16:29:58.1Z', bar_day='2026-09-25', ref_day='2026-09-24'):
    bar = {'dailyBar': {'t': midnight(bar_day), 'v': vol}} if vol else {}
    return {'latestTrade': {'p': price, 't': t}, 'prevDailyBar': {'c': prev, 't': midnight(ref_day)}, **bar}


BIG = {'AAPL': snap(200.0, 204.0, vol=3000), 'NVDA': snap(180.0, 170.0), 'MSFT': snap(400.0, 401.0)}  # the rest: no snapshot
REGULAR_FRAC = 0.05 + 0.95 * 180 / 390  # 12:30 ET: 180 of the session's 390 minutes
# A /v2/assets?status=active&asset_class=us_equity response, hand-built (not captured: the endpoint needs credentials):
# one or more rows per exchange code in Alpaca's documented us_equity enum. Symbols, names and ids are illustrative.
ASSETS_FIXTURE = Path(__file__).parents[1] / 'fixtures' / 'alpaca' / 'assets_us_equity.json'


def unclassified(amap: dict) -> set:
    """Exchange codes in an asset map that neither ``LISTED_EXCHANGES`` nor ``NOT_LISTED_EXCHANGES`` names (#474)."""
    return {a['exchange'] for a in amap.values()} - intel.LISTED_EXCHANGES - intel.NOT_LISTED_EXCHANGES


class Feeds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.calls = []
        self.assets = ASSETS
        for p in (patch.dict(os.environ, KEYS), patch.object(intel, 'CACHE', Path(self.tmp.name)),
                  patch.dict(intel._ASSETS, clear=True), patch.dict(intel._IEX_AVG, clear=True), patch.dict(intel._STORIES, clear=True),
                  patch.object(intel, 'calendar', return_value=[]), patch.object(activity, 'LOG', Path(self.tmp.name) / 'a.jsonl'),
                  patch.object(intel, 'average_volumes', lambda syms, today, key, **k: {s: 5e8 for s in syms}),
                  patch.object(intel, '_get', self.fake_get)):
            p.start()
            self.addCleanup(p.stop)

    def fake_get(self, url, headers=None, timeout=20):
        self.calls.append(url)
        if url == intel.ASSETS_URL:
            if isinstance(self.assets, Exception):
                raise self.assets
            return self.assets
        if 'movers' in url:
            return MOVERS
        if 'most-actives' in url:
            return ACTIVES
        if '/v2/stocks/snapshots' in url:
            syms = url.split('symbols=')[1].split('&')[0].split(',')
            table = {**BIG, 'SPY': snap(570.0, 575.0), 'OTCX': snap(9.0, 8.0)}
            return {s: table[s] for s in syms if s in table}
        if '/v2/stocks/bars' in url:
            return {'bars': {'AAPL': [{'v': 1000}] * 20}}
        if 'crypto' in url:
            return {'snapshots': {}}
        if 'news' in url:
            return {'news': []}
        raise AssertionError(url)

    def asset_reads(self):
        return sum(u == intel.ASSETS_URL for u in self.calls)

    def test_screeners_keep_only_names_listed_on_an_exchange(self):
        out = intel.run(['HELDO'], now=NOW)
        self.assertEqual([(r['symbol'], r['exchange'], r['listing']) for r in out['gainers']],
                         [('NVDA', 'NASDAQ', 'listed'), ('HELDO', 'OTC', 'not_listed')])  # a held name is never hidden
        self.assertEqual([(r['symbol'], r['exchange']) for r in out['losers']], [('XOM', 'NYSE')])
        self.assertEqual([(r['symbol'], r['exchange'], r['listing']) for r in out['actives']], [('SPY', 'ARCA', 'listed')])
        self.assertEqual([r['symbol'] for r in out['unusual']], ['SPY'])  # built from the listed actives
        # OTCX (OTC) twice, GONE (not in the list) and DEAD (inactive): dropped and counted
        self.assertEqual(out['listing'], {'status': 'verified', 'as_of': NOW.isoformat(timespec='seconds'), 'dropped': 4,
                                          'source': 'Alpaca /v2/assets'})
        self.assertEqual(out['filtered'], {'thin': 0, 'price': 0})  # the liquidity counters are unchanged

    def test_the_snapshot_says_whether_the_catalysts_have_official_times(self):
        # critic round 2 (#684), minor 4: an unreadable or expired release table is served, not silent
        from lab.calendars import events as calendars
        out = intel.run([], now=NOW)
        self.assertEqual(out['release_table'], intel.release_table(NOW))
        self.assertEqual(out['release_table']['status'], 'ok')
        with patch.object(calendars, 'release_coverage', side_effect=ValueError('bad table')):
            out = intel.run([], now=NOW)
        self.assertEqual((out['release_table']['status'], out['release_table']['error']), ('unreadable', 'ValueError'))
        self.assertNotIn('release_table_error', out)

    def test_the_tape_is_the_word_it_is_given_never_its_own_rule(self):
        # #2030: the snapshot's sentiment is the regime label's word (terminal/scheduler.py intel_job passes
        # lab.desk.regime.tape of the latest market read); without one it is 'Unknown', whatever SPY and VIXY did
        self.assertEqual(intel.run([], now=NOW, tape='Risk-off')['sentiment'], 'Risk-off')
        self.assertEqual(intel.run([], now=NOW)['sentiment'], 'Unknown')

    def test_the_whitelist_and_the_standouts_are_not_filtered_by_listing(self):
        self.assets = [a for a in ASSETS if a['symbol'] != 'NVDA']  # NVDA unknown to the asset list
        out = intel.run([], now=NOW)
        self.assertNotIn('NVDA', [r['symbol'] for r in out['gainers']])
        self.assertIn('NVDA', [r['symbol'] for r in out['standouts']])
        self.assertIn('NVDA', intel.BIG_NAMES)
        self.assertIn('NVDA', analyst.allowed_alpaca())

    def test_asset_list_is_read_at_most_once_a_day_and_survives_a_restart(self):
        intel.run([], now=NOW)
        intel.run([], now=NOW + timedelta(hours=6))
        self.assertEqual(self.asset_reads(), 1)
        intel._ASSETS.clear()  # a restart: the file under the cache serves it
        out = intel.run([], now=NOW + timedelta(hours=7))
        self.assertEqual((self.asset_reads(), out['listing']['status']), (1, 'verified'))
        intel.run([], now=NOW + timedelta(hours=24, minutes=1))
        self.assertEqual(self.asset_reads(), 2)

    def test_unreadable_asset_list_keeps_rows_marked_unverified(self):
        self.assets = RuntimeError('503')
        out = intel.run([], now=NOW)
        self.assertEqual([(r['symbol'], r['exchange'], r['listing']) for r in out['gainers']],
                         [(s, None, 'unverified') for s in ('NVDA', 'OTCX', 'GONE', 'DEAD', 'HELDO')])
        self.assertTrue(all(r['listing'] == 'unverified' for k in ('losers', 'actives', 'unusual') for r in out[k]))
        self.assertEqual(out['listing'], {'status': 'unverified', 'as_of': None, 'dropped': 0, 'source': 'Alpaca /v2/assets'})
        intel.run([], now=NOW + timedelta(minutes=30))
        self.assertEqual(self.asset_reads(), 1)  # a failure is retried after an hour, not every cycle
        self.assets = ASSETS
        self.assertEqual(intel.run([], now=NOW + timedelta(minutes=61))['listing']['status'], 'verified')
        self.assertEqual(self.asset_reads(), 2)

    def test_a_failed_refresh_keeps_the_last_good_list_for_a_week(self):
        intel.run([], now=NOW)
        self.assets = RuntimeError('503')
        day2 = intel.run([], now=NOW + timedelta(days=2))
        self.assertEqual((day2['listing']['status'], day2['listing']['as_of']), ('verified', NOW.isoformat(timespec='seconds')))
        later = intel.run([], now=NOW + timedelta(days=8))
        self.assertEqual(later['listing']['status'], 'unverified')
        self.assertTrue(all(r['listing'] == 'unverified' for r in later['gainers']))

    def test_a_failed_asset_list_write_leaves_the_last_good_file_whole(self):
        """A write that fails part-way (the file-size limit stands in for a full disk) keeps the cached list whole: no
        truncated file, no temporary file left, and a restart with Alpaca down still verifies listings (#474)."""
        intel.listings({}, NOW)
        path = Path(self.tmp.name) / 'intel' / 'assets.json'
        good = path.read_bytes()
        self.assets = [{'symbol': f'S{i:04d}', 'exchange': 'NYSE', 'status': 'active', 'tradable': True} for i in range(400)]
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)  # a write past the limit then fails with EFBIG
        resource.setrlimit(resource.RLIMIT_FSIZE, (1024, hard))  # the new list (~25 kB) cannot be written whole
        try:
            intel.listings({}, NOW + timedelta(days=1, minutes=1))
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
            signal.signal(signal.SIGXFSZ, handler)
        self.assertEqual(self.asset_reads(), 2)  # the new list was read; only its write failed
        self.assertEqual(path.read_bytes(), good)
        self.assertEqual(os.listdir(path.parent), ['assets.json'])
        intel._ASSETS.clear()  # a restart while the asset list cannot be read
        self.assets = RuntimeError('503')
        amap, as_of = intel.listings({}, NOW + timedelta(days=1, minutes=2))
        self.assertEqual((sorted(amap), as_of), (sorted(a['symbol'] for a in ASSETS), NOW.isoformat(timespec='seconds')))

    def test_every_exchange_code_in_the_asset_list_is_classified(self):
        """Each exchange code of a /v2/assets-shaped list is classified listed or not listed; a code in neither set fails
        here instead of being dropped unseen (#474)."""
        self.assets = json.loads(ASSETS_FIXTURE.read_text())
        amap, _ = intel.listings({}, NOW)
        self.assertEqual(len(amap), len(self.assets))  # every row parsed
        self.assertEqual(unclassified(amap), set(), 'add each new Alpaca exchange code to LISTED_EXCHANGES or NOT_LISTED_EXCHANGES')
        self.assertFalse(intel.LISTED_EXCHANGES & intel.NOT_LISTED_EXCHANGES)
        self.assertEqual({a['exchange'] for a in amap.values()}, intel.LISTED_EXCHANGES | intel.NOT_LISTED_EXCHANGES)  # covers both sets
        self.assertEqual({s for s, a in amap.items() if not intel.listed(a)}, {'TCEHY'})  # the OTC row only

    def test_an_unknown_exchange_code_fails_the_check_and_is_never_called_listed(self):
        self.assets = json.loads(ASSETS_FIXTURE.read_text()) + [
            {'symbol': 'NEWX', 'exchange': 'NEWEX', 'status': 'active', 'tradable': True}]
        amap, _ = intel.listings({}, NOW)
        self.assertEqual(unclassified(amap), {'NEWEX'})  # the classification test above fails on such a list
        self.assertFalse(intel.listed(amap['NEWX']))  # at run time an unknown code still fails closed: not listed

    def test_big_names_table_reuses_the_standouts_snapshots(self):
        out = intel.run([], now=NOW)
        big_fetches = [u for u in self.calls if '/v2/stocks/snapshots' in u and 'AAPL' in u]
        self.assertEqual(len(big_fetches), 1)  # one snapshot fetch serves both
        rows = out['big_names']
        self.assertEqual([r['symbol'] for r in rows], list(intel.BIG_NAMES)[:intel.BIG_NAMES_MAX])
        self.assertLessEqual(len(rows), 100)
        self.assertTrue(all(set(r) == {'symbol', 'price', 'change_pct', 'volume_pace', 'pace_basis', 'bar_date', 'as_of', 'price_check'}
                            | set(intel.CHANGE_PAIR_FIELDS) for r in rows))  # the change-pair fields are additive (#230)
        aapl, nvda, msft = (next(r for r in rows if r['symbol'] == s) for s in ('AAPL', 'NVDA', 'MSFT'))
        self.assertAlmostEqual(aapl['change_pct'], (200 / 204 - 1) * 100)
        self.assertAlmostEqual(aapl['volume_pace'], 3000 / (1000 * REGULAR_FRAC))
        self.assertEqual((aapl['pace_basis'], aapl['bar_date'], aapl['as_of']), ('intraday', '2026-09-25', '2026-09-25T16:29:58.1Z'))
        self.assertEqual((nvda['volume_pace'], nvda['pace_basis']), (None, None))
        jpm = next(r for r in rows if r['symbol'] == 'JPM')
        self.assertEqual({k: v for k, v in jpm.items() if k not in intel.CHANGE_PAIR_FIELDS},
                         {'symbol': 'JPM', 'price': None, 'change_pct': None, 'volume_pace': None, 'pace_basis': None, 'bar_date': None,
                          'as_of': None, 'price_check': {'status': 'unknown', 'reason': 'no reference price', 'ssr': None}})
        self.assertEqual((jpm['change_basis'], jpm['pair_status']), ('unknown', 'missing_price'))
        # the standouts are the same selection as before: |move| >= 2% or pace >= 2x (MSFT -0.25% stays out)
        self.assertEqual([r['symbol'] for r in out['standouts']], ['NVDA', 'AAPL'])
        self.assertEqual({k: out['standouts'][1][k] for k in ('pace_basis', 'bar_date')}, {'pace_basis': 'intraday', 'bar_date': '2026-09-25'})
        self.assertLess(abs(msft['change_pct']), 2)

    def test_every_mover_row_says_what_its_change_is(self):
        """#230: each row carries its reference bar, price observation, basis and pair status; nothing else changes."""
        out = intel.run(['HELDO'], now=NOW)
        at = NOW.isoformat(timespec='seconds')
        aapl = next(r for r in out['big_names'] if r['symbol'] == 'AAPL')
        self.assertEqual({k: aapl[k] for k in intel.CHANGE_PAIR_FIELDS}, {
            'ref_at': '2026-09-24T04:00:00+00:00', 'ref_session': '2026-09-24', 'ref_close': 204.0,
            'price_at': '2026-09-25T16:29:58.100000+00:00', 'price_session': '2026-09-25', 'price_segment': 'regular',
            'change_basis': 'session_vs_prior_close', 'pair_status': 'valid', 'session_phase': 'regular',
            'expected_session': '2026-09-25', 'collected_at': at})
        for s in out['standouts']:  # the same pair as the big_names row the standout came from
            row = next(r for r in out['big_names'] if r['symbol'] == s['symbol'])
            self.assertEqual({k: s[k] for k in intel.CHANGE_PAIR_FIELDS}, {k: row[k] for k in intel.CHANGE_PAIR_FIELDS})
        spy = out['actives'][0]
        self.assertEqual((spy['symbol'], spy['ref_session'], spy['change_basis'], spy['pair_status'], spy['collected_at']),
                         ('SPY', '2026-09-24', 'session_vs_prior_close', 'valid', at))
        self.assertIs(out['unusual'][0], spy)
        for r in out['gainers'] + out['losers']:  # the screener serves no timestamps to check
            self.assertEqual((r['change_basis'], r['pair_status'], r['ref_at'], r['price_at'], r['session_phase']),
                             ('unknown', 'unverifiable', None, None, 'regular'))
        self.assertEqual(out['gainers'][0]['change_pct'], 9.0)

    def test_a_stale_pair_is_served_as_it_is_and_says_so(self):
        """Monday pre-market with Alpaca's daily bar not yet rolled: the change is Friday's move (vs Thursday's close).
        The row keeps its change_pct and its standout place; its status says the pair is not Monday's."""
        monday = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)  # 08:00 ET
        table = {'AAPL': snap(212.0, 200.0, t='2026-09-28T11:50:00Z', bar_day='2026-09-25', ref_day='2026-09-24'),
                 'MSFT': snap(212.0, 200.0, t='2026-09-25T23:59:00Z', bar_day='2026-09-25', ref_day='2026-09-24'),
                 'NVDA': snap(212.0, 200.0, t='2026-09-28T11:50:00Z', bar_day='2026-09-28', ref_day='2026-09-25')}
        with patch.dict(BIG, table, clear=True):
            out = intel.run([], now=monday)
        rows = {r['symbol']: r for r in out['big_names']}
        self.assertEqual({s: (rows[s]['change_basis'], rows[s]['pair_status']) for s in table},
                         {'AAPL': ('stale', 'stale_reference'), 'MSFT': ('postmarket_vs_prior_close', 'stale_price'),
                          'NVDA': ('premarket_vs_prior_close', 'valid')})
        self.assertTrue(all(abs(rows[s]['change_pct'] - 6.0) < 1e-9 for s in table))  # never recomputed
        self.assertEqual(sorted(r['symbol'] for r in out['standouts']), ['AAPL', 'MSFT', 'NVDA'])  # never hidden
        self.assertEqual({(rows[s]['session_phase'], rows[s]['expected_session']) for s in table}, {('pre', '2026-09-28')})

    def pace(self, now, bar_day, vol=3000):
        """AAPL's big_names row at ``now`` with a daily bar from ``bar_day`` (avg 1000; a -0.2% day, so only pace can
        make it a standout)."""
        table = {'AAPL': snap(203.6, 204.0, vol=vol, bar_day=bar_day)}
        with patch.dict(BIG, table, clear=True):
            out = intel.run([], now=now)
        return out['big_names'][0], [r['symbol'] for r in out['standouts']]

    def test_volume_pace_is_today_so_far_in_a_session_and_the_full_day_after_it(self):
        row, standouts = self.pace(NOW, '2026-09-25')  # regular: today's bar vs the volume expected by 12:30
        self.assertEqual((row['pace_basis'], row['bar_date'], standouts), ('intraday', '2026-09-25', ['AAPL']))
        self.assertAlmostEqual(row['volume_pace'], 3 / REGULAR_FRAC)
        row, _ = self.pace(NOW, '2026-09-24')  # regular, but the bar is yesterday's: no pace
        self.assertEqual((row['volume_pace'], row['pace_basis'], row['bar_date']), (None, None, '2026-09-24'))
        row, standouts = self.pace(datetime(2026, 9, 25, 21, 0, tzinfo=timezone.utc), '2026-09-25')  # 17:00 ET, after hours
        self.assertEqual((row['volume_pace'], row['pace_basis'], standouts), (3.0, 'full_session', ['AAPL']))
        row, _ = self.pace(datetime(2026, 9, 25, 12, 0, tzinfo=timezone.utc), '2026-09-24')  # 8:00 ET pre-market: none
        self.assertEqual((row['volume_pace'], row['pace_basis']), (None, None))
        row, _ = self.pace(datetime(2026, 9, 25, 7, 0, tzinfo=timezone.utc), '2026-09-24')  # 3:00 ET: yesterday in full
        self.assertEqual((row['volume_pace'], row['pace_basis'], row['bar_date']), (3.0, 'full_session', '2026-09-24'))

    def test_a_closed_day_never_inflates_pace_into_false_standouts(self):
        # Astra's QA of 2026-09-27 (Sunday, 13:26Z = 9:26 ET): the old 5% open fraction on a closed day read Friday's
        # full volume as 14-46x pace. Now: Friday's bar in full (1.2x, not a standout); an older bar: no pace at all.
        sunday = datetime(2026, 9, 27, 13, 26, tzinfo=timezone.utc)
        row, standouts = self.pace(sunday, '2026-09-25', vol=1200)
        self.assertEqual((row['volume_pace'], row['pace_basis'], row['bar_date'], standouts), (1.2, 'full_session', '2026-09-25', []))
        row, _ = self.pace(sunday, '2026-09-24', vol=1200)
        self.assertEqual((row['volume_pace'], row['pace_basis']), (None, None))
        # Labor Day (Monday 2026-09-07, 12:30 ET): closed all day; the last session is Friday 2026-09-04
        labor_day = datetime(2026, 9, 7, 16, 30, tzinfo=timezone.utc)
        row, standouts = self.pace(labor_day, '2026-09-04', vol=1200)
        self.assertEqual((row['volume_pace'], row['pace_basis'], row['bar_date'], standouts), (1.2, 'full_session', '2026-09-04', []))
        # the day after Thanksgiving closes at 13:00 ET: 12:00 ET is 150 of 210 minutes, and 14:00 ET is the full day
        row, _ = self.pace(datetime(2026, 11, 27, 17, 0, tzinfo=timezone.utc), '2026-11-27')
        self.assertAlmostEqual(row['volume_pace'], 3 / (0.05 + 0.95 * 150 / 210))
        row, _ = self.pace(datetime(2026, 11, 27, 19, 0, tzinfo=timezone.utc), '2026-11-27')
        self.assertEqual((row['volume_pace'], row['pace_basis']), (3.0, 'full_session'))

    def test_a_failed_snapshot_read_is_not_fetched_twice(self):
        real = self.fake_get

        def failing(url, headers=None, timeout=20):
            if '/v2/stocks/snapshots' in url and 'AAPL' in url:
                self.calls.append(url)
                raise TimeoutError('slow')
            return real(url, headers, timeout)
        with patch.object(intel, '_get', failing):
            out = intel.run([], now=NOW)
        self.assertEqual((out.get('big_names_error'), out.get('standouts_error'), 'big_names' in out), ('TimeoutError', 'TimeoutError', False))
        self.assertEqual(len([u for u in self.calls if '/v2/stocks/snapshots' in u and 'AAPL' in u]), 1)



class StoryNamesItsMover(unittest.TestCase):
    """Critic round 4, rank 17: a standout's story must name it. On 2026-10-08 the wire tagged "Micron Analyst Sees Stock
    Nearly Tripling to $3,000" with AMD, INTC and MU, and the read served it as INTC's story (INTC −5.0%); only MU's row
    may carry it. Its headline and tags are the 21:27 UTC snapshot's (critic evidence ``desk.json`` ``intel.standouts``)."""
    MICRON = "Micron Analyst Sees Stock Nearly Tripling to $3,000, Warns Short Sellers: 'You Have an Expiry'"

    def test_a_headline_names_its_symbol_by_company_or_ticker(self):
        self.assertTrue(intel.names_symbol(self.MICRON, 'MU'))
        self.assertFalse(intel.names_symbol(self.MICRON, 'INTC'))
        self.assertFalse(intel.names_symbol(self.MICRON, 'AMD'))
        self.assertTrue(intel.names_symbol('Lattice Semiconductor Partners With Arm Over Securing Control', 'ARM'))
        self.assertTrue(intel.names_symbol('What Is Going on With Super Micro Stock on Thursday?', 'SMCI'))
        self.assertTrue(intel.names_symbol('AT&T Raises Its Dividend', 'T'))
        self.assertTrue(intel.names_symbol('Why $T Is Moving', 'T'))
        self.assertFalse(intel.names_symbol('T-Mobile Adds Subscribers', 'T'))  # neither AT&T nor a ticker T
        self.assertTrue(intel.names_symbol('AMD Unveils New Chips', 'AMD'))  # a bare ticker of two letters or more
        self.assertFalse(intel.names_symbol('', 'MU'))
        self.assertFalse(intel.names_symbol(self.MICRON, ''))
        # every big name has the words a headline calls it by
        self.assertEqual(set(intel.BIG_NAMES) - set(intel.BIG_NAME_WORDS), set())

    def test_the_micron_story_explains_mus_move_only(self):
        from tests.desk.test_intel_change_pair import COLLECTED, mover, ny, story
        rows = [mover('INTC', -5.01), mover('MU', -4.59), mover('AMD', -3.88)]
        news = [story(self.MICRON, ['AMD', 'INTC', 'MU'], '2026-10-07 13:45')]
        with patch.dict(intel._STORIES, clear=True), patch.object(intel, '_get', return_value={'news': []}):
            out = {r['symbol']: r for r in intel.standouts({}, ny(COLLECTED), set(), news, rows)}
        self.assertEqual((out['MU']['headline'], out['MU']['story_status']), (self.MICRON, 'causal headline'))
        for s in ('INTC', 'AMD'):  # their own news was read and nothing named them
            self.assertEqual((out[s]['headline'], out[s]['story'], out[s]['story_status']), (None, None, 'no causal headline found'), s)

    def test_a_storys_tags_keep_the_big_names_it_names(self):
        # review of the slice: the same story in intel.news keeps its wire tags; only those the headline names are its own
        self.assertEqual(intel.story_tags(self.MICRON, ['AMD', 'INTC', 'MU']), ['MU'])
        self.assertEqual(intel.story_tags('Intel And Micron Shares Slide', ['AMD', 'INTC', 'MU']), ['INTC', 'MU'])
        # a headline that names none keeps them all; a tag without a name table is kept (only its ticker could show it)
        self.assertEqual(intel.story_tags('iPhone Sales Jump In China', ['AAPL']), ['AAPL'])
        self.assertEqual(intel.story_tags('Micron Supplier Lifts Outlook', ['MU', 'ACMR']), ['MU', 'ACMR'])
        self.assertEqual(intel.story_tags("'Pentagon Draws Up New Iran Strike Plans'", ['SPY', 'USO']), ['SPY', 'USO'])
        self.assertEqual(intel.story_tags(self.MICRON, []), [])


if __name__ == '__main__':
    unittest.main()
