"""Expert critique round 4, backend slice account-truth-after-hours (ranks 9 and 22: R4-BB-07, R4-PPX-03, R4-TV-10,
R4-BB-17, R4-BB-02): after 16:00 ET the account numbers tell the official close from after-hours prints, the day bridge
names the fills it cannot attribute, and pulse's ``now.next`` lists what the bot does, not a scanner's cadence.

The fixture is production's /api/desk at 2026-10-08 21:32:46 UTC, NYSE closed (17:32 ET; tests/fixtures/
after_hours_2026-10-08.json says what it keeps). That read served VNQ at 89.61 with +$102.12 of day P&L on 111 shares,
inside an etf_open of +$112.18, while the market read served VNQ's session close as +0.7215% on the day (89.33).

The session closes the tests put in terminal/marketdata.py's cache are constructed, not recorded: no SIP bar of that
session was saved. Each is the ETF's prior close (its mark less its day P&L per share) moved by the market read's
``today_pct`` (an IEX regular-session close), to the cent: ``CLOSES``. BMY (no leaning) is put at its mark: no move after
the close. Known answers: VNQ's close 89.33, so 111 × (89.61 − 89.33) = +$31.08 of the +$102.12 printed after the close;
the after-hours moves add up to +$21.31, so etf_open +$112.18 = etf_session +$90.87 + etf_after_hours +$21.31.

The ledger part loads the fixture's fills into a temporary ledger: the ETH/USD stop sale of 1.88782 at 2486.07 at
15:21:24Z ($4,693.25, fee $11.73), the three lots it closed, and the probe round trips.

No network: ``fetch_json`` is replaced where the refresher reads, and netguard refuses the rest."""
import contextlib
from datetime import datetime, timezone
from decimal import Decimal
import copy
import io
import json
import os
import sqlite3
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import marketdata  # noqa: E402  terminal/marketdata.py
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from tests import netguard  # noqa: E402
from tests.test_api_trims import _Service  # noqa: E402  jobs and a temporary volume, restored after each test

netguard.install()

FIXTURE = json.loads((ROOT / 'tests' / 'fixtures' / 'after_hours_2026-10-08.json').read_text())
ASOF = datetime(2026, 10, 8, 21, 31, 41, 832606, tzinfo=timezone.utc)  # the account read (FIXTURE['account']['asOf'])
KEYS = {'ALPACA_DATA_KEY': '', 'ALPACA_DATA_SECRET': '', 'ALPACA_STRATEGY_KEY': 'PKTEST', 'ALPACA_STRATEGY_SECRET': 'test-secret',
        'STAGING': ''}  # test values


def by_symbol(rows):
    return {r['symbol']: r for r in rows}


def constructed_close(p):
    """The module docstring's construction: prior close × (1 + today_pct / 100), to the cent; the mark without a leaning."""
    pct = FIXTURE['market_read_today_pct'].get(p['symbol'])
    if pct is None:
        return p['current_price']
    prior = p['current_price'] - p['unrealized_intraday_pl'] / p['qty']
    return round(prior * (1 + pct / 100), 2)


CLOSES = {p['symbol']: constructed_close(p) for p in FIXTURE['positions'] if p['asset_class'] == 'us_equity'}


def snapshot(basis='sip', session='2026-10-08', closes=None, quotes=None):
    """``marketdata.marks()``' shape, with the constructed closes."""
    return {'closes': {s: {'session': session, 'price': c, 'basis': basis, 'read_at': '2026-10-08T21:31:00Z'}
                       for s, c in (CLOSES if closes is None else closes).items()},
            'quotes': quotes or {}, 'at': '2026-10-08T21:31:00Z', 'errors': {}}


def full_desk(account=None):
    """The full desk payload the fixture's parts make (as ``desk()`` assembles it before ``light_desk``)."""
    return {'at': FIXTURE['at'], 'stop_levels': FIXTURE['stops'],
            'accounts': {'alpaca_strategy': dict(account or FIXTURE['account']), 'alpaca_positions': copy.deepcopy(FIXTURE['positions']),
                         'sleeves': copy.deepcopy(FIXTURE['sleeves']), 'ai_ideas': {'ideas': copy.deepcopy(FIXTURE['ai_ideas'])}}}


def light(marks=None, account=None, closed=None):
    return service.light_desk(full_desk(account), derived={'by_scanner': {}, 'sources': {}}, closed=closed, marks=marks)


def exact(*values):
    return sum(Decimal(repr(v)) for v in values)


