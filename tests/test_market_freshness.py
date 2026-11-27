"""Market-picture freshness (#122 items 2-4, #409, #482's Treasury item): lab.desk.regime and lab.desk.session_summary.

Proves, on synthetic Alpaca bars and snapshots, Treasury CSV records, VIX and fear & greed payloads (no network):
* daily bars are requested with explicit RFC 3339 session-bound timestamps, only completed sessions are kept (early closes
  included), and a fetch made before a close is never served as that session's after it (the cache follows the session);
* the regime components' live points keep #392/#409's rules: after the close the snapshot's regular-session close, never
  a post-market print; no pre-market print in the session; the leaning's no-previous-close path keeps the trade rules;
* the Treasury curve is daily, latest-published data judged on the bond-market calendar with a stated grace, its quote
  and comparison dates always served apart from the retrieval, also on the Desk strip;
* the regime score counts only current components and says which it left out; VIX keeps a closed session's recorded
  close; the narrative states each gauge's meaning and freshness and which inputs agree or conflict; sentiment is
  context only.
"""
from __future__ import annotations

import json
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from lab.calendars import bond as bond_calendar, nyse as nyse_calendar
from lab.desk import regime, session_summary
from tests.desk.test_regime import (ACCOUNT, CARDS, CNN, FNG, HEDGE, INTEL, NOW, PLAN, RULES, TSY, alpaca_ts, cut, inputs, market,
                               session_bars, trend, vix_hist)


def ny(*a):
    return datetime(*a, tzinfo=regime.NY)


def row(d, c=1.0):
    """An Alpaca daily bar as the API writes it: stamped at the session's New York midnight."""
    t = datetime.fromisoformat(d).replace(tzinfo=regime.NY).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    return {'t': t, 'o': c, 'h': c, 'l': c, 'c': c}