class AfterHoursMarks(unittest.TestCase):
    """R4-BB-07 / R4-PPX-03 / R4-TV-10 (rank 9): each US row says whether its mark is the session's close or a print since."""

    def test_vnq_known_answer(self):
        self.assertEqual(CLOSES['VNQ'], 89.33)  # 88.69 × 1.007215
        vnq = by_symbol(light(snapshot())['accounts']['positions_index'])['VNQ']
        self.assertEqual(vnq['session_close'], {'price': 89.33, 'session': '2026-10-08', 'basis': 'sip',
                                                'source': marketdata.CLOSE_SOURCES['sip']})
        self.assertEqual((vnq['mark_hours'], vnq['ext_change_usd'], vnq['mark_at']), ('extended', 31.08, '2026-10-08T21:31:41Z'))
        self.assertEqual((vnq['current_price'], vnq['unrealized_intraday_pl']), (89.61, 102.12))  # Alpaca's mark is served as it was

    def test_the_day_bridge_splits_etf_open_at_the_close_to_the_cent(self):
        parts = light(snapshot())['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['total'], parts['etf_open'], parts['crypto_open'], parts['unattributed']), (-601.37, 112.18, -531.72, -181.83))
        self.assertEqual((parts['etf_session'], parts['etf_after_hours']), (90.87, 21.31))
        self.assertEqual(exact(parts['etf_session'], parts['etf_after_hours']), exact(parts['etf_open']))
        self.assertEqual(exact(parts['etf_session'], parts['etf_after_hours'], parts['crypto_open'], parts['unattributed']),
                         exact(parts['total']))  # what JSON carries still adds up exactly
        rows = light(snapshot())['accounts']['positions_index']
        self.assertEqual(exact(*(r['ext_change_usd'] for r in rows if r['asset_class'] == 'us_equity')), exact(parts['etf_after_hours']))
        self.assertIn('etf_after_hours is the move of the marks since that close', parts['etf_split_note'])
        self.assertNotIn('Null now', parts['etf_split_note'])  # the split is served: no reason to give

    def test_a_mark_at_the_close_is_regular_and_a_short_moves_the_other_way(self):
        rows = by_symbol(light(snapshot())['accounts']['positions_index'])
        self.assertEqual((rows['BMY']['mark_hours'], rows['BMY']['ext_change_usd']), ('regular', 0.0))  # put at its mark
        self.assertEqual(rows['BMY']['session_close']['price'], 59.58)
        self.assertEqual((rows['IEF']['mark_hours'], rows['IEF']['ext_change_usd']), ('extended', -1.32))  # −22 × (89.49 − 89.43)
        self.assertEqual(rows['DBC']['ext_change_usd'], -9.0)  # 300 × (32.90 − 32.93): the print fell after the close
        self.assertNotIn('session_close', rows['YFIUSD'])  # coins have no session close

    def test_before_the_sip_bar_the_iex_close_is_named(self):
        rows = by_symbol(light(snapshot(basis='iex'))['accounts']['positions_index'])
        self.assertEqual((rows['VNQ']['session_close']['basis'], rows['VNQ']['session_close']['source']), ('iex', marketdata.CLOSE_SOURCES['iex']))
        self.assertEqual(rows['VNQ']['ext_change_usd'], 31.08)

    def test_during_regular_hours_the_mark_is_regular_and_all_of_etf_open_is_session(self):
        account = {**FIXTURE['account'], 'asOf': '2026-10-08T18:00:00+00:00'}  # 14:00 ET
        desk = light(snapshot(), account)
        vnq = by_symbol(desk['accounts']['positions_index'])['VNQ']
        self.assertEqual((vnq['session_close'], vnq['mark_hours'], vnq['ext_change_usd'], vnq['mark_at']),
                         (None, 'regular', 0.0, '2026-10-08T18:00:00Z'))
        parts = desk['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['etf_session'], parts['etf_after_hours']), (112.18, 0.0))

    def test_pre_market_and_weekends_read_the_last_closed_session(self):
        vnq = lambda asof, snap: by_symbol(light(snap, {**FIXTURE['account'], 'asOf': asof})['accounts']['positions_index'])['VNQ']
        friday_pre = vnq('2026-10-09T12:00:00+00:00', snapshot())  # Fri 08:00 ET: Thursday's close, a pre-market print
        self.assertEqual((friday_pre['session_close']['session'], friday_pre['mark_hours']), ('2026-10-08', 'extended'))
        saturday = vnq('2026-10-10T15:00:00+00:00', snapshot())  # Friday's close is the one, and it was not read: unknown
        self.assertEqual((saturday['session_close'], saturday['mark_hours']), (None, None))
        self.assertEqual(vnq('2026-10-10T15:00:00+00:00', snapshot(session='2026-10-09'))['session_close']['session'], '2026-10-09')
        session = lambda *t: marketdata.nyse_session(datetime(*t, tzinfo=timezone.utc))
        self.assertEqual(session(2026, 10, 12, 13), {'state': 'closed', 'session': '2026-10-09',  # Mon 09:00 ET: Friday's
                                                     'closes_at': datetime(2026, 10, 9, 20, tzinfo=timezone.utc)})
        self.assertEqual(session(2026, 10, 12, 13, 30)['state'], 'regular')  # 09:30 ET
        self.assertEqual(session(2026, 11, 27, 18, 0)['state'], 'closed')  # 13:00 ET: the day after Thanksgiving closes early
        self.assertEqual(session(2026, 11, 26, 18, 0)['session'], '2026-11-25')  # Thanksgiving: Wednesday's
        self.assertIsNone(session(2028, 1, 5, 21))  # beyond the calendar: unknown

    def test_an_unread_close_is_unknown_and_the_split_waits_for_every_row(self):
        desk = light(snapshot(closes={s: c for s, c in CLOSES.items() if s != 'VNQ'}))
        rows = by_symbol(desk['accounts']['positions_index'])
        self.assertEqual((rows['VNQ']['session_close'], rows['VNQ']['mark_hours'], rows['VNQ']['ext_change_usd']), (None, None, None))
        self.assertEqual(rows['VNQ']['mark_at'], '2026-10-08T21:31:41Z')
        self.assertEqual(rows['SPY']['ext_change_usd'], 0.48)  # the others are still served
        parts = desk['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['etf_open'], parts['etf_session'], parts['etf_after_hours']), (112.18, None, None))
        self.assertTrue(parts['etf_split_note'].endswith("Null now: the last session's close has not been read yet for VNQ."))
        stale = by_symbol(light(snapshot(session='2026-10-07'))['accounts']['positions_index'])['VNQ']  # an older session's
        self.assertEqual(stale['session_close'], None)

    def test_without_a_current_read_or_a_snapshot_nothing_is_claimed(self):
        failed = light(snapshot(), {'status': 'failed', 'error': 'ReadTimeout', 'failed_at': '2026-10-08T21:33:00Z'})
        vnq = by_symbol(failed['accounts']['positions_index'])['VNQ']
        self.assertEqual({k: vnq[k] for k in ('session_close', 'mark_hours', 'ext_change_usd', 'mark_at')},
                         dict.fromkeys(('session_close', 'mark_hours', 'ext_change_usd', 'mark_at')))
        saved = light(None)  # a saved payload has no snapshot: the rows are as before, and the split is unknown
        self.assertFalse({'session_close', 'mark_hours', 'ext_change_usd', 'mark_at', 'mark_ref'}
                         & {k for r in saved['accounts']['positions_index'] for k in r})
        parts = saved['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['etf_open'], parts['etf_session'], parts['etf_after_hours']), (112.18, None, None))
        self.assertTrue(parts['etf_split_note'].endswith('Null now: this payload carries no session closes.'))
        self.assertIsNone(saved['accounts']['marks_status'])


class DayBasisRoll(unittest.TestCase):
    """#852 (critic 2026-10-13, rank 3): the day bridge's window (``day_parts.since``) is the close Alpaca's day figures
    measure from. Alpaca rolls ``last_equity`` and the positions' ``unrealized_intraday_pl`` to a trading day's 16:00 ET
    close in its evening, not at New York midnight, where ``prior_close`` used to roll: so at 23:59 ET Monday the window
    read "since Fri 16:00 ET" against figures measured from Monday's close, and flipped at 00:02 ET Tuesday while the
    figures did not. The fixture's positions and constructed closes stand in for Monday 2026-10-12: a "rolled" read
    sets every US row's day P&L to its move since that session's close, which is what Alpaca serves once it has rolled;
    the fixture's own rows (day P&L from Wednesday's close at 17:31 ET Thursday) are the "not yet rolled" read."""

    MON_CLOSE, FRI_CLOSE = '2026-10-12T20:00:00Z', '2026-10-09T20:00:00Z'
    ACCOUNT = {'status': 'current', 'currency': 'USD', 'paper': True, 'equity': 98773.88, 'lastEquity': 98480.73, 'dayChangeUSD': 293.15}

    @staticmethod
    def account(as_of):
        return {**DayBasisRoll.ACCOUNT, 'asOf': as_of}

    @staticmethod
    def rolled(positions, facts, every=True):
        """The rows as Alpaca serves them after its roll: each US row's day P&L is its move since the close (within the
        cent the tolerance allows), or only every other one for a mixed read."""
        rows = copy.deepcopy(positions)
        for i, p in enumerate(r for r in rows if r['asset_class'] == 'us_equity'):
            if every or i % 2 == 0:  # the first row within the cent the tolerance allows, the rest exact
                p['unrealized_intraday_pl'] = facts[service.symbol_key(p['symbol'])]['ext_change_usd'] + (0.004 if i == 0 else 0.0)
        return rows

    def read(self, as_of, rolled=True, marks=True, positions=None, fees=None, closes=None):
        account = self.account(as_of)
        snap = snapshot(session='2026-10-12', closes=closes)
        rows = positions if positions is not None else FIXTURE['positions']
        facts = service.row_marks(rows, account, snap)
        if rolled:
            rows = self.rolled(rows, facts, every=rolled is True)
        return service.day_parts(account, rows, fees=fees, marks=facts if marks else None)

    def test_at_2359_et_monday_and_0002_et_tuesday_the_window_is_mondays_close(self):
        seen = []
        for as_of in ('2026-10-13T03:59:00Z', '2026-10-13T04:02:00Z'):  # 23:59 ET Mon, 00:02 ET Tue
            parts = self.read(as_of, fees=lambda since: seen.append(since) or 0.0)
            self.assertEqual(parts['since'], self.MON_CLOSE, as_of)
            anchor = parts['anchor']
            self.assertEqual((anchor['check'], anchor['last_equity_at'], anchor['session_close_at'], anchor['prior_session_close_at']),
                             ('rolled', self.MON_CLOSE, self.MON_CLOSE, self.FRI_CLOSE), as_of)
            self.assertEqual((anchor['rows_checked'], anchor['rows_at_close']), (11, 11))
            self.assertEqual((anchor['last_equity'], anchor['equity'], anchor['at']), (98480.73, 98773.88, as_of))
            self.assertEqual(parts['total'], 293.15)
            self.assertEqual(parts['etf_session'], 0.0)  # Alpaca has rolled: Monday's session is not in its day figures
            self.assertEqual(exact(parts['etf_open'], parts['crypto_open'], parts['unattributed']), exact(parts['total']), as_of)
            self.assertEqual(exact(parts['etf_session'], parts['etf_after_hours'], parts['crypto_open'], parts['unattributed']),
                             exact(parts['total']), as_of)
            self.assertIn('rolled to it', anchor['note'])
        self.assertEqual(seen, [datetime(2026, 10, 12, 20, tzinfo=timezone.utc)] * 2)  # the ledger reads use the same basis
        self.assertEqual(service.DAY_BASIS, self.read('2026-10-13T03:59:00Z')['basis'])
        self.assertIn('day_parts.anchor says whether it has', service.DAY_BASIS)

    def test_before_alpacas_evening_roll_the_window_is_fridays_close_and_the_anchor_says_so(self):
        parts = self.read('2026-10-12T21:31:00Z', rolled=False)  # 17:31 ET Mon: the rows still measure from Friday's close
        anchor = parts['anchor']
        self.assertEqual((parts['since'], anchor['check'], anchor['last_equity_at'], anchor['session_close_at']),
                         (self.FRI_CLOSE, 'not_rolled', self.FRI_CLOSE, self.MON_CLOSE))
        self.assertEqual((anchor['rows_checked'], anchor['rows_at_close']), (11, 0))
        self.assertIn('do not yet measure from the last 16:00 ET close', anchor['note'])
        self.assertEqual(exact(parts['etf_open'], parts['crypto_open'], parts['unattributed']), exact(parts['total']))
        self.assertNotEqual(parts['etf_session'], 0.0)  # Monday's session is still inside Alpaca's figures

    def test_during_the_session_and_without_closes_the_calendar_close_is_served_as_such(self):
        parts = self.read('2026-10-12T19:59:00Z', rolled=False)  # 15:59 ET Mon
        self.assertEqual((parts['since'], parts['anchor']['check'], parts['anchor']['rows_checked']), (self.FRI_CLOSE, 'session_open', 0))
        parts = self.read('2026-10-12T20:00:00Z', rolled=False, closes={})  # 16:00 ET Mon: just closed, no close read yet
        self.assertEqual((parts['since'], parts['anchor']['check']), (self.MON_CLOSE, 'unverified'))
        parts = self.read('2026-10-13T03:59:00Z', marks=False)  # no session closes at all (a saved payload)
        self.assertEqual((parts['since'], parts['anchor']['check'], parts['anchor']['rows_checked']), (self.MON_CLOSE, 'unverified', 0))
        self.assertIn('Not checked', parts['anchor']['note'])
        coins = [p for p in FIXTURE['positions'] if p['asset_class'] == 'crypto']
        parts = self.read('2026-10-13T03:59:00Z', rolled=False, positions=coins)  # nothing to check against
        self.assertEqual((parts['since'], parts['anchor']['check']), (self.MON_CLOSE, 'unverified'))
        parts = self.read('2026-10-13T03:59:00Z', rolled='mixed')
        self.assertEqual((parts['since'], parts['anchor']['check'], parts['anchor']['rows_at_close']), (self.MON_CLOSE, 'mixed', 6))
        self.assertIn('Inconclusive', parts['anchor']['note'])

    def test_the_desk_payload_carries_the_anchor(self):
        account = self.account('2026-10-13T04:02:00Z')
        full = full_desk(account)
        facts = service.row_marks(FIXTURE['positions'], account, snapshot(session='2026-10-12'))
        full['accounts']['alpaca_positions'] = self.rolled(FIXTURE['positions'], facts)
        desk = service.light_desk(full, derived={'by_scanner': {}, 'sources': {}}, marks=snapshot(session='2026-10-12'))
        parts = desk['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['since'], parts['anchor']['check'], parts['anchor']['session_close_at']), (self.MON_CLOSE, 'rolled', self.MON_CLOSE))
        self.assertEqual(set(parts['anchor']), {'last_equity', 'equity', 'at', 'last_equity_at', 'session_close_at',
                                                'prior_session_close_at', 'check', 'rows_checked', 'rows_at_close', 'note'})


class Refresher(unittest.TestCase):
    """The cache behind those fields (terminal/marketdata.py): read by a background thread, never by a request."""

    def setUp(self):
        self.calls, self.sip_error, self.quotes = [], None, {}
        marketdata.clear_marks()
        self.addCleanup(marketdata.clear_marks)
        for p in (patch.dict(os.environ, KEYS), patch.object(marketdata, 'fetch_json', side_effect=self.fetch)):
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, url, headers=None, timeout=10):
        path, query = url.split('?', 1)
        q = dict(urllib.parse.parse_qsl(query))
        self.calls.append((path.rsplit('/', 3)[-3:], q))
        symbols = q['symbols'].split(',')
        if path.endswith('/v2/stocks/bars'):
            if self.sip_error:
                raise self.sip_error
            # a constructed SIP answer (the module docstring): one daily bar per symbol, stamped at its New York midnight
            return {'bars': {s: [{'t': '2026-10-08T04:00:00Z', 'o': CLOSES[s], 'h': CLOSES[s], 'l': CLOSES[s], 'c': CLOSES[s], 'v': 1}]
                             for s in symbols}, 'next_page_token': None}
        if path.endswith('/v2/stocks/snapshots'):
            return {s: {'dailyBar': {'t': '2026-10-08T04:00:00Z', 'c': round(CLOSES[s] - 0.01, 2)}} for s in symbols}
        if path.endswith('/latest/quotes'):
            return {'quotes': {s: self.quotes[s] for s in symbols if s in self.quotes}}
        raise AssertionError(url)

    def test_after_1615_et_the_sip_bar_is_read_once_unadjusted(self):
        now = datetime(2026, 10, 8, 21, 32, 46, tzinfo=timezone.utc)
        out = marketdata.refresh_marks(['VNQ', 'SPY', 'BTC/USD'], [], now)
        (path, q), = self.calls
        self.assertEqual(path, ['v2', 'stocks', 'bars'])
        self.assertEqual((q['feed'], q['adjustment'], q['timeframe'], q['symbols']), ('sip', 'raw', '1Day', 'SPY,VNQ'))
        self.assertEqual((q['start'], q['end']), ('2026-10-08T04:00:00Z', '2026-10-08T20:00:00Z'))  # the session, to its close
        self.assertEqual(out['closes']['VNQ'], {'session': '2026-10-08', 'price': 89.33, 'basis': 'sip', 'read_at': '2026-10-08T21:32:46Z'})
        marketdata.refresh_marks(['VNQ', 'SPY'], [], now.replace(minute=40))
        self.assertEqual(len(self.calls), 1)  # final for its session: not read again

    def test_before_1615_et_iex_then_sip_replaces_it(self):
        out = marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 20, 10, tzinfo=timezone.utc))  # 16:10 ET
        self.assertEqual([p[-1] for p, _ in self.calls], ['snapshots'])
        self.assertEqual(self.calls[0][1]['feed'], 'iex')
        self.assertEqual((out['closes']['VNQ']['basis'], out['closes']['VNQ']['price']), ('iex', 89.32))
        marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 20, 12, tzinfo=timezone.utc))
        self.assertEqual(len(self.calls), 1)  # an IEX close is held until SIP is due
        out = marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 20, 15, tzinfo=timezone.utc))  # 16:15 ET
        self.assertEqual([p[-1] for p, _ in self.calls], ['snapshots', 'bars'])
        self.assertEqual((out['closes']['VNQ']['basis'], out['closes']['VNQ']['price']), ('sip', 89.33))

    def test_sip_refused_keeps_iex_names_the_error_and_waits_before_retrying(self):
        self.sip_error = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars', 403, 'no', {}, None)
        now = datetime(2026, 10, 8, 21, 0, tzinfo=timezone.utc)
        out = marketdata.refresh_marks(['VNQ'], [], now)
        self.assertEqual([p[-1] for p, _ in self.calls], ['bars', 'snapshots'])
        failed = {'sip': {'error': 'HTTP 403', 'at': '2026-10-08T21:00:00Z'}}
        self.assertEqual((out['closes']['VNQ']['basis'], out['errors']), ('iex', failed))
        out = marketdata.refresh_marks(['VNQ'], [], now.replace(minute=2))
        self.assertEqual(len(self.calls), 2)  # SIP is left alone for MARKS_RETRY, the IEX close stays
        self.assertEqual((out['errors'], out['at']), (failed, '2026-10-08T21:02:00Z'))  # review of #750: still failed, not {}
        self.sip_error = None
        out = marketdata.refresh_marks(['VNQ'], [], now.replace(minute=6))
        self.assertEqual((len(self.calls), out['closes']['VNQ']['basis'], out['errors']), (3, 'sip', {}))

    def test_every_feed_refused_stays_failed_between_attempts(self):
        # review of #750 (major): SIP, IEX and the quotes all answer 403; the draft served {} two minutes later
        refused = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars', 403, 'no', {}, None)
        with patch.object(marketdata, 'fetch_json', side_effect=refused):
            out = marketdata.refresh_marks(['VNQ'], ['YFI/USD'], datetime(2026, 10, 8, 21, 32, tzinfo=timezone.utc))
            self.assertEqual(sorted(out['errors']), ['iex', 'quotes', 'sip'])
            later = marketdata.refresh_marks(['VNQ'], ['YFI/USD'], datetime(2026, 10, 8, 21, 34, tzinfo=timezone.utc))
        self.assertEqual({k: v['error'] for k, v in later['errors'].items()}, {'sip': 'HTTP 403', 'iex': 'HTTP 403', 'quotes': 'HTTP 403'})
        self.assertEqual(later['errors']['sip']['at'], '2026-10-08T21:32:00Z')  # the failed attempt, not retried yet
        self.assertEqual(later['errors']['quotes']['at'], '2026-10-08T21:34:00Z')  # quotes are read on every refresh
        self.assertEqual(later['closes'], {})

    def test_a_whole_refresh_failure_keeps_the_feeds_errors_until_they_are_tried_again(self):
        # #760 (review of #750): SIP and IEX answer 403 at 21:32, the whole refresh fails at 21:33, and the 21:34 refresh
        # (both feeds inside MARKS_RETRY, so not tried) served marks_status 'ok' with no close held
        failed = {'error': 'HTTP 403', 'at': '2026-10-08T21:32:00Z'}
        refused = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars', 403, 'no', {}, None)
        with patch.object(marketdata, 'fetch_json', side_effect=refused):
            marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 21, 32, tzinfo=timezone.utc))
        marketdata._failed('RuntimeError', datetime(2026, 10, 8, 21, 33, tzinfo=timezone.utc))
        self.assertEqual(marketdata.marks()['errors'], {'sip': failed, 'iex': failed,
                                                         'refresh': {'error': 'RuntimeError', 'at': '2026-10-08T21:33:00Z'}})
        later = marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 21, 34, tzinfo=timezone.utc))
        self.assertEqual((self.calls, later['errors'], later['closes']), ([], {'sip': failed, 'iex': failed}, {}))
        self.assertEqual(service.marks_status(later)['state'], 'failed')
        out = marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 21, 37, tzinfo=timezone.utc))  # retried: answered
        self.assertEqual((out['errors'], out['closes']['VNQ']['basis']), ({}, 'sip'))

    def test_regular_hours_read_no_close(self):
        out = marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 18, tzinfo=timezone.utc))
        self.assertEqual((self.calls, out['closes']), ([], {}))

    def test_coin_quotes_serve_a_two_sided_midpoint(self):
        self.quotes = {'YFI/USD': {'bp': 2300.0, 'ap': 2304.0, 't': '2026-10-08T21:32:40.5Z'},
                       'RENDER/USD': {'bp': 1.84, 'ap': 0.0, 't': '2026-10-08T21:32:41Z'}}  # one-sided: left out
        out = marketdata.refresh_marks([], ['YFI/USD', 'RENDER/USD'], datetime(2026, 10, 8, 21, 32, 46, tzinfo=timezone.utc))
        (path, q), = self.calls
        self.assertEqual((path[-2:], q['symbols']), (['latest', 'quotes'], 'RENDER/USD,YFI/USD'))
        self.assertEqual(out['quotes'], {'YFI/USD': {'price': 2302.0, 'bid': 2300.0, 'ask': 2304.0, 'at': '2026-10-08T21:32:40.5Z',
                                                     'read_at': '2026-10-08T21:32:46Z'}})

    def test_marks_never_reads_upstream(self):
        with patch.object(marketdata, 'fetch_json', side_effect=AssertionError('a request read upstream')):
            self.assertEqual(marketdata.marks(), {'closes': {}, 'quotes': {}, 'at': None, 'errors': {}})

    def test_without_keys_nothing_is_read(self):
        with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': ''}):
            with self.assertRaises(marketdata.MarketError) as e:
                marketdata.refresh_marks(['VNQ'], [], datetime(2026, 10, 8, 21, tzinfo=timezone.utc))
        self.assertEqual((e.exception.code, self.calls), ('not_configured', []))

    def test_a_stale_read_starts_one_background_refresh_and_never_waits(self):
        release, seen = threading.Event(), []

        def refresh(stocks, coins, now=None):  # a slow upstream: holds until the test releases it
            seen.append((stocks, coins))
            release.wait(5)
            return {'errors': {}}
        stop = threading.Event()
        self.addCleanup(release.set)
        with patch.dict(marketdata._REFRESH), patch.object(marketdata, 'refresh_marks', side_effect=refresh):
            self.assertEqual(marketdata.marks()['closes'], {})  # not turned on: no refresh at all
            marketdata.serve_marks(stop, lambda: (['VNQ'], ['YFI/USD']))
            marketdata.marks()  # stale: starts one refresh and returns while it is still reading
            thread = marketdata._REFRESH['thread']
            self.assertTrue(thread.is_alive())
            marketdata.marks()  # one at a time, and none again within MARKS_EVERY
            self.assertIs(marketdata._REFRESH['thread'], thread)
            release.set()
            thread.join(5)
            self.assertEqual(seen, [(['VNQ'], ['YFI/USD'])])
            with patch.object(marketdata.time, 'time', return_value=time.time() + marketdata.MARKS_EVERY):
                marketdata.marks()  # due again: a second refresh
                marketdata._REFRESH['thread'].join(5)
            self.assertEqual(len(seen), 2)
            stop.set()  # main() has stopped serving
            with patch.object(marketdata.time, 'time', return_value=time.time() + 10 * marketdata.MARKS_EVERY):
                marketdata.marks()
            self.assertEqual(len(seen), 2)

    def test_a_failed_refresh_is_logged_once_and_never_raises(self):
        with patch.dict(marketdata._REFRESH, last_error=None), patch('builtins.print') as log:
            with patch.object(marketdata, 'refresh_marks', side_effect=RuntimeError('boom')):
                marketdata._refresh_once(lambda: (['VNQ'], []))
                marketdata._refresh_once(lambda: (['VNQ'], []))
            self.assertEqual(log.call_count, 1)
            self.assertIn('RuntimeError', log.call_args.args[0])
            snap = marketdata.marks()  # review of #750: the failure is in the cache, never an unread one
            self.assertEqual((snap['errors']['refresh']['error'], snap['at']), ('RuntimeError', snap['errors']['refresh']['at']))
            with patch.object(marketdata, 'refresh_marks', side_effect=marketdata.MarketError(503, 'not_configured')):
                marketdata._refresh_once(lambda: (['VNQ'], []))  # no keys: nothing read, nothing logged, recorded
            self.assertEqual(marketdata.marks()['errors']['refresh']['error'], 'not_configured')
            with patch.object(marketdata, 'refresh_marks', side_effect=AssertionError('read')):
                marketdata._refresh_once(lambda: ([], []))  # nothing held: nothing read
            self.assertEqual(log.call_count, 1)

    def test_marks_wanted_are_the_held_us_symbols_and_the_stale_coins(self):
        stocks, coins = service.marks_wanted({'positions': FIXTURE['positions']})
        self.assertEqual(stocks, ['BMY', 'DBC', 'EEM', 'EFA', 'GLD', 'IEF', 'IWM', 'LQD', 'SPY', 'TLT', 'VNQ'])
        self.assertEqual(len(coins), 14)  # the "14 stale" KPI
        self.assertIn('YFI/USD', coins)
        self.assertNotIn('BTC/USD', coins)  # not flagged stale
        self.assertEqual(service.marks_wanted({}), ([], []))