class BarRequests(unittest.TestCase):
    """#122 item 2: the daily bars' ``end`` was a date-only ``today - 1`` whose timezone Alpaca does not document."""

    def setUp(self):
        regime._CACHE.clear()
        regime._FEED.clear()
        self.urls = []
        self.served = {'stocks': ['2026-09-23', '2026-09-24'], 'crypto': ['2026-09-23', '2026-09-24']}

    def tearDown(self):
        regime._CACHE.clear()

    def fake(self, url, headers=None, timeout=None):
        self.urls.append(url)
        if isinstance(self.served, Exception):
            raise self.served
        crypto = '/crypto/' in url
        days = self.served['crypto' if crypto else 'stocks']
        if crypto:
            body = {'BTC/USD': [{**row(d), 't': f'{d}T00:00:00Z'} for d in days]}
        else:
            body = {s: [row(d) for d in days] for s in ('SPY', 'XLK')}
        return json.dumps({'bars': body, 'next_page_token': None}).encode()

    def read(self, now):
        with patch.object(regime, '_fetch', side_effect=self.fake), patch.object(regime, '_alpaca_headers', return_value={'k': 'v'}), \
                patch.dict(regime._STATUS):
            return regime.daily_bars(now)

    def query(self, crypto=False):
        url = [u for u in self.urls if ('/crypto/' in u) == crypto][-1]
        return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}

    def test_the_request_is_bounded_by_explicit_session_timestamps(self):
        self.read(NOW)  # Friday 12:30 ET: Thursday is the last completed session
        q = self.query()
        self.assertEqual((q['start'], q['end']), ('2025-03-13T04:00:00Z', '2026-09-24T20:00:00Z'))  # Thursday's 16:00 ET close
        c = self.query(crypto=True)
        self.assertEqual((c['start'], c['end']), ('2025-03-13T00:00:00Z', '2026-09-24T23:59:59Z'))  # the UTC day's last second
        for v in (q['start'], q['end'], c['start'], c['end']):
            self.assertRegex(v, r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$')  # RFC 3339, never a date-only value

    def test_an_early_close_session_is_complete_twenty_minutes_after_1300(self):
        self.assertEqual(regime.bars_through(ny(2026, 11, 27, 13, 19)), '2026-11-25')
        self.assertEqual(regime.bars_through(ny(2026, 11, 27, 13, 20)), '2026-11-27')
        self.served['stocks'] = ['2026-11-25', '2026-11-27']
        self.read(ny(2026, 11, 27, 13, 30))
        self.assertEqual(self.query()['end'], '2026-11-27T18:00:00Z')  # 13:00 ET

    def test_the_session_boundary_before_and_after_the_close(self):
        b = lambda *a: regime.bars_through(ny(*a))
        self.assertEqual([b(2026, 9, 25, 15, 59), b(2026, 9, 25, 16, 19), b(2026, 9, 25, 16, 20), b(2026, 9, 26, 12),
                          b(2026, 9, 28, 9, 0), b(2026, 9, 8, 9, 0)],
                         ['2026-09-24', '2026-09-24', '2026-09-25', '2026-09-25', '2026-09-25', '2026-09-04'])  # Labor Day
        utc = lambda *a: regime.bars_through(datetime(*a, tzinfo=timezone.utc), 'utc')
        # crypto: the UTC day's bar is due 10 minutes after midnight UTC (#503 QA: never cached before it is final)
        self.assertEqual([utc(2026, 9, 26, 0, 9), utc(2026, 9, 26, 0, 10)], ['2026-09-24', '2026-09-25'])

    def test_a_fetch_before_the_close_is_never_served_as_that_session_after_it(self):
        before = self.read(ny(2026, 9, 25, 15, 59))
        self.assertEqual(before['SPY'][-1]['d'], '2026-09-24')
        self.assertEqual(len([u for u in self.urls if '/stocks/' in u]), 1)
        self.read(ny(2026, 9, 25, 16, 19))  # same session: cached
        self.assertEqual(len([u for u in self.urls if '/stocks/' in u]), 1)
        self.served['stocks'] = ['2026-09-24', '2026-09-25']
        after = self.read(ny(2026, 9, 25, 16, 21))  # Friday is complete: fetched again, through Friday's close
        self.assertEqual(len([u for u in self.urls if '/stocks/' in u]), 2)
        self.assertEqual((self.query()['end'], after['SPY'][-1]['d']), ('2026-09-25T20:00:00Z', '2026-09-25'))
        self.assertEqual([k for k in regime._CACHE if k.startswith('bars:stocks:')], ['bars:stocks:2026-09-25'])  # one at a time

    def test_an_unfinished_session_bar_is_dropped(self):
        self.served['stocks'] = ['2026-09-24', '2026-09-25']  # the endpoint returns Friday's partial bar mid-session
        out = self.read(NOW)
        self.assertEqual(out['SPY'][-1]['d'], '2026-09-24')

    def test_a_fetch_short_of_its_session_is_retried_sooner(self):
        now = ny(2026, 9, 25, 16, 30)  # Friday complete, but the endpoint has not delivered it yet
        self.assertEqual(self.read(now)['SPY'][-1]['d'], '2026-09-24')
        key = 'bars:stocks:2026-09-25'
        t, v = regime._CACHE[key]
        regime._CACHE[key] = (t - regime.TTL['bars_retry'] - 1, v)
        self.served['stocks'] = ['2026-09-24', '2026-09-25']
        self.assertEqual(self.read(now)['SPY'][-1]['d'], '2026-09-25')  # retried after TTL['bars_retry'], not six hours
        t, v = regime._CACHE[key]
        regime._CACHE[key] = (t - regime.TTL['bars_retry'] - 1, v)
        n = len(self.urls)
        self.read(now)
        self.assertEqual(len(self.urls), n)  # complete: kept for TTL['bars']

    def test_a_failed_fetch_of_a_new_session_serves_the_last_bars_and_they_read_stale(self):
        self.read(ny(2026, 9, 25, 12))
        self.served = OSError('503')
        now = ny(2026, 9, 25, 16, 30)
        out = self.read(now)
        self.assertEqual(out['SPY'][-1]['d'], '2026-09-24')  # the last good bars, never nothing
        self.assertEqual(regime.datum_status(regime.bar_datum(out, 'SPY'), now), 'stale')  # Friday is due
        self.assertEqual(regime.datum_status(regime.bar_datum(out, 'SPY'), ny(2026, 9, 25, 16, 10)), 'ok')  # not yet due


class SectorReturns(unittest.TestCase):
    """#122 item 2: after a session's close the sector returns are that session's, or read stale; never the previous
    session's labelled ok."""

    def rows(self, end):
        b = market(up=True)
        b['XLK'] = session_bars(trend(100, 0.002), end=end)
        b['SPY'] = session_bars([r['c'] for r in b['SPY']], end=end)
        return b

    def test_after_the_close_the_sector_returns_are_that_sessions_or_stale(self):
        evening = ny(2026, 9, 25, 16, 30)
        fresh = next(x for x in regime.sectors(self.rows('2026-09-25'), evening) if x['symbol'] == 'XLK')
        self.assertEqual((fresh['session'], fresh['status']), ('2026-09-25', 'ok'))
        old = next(x for x in regime.sectors(self.rows('2026-09-24'), evening) if x['symbol'] == 'XLK')
        self.assertEqual((old['session'], old['status'], old['metrics']['ret_1d']['status']), ('2026-09-24', 'stale', 'stale'))
        self.assertEqual(regime.sectors_meta([old], evening)['expected_session'], '2026-09-25')
        # before the bars are due (16:10 ET), Thursday's are the latest
        self.assertEqual(next(x for x in regime.sectors(self.rows('2026-09-24'), ny(2026, 9, 25, 16, 10)) if x['symbol'] == 'XLK')['status'], 'ok')


def snapshot(close, day, trade, trade_at, quote_at=None, fetched=None, prev=None):
    """A production-shaped IEX snapshot (``regime._snap``)."""
    v = {'latestTrade': {'t': alpaca_ts(trade_at), 'p': trade}, 'dailyBar': {'t': f'{day}T04:00:00Z', 'c': close}}
    if prev is not None:
        v['prevDailyBar'] = {'t': '2026-09-24T04:00:00Z', 'c': prev}
    if quote_at:
        v['latestQuote'] = {'t': alpaca_ts(quote_at)}
    return regime._snap(v, alpaca_ts(fetched) if fetched else None)


class LivePoints(unittest.TestCase):
    """#409: the three edge cases that predate #392, and the session boundary."""

    def setUp(self):
        self.b = market(up=True)  # bars through Thursday 2026-09-24
        self.last = self.b['UUP'][-1]['c']

    def dollar(self, live, now):
        return next(c for c in regime.components(self.b, live, None, now) if c['key'] == 'dollar')

    def test_1_an_evening_post_market_print_is_never_a_live_point(self):
        eve = ny(2026, 9, 25, 16, 45)  # Friday; UUP's latest IEX trade is a 16:34:47 print, 3% off its close
        post = {'price': self.last * 1.03, 'prev_close': self.last, 'at': alpaca_ts(ny(2026, 9, 25, 16, 34, 47)), 'fetched_at': alpaca_ts(eve)}
        c = self.dollar({'UUP': post}, eve)
        self.assertEqual([d['id'] for d in c['z_metric']['inputs']], ['UUP:bar'])
        self.assertEqual(c['excluded_inputs'][0]['id'], 'UUP:trade')
        self.assertIn('extended hours', c['excluded_inputs'][0]['reason'])
        base = self.dollar({}, eve)
        self.assertEqual((c['value'], c['z']), (base['value'], base['z']))  # the print moved nothing
        # with the snapshot's regular-session bar (taken after the close), its close is the point, never the print
        snap = snapshot(self.last * 1.001, '2026-09-25', self.last * 1.03, ny(2026, 9, 25, 16, 34, 47), fetched=eve, prev=self.last)
        d = self.dollar({'UUP': snap}, eve)
        self.assertEqual([(x['id'], x['observed_at_basis'], x['status']) for x in d['z_metric']['inputs']],
                         [('UUP:bar', 'session', 'ok'), ('UUP:daily_bar', 'snapshot', 'ok')])
        self.assertAlmostEqual(d['value'], round((self.last * 1.001 / self.b['UUP'][-20]['c'] - 1) * 100, 1), places=6)
        self.assertEqual(d['z_metric']['status'], 'ok')
        self.assertIsNone(regime.score_gate(d))  # it counts in the score

    def test_2_a_pre_market_print_in_the_session_is_neither_a_live_point_nor_an_ok_move(self):
        early = ny(2026, 9, 25, 9, 35)
        pre = {'price': self.last * 1.01, 'prev_close': self.last, 'at': alpaca_ts(ny(2026, 9, 25, 9, 15)), 'fetched_at': alpaca_ts(early)}
        c = self.dollar({'UUP': pre}, early)
        self.assertEqual([d['id'] for d in c['z_metric']['inputs']], ['UUP:bar'])
        self.assertIn('extended hours', c['excluded_inputs'][0]['reason'])
        x = regime.leaning('UUP', 'UUP', 'US dollar', self.b, {'UUP': pre}, RULES, {}, early)
        self.assertEqual((x['today_basis'], x['today_metric']['status']), ('extended', 'stale'))
        self.assertNotIn('extended', regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0])
        # a 09:31 regular-hours trade read at 09:35 is the open session's point and an ok intraday move
        reg = {**pre, 'at': alpaca_ts(ny(2026, 9, 25, 9, 31))}
        self.assertEqual([d['id'] for d in self.dollar({'UUP': reg}, early)['z_metric']['inputs']], ['UUP:bar', 'UUP:trade'])
        y = regime.leaning('UUP', 'UUP', 'US dollar', self.b, {'UUP': reg}, RULES, {}, early)
        self.assertEqual((y['today_basis'], y['today_metric']['status']), ('intraday', 'ok'))

    def test_the_move_is_served_with_its_price_and_session(self):
        # #2360: a tile printed the last daily bar's close beside the read's move with no date; the leaning now serves the
        # price its move is measured at and the session it belongs to, so the tile prints one mark with its session.
        early = ny(2026, 9, 25, 9, 35)
        reg = {'price': self.last * 1.01, 'prev_close': self.last, 'at': alpaca_ts(ny(2026, 9, 25, 9, 31)), 'fetched_at': alpaca_ts(early)}
        x = regime.leaning('UUP', 'UUP', 'US dollar', self.b, {'UUP': reg}, RULES, {}, early)
        self.assertEqual((x['today_basis'], x['today_price'], x['today_session']), ('intraday', reg['price'], '2026-09-25'))
        eve = ny(2026, 9, 25, 16, 45)
        snap = snapshot(self.last * 1.001, '2026-09-25', self.last * 1.03, ny(2026, 9, 25, 16, 34, 47), fetched=eve, prev=self.last)
        y = regime.leaning('UUP', 'UUP', 'US dollar', self.b, {'UUP': snap}, RULES, {}, eve)
        self.assertEqual((y['today_basis'], y['today_price'], y['today_session']), ('session', self.last * 1.001, '2026-09-25'))
        z = regime.leaning('UUP', 'UUP', 'US dollar', self.b, {}, RULES, {}, eve)  # no move: no price, no session
        self.assertEqual((z['today_pct'], z['today_price'], z['today_session']), (None, None, None))

    def test_3_without_a_previous_close_the_move_keeps_the_leanings_trade_rules(self):
        eve = ny(2026, 9, 25, 17)
        lean = lambda tip, now=eve: regime.leaning('UUP', 'UUP', 'US dollar', self.b, {'UUP': tip}, RULES, {}, now)
        post = {'price': self.last * 1.02, 'at': alpaca_ts(ny(2026, 9, 25, 16, 34, 47)), 'fetched_at': alpaca_ts(eve)}  # no prev_close
        x = lean(post)
        self.assertEqual((x['today_pct'], x['today_basis'], x['today_metric']['status']), (2.0, 'extended', 'stale'))
        self.assertEqual({d['id']: d['status'] for d in x['today_metric']['inputs']}, {'UUP:bar': 'ok', 'UUP:trade': 'stale'})
        # a closing-window trade from a snapshot fetched after the close is the session's move ...
        close = {'price': self.last * 1.02, 'at': alpaca_ts(ny(2026, 9, 25, 15, 59, 30)), 'fetched_at': alpaca_ts(ny(2026, 9, 25, 16, 0, 10))}
        y = lean(close)
        self.assertEqual((y['today_basis'], y['today_metric']['status']), ('session', 'ok'))
        self.assertEqual([d['observed_session'] for d in y['today_metric']['inputs'] if d['id'] == 'UUP:bar'], ['2026-09-24'])
        # ... never from one fetched before the close (the no-previous-close path had no such check)
        z = lean({**close, 'fetched_at': alpaca_ts(ny(2026, 9, 25, 15, 59, 31))})
        self.assertEqual((z['today_basis'], z['today_metric']['status']), ('stale', 'stale'))
        self.assertNotIn('S&P 500', regime.summarize({}, {}, [{**z, 'asset': 'SPY'}], [], [], [], {})[0])
        # without the previous session's bar there is no reference, so no move
        self.assertIsNone(regime.leaning('UUP', 'UUP', 'US dollar', {'UUP': cut(self.b['UUP'], '2026-09-23')}, {'UUP': close}, RULES, {},
                                         eve)['today_pct'])

    def test_the_session_boundary_before_and_after_the_close(self):
        inside = {'price': self.last * 1.01, 'prev_close': self.last, 'at': alpaca_ts(ny(2026, 9, 25, 15, 59, 30)),
                  'fetched_at': alpaca_ts(ny(2026, 9, 25, 15, 59, 31))}
        ids = lambda live, now: [d['id'] for d in self.dollar(live, now)['z_metric']['inputs']]
        self.assertEqual(ids({'UUP': inside}, ny(2026, 9, 25, 15, 59, 45)), ['UUP:bar', 'UUP:trade'])  # the open session's point
        # the same snapshot after the close: fetched before it, it is not the close, and the bars are due through Thursday
        c = self.dollar({'UUP': inside}, ny(2026, 9, 25, 16, 5))
        self.assertEqual(([d['id'] for d in c['z_metric']['inputs']], c['z_metric']['status']), (['UUP:bar'], 'ok'))
        self.assertIn("not its close", c['excluded_inputs'][0]['reason'])
        # 20 minutes after the close the bars are due through Friday: without Friday's close the component is stale and
        # the score leaves it out ...
        late = ny(2026, 9, 25, 16, 25)
        stale = self.dollar({'UUP': inside}, late)
        self.assertEqual(stale['z_metric']['status'], 'stale')
        self.assertIn('left out, stale', regime.score_gate(stale))
        # ... with the snapshot's regular-session close (taken after the close) it is current
        snap = snapshot(self.last * 1.01, '2026-09-25', self.last * 1.01, ny(2026, 9, 25, 15, 59, 30), fetched=ny(2026, 9, 25, 16, 0, 10),
                        prev=self.last)
        self.assertEqual(self.dollar({'UUP': snap}, late)['z_metric']['status'], 'ok')
        # and once the bars hold Friday, no live point is needed
        b = {**self.b, 'UUP': self.b['UUP'] + [{'d': '2026-09-25', 'o': 1, 'h': 1, 'l': 1, 'c': self.last * 1.01}]}
        done = next(x for x in regime.components(b, {'UUP': snap}, None, late) if x['key'] == 'dollar')
        self.assertEqual(([d['id'] for d in done['z_metric']['inputs']], done['z_metric']['status']), (['UUP:bar'], 'ok'))

    def test_a_pair_appends_a_point_only_when_both_legs_are_of_the_same_session(self):
        # #503 QA (M14): Friday 10:00 ET. SPY has the open session's trade; TLT's bars stop at Wednesday and its snapshot
        # (fetched a minute ago) still shows Thursday's regular-session bar. Different sessions: no point is appended
        now = ny(2026, 9, 25, 10)
        b = {**self.b, 'TLT': cut(self.b['TLT'], '2026-09-23')}
        live = {'SPY': {'price': b['SPY'][-1]['c'], 'prev_close': b['SPY'][-1]['c'], 'at': alpaca_ts(ny(2026, 9, 25, 9, 58))},
                'TLT': snapshot(b['TLT'][-1]['c'], '2026-09-24', b['TLT'][-1]['c'], ny(2026, 9, 24, 15, 59), fetched=ny(2026, 9, 25, 9, 59))}
        self.assertEqual(regime.live_point(b, live, 'TLT', now)[0]['session'], '2026-09-24')
        self.assertEqual(regime.live_point(b, live, 'SPY', now)[0]['session'], '2026-09-25')
        cs = regime.component_series(b, live, 'SPY', 'TLT', now)
        common = sorted({r['d'] for r in b['SPY']} & {r['d'] for r in b['TLT']})
        self.assertEqual((cs['live'], len(cs['xs']), [d['id'] for d in cs['inputs']]), (False, len(common), ['SPY:bar', 'TLT:bar']))
        self.assertEqual({x['id']: x['reason'] for x in cs['excluded']},
                         {'SPY:trade': 'TLT has no live point for 2026-09-25', 'TLT:daily_bar': 'SPY has no live point for 2026-09-24'})
        # the same legs on one session are appended
        both = {**live, 'TLT': {'price': b['TLT'][-1]['c'], 'prev_close': b['TLT'][-1]['c'], 'at': alpaca_ts(ny(2026, 9, 25, 9, 57))}}
        same = regime.component_series({**b, 'TLT': self.b['TLT']}, both, 'SPY', 'TLT', now)
        self.assertEqual((same['live'], [d['id'] for d in same['inputs']]), (True, ['SPY:bar', 'TLT:bar', 'SPY:trade', 'TLT:trade']))

    def test_a_stale_intraday_trade_is_left_out_and_the_component_reads_its_bars(self):
        noon = ny(2026, 9, 25, 12, 30)
        old = {'price': self.last * 1.05, 'prev_close': self.last, 'at': alpaca_ts(ny(2026, 9, 25, 11, 45))}  # 45 minutes old
        c = self.dollar({'UUP': old}, noon)
        self.assertEqual(([d['id'] for d in c['z_metric']['inputs']], c['z_metric']['status']), (['UUP:bar'], 'ok'))
        self.assertIn('stale', c['excluded_inputs'][0]['reason'])
        self.assertEqual(c['value'], self.dollar({}, noon)['value'])