class FailedReads(unittest.TestCase):
    """Review of #750 (major): a marks read that failed is served as failed (``accounts.marks_status``, the split note,
    the stale coins' label), never as one not made yet. The critic's probe: every upstream read answers HTTP 403."""

    NOW = datetime(2026, 10, 8, 21, 32, tzinfo=timezone.utc)

    def setUp(self):
        marketdata.clear_marks()
        self.addCleanup(marketdata.clear_marks)
        refused = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars', 403, 'no', {}, None)
        for p in (patch.dict(os.environ, KEYS), patch.object(marketdata, 'fetch_json', side_effect=refused)):
            p.start()
            self.addCleanup(p.stop)

    def test_a_refused_read_is_served_as_failed(self):
        marketdata.refresh_marks(*service.marks_wanted({'positions': FIXTURE['positions']}), now=self.NOW)
        desk = light(marketdata.marks())
        acc = desk['accounts']
        failed = {'error': 'HTTP 403', 'at': '2026-10-08T21:32:00Z'}
        self.assertEqual(acc['marks_status'], {'at': '2026-10-08T21:32:00Z', 'state': 'failed',
                                               'errors': {'sip': failed, 'iex': failed, 'quotes': failed}})
        rows = by_symbol(acc['positions_index'])
        self.assertEqual((rows['VNQ']['session_close'], rows['VNQ']['mark_hours']), (None, None))
        parts = acc['alpaca_strategy']['day_parts']
        self.assertEqual((parts['etf_session'], parts['etf_after_hours']), (None, None))
        self.assertIn('Null now: the session-close read failed (iex HTTP 403 at 2026-10-08T21:32:00Z; sip HTTP 403 at '
                      '2026-10-08T21:32:00Z), so no close is known for BMY, DBC, EEM, EFA, GLD and 6 more.', parts['etf_split_note'])
        self.assertEqual((rows['YFIUSD']['stop_basis_label'], rows['YFIUSD']['stop_ref']), ('stale mark (quote read failed)', None))
        self.assertEqual(rows['BTCUSD']['stop_basis_label'], 'mark')  # not stale: its own mark

    def test_before_the_first_read_it_says_not_read(self):
        acc = light(marketdata.marks())['accounts']
        self.assertEqual(acc['marks_status'], {'at': None, 'state': 'not_read', 'errors': {}})
        self.assertIn('Null now: no session close has been read yet since the service started',
                      acc['alpaca_strategy']['day_parts']['etf_split_note'])
        self.assertEqual(by_symbol(acc['positions_index'])['YFIUSD']['stop_basis_label'], 'stale mark (quote not read yet)')

    def test_a_whole_refresh_that_failed_is_failed(self):
        with patch.dict(os.environ, {'ALPACA_STRATEGY_KEY': '', 'ALPACA_STRATEGY_SECRET': ''}), \
                patch.dict(marketdata._REFRESH, last_error=None):
            marketdata._refresh_once(lambda: service.marks_wanted({'positions': FIXTURE['positions']}))  # no keys
        acc = light(marketdata.marks())['accounts']
        self.assertEqual((acc['marks_status']['state'], acc['marks_status']['errors']['refresh']['error']), ('failed', 'not_configured'))
        self.assertIn('Null now: the session-close read failed (refresh not_configured at ',
                      acc['alpaca_strategy']['day_parts']['etf_split_note'])
        self.assertEqual(by_symbol(acc['positions_index'])['YFIUSD']['stop_basis_label'], 'stale mark (quote read failed)')

    def test_a_read_that_answered_is_ok(self):
        acc = light(snapshot())['accounts']
        self.assertEqual(acc['marks_status'], {'at': '2026-10-08T21:31:00Z', 'state': 'ok', 'errors': {}})
        self.assertEqual(by_symbol(acc['positions_index'])['YFIUSD']['stop_basis_label'], 'stale mark')  # read: no newer quote


class MainTurnsTheRefreshOn(unittest.TestCase):
    """``main`` turns the background refresh on for as long as it serves, and starts no thread of its own for it."""

    def test_main_turns_on_the_refresh_until_it_stops(self):
        with patch.dict(os.environ, {'STAGING': '', 'PORT': '0'}), patch.object(service, 'DEV', True), \
                patch.object(scheduler, 'DEV', True), patch.object(service, 'ThreadingHTTPServer') as server, \
                patch.object(marketdata, 'serve_marks') as serve, \
                patch.object(service.threading, 'Thread', side_effect=AssertionError('main started a thread')), \
                contextlib.redirect_stdout(io.StringIO()):
            server.return_value.serve_forever.side_effect = lambda: None
            service.main()
        stop, wanted = serve.call_args.args
        self.assertIs(wanted, service.marks_wanted)
        self.assertTrue(stop.is_set())  # main has returned: the refresh is off again


class DeskReadsTheCache(_Service):
    """``desk()`` serves the fields from the cache and never fetches: the refresher thread is the only reader."""

    def setUp(self):
        super().setUp()
        marketdata.clear_marks()
        self.addCleanup(marketdata.clear_marks)
        value = {'account': FIXTURE['account'], 'positions': FIXTURE['positions'], 'stops': FIXTURE['stops'],
                 'sleeves': {n: {k: v for k, v in s.items() if k not in ('targets', 'unit', 'nav_basis')}
                             | ({'notional': s['targets']} if s.get('unit') == 'usd' else {'shares': s['targets']})
                             for n, s in FIXTURE['sleeves'].items()},
                 'ai_ideas': {'ideas': FIXTURE['ai_ideas']}, 'orders': [], 'configured': True}
        scheduler.JOBS['account'].update(value=value, at=FIXTURE['at'], error=None)

    def test_the_desk_serves_the_cached_marks_without_a_fetch(self):
        with patch.dict(os.environ, KEYS), patch.object(marketdata, 'fetch_json', side_effect=self.constructed):
            marketdata.refresh_marks(*service.marks_wanted(), now=datetime(2026, 10, 8, 21, 32, tzinfo=timezone.utc))
        with patch.object(marketdata, 'fetch_json', side_effect=AssertionError('/api/desk read upstream')):
            desk = service.desk()
        rows = by_symbol(desk['accounts']['positions_index'])
        self.assertEqual((rows['VNQ']['session_close']['price'], rows['VNQ']['ext_change_usd']), (89.33, 31.08))
        self.assertEqual(desk['accounts']['alpaca_strategy']['day_parts']['etf_after_hours'], 21.31)
        marketdata.clear_marks()
        with patch.object(marketdata, 'fetch_json', side_effect=AssertionError('/api/desk read upstream')):
            empty = by_symbol(service.desk()['accounts']['positions_index'])  # before the first read: unknown, not a wait
        self.assertEqual((empty['VNQ']['session_close'], empty['VNQ']['mark_hours']), (None, None))

    @staticmethod
    def constructed(url, headers=None, timeout=10):
        q = dict(urllib.parse.parse_qsl(url.split('?', 1)[1]))
        if '/latest/quotes' in url:
            return {'quotes': {}}
        return {'bars': {s: [{'t': '2026-10-08T04:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': CLOSES[s], 'v': 1}] for s in q['symbols'].split(',')}}