class Treasury(unittest.TestCase):
    """#482 and #122 item 3: judged on the bond-market calendar and a stated grace (a heuristic, not a Treasury rule)."""

    def setUp(self):
        regime._CACHE.clear()
        regime._STATUS.clear()

    def data(self, through, **extra):
        rows = [{'date': d, 'curve': {'2Y': 4.0 + i / 100, '10Y': 4.5 + i / 100, '3M': 4.2}} for i, d in enumerate(through)]
        return {'records': rows, 'url': 'u', **extra}

    def test_columbus_and_veterans_day_have_no_record_and_are_not_stale(self):
        self.assertFalse({'2026-10-12', '2026-11-11'} & nyse_calendar.HOLIDAYS)  # NYSE trades both days
        fri = self.data(['2026-10-08', '2026-10-09'])
        for now in (ny(2026, 10, 12, 20), ny(2026, 10, 13, 11)):  # Columbus Day evening; Tuesday before noon
            r = regime.rates_view(fri, now)
            self.assertEqual((r['status'], r['expected_date'], r['records_behind']), ('ok', '2026-10-09', 0), now)
        self.assertEqual(regime.rates_view(fri, ny(2026, 10, 14, 12))['status'], 'stale')  # Tuesday's curve overdue
        tue = self.data(['2026-11-09', '2026-11-10'])
        self.assertEqual(regime.rates_view(tue, ny(2026, 11, 11, 20))['status'], 'ok')  # Veterans Day
        self.assertEqual(regime.rates_view(tue, ny(2026, 11, 12, 13))['status'], 'ok')  # its curve never comes
        self.assertEqual(regime.rates_view(tue, ny(2026, 11, 13, 12))['status'], 'stale')

    def test_after_the_close_and_on_an_early_close_the_latest_published_curve_is_ok(self):
        thu = self.data(['2026-09-23', '2026-09-24'])
        r = regime.rates_view(thu, ny(2026, 9, 25, 16, 30))  # Friday's curve is not out yet: Thursday is the latest published
        self.assertEqual((r['status'], r['observed_date'], r['comparison_date'], r['comparison_business_days']),
                         ('ok', '2026-09-24', '2026-09-23', 1))
        self.assertEqual((r['period'], r['intraday'], r['publication'], r['grace_hours']), ('daily', False, 'latest published', 12.0))
        # the day after Thanksgiving: NYSE closes at 13:00 and the bond market at 14:00; Wednesday's curve is the latest
        wed = self.data(['2026-11-24', '2026-11-25'])
        self.assertEqual(regime.rates_view(wed, ny(2026, 11, 27, 14, 30))['status'], 'ok')

    def test_a_failed_retrieval_is_kept_apart_from_the_observation(self):
        r = regime.rates_view(self.data(['2026-09-24', '2026-09-25'], retrieved_at='2026-09-26T13:00:00+00:00',
                                        retrieval_error='OSError: timed out'), ny(2026, 9, 26, 10))
        self.assertEqual((r['status'], r['observed_date'], r['retrieved_at'], r['retrieval_error']),
                         ('stale', '2026-09-25', '2026-09-26T13:00:00+00:00', 'OSError: timed out'))
        self.assertIn('retrieval failed', r['status_reason'])
        ok = regime.rates_view(self.data(['2026-09-24', '2026-09-25'], retrieved_at='2026-09-26T13:00:00+00:00'), ny(2026, 9, 26, 10))
        self.assertEqual((ok['status'], ok['retrieval_error']), ('ok', None))

    def test_the_fetch_records_its_retrieval_time_and_error(self):
        calls = []

        def fake(url, headers=None, timeout=None):
            calls.append(url)
            if len(calls) > 1:
                raise OSError('timed out')
            return TSY.encode()
        sat = ny(2026, 9, 26, 10)
        with patch.object(regime, '_fetch', side_effect=fake):
            first = regime.treasury_curve(sat)
            key = 'treasury:202609'
            t, v = regime._CACHE[key]
            regime._CACHE[key] = (t - regime.TTL['treasury'] - 1, v)
            second = regime.treasury_curve(sat)
        self.assertIsNone(first['retrieval_error'])
        self.assertEqual(second['records'], first['records'])  # the last good records, with their own dates
        self.assertEqual(second['retrieved_at'], regime._iso(datetime.fromtimestamp(t - regime.TTL['treasury'] - 1, timezone.utc)))
        self.assertIn('timed out', second['retrieval_error'])

    def test_the_strip_always_carries_the_dates_and_status(self):
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=inputs(), now=ny(2026, 9, 26, 10))
        s = session_summary.rates(r)
        self.assertEqual((s['yield_pct'], s['change_bp'], s['observed_date'], s['comparison_date'], s['status'], s['period'], s['intraday']),
                         (5.17, -1.0, '2026-09-25', '2026-09-24', 'ok', 'daily', False))
        self.assertEqual(s['label'], 'US Treasury 10Y 5.17%, -1.0 bp vs 2026-09-24; daily, latest published 2026-09-25; ok')
        # without a previous record the date and status stay, and the change is named as absent
        one = {**r, 'rates': regime.rates_view({'records': regime.parse_treasury_csv(TSY)[-1:]}, ny(2026, 9, 26, 10))}
        s1 = session_summary.rates(one)
        self.assertEqual((s1['change_bp'], s1['observed_date'], s1['status']), (None, '2026-09-25', 'ok'))
        self.assertIn('latest published 2026-09-25; ok', s1['label'])
        self.assertIn('rates', session_summary.build(r, None, ny(2026, 9, 26, 10), 600))
        self.assertIsNone(session_summary.rates({'at': 'x'}))

    def test_a_prior_months_one_off_error_is_gone_once_it_is_no_longer_served(self):
        # #503 QA (TSY-1): on Oct 1 October has one record, September's fetch (needed for the comparison) fails; on Oct 2
        # October has two records and September is not read: its error must not linger in rates, the strip or sources
        oct_rows = [TSY.splitlines()[0], '10/01/2026,4.00,4.10,4.15,4.20,4.30,4.30,4.45,4.80,4.90,4.95,5.00,5.10,5.50,5.40']
        state = {'oct': '\n'.join(oct_rows) + '\n', 'sep_fails': True}

        def fake(url, headers=None, timeout=None):
            if 'month=202610' in url:
                return state['oct'].encode()
            if state['sep_fails']:
                raise OSError('503 Service Unavailable')
            return TSY.encode()
        oct1, oct2 = ny(2026, 10, 1, 19), ny(2026, 10, 2, 19)
        with patch.object(regime, '_fetch', side_effect=fake):
            first = regime.treasury_curve(oct1)
        self.assertEqual((first['retrieval_error'], first['records'][-1]['date']), (None, '2026-10-01'))
        self.assertIn('503', first['comparison_error'])
        r1 = regime.rates_view(first, oct1, first['retrieval_error'])
        self.assertEqual((r1['status'], r1['previous'], r1['error']), ('ok', None, None))  # the comparison alone never stales it
        self.assertIn("last month's retrieval failed", r1['status_reason'])
        state['oct'] += '10/02/2026,4.01,4.10,4.15,4.21,4.30,4.30,4.45,4.81,4.90,4.95,5.00,5.12,5.50,5.41\n'
        regime._CACHE.clear()  # October refreshes; September is no longer read
        with patch.object(regime, '_fetch', side_effect=fake):
            second = regime.treasury_curve(oct2)
        self.assertEqual((second['retrieval_error'], second['comparison_error']), (None, None))
        self.assertNotIn('treasury:202609', regime.source_status())
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs={**inputs(), 'rates': second}, now=oct2)
        self.assertEqual((r['rates']['status'], r['rates']['error'], r['rates']['retrieval_error']), ('ok', None, None))
        src = next(x for x in r['sources'] if x['name'].startswith('U.S. Treasury'))
        self.assertEqual((src['ok'], src['error']), (True, None))
        self.assertIsNone(session_summary.rates(r)['retrieval_error'])
        tsy = next(i for i in session_summary.facts(r, oct2, 600)['inputs'] if i['source'].startswith('U.S. Treasury'))
        self.assertEqual((tsy['status'], tsy['error']), ('ok', None))
        # the strip never falls back to another error field
        self.assertIsNone(session_summary.rates({'rates': {**r['rates'], 'error': 'old: boom'}})['retrieval_error'])

    def test_at_a_month_start_a_failed_fetch_serves_last_months_cached_curve_as_stale(self):
        # #503 QA (TSY-2): September was read on Sep 28; on Oct 1 October's first fetch fails with nothing cached
        calls = []

        def fake(url, headers=None, timeout=None):
            calls.append(url)
            if 'month=202610' in url:
                raise OSError('timed out')
            return TSY.encode()
        with patch.object(regime, '_fetch', side_effect=fake):
            regime.treasury_curve(ny(2026, 9, 28, 12))
            got = regime.treasury_curve(ny(2026, 10, 1, 10))
        self.assertEqual((got['records'][-1]['date'], got['url'].count('202609')), ('2026-09-25', 2))
        self.assertIn('timed out', got['retrieval_error'])
        self.assertEqual(got['retrieved_at'], regime._iso(datetime.fromtimestamp(regime._CACHE['treasury:202609'][0], timezone.utc)))
        r = regime.rates_view(got, ny(2026, 10, 1, 10), got['retrieval_error'])
        self.assertEqual((r['status'], r['observed_date'], r['comparison_date']), ('stale', '2026-09-25', '2026-09-24'))
        # with nothing cached for either month it is None, and the read says error
        regime._CACHE.clear()
        with patch.object(regime, '_fetch', side_effect=OSError('down')):
            self.assertIsNone(regime.treasury_curve(ny(2026, 10, 1, 10)))

    def test_the_bond_calendar(self):
        self.assertFalse(bond_calendar.business_day(date(2026, 10, 12)))
        self.assertTrue(bond_calendar.business_day(date(2026, 11, 27)))  # an early close is a business day
        self.assertEqual(bond_calendar.previous_business_day(date(2026, 10, 13)), date(2026, 10, 9))
        self.assertEqual(bond_calendar.business_days_between(date(2026, 10, 8), date(2026, 10, 13)), 2)  # 10-09, 10-13
        self.assertGreaterEqual(bond_calendar.covered_through(), 2027)
        # the two calendars lapse together, so one coverage check covers both (#503 QA)
        self.assertEqual((bond_calendar.FIRST_YEAR, bond_calendar.covered_through()), (nyse_calendar.FIRST_YEAR, nyse_calendar.covered_through()))
        self.assertEqual({d[:4] for d in bond_calendar.HOLIDAYS}, {str(y) for y in range(bond_calendar.FIRST_YEAR, bond_calendar.LAST_YEAR + 1)})
        self.assertFalse(regime.rates_view({'records': [{'date': '2028-01-03', 'curve': {'10Y': 4.0}}]}, ny(2028, 1, 4, 13))['calendar_covered'])
        # every NYSE full closure is a bond holiday too, but the 2025-01-09 day of mourning and the 2026-04-03 Good Friday
        # (a jobs-report day), both bond-market early closes
        self.assertEqual(sorted(set(nyse_calendar.HOLIDAYS) - bond_calendar.HOLIDAYS), ['2025-01-09', '2026-04-03'])


class RegimeFreshness(unittest.TestCase):
    """#122 item 4."""

    def build(self, now=NOW, **over):
        with patch.object(regime, 'rules', return_value=RULES):
            return regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs={**inputs(), **over}, now=now)

    def hist_with_friday(self, fetched):
        """CBOE history through Thursday plus a Friday 2026-09-25 row (VIX 20.0, VIX3M 21.0) fetched at ``fetched``."""
        hist = vix_hist()
        hist['VIX'] = hist['VIX'] + [('2026-09-25', 20.0)]
        hist['VIX3M'] = hist['VIX3M'] + [('2026-09-25', 21.0)]
        hist['fetched_at'] = {'VIX': alpaca_ts(fetched), 'VIX3M': alpaca_ts(fetched)}
        return hist

    def test_a_morning_quote_never_replaces_the_same_days_recorded_close(self):
        hist = self.hist_with_friday(ny(2026, 9, 25, 17))  # fetched after 16:15 ET: Friday's recorded close
        morning = {'price': 17.0, 'prev_close': 15.5, 'at': alpaca_ts(ny(2026, 9, 25, 10))}
        for now in (ny(2026, 9, 25, 18), ny(2026, 9, 26, 12)):  # Friday evening, Saturday
            g = regime.vix_gauge(hist, {'VIX': morning, 'VIX3M': {**morning, 'price': 18.0}}, now)
            self.assertEqual((g['level'], g['as_of'], g['intraday'], g['source'], g['series'][-1]), (20.0, '2026-09-25 close', False, 'cboe-history', 20.0), now)
            self.assertAlmostEqual(g['term_series'][-1], 20.0 / 21.0)
        # while the session is open, a row CBOE wrote during it is still replaced by the fresher quote
        partial = self.hist_with_friday(ny(2026, 9, 25, 12))
        live = regime.vix_gauge(partial, {'VIX': {**morning, 'at': alpaca_ts(ny(2026, 9, 25, 12, 20))}}, ny(2026, 9, 25, 12, 30))
        self.assertEqual((live['level'], live['intraday'], live['series'][-1]), (17.0, True, 17.0))
        # without a fetch time a past session's row counts as its close, today's does not
        bare = {k: v for k, v in hist.items() if k != 'fetched_at'}
        self.assertTrue(regime.recorded_close(bare, 'VIX', ny(2026, 9, 26, 12)))
        self.assertFalse(regime.recorded_close(bare, 'VIX', ny(2026, 9, 25, 18)))
        # a quote of a newer session than the history is appended, as before
        newer = regime.vix_gauge(vix_hist(), {'VIX': morning}, ny(2026, 9, 25, 10, 5))
        self.assertEqual((newer['level'], len(newer['series'])), (17.0, 301))

    def test_after_1600_a_row_written_during_the_session_never_beats_its_fresher_quote(self):
        # #503 QA TZ-1: CBOE's history fetched at 12:00 holds a partial Friday row (20.0); the delayed quotes run to 16:15
        partial = self.hist_with_friday(ny(2026, 9, 25, 12))
        for q_at, now in (((16, 4), (16, 5)), ((16, 13), (16, 14)), ((16, 14), (16, 30))):
            quote = {'price': 17.5, 'prev_close': 15.5, 'at': alpaca_ts(ny(2026, 9, 25, *q_at))}
            g = regime.vix_gauge(partial, {'VIX': quote}, ny(2026, 9, 25, *now))
            self.assertEqual((g['level'], g['source'], g['series'][-1], len(g['series'])), (17.5, 'cboe-delayed', 17.5, 301), now)
            comp = next(c for c in regime.components({}, {}, g, ny(2026, 9, 25, *now)) if c['key'] == 'vix')
            self.assertEqual(comp['metric']['status'], 'ok', now)
        # once the history is fetched after 16:15 ET, its row is Friday's recorded close and wins
        final = self.hist_with_friday(ny(2026, 9, 25, 16, 20))
        g = regime.vix_gauge(final, {'VIX': {'price': 17.5, 'at': alpaca_ts(ny(2026, 9, 25, 16, 14))}}, ny(2026, 9, 25, 16, 30))
        self.assertEqual((g['level'], g['as_of'], g['source']), (20.0, '2026-09-25 close', 'cboe-history'))

    def test_before_the_open_a_pre_open_quote_never_displaces_the_last_close(self):
        # #503 QA TZ-2: Monday 08:00 ET, the history holds Friday's close (fetched Friday 18:00); CBOE quotes VIX from 03:15
        hist = self.hist_with_friday(ny(2026, 9, 25, 18))
        pre = {'price': 22.0, 'prev_close': 20.0, 'at': alpaca_ts(ny(2026, 9, 28, 7, 45))}
        now = ny(2026, 9, 28, 8)
        g = regime.vix_gauge(hist, {'VIX': pre, 'VIX3M': {**pre, 'price': 23.0}}, now)
        self.assertEqual((g['level'], g['as_of'], g['source'], len(g['series'])), (20.0, '2026-09-25 close', 'cboe-history', 301))
        comps = {c['key']: c for c in regime.components({}, {}, g, now)}
        self.assertEqual((regime.score_gate(comps['vix']), regime.score_gate(comps['vix_term'])), (None, None))  # still in the score
        # at 09:31 the same Monday's quote is the open session's and is used
        live = regime.vix_gauge(hist, {'VIX': {**pre, 'at': alpaca_ts(ny(2026, 9, 28, 9, 31))}}, ny(2026, 9, 28, 9, 35))
        self.assertEqual((live['level'], live['intraday']), (22.0, True))
        # when the last close is itself stale (Tuesday 08:00: Monday's close is missing), the newer quote is shown, stale
        stale = regime.vix_gauge(hist, {'VIX': {**pre, 'at': alpaca_ts(ny(2026, 9, 29, 7, 45))}}, ny(2026, 9, 29, 8))
        self.assertEqual((stale['level'], stale['source']), (22.0, 'cboe-delayed'))

    def test_the_score_counts_current_components_and_names_those_left_out(self):
        b = market(up=True)
        b['IEF'] = cut(b['IEF'], '2026-09-10')  # IEF stopped: credit is stale
        r = self.build(bars=b)
        comps = {c['key']: c for c in r['regime']['components']}
        m = r['regime']['metric']
        self.assertEqual((comps['credit']['in_score'], comps['credit']['z_metric']['status']), (False, 'stale'))
        self.assertIn('IEF:bar (2026-09-10, stale)', comps['credit']['score_note'])
        self.assertEqual([x['key'] for x in m['excluded_components']], ['credit'])
        self.assertEqual((m['score_coverage'], m['coverage'], m['status'], m['affected']), ({'have': 8, 'need': 9}, {'have': 9, 'need': 9},
                                                                                           'partial', ['credit']))
        self.assertNotIn('credit', m['scored_components'])
        self.assertNotIn('IEF:bar', {d['id'] for d in m['inputs']})
        counted = [max(-2, min(2, c['z'])) for c in comps.values() if c['in_score']]
        self.assertEqual(r['regime']['score'], round(50 * sum(counted) / len(counted)))  # never scored on the stale credit z
        self.assertIn('credit left out as not current', r['today']['summary'])
        self.assertIn('left out: credit', r['regime']['freshness']['note'])
        # #503 QA (M17b): credit reads risk-on, yet a left-out component leads nothing and is no risk-on driver
        self.assertEqual(comps['credit']['read'], 'risk-on')
        self.assertNotIn('credit', r['today']['headline'].lower())
        drivers = r['today']['summary'].split('risk-on from ')[1].split(';')[0]
        self.assertNotIn('credit', drivers)
        # #503 QA (M18): the agreement names credit as not current, never as agreeing
        a = r['regime']['agreement']
        self.assertEqual(a['not_current'], ['credit'])
        self.assertEqual(next(x['relation'] for x in a['inputs'] if x['key'] == 'credit'), 'not current')
        self.assertNotIn('credit', a['agree'] + a['conflict'])
        # every component stale: no score, and the status says stale rather than missing
        late = self.build(now=NOW + timedelta(days=10), vix_quotes={}, fear_greed={})
        self.assertEqual((late['regime']['score'], late['regime']['label'], late['regime']['metric']['status'],
                          late['regime']['metric']['score_coverage']['have']), (None, 'unknown', 'stale', 0))
        self.assertIn('no reading', late['today']['summary'])

    def test_with_fewer_than_three_current_nothing_counts(self):
        # #503 QA (R2, R3): the bars stopped two weeks ago, the VIX quote is fresh, so only vix and vix_term are current:
        # no score, and every served field says so consistently
        b = {k: cut(v, '2026-09-10') for k, v in market(up=True).items()}
        r = self.build(bars=b)
        reg, m = r['regime'], r['regime']['metric']
        self.assertEqual((reg['score'], reg['label'], m['status']), (None, 'unknown', 'stale'))
        self.assertEqual((m['scored_components'], m['instruments'], m['inputs'], m['score_coverage']), ([], [], [], {'have': 0, 'need': 9}))
        self.assertEqual({c['key']: c['in_score'] for c in reg['components']}, {c['key']: False for c in reg['components']})
        current = {c['key'] for c in reg['components'] if regime.score_gate(c) is None}
        self.assertEqual(current, {'vix', 'vix_term'})
        self.assertEqual({c['key']: c['score_note'] for c in reg['components'] if c['key'] in current},
                         {k: 'no score: fewer than 3 components are current' for k in current})
        a = reg['agreement']
        self.assertEqual((a['label'], a['agree'], a['conflict']), (None, [], []))
        self.assertEqual(sorted(x['key'] for x in a['inputs'] if x['kind'] == 'component' and x['relation'] != 'not current'), [])
        self.assertTrue(r['today']['headline'].startswith('Regime unknown'))

    def test_compute_time_is_kept_apart_from_the_inputs_observations(self):
        r = self.build()
        reg = r['regime']
        self.assertEqual(reg['computed_at'], '2026-09-25T16:30:00+00:00')
        self.assertEqual(reg['observed_newest'], '2026-09-25T16:10:00+00:00')  # the VIX quote's own time, not the compute time
        self.assertEqual(reg['observed_oldest'], '2026-09-24')  # a daily bar keeps its session date
        self.assertEqual((reg['freshness']['status'], reg['freshness']['computed_at'], reg['freshness']['period']),
                         ('ok', '2026-09-25T16:30:00+00:00', 'intraday'))
        self.assertEqual(r['gauges']['computed_at'], '2026-09-25T16:30:00+00:00')
        v = r['gauges']['vix']['freshness']
        self.assertEqual((v['status'], v['observed_at'], v['period']), ('ok', '2026-09-25T16:10:00+00:00', 'intraday'))
        self.assertIn('delayed CBOE quote of 2026-09-25 12:10 ET', v['note'])

    def test_the_score_period_reads_close_once_the_session_has_closed(self):
        # critic 2026-10-13 rank 10: 03:55 UTC on Tuesday 2026-09-22, eight hours after Monday's close; every input is
        # Monday's close (the VIX quote of 16:10 ET, the daily bars through 2026-09-21), so the period is 'close', not
        # 'intraday' as any live basis used to read. In session (Friday 12:30 ET with a 12:10 ET quote) it stays 'intraday'.
        monday = '2026-09-21'
        q = {'price': 16.0, 'prev_close': 15.5, 'at': '2026-09-21T20:10:00+00:00'}
        bars = {k: cut(v, monday) for k, v in market(up=True).items()}
        hist = {k: [(d, v) for d, v in rows if d <= monday] for k, rows in vix_hist().items()}
        r = self.build(now=datetime(2026, 9, 22, 3, 55, tzinfo=timezone.utc), bars=bars, vix_history=hist,
                       vix_quotes={'VIX': q, 'VIX9D': {**q, 'price': 15.0}, 'VIX3M': {**q, 'price': 18.0}})
        f = r['regime']['freshness']
        self.assertIsNotNone(r['regime']['score'])
        self.assertEqual((f['observed_session'], f['period'], f['status']), (monday, 'close', 'ok'))
        self.assertIn('quote', {d['observed_at_basis'] for d in r['regime']['metric']['inputs']})  # a live basis, still 'close'
        self.assertEqual(self.build()['regime']['freshness']['period'], 'intraday')
        # a snapshot's regular-session bar after the close (basis 'snapshot') is a close too, never intraday
        block = {'inputs': [{'observed_at_basis': 'snapshot', 'calendar': 'nyse', 'observed_session': '2026-09-25'}]}
        self.assertEqual(regime.score_period(block, datetime(2026, 9, 26, 3, 55, tzinfo=timezone.utc)), 'close')
        self.assertEqual(regime.score_period(block, NOW), 'close')
        block = {'inputs': [{'observed_at_basis': 'trade', 'calendar': 'nyse', 'observed_session': '2026-09-25'}]}
        self.assertEqual(regime.score_period(block, NOW), 'intraday')
        self.assertEqual(regime.score_period(block, datetime(2026, 9, 25, 20, 30, tzinfo=timezone.utc)), 'close')  # 16:30 ET

    def test_fear_and_greed_freshness_follows_each_publisher(self):
        crypto = regime.parse_crypto_fng(FNG)  # stamped 2026-09-25 00:00 UTC
        m = lambda now: regime.gauge_provenance(None, {'crypto': crypto}, now)['fear_greed_crypto']['status']
        self.assertEqual([m(datetime(2026, 9, 25, 16, 30, tzinfo=timezone.utc)), m(datetime(2026, 9, 26, 5, 59, tzinfo=timezone.utc)),
                          m(datetime(2026, 9, 26, 6, 0, tzinfo=timezone.utc))], ['ok', 'ok', 'stale'])  # FNG_CRYPTO_GRACE
        stocks = regime.parse_cnn_fng(CNN)  # updated Friday 12:20 ET
        s = lambda now: regime.gauge_provenance(None, {'stocks': stocks}, now)['fear_greed_stocks']['status']
        self.assertEqual([s(ny(2026, 9, 25, 15)), s(ny(2026, 9, 26, 12)), s(ny(2026, 9, 28, 15, 59)), s(ny(2026, 9, 28, 16, 1))],
                         ['ok', 'ok', 'ok', 'stale'])  # stale once Monday has closed without an update

    def test_the_narrative_explains_each_gauge_its_freshness_and_the_agreement(self):
        r = self.build()
        self.assertEqual(r['regime']['label'], 'risk-on')
        summary = r['today']['summary']
        self.assertIn('VIX 16.0 (expected 30-day S&P 500 volatility; delayed CBOE quote of 2026-09-25 12:10 ET)', summary)
        self.assertIn('stock fear & greed 38 (fear, CNN unofficial, updated 2026-09-25 12:20 ET)', summary)
        self.assertIn('crypto fear & greed 71 (greed, daily value for 2026-09-25 (UTC))', summary)
        self.assertIn('against the risk-on gauge, stock fear & greed conflicts while crypto fear & greed agrees', summary)
        a = r['regime']['agreement']
        self.assertEqual((a['conflict'][-1], 'fear_greed_crypto' in a['agree'], a['not_current']), ('fear_greed_stocks', True, []))
        self.assertTrue(3 <= len(summary.split('. ')) <= 6, summary)
        for k in ('stocks', 'crypto'):
            g = r['gauges']['fear_greed'][k]
            self.assertEqual((g['scored'], g['order_input'], g['freshness']['status']), (False, False, 'ok'))
            self.assertTrue(g['meaning'])
        self.assertIn("S&P 500's expected volatility", r['gauges']['vix']['meaning'])
        # a stale gauge is said to be stale and never counted as agreeing or conflicting
        old = self.build(now=ny(2026, 9, 28, 16, 30))
        self.assertIn('stale: updated 2026-09-25 12:20 ET', old['gauges']['fear_greed']['stocks']['freshness']['note'])
        self.assertIn('fear_greed_stocks', old['regime']['agreement']['not_current'])
        self.assertNotIn('stock fear & greed conflicts', old['today']['summary'])
        self.assertIn('VIX 16.0 (stale)', old['today']['headline'])
        facts = regime.brief_facts(old)
        self.assertEqual((facts['vix']['status'], facts['fear_greed']['stocks']['status']), ('stale', 'stale'))

    def test_sentiment_is_context_only(self):
        a = self.build()
        flipped = {'stocks': {**regime.parse_cnn_fng(CNN), 'value': 95, 'label': 'Extreme Greed'},
                   'crypto': {**regime.parse_crypto_fng(FNG), 'value': 5, 'label': 'Extreme Fear'}}
        b = self.build(fear_greed=flipped)
        self.assertEqual((a['regime']['score'], a['regime']['label'], a['regime']['metric']['inputs']),
                         (b['regime']['score'], b['regime']['label'], b['regime']['metric']['inputs']))
        self.assertEqual([x['direction'] for x in a['today']['leanings']], [x['direction'] for x in b['today']['leanings']])
        self.assertEqual(a['today']['bot_plan'], b['today']['bot_plan'])
        self.assertEqual((a['gauges']['order_input'], a['regime']['order_input']), (False, False))
        self.assertNotIn('fear', ' '.join(k for k, _ in regime.declared_components()))

    def test_sources_carry_their_own_freshness(self):
        r = self.build(now=ny(2026, 9, 28, 16, 30))  # Monday after the close: Thursday's bars and Friday's CNN read stale
        src = {s['name']: s for s in r['sources']}
        self.assertEqual((src['Alpaca daily bars (SIP history)']['ok'], src['Alpaca daily bars (SIP history)']['freshness']), (True, 'stale'))
        self.assertEqual(src['CNN Fear & Greed (unofficial endpoint)']['freshness'], 'stale')
        f = session_summary.facts(r, ny(2026, 9, 28, 16, 31), 600)
        self.assertEqual({i['source']: (i['status'], i['freshness']) for i in f['inputs']}['Alpaca daily bars (SIP history)'], ('ok', 'stale'))


if __name__ == '__main__':
    unittest.main()