class ClosedSince(_Service):
    """R4-BB-02 (rank 22): the bridge names the fills since ``since`` that closed or cut a position, claiming no cause."""

    SINCE = datetime(2026, 10, 7, 20, tzinfo=timezone.utc)
    ETH_SALE = '20261008112124893::0a000000-0000-4000-8000-000000000002'

    def setUp(self):
        super().setUp()
        from lab.accounting import ledger
        con = ledger._db()
        for f in FIXTURE['ledger_fills']:
            con.execute(ledger.INSERT_FILL, (f['id'], f['venue'], f['symbol'], f['side'], f['qty'], f['price'], f['fee'], f['at'],
                                             f['order_id'], f['tag'], ledger.STRATEGY))
            owner = {'strategy': 'crypto-trend' if f['id'] == self.ETH_SALE else None, 'probe': 'probe'}.get(f['tag'])
            if owner:  # the ledger's attribution: the stop's split record names crypto-trend; probes are direct
                con.execute('INSERT INTO fill_alloc(fill_id, strategy, frac, qty, status) VALUES(?,?,?,?,?)',
                            (f['id'], owner, 1.0, f['qty'] * (1 if f['side'] == 'buy' else -1), 'split' if owner != 'probe' else 'direct'))
        con.commit()
        con.close()

    def test_the_eth_stop_sale_is_listed_with_its_sleeve(self):
        rows = service.ledger_closed_since(self.SINCE)
        self.assertEqual([(r['symbol'], r['side'], r['tag']) for r in rows],
                         [('BTC/USD', 'sell', 'probe'), ('ETH/USD', 'sell', 'strategy'), ('SPY', 'sell', 'probe')])  # oldest first
        eth = rows[1]
        self.assertEqual({k: eth[k] for k in ('symbol', 'side', 'sleeve', 'sleeves', 'tag', 'at', 'qty', 'price', 'usd', 'fees')},
                         {'symbol': 'ETH/USD', 'side': 'sell', 'sleeve': 'crypto-trend', 'sleeves': [{'sleeve': 'crypto-trend', 'frac': 1.0}],
                          'tag': 'strategy', 'at': '2026-10-08T15:21:24.893992Z', 'qty': 1.887818844, 'price': 2486.07,
                          'usd': 4693.25, 'fees': 11.73})  # 1.887818844 × 2486.07; fee 25 bp
        self.assertEqual([lot['opened_at'][:10] for lot in eth['lots']], ['2026-09-25', '2026-09-26', '2026-10-02'])
        self.assertIsNone(eth['realized'])  # crypto lots held through the 16:00 ET close: no close to measure from (#3009)
        self.assertEqual([(r['realized'], r['realized_basis']) for r in (rows[0], rows[2])], [(-0.3, 'entry'), (-0.02, 'entry')])
        self.assertEqual(service.ledger_closed_since(datetime(2026, 10, 8, 15, 30, tzinfo=timezone.utc))[0]['symbol'], 'SPY')
        self.assertEqual(service.ledger_closed_since(datetime(2026, 10, 9, tzinfo=timezone.utc)), [])

    def test_the_note_names_the_fills_and_claims_no_cause(self):
        # 17:31 ET Thu: Alpaca had not rolled to Thursday's close (VNQ's day P&L is its move since Wednesday's), which the
        # session closes show (#852), so the fills since Wednesday's close are the ones named
        facts = service.row_marks(FIXTURE['positions'], FIXTURE['account'], snapshot())
        parts = service.day_parts(FIXTURE['account'], FIXTURE['positions'], closed=service.ledger_closed_since, marks=facts)
        self.assertEqual((parts['since'], parts['anchor']['check']), ('2026-10-07T20:00:00Z', 'not_rolled'))
        self.assertEqual(len(parts['closed_since']), 3)
        self.assertIn('ETH/USD sell 1.88782 at 15:21 UTC ($4,693.25, fee $11.73)', parts['unattributed_note'])
        self.assertIn('these have no realized figure', parts['unattributed_note'])
        self.assertNotIn('BTC/USD sell', parts['unattributed_note'])  # the probe round trips are priced from their entries
        self.assertTrue(parts['unattributed_note'].startswith(service.UNATTRIBUTED_NOTE))
        self.assertNotIn('closed trades', json.dumps(parts).lower())
        self.assertEqual((parts['closed_realized'], parts['unattributed']), (-0.32, -181.51))  # was -181.83, all unattributed

    def test_an_opening_fill_is_not_listed_and_an_unreadable_ledger_is_unknown(self):
        self.assertNotIn('XRP/USD', [r['symbol'] for r in service.ledger_closed_since(self.SINCE)])  # a buy that opened
        from lab.accounting import ledger
        with patch.object(ledger, '_db', side_effect=OSError('disk I/O error')), patch('traceback.print_exc'):
            self.assertIsNone(service.ledger_closed_since(self.SINCE))
            parts = service.day_parts(FIXTURE['account'], FIXTURE['positions'], closed=service.ledger_closed_since)
        self.assertIsNone(parts['closed_since'])
        self.assertEqual(parts['unattributed_note'], service.UNATTRIBUTED_NOTE)
        self.assertIsNone(service.day_parts(FIXTURE['account'], FIXTURE['positions'])['closed_since'])  # not asked

    def test_a_replay_that_raises_on_a_cache_miss_is_unknown_and_never_cached(self):
        # #760 (review of #750): the test above fails the open, before the cache; here the ledger opens and the match
        # itself raises on a cache miss, which is null (never [] or a previous answer), and nothing is kept for later
        from lab.accounting import ledger
        with patch.object(service, '_CLOSED_CACHE', (None, None)):
            with patch.object(ledger, 'match', side_effect=sqlite3.OperationalError('database is locked')), \
                    patch('traceback.print_exc') as logged:
                self.assertIsNone(service.ledger_closed_since(self.SINCE))
            self.assertEqual((logged.call_count, service._CLOSED_CACHE), (1, (None, None)))
            self.assertEqual(len(service.ledger_closed_since(self.SINCE)), 3)  # the next read replays again

    def test_the_replay_runs_once_until_the_ledger_or_since_changes(self):
        # review of #750: ledger.match replays the account's whole fill history; the draft ran it on every /api/desk read
        from lab.accounting import ledger
        with patch.object(ledger, 'match', wraps=ledger.match) as replay:
            first = service.ledger_closed_since(self.SINCE)
            again = service.ledger_closed_since(self.SINCE)
            self.assertEqual((replay.call_count, again), (1, first))
            again[0]['symbol'] = 'edited by a caller'
            self.assertEqual(service.ledger_closed_since(self.SINCE), first)  # a copy each time
            service.ledger_closed_since(datetime(2026, 10, 8, 15, 30, tzinfo=timezone.utc))  # another since
            self.assertEqual(replay.call_count, 2)
            con = ledger._db()
            con.execute(ledger.INSERT_FILL, ('20261008200000000::xrp-sell', 'alpaca', 'XRP/USD', 'sell', 40.0, 2.5, 0.25,
                                             '2026-10-08T20:00:00Z', 'xrp-sell', 'strategy', ledger.STRATEGY))  # a new close
            con.commit()
            self.assertIn('XRP/USD', [r['symbol'] for r in service.ledger_closed_since(self.SINCE)])
            self.assertEqual(replay.call_count, 3)
            meta = ('INSERT OR REPLACE INTO fill_meta(fill_id, venue, attribution_status, updated_at) VALUES(?,?,?,?)')
            con.execute(meta, (self.ETH_SALE, 'alpaca', 'split', '2026-10-08T16:00:00Z'))
            con.commit()
            service.ledger_closed_since(self.SINCE)
            self.assertEqual(replay.call_count, 4)
            # a re-attribution replaces the fill's fill_meta row and rewrites its fill_alloc rows (lab.accounting.ledger.attribute):
            # no row count changes, and the replaced fill_meta row takes a new rowid
            con.execute(meta, (self.ETH_SALE, 'alpaca', 'split', '2026-10-08T16:00:01Z'))
            con.execute('DELETE FROM fill_alloc WHERE fill_id=?', (self.ETH_SALE,))
            con.execute('INSERT INTO fill_alloc(fill_id, strategy, frac, qty, status) VALUES(?,?,?,?,?)',
                        (self.ETH_SALE, 'crypto-trend-basket', 1.0, -1.887818844, 'split'))
            con.commit()
            con.close()
            eth = [r for r in service.ledger_closed_since(self.SINCE) if r['symbol'] == 'ETH/USD'][0]
            self.assertEqual((replay.call_count, eth['sleeve']), (5, 'crypto-trend-basket'))

    def test_the_desk_serves_closed_since(self):
        value = {'account': FIXTURE['account'], 'positions': FIXTURE['positions'], 'orders': [], 'configured': True}
        scheduler.JOBS['account'].update(value=value, at=FIXTURE['at'], error=None)
        with patch.object(marketdata, 'marks', return_value=snapshot()):  # the session closes: Alpaca had not rolled (#852)
            parts = service.desk()['accounts']['alpaca_strategy']['day_parts']
        self.assertEqual((parts['since'], parts['anchor']['check']), ('2026-10-07T20:00:00Z', 'not_rolled'))
        self.assertEqual([r['symbol'] for r in parts['closed_since']], ['BTC/USD', 'ETH/USD', 'SPY'])
        unchecked = service.desk()['accounts']['alpaca_strategy']['day_parts']  # no close read: the calendar's close, said so
        self.assertEqual((unchecked['since'], unchecked['anchor']['check'], unchecked['closed_since']),
                         ('2026-10-08T20:00:00Z', 'unverified', []))


class Pulse(_Service):
    """R4-BB-17: ``now.next`` lists what the bot does; how often a shadow scanner looks is not one of them."""

    NOW = datetime(2026, 10, 8, 21, 32, tzinfo=timezone.utc)
    OFF_PEAK = {'label': 'off_hours', 'peak': False, 'next_peak': '2099-01-02T12:00:00+00:00'}

    def test_no_scanner_cadence_in_now_next(self):
        plan = {'crypto': {'session_at': '2026-10-09T00:10:00Z', 'orders': []}}
        now = service.compose_now(None, None, plan, None, {**self.OFF_PEAK, 'next_peak': '2026-10-09T12:00:00+00:00'}, None, self.NOW)
        self.assertEqual([x['what'] for x in now['next']], ['Crypto rebalance: no orders needed'])
        self.assertNotIn('scans every minute', json.dumps(now))

    def test_the_pulse_serves_no_scanner_cadence(self):
        from lab.core import sessions
        with patch.object(sessions, 'status', return_value=self.OFF_PEAK):
            nxt = service.pulse()['now']['next']
        self.assertFalse([x for x in nxt if 'scan' in x['what'] or x['at'] == self.OFF_PEAK['next_peak']])


if __name__ == '__main__':
    unittest.main()
