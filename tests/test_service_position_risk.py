"""Expert critique round 2, backend slice position-risk-facts (ranks 1, 3, 4, 9, 12, 16, 19): the Desk's risk facts,
served by terminal/service.py from what the account job already holds. No trading code changes (lab/trading/live.py is read).

The fixture is production's /api/desk at 2026-10-08 06:44 UTC (tests/fixtures/position_risk_2026-10-08.json, which
says how the account job's stops were rebuilt). Known answers from it:

* BTCUSD and ETHUSD carry both sleeves' stops: crypto-trend's minute-checked 79,379.4 / 2,490.64 on $5,045.53 /
  $4,859.51, and crypto-trend-basket's daily-close 81,854.85 / 2,548.41 on $665.29 / $640.77 (R2-BB-02: only the
  basket's was served, as ``sl``);
* BCHUSD, LTCUSD, XRPUSD and DOGEUSD are marked through their stops, while ``review`` still reads "on target"
  (TV2-15: ``review`` is a size check and stays one);
* the 22 crypto rows: 15 stale ones keep ``stale_quote``, and the crypto orders into stale books (ARB, BCH, DOGE,
  SHIB) carry the row's ``stale_quote`` (R2-BB-07). No row is claimed fresh: the account job's stale check fails open
  (an unreadable trades feed, or a trade without a time, flags nothing), so a missing flag is not a fresh quote;
* the crypto preview read the unfinished Oct 8 bar, which closes at 2026-10-09T00:00Z (R2-BB-03);
* the −$922.38 day splits into ETFs −$21.50, crypto −$170.74 and −$730.14 unattributed, to the cent (R2-BB-05);
* a killed or retired sleeve's stop is not served, nor named in the index's ``exit_rule``: lab/trading/live.py keeps its exit
  record, but nothing checks it;
* (round 3, R3-BB-02) BMY, the AI sleeve's short, holds its idea's 6% stop, 58.58 × 1.06 = 62.0948, on 34 × 59.70:
  the account job's ``ai_ideas`` (``IDEAS``, the idea as tests/fixtures/desk_facts_2026-10-08.json holds it) is now
  read too, and its stops were [] before.

No network: netguard refuses it."""
from datetime import datetime, timezone
from decimal import Decimal
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'terminal'))
import scheduler  # noqa: E402  terminal/scheduler.py
import service  # noqa: E402  terminal/service.py
from tests import netguard  # noqa: E402
from tests.test_api_trims import _Service  # noqa: E402  jobs and a temporary volume, restored after each test

netguard.install()

FIXTURE = json.loads((ROOT / 'tests' / 'fixtures' / 'position_risk_2026-10-08.json').read_text())
TREND, BASKET = '2×ATR stop, checked every minute', 'trailing 2×ATR stop, checked at the daily close'
IDEAS = {'bmy-pipeline-downgrade-short': {'id': 'bmy-pipeline-downgrade-short', 'symbol': 'BMY', 'side': 'short', 'status': 'open',
                                          'venue': 'alpaca', 'shares': 34, 'entry_price': 58.58, 'stop_pct': 6.0, 'target_pct': 6.0,
                                          'horizon_days': 7, 'entered_at': '2026-10-05T14:50:05+00:00'}}
AI_STOP = {'sleeve': 'ai-ideas', 'level': 62.0948, 'rule': 'AI idea stop 6%, checked every 5 minutes from the 09:30 bell to 15 minutes before the close',
           'trigger': 'trader_pass', 'share_usd': 2029.8, 'blocked': False, 'side': 'short'}


def by_symbol(rows):
    return {r['symbol']: r for r in rows}


def fields(stops):
    """Served stops without ``distance_pct`` (critique round 4 added it to every stop; ``StaleMarks`` tests it)."""
    return [{k: v for k, v in s.items() if k != 'distance_pct'} for s in stops]


def index(sleeves=None, ideas=IDEAS):
    return by_symbol(service.position_index(FIXTURE['positions'], FIXTURE['stops'], FIXTURE['sleeves'] if sleeves is None else sleeves,
                                            ideas))


def journal_sleeves(slim):
    """The account job's (journal) sleeves from the served slim ones: dollar targets as ``notional``."""
    return {name: {k: v for k, v in s.items() if k not in ('targets', 'unit', 'nav_basis')}
            | ({'notional': s['targets']} if s.get('unit') == 'usd' else {'shares': s['targets']}) for name, s in slim.items()}


class Stops(unittest.TestCase):
    """R2-BB-02 / R2-PPX-01 / TV2-01 (rank 1)."""

    def test_btc_and_eth_carry_every_sleeves_stop_with_its_trigger_and_dollars(self):
        rows = index()
        self.assertEqual(fields(rows['BTCUSD']['stops']), [
            {'sleeve': 'crypto-trend', 'level': 79379.4, 'rule': TREND, 'trigger': 'intraday', 'share_usd': 5045.53, 'blocked': False,
             'side': 'long'},
            {'sleeve': 'crypto-trend-basket', 'level': 81854.847, 'rule': BASKET, 'trigger': 'daily_close', 'share_usd': 665.29,
             'blocked': False, 'side': 'long'}])
        self.assertEqual(fields(rows['ETHUSD']['stops']), [
            {'sleeve': 'crypto-trend', 'level': 2490.64, 'rule': TREND, 'trigger': 'intraday', 'share_usd': 4859.51, 'blocked': False,
             'side': 'long'},
            {'sleeve': 'crypto-trend-basket', 'level': 2548.409, 'rule': BASKET, 'trigger': 'daily_close', 'share_usd': 640.77,
             'blocked': False, 'side': 'long'}])
        # kept for compatibility: ``sl`` is still the highest stop, and the rule text is now served too
        self.assertEqual((rows['BTCUSD']['sl'], rows['ETHUSD']['sl']), (81854.847, 2548.409))
        self.assertEqual(rows['ETHUSD']['exit_rule'], f'{TREND}; {BASKET}')

    def test_a_coin_only_the_basket_holds_has_one_stop_and_an_etf_none(self):
        rows = index()
        self.assertEqual(fields(rows['SOLUSD']['stops']), [{'sleeve': 'crypto-trend-basket', 'level': 111.803, 'rule': BASKET,
                                                    'trigger': 'daily_close', 'share_usd': 438.49, 'blocked': False, 'side': 'long'}])
        self.assertEqual((rows['SPY']['stops'], rows['SPY']['stop_state']), ([], None))
        self.assertNotIn('exit_rule', rows['SPY'])

    def test_the_ai_short_holds_its_idea_stop(self):
        # round 3, R3-BB-02: the [] served here before hid the mandatory stop the trader checks each pass
        self.assertEqual(index(ideas=None)['BMY']['stops'], [])
        bmy = index()['BMY']
        self.assertEqual((fields(bmy['stops']), bmy['stop_state'], bmy['exit_rule']), ([AI_STOP], None, AI_STOP['rule']))  # 4.0% away

    def test_without_the_account_jobs_stops_the_rows_are_as_before(self):
        plain = service.position_index(FIXTURE['positions'])  # what the staging replay builds
        self.assertFalse({'stops', 'stop_state', 'quote_fresh_within_min'} & {k for r in plain for k in r})

    def test_trigger_comes_from_the_rule_text(self):
        self.assertEqual([service.stop_trigger(r) for r in (TREND, BASKET, None, '')], ['intraday', 'daily_close', 'daily_close', 'daily_close'])

    def test_a_killed_or_retired_sleeves_stop_is_not_served(self):
        # review of #706 (P2): a kill pops the sleeve from the journal's sleeves (lab/trading/live.py ``_killed``) and a retired one
        # leaves them, but neither clears ``journal['exits'][name]``, so ``stop_levels`` still lists its stops. Nothing
        # checks them (``check_intraday_stops`` skips a sleeve not in the journal's sleeves; the sessions run live ones).
        stops = {**FIXTURE['stops'], 'crypto-trend': {**FIXTURE['stops']['crypto-trend'],
                                                     'BTC/USD': {'stop': 82200.0, 'take_profit': None, 'blocked': False, 'rule': TREND}}}
        live = {k: v for k, v in FIXTURE['sleeves'].items() if k != 'crypto-trend'}  # crypto-trend killed
        rows = by_symbol(service.position_index(FIXTURE['positions'], stops, live))
        self.assertEqual([s['sleeve'] for s in rows['BTCUSD']['stops']], ['crypto-trend-basket'])
        self.assertIsNone(rows['BTCUSD']['stop_state'])  # the dead minute stop 0.4% below the mark is not 'near'
        self.assertEqual([s['sleeve'] for s in rows['ETHUSD']['stops']], ['crypto-trend-basket'])
        self.assertEqual(by_symbol(service.position_index(FIXTURE['positions'], stops, FIXTURE['sleeves']))['BTCUSD']['stop_state'],
                         'near')  # the same stop on a live sleeve is
        self.assertEqual({s for r in service.position_index(FIXTURE['positions'], stops, {}) for s in r['stops']}, set())  # none live
        self.assertEqual(service.position_stops('BTCUSD', stops, None), [])  # unknown sleeves: no stop is claimed live

    def test_exit_rule_names_only_the_served_stops_rules(self):
        # re-review of #706: lab/trading/live.py's ``exit_rule`` joins every non-blocked rule in its exit records, a killed
        # sleeve's included, so the index rebuilds it from the row's live, non-blocked ``stops``
        live = {k: v for k, v in FIXTURE['sleeves'].items() if k != 'crypto-trend'}  # crypto-trend killed
        rows = index(live)
        self.assertIn(TREND, by_symbol(FIXTURE['positions'])['BTCUSD']['exit_rule'])  # what lab/trading/live.py still serves for BTC
        self.assertEqual((rows['BTCUSD']['exit_rule'], rows['ETHUSD']['exit_rule']), (BASKET, BASKET))
        self.assertEqual(index()['BTCUSD']['exit_rule'], f'{TREND}; {BASKET}')  # both sleeves live
        self.assertFalse({'exit_rule'} & {k for r in index({}).values() for k in r})  # no live sleeve: no rule claimed
        blocked = {**FIXTURE['stops'], 'crypto-trend-basket': {**FIXTURE['stops']['crypto-trend-basket'],
                   'SOL/USD': {**FIXTURE['stops']['crypto-trend-basket']['SOL/USD'], 'blocked': True}}}
        sol = by_symbol(service.position_index(FIXTURE['positions'], blocked, FIXTURE['sleeves']))['SOLUSD']
        self.assertEqual((sol['stops'], 'exit_rule' in sol), ([], False))  # a fired stop: not served (round 4), no rule

    def test_a_shares_sleeve_has_no_dollar_share(self):
        stops = {'etf-sma-trend': {'SPY': {'stop': 700.0, 'rule': 'x, checked at the daily close', 'blocked': False}}}
        sleeves = {'etf-sma-trend': {'unit': 'shares', 'targets': {'SPY': 12}}}
        self.assertEqual(service.position_stops('SPY', stops, sleeves)[0]['share_usd'], None)


class StopState(unittest.TestCase):
    """TV2-15 / R2-BB-03 (rank 12): through, near, or nothing; ``review`` is left as the size check it is."""

    def test_the_fixtures_rows_through_their_stops(self):
        rows = index()
        through = sorted(s for s, r in rows.items() if r.get('stop_state') == 'through')
        self.assertEqual(through, ['BCHUSD', 'DOGEUSD', 'LTCUSD', 'XRPUSD'])
        self.assertEqual(sorted(s for s, r in rows.items() if r.get('stop_state') == 'near'), [])  # BTC 3.8%, ETH 2.5% from minute stops
        self.assertEqual({r['review'] for r in rows.values()}, {'on target'})  # unchanged
        self.assertEqual([r['review'] for r in FIXTURE['positions']], [rows[p['symbol']]['review'] for p in FIXTURE['positions']])

    def stops(self, *specs):
        return [{'sleeve': f's{i}', 'level': level, 'rule': None, 'trigger': trigger, 'share_usd': None, 'blocked': blocked}
                for i, (level, trigger, blocked) in enumerate(specs)]

    def test_near_is_within_one_percent_of_a_minute_checked_stop_only(self):
        row = {'current_price': 100.0, 'side': 'long'}
        self.assertEqual(service.stop_state(row, self.stops((99.2, 'intraday', False))), 'near')
        self.assertEqual(service.stop_state(row, self.stops((99.0, 'intraday', False))), 'near')  # exactly 1%
        self.assertIsNone(service.stop_state(row, self.stops((98.9, 'intraday', False))))
        self.assertIsNone(service.stop_state(row, self.stops((99.8, 'daily_close', False))))  # decided at the close
        self.assertEqual(service.stop_state(row, self.stops((100.0, 'daily_close', False))), 'through')  # at the stop
        self.assertEqual(service.stop_state(row, self.stops((100.5, 'intraday', False))), 'through')

    def test_a_blocked_stop_and_a_missing_mark_say_nothing(self):
        self.assertIsNone(service.stop_state({'current_price': 90.0}, self.stops((100.0, 'daily_close', True))))
        self.assertIsNone(service.stop_state({'current_price': None}, self.stops((100.0, 'daily_close', False))))
        self.assertIsNone(service.stop_state({'current_price': 90.0}, []))

    def test_a_short_is_through_above_its_stop(self):
        # a stop without its own ``side`` takes the row's (round 3: served stops carry one; tests/test_service_desk_facts.py)
        self.assertEqual(service.stop_state({'current_price': 101.0, 'side': 'short'}, self.stops((100.0, 'daily_close', False))), 'through')
        self.assertIsNone(service.stop_state({'current_price': 99.0, 'side': 'short'}, self.stops((100.0, 'daily_close', False))))


class Unreadable:
    """An Alpaca client whose trades read fails (``lab.trading.live.flag_stale_quotes`` then flags nothing)."""

    def _call(self, url, *a, **k):
        raise TimeoutError('alpaca data: read timed out')


class NoTime:
    """An Alpaca client whose latest trades carry no time (``lab.trading.live.stale_quotes`` flags none of them)."""

    def _call(self, url, *a, **k):
        return {'trades': {s: {'p': 1.0} for s in url.split('symbols=', 1)[1].split(',')}}


class QuoteFreshness(_Service):
    """R2-BB-07 / TV2-06 (rank 9), review of #706 (P1): a crypto row the account job did not flag is "not flagged", never
    "fresh". ``lab.trading.live.flag_stale_quotes`` fails open, so the Desk claims no freshness it cannot verify."""

    def desk_after_the_check(self, api):
        from lab.trading import live
        rows = [{k: v for k, v in p.items() if k != 'stale_quote'} for p in FIXTURE['positions']]
        live.flag_stale_quotes(api, rows, datetime(2026, 10, 8, 6, 43, tzinfo=timezone.utc))
        self.assertFalse([r for r in rows if r.get('stale_quote')])  # the check flagged nothing
        value = {'account': FIXTURE['account'], 'positions': rows, 'stops': FIXTURE['stops'],
                 'sleeves': journal_sleeves(FIXTURE['sleeves']), 'orders': [], 'configured': True}
        scheduler.JOBS['account'].update(value=value, at=FIXTURE['at'], error=None)
        return service.desk()

    def assert_no_freshness_claimed(self, desk):
        rows = desk['accounts']['positions_index']
        self.assertEqual(desk['accounts']['alpaca_strategy']['status'], 'current')
        self.assertEqual(len([r for r in rows if r['asset_class'] == 'crypto']), 22)
        self.assertFalse([(r['symbol'], k) for r in rows for k in r if 'fresh' in k])

    def test_a_failed_trades_read_is_not_served_as_fresh_quotes(self):
        self.assert_no_freshness_claimed(self.desk_after_the_check(Unreadable()))

    def test_trades_without_a_time_are_not_served_as_fresh_quotes(self):
        self.assert_no_freshness_claimed(self.desk_after_the_check(NoTime()))

    def test_the_fixtures_stale_rows_keep_their_flag_and_no_row_is_called_fresh(self):
        rows = index().values()
        crypto = [r for r in rows if r['asset_class'] == 'crypto']
        self.assertEqual((len(crypto), len([r for r in crypto if r.get('stale_quote')])), (22, 15))
        self.assertFalse([r['symbol'] for r in rows if 'quote_fresh_within_min' in r])

    def test_planned_crypto_orders_into_stale_books_carry_the_rows_flag(self):
        stale = {service.symbol_key(p['symbol']): p['stale_quote'] for p in FIXTURE['positions'] if p.get('stale_quote')}
        plan = service.slim_plan(FIXTURE['plan'], stale, FIXTURE['at'])
        orders = plan['value']['crypto']['orders']
        flagged = {o['symbol']: o['stale_quote'] for o in orders if 'stale_quote' in o}
        self.assertEqual(sorted(flagged), ['ARB/USD', 'BCH/USD', 'DOGE/USD', 'SHIB/USD'])
        self.assertEqual(flagged['ARB/USD'], {'last_trade_at': '2026-10-07T20:20:46.904542544Z', 'reason': 'no Alpaca trade for 10 h'})
        self.assertEqual(len(orders), len(FIXTURE['plan']['value']['crypto']['orders']))
        self.assertNotIn('stale_quote', FIXTURE['plan']['value']['crypto']['orders'][0])  # the job's plan is not changed


class CryptoBar(unittest.TestCase):
    """R2-BB-03 / TV2-02 (rank 4): preview stops on an unfinished UTC bar are provisional."""

    def bar(self, at, computed_at=None, through='2026-10-08'):
        plan = {'at': computed_at, 'value': {'computed_at': computed_at,
                                             'crypto': {'orders': [], 'sleeves': {'a': {'data_through': through}, 'b': {'data_through': '2026-10-07'}}}}}
        return service.slim_plan(plan, {}, at)['value']['crypto']['bar']

    def test_the_fixtures_preview_read_the_unfinished_oct_8_bar(self):
        bar = service.slim_plan(FIXTURE['plan'], {}, FIXTURE['at'])['value']['crypto']['bar']
        self.assertEqual(bar, {'data_through': '2026-10-08', 'closes_at': '2026-10-09T00:00:00Z', 'complete': False})

    def test_a_plan_computed_before_the_close_stays_provisional_after_it(self):
        self.assertFalse(self.bar('2026-10-09T00:05:00Z', '2026-10-08T23:58:00+00:00')['complete'])
        self.assertTrue(self.bar('2026-10-09T00:05:00Z', '2026-10-09T00:01:00+00:00')['complete'])
        self.assertFalse(self.bar('2026-10-08T23:00:00Z')['complete'])  # no computed time: the response time
        self.assertEqual(self.bar('2026-10-08T23:00:00Z')['data_through'], '2026-10-08')  # the newest sleeve bar

    def test_no_readable_bar_is_null(self):
        self.assertIsNone(service.crypto_bar({'sleeves': {'a': {'data_through': None}, 'b': 'x'}}, datetime.now(timezone.utc)))


class DayParts(unittest.TestCase):
    """R2-BB-05 / R2-PPX-02 / TV2-03 (rank 3)."""

    def test_the_fixtures_day_splits_exactly_to_the_cent(self):
        seen = []
        parts = service.day_parts(FIXTURE['account'], FIXTURE['positions'], fees=lambda since: seen.append(since) or 3.96)
        self.assertEqual((parts['total'], parts['etf_open'], parts['crypto_open'], parts['unattributed']), (-922.38, -21.5, -170.74, -730.14))
        exact = sum(Decimal(repr(parts[k])) for k in ('etf_open', 'crypto_open', 'unattributed'))
        self.assertEqual(exact, Decimal(repr(parts['total'])))  # what JSON carries adds up exactly
        self.assertEqual(Decimal(repr(parts['total'])), Decimal(repr(round(FIXTURE['account']['dayChangeUSD'], 2))))
        self.assertEqual(parts['basis'], service.DAY_BASIS)
        self.assertIn('rolls to a', parts['basis'])  # #852: the label says Alpaca rolls after 16:00 and that anchor says whether it has
        # 02:43 ET Thu with no session closes to check: the calendar's last 16:00 ET close (Wednesday's), and the anchor says
        # it was not checked, never that Alpaca's figures measure from it
        self.assertEqual((parts['since'], seen), ('2026-10-07T20:00:00Z', [datetime(2026, 10, 7, 20, 0, tzinfo=timezone.utc)]))
        self.assertEqual({k: parts['anchor'][k] for k in ('check', 'last_equity_at', 'session_close_at', 'prior_session_close_at',
                                                           'rows_checked', 'rows_at_close', 'last_equity', 'equity', 'at')},
                         {'check': 'unverified', 'last_equity_at': '2026-10-07T20:00:00Z', 'session_close_at': '2026-10-07T20:00:00Z',
                          'prior_session_close_at': '2026-10-06T20:00:00Z', 'rows_checked': 0, 'rows_at_close': 0,
                          'last_equity': FIXTURE['account']['lastEquity'], 'equity': 98896.28, 'at': FIXTURE['account']['asOf']})
        self.assertIn('Not checked', parts['anchor']['note'])
        self.assertEqual(parts['fees_today'], 3.96)
        self.assertIn("Alpaca's crypto day", parts['crypto_basis'])

    def test_no_part_or_note_names_a_cause_it_did_not_compute(self):
        parts = service.day_parts(FIXTURE['account'], FIXTURE['positions'])
        text = json.dumps(parts).lower()
        self.assertNotIn('closed trades', text)
        self.assertIn('not attributed to any cause', parts['unattributed_note'])
        self.assertIsNone(parts['fees_today'])  # no ledger read given: unknown, never 0
        self.assertIn('never added to the parts', parts['fees_note'])

    def test_a_failed_or_unknown_read_has_no_parts(self):
        self.assertIsNone(service.day_parts({'status': 'failed', 'error': 'x', 'failed_at': 't'}, FIXTURE['positions']))
        self.assertIsNone(service.day_parts({**FIXTURE['account'], 'dayChangeUSD': None}, FIXTURE['positions']))
        self.assertIsNone(service.day_parts(None, []))

    def test_a_position_without_a_day_figure_counts_as_unattributed(self):
        rows = [{'symbol': 'SPY', 'asset_class': 'us_equity', 'unrealized_intraday_pl': -10.0},
                {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'unrealized_intraday_pl': None}]
        parts = service.day_parts({'status': 'current', 'asOf': '2026-10-08T14:00:00+00:00', 'dayChangeUSD': -25.0}, rows)
        self.assertEqual((parts['etf_open'], parts['crypto_open'], parts['unattributed']), (-10.0, 0.0, -15.0))
        self.assertIn('1 position without a day P&L figure counts here', parts['unattributed_note'])

    def test_the_prior_close_follows_the_nyse_calendar(self):
        close = lambda at: service.prior_close(at).strftime('%Y-%m-%dT%H:%M:%SZ') if service.prior_close(at) else None
        self.assertEqual(close('2026-10-08T06:43:08.982093+00:00'), '2026-10-07T20:00:00Z')  # Thu 02:43 ET: Wed 16:00 EDT
        self.assertEqual(close('2026-10-07T21:30:00Z'), '2026-10-07T20:00:00Z')  # Wed 17:30 ET: Wednesday's own close (#852)
        self.assertEqual(close('2026-10-07T19:59:00Z'), '2026-10-06T20:00:00Z')  # Wed 15:59 ET: still Tuesday's
        self.assertEqual(close('2026-10-07T20:00:00Z'), '2026-10-07T20:00:00Z')  # Wed 16:00 ET: rolls at the close itself
        self.assertEqual(close('2026-10-12T13:00:00Z'), '2026-10-09T20:00:00Z')  # Monday morning: Friday's close
        self.assertEqual(close('2026-10-13T03:59:00Z'), '2026-10-12T20:00:00Z')  # Mon 23:59 ET: Monday's close
        self.assertEqual(close('2026-10-13T04:02:00Z'), '2026-10-12T20:00:00Z')  # Tue 00:02 ET: the same close, no flip at midnight
        self.assertEqual(close('2026-10-10T15:00:00Z'), '2026-10-09T20:00:00Z')  # Saturday: Friday's
        self.assertEqual(close('2026-09-08T03:59:00Z'), '2026-09-04T20:00:00Z')  # Labor Day Mon 23:59 ET: the Friday before
        self.assertEqual(close('2026-11-27T15:00:00Z'), '2026-11-25T21:00:00Z')  # after Thanksgiving: Wed 16:00 EST
        self.assertEqual(close('2026-11-27T18:30:00Z'), '2026-11-25T21:00:00Z')  # 13:30 ET on the early close: not 16:00 yet
        self.assertIsNone(close('2028-01-05T15:00:00Z'))  # beyond the calendar: unknown
        two = service.session_closes('2026-10-13T03:59:00Z')
        self.assertEqual([t.strftime('%Y-%m-%dT%H:%M:%SZ') for t in two], ['2026-10-12T20:00:00Z', '2026-10-09T20:00:00Z'])
        self.assertEqual(service.session_closes(None), [])
        self.assertIsNone(close(None))


class LedgerFees(_Service):
    def test_fees_are_the_strategy_accounts_fills_since_the_close(self):
        from lab.accounting import ledger
        con = ledger._db()
        for row in (('a0', 'alpaca', 'BTC/USD', 'buy', 0.01, 83000.0, 2.075, '2026-10-07T19:59:59.9Z', 'o0', 'strategy', 'alpaca:strategy'),
                    ('a1', 'alpaca', 'UNI/USD', 'sell', 24.1, 7.9, 0.48, '2026-10-08T00:11:08.895959Z', 'o1', 'strategy', 'alpaca:strategy'),
                    ('a2', 'alpaca', 'XRP/USD', 'buy', 40.0, 1.42, 0.14, '2026-10-08T00:11:09.163038Z', 'o2', 'strategy', 'alpaca:strategy'),
                    ('a3', 'alpaca', 'SPY', 'buy', 1, 775.0, 0.0, '2026-10-08T13:31:00Z', 'o3', 'strategy', 'alpaca:strategy'),
                    ('k1', 'kalshi', 'KXCPI-26SEP-T0.5', 'sell', 1, 0.5, 0.02, '2026-10-08T01:00:00Z', 'k', 'kalshi', 'kalshi:demo')):
            con.execute(ledger.INSERT_FILL, row)
        con.commit()
        con.close()
        self.assertAlmostEqual(service.ledger_fees_since(datetime(2026, 10, 7, 20, tzinfo=timezone.utc)), 0.62)
        self.assertEqual(service.ledger_fees_since(datetime(2026, 10, 9, tzinfo=timezone.utc)), 0)


class Desk(_Service):
    """The facts through ``desk()``, built from the account job's value as production holds it."""

    def setUp(self):
        super().setUp()
        value = {'account': FIXTURE['account'], 'positions': FIXTURE['positions'], 'stops': FIXTURE['stops'],
                 'sleeves': journal_sleeves(FIXTURE['sleeves']), 'ai_ideas': {'ideas': IDEAS}, 'orders': [], 'configured': True}
        scheduler.JOBS['account'].update(value=value, at=FIXTURE['at'], error=None)
        scheduler.JOBS['preview'].update(value=FIXTURE['plan']['value'], at=FIXTURE['plan']['at'], error=None)

    def test_the_desk_serves_the_risk_facts(self):
        from lab.accounting import ledger
        con = ledger._db()
        con.execute(ledger.INSERT_FILL, ('a1', 'alpaca', 'UNI/USD', 'sell', 24.1, 7.9, 0.48, '2026-10-08T00:11:08Z', 'o1', 'strategy', 'alpaca:strategy'))
        con.commit()
        con.close()
        desk = service.desk()
        acc = desk['accounts']
        rows = by_symbol(acc['positions_index'])
        self.assertEqual([(s['sleeve'], s['trigger'], s['share_usd']) for s in rows['BTCUSD']['stops']],
                         [('crypto-trend', 'intraday', 5045.53), ('crypto-trend-basket', 'daily_close', 665.29)])
        self.assertEqual(sorted(s for s, r in rows.items() if r['stop_state'] == 'through'), ['BCHUSD', 'DOGEUSD', 'LTCUSD', 'XRPUSD'])
        self.assertEqual(fields(rows['BMY']['stops']), [AI_STOP])  # round 3: the AI short's idea stop, from accounts.ai_ideas
        self.assertNotIn('quote_fresh_within_min', rows['BTCUSD'])  # review of #706 (P1): no freshness claimed
        self.assertNotIn('stop_levels', desk)  # the input is not served
        parts = acc['alpaca_strategy']['day_parts']
        self.assertEqual((parts['total'], parts['unattributed'], parts['fees_today']), (-922.38, -730.14, 0.48))
        crypto = desk['plan']['value']['crypto']
        self.assertEqual(crypto['bar']['closes_at'], '2026-10-09T00:00:00Z')
        self.assertEqual(sorted(o['symbol'] for o in crypto['orders'] if 'stale_quote' in o), ['ARB/USD', 'BCH/USD', 'DOGE/USD', 'SHIB/USD'])

    def test_a_killed_sleeves_stop_is_not_served_through_the_desk(self):
        value = scheduler.JOBS['account']['value']
        sleeves = {k: v for k, v in value['sleeves'].items() if k != 'crypto-trend'}  # ``_killed`` popped it
        scheduler.JOBS['account'].update(value={**value, 'sleeves': sleeves})
        acc = service.desk()['accounts']
        self.assertNotIn('crypto-trend', acc['sleeves'])
        rows = by_symbol(acc['positions_index'])
        self.assertEqual([(s['sleeve'], s['trigger']) for s in rows['BTCUSD']['stops']], [('crypto-trend-basket', 'daily_close')])
        self.assertFalse([s for r in rows.values() for s in r['stops'] if s['sleeve'] == 'crypto-trend'])

    def test_rows_left_from_an_earlier_read_have_no_day_parts(self):
        scheduler.JOBS['account'].update(error='ReadTimeout: alpaca', at='2026-10-08T06:50:00+00:00')
        acc = service.desk()['accounts']
        self.assertEqual(acc['alpaca_strategy']['status'], 'failed')
        self.assertNotIn('day_parts', acc['alpaca_strategy'])
        self.assertFalse([r for r in acc['positions_index'] if 'quote_fresh_within_min' in r])


AFTER = json.loads((ROOT / 'tests' / 'fixtures' / 'after_hours_2026-10-08.json').read_text())  # /api/desk, 2026-10-08 21:32Z
AT = datetime(2026, 10, 8, 21, 32, 46, tzinfo=timezone.utc)  # that response


def quote(bid, ask, at='2026-10-08T21:32:40.5Z', read_at='2026-10-08T21:32:30Z'):
    return {'price': (bid + ask) / 2, 'bid': bid, 'ask': ask, 'at': at, 'read_at': read_at}


def after_index(quotes=None, sleeves=None, at=AT):
    """The 21:32Z rows as /api/desk builds them, with ``quotes`` in terminal/marketdata.py's cache."""
    marks = service.row_marks(AFTER['positions'], AFTER['account'], {'closes': {}, 'quotes': quotes or {}}, at)
    return by_symbol(service.position_index(AFTER['positions'], AFTER['stops'], AFTER['sleeves'] if sleeves is None else sleeves,
                                            AFTER['ai_ideas'], marks))


class StaleMarks(unittest.TestCase):
    """R4-TV-05 (rank 12): 14 coins were marked at stale last trades (38 min to 18 h), and their stops were judged on
    those prints. A stale coin with a fresher quote also carries the judgement on its midpoint (``stop_ref``, from
    ``mark_ref``); ``stop_state`` and ``stops[].distance_pct`` stay on ``current_price``, the price the Desk computes its
    stop cells and Attention from, so one row never says two things (review of #750). The quotes here are constructed
    (no quote was recorded): YFI's 2,302 is the preview's close the critic cites, 2.6% through its 2,364.10 stop;
    RENDER's 1.85 the preview's close above its 1.837 stop."""

    def test_yfi_is_judged_on_its_quote_mid_in_stop_ref(self):
        before = after_index()['YFIUSD']  # no quote read: today's behaviour, labelled
        self.assertEqual(before['stale_quote']['reason'], 'no Alpaca trade for 18 h')
        self.assertEqual((before['stop_state'], before['stop_basis_label'], before['stop_ref'], 'mark_ref' in before),
                         (None, 'stale mark', None, False))
        self.assertAlmostEqual(before['stops'][0]['distance_pct'], (2377.031 - 2364.1) / 2377.031, places=6)  # "0.5% to stop"
        self.assertNotIn('distance_pct_ref', before['stops'][0])
        yfi = after_index({'YFI/USD': quote(2300.0, 2304.0)})['YFIUSD']
        self.assertEqual(yfi['mark_ref'], {'price': 2302.0, 'source': 'alpaca quote mid', 'at': '2026-10-08T21:32:40.5Z'})
        self.assertEqual(yfi['stop_ref'], {'price': 2302.0, 'basis': 'quote_mid', 'label': 'alpaca quote mid',
                                           'at': '2026-10-08T21:32:40.5Z', 'state': 'through'})
        self.assertAlmostEqual(yfi['stops'][0]['distance_pct_ref'], (2302.0 - 2364.1) / 2302.0, places=6)  # 2.7% through, on the mid
        # what the Desk reads today stays on the mark, and agrees with itself: 0.5% to the stop, not through it
        self.assertEqual((yfi['stop_state'], yfi['stop_basis_label']), (None, 'stale mark'))
        self.assertAlmostEqual(yfi['stops'][0]['distance_pct'], (2377.031 - 2364.1) / 2377.031, places=6)
        self.assertEqual((yfi['current_price'], yfi['market_value']), (2377.031, 479.052463))  # the broker's mark is still the value

    def test_a_quote_can_clear_a_through_read_on_a_stale_print(self):
        self.assertEqual(after_index()['RENDERUSD']['stop_state'], 'through')  # 1.782, four hours old, below 1.837
        render = after_index({'RENDER/USD': quote(1.849, 1.851)})['RENDERUSD']
        self.assertEqual((render['stop_ref']['state'], render['stop_ref']['basis']), (None, 'quote_mid'))
        self.assertGreater(render['stops'][0]['distance_pct_ref'], 0)
        self.assertEqual(render['stop_state'], 'through')  # on its mark, as the Desk's own distance says
        self.assertLessEqual(render['stops'][0]['distance_pct'], 0)

    def test_stop_state_agrees_with_the_desks_own_distance_on_every_row(self):
        # review of #750 (major): with stop_state judged on a quote mid, the Desk, which computes each stop's distance
        # from current_price on the stop's side (desk-model.js stopDistance), showed a THROUGH badge beside "0.5% to
        # close stop" (YFI) and "3.1% through" without a badge (RENDER): the same row read two ways
        quotes = {'YFI/USD': quote(2300.0, 2304.0), 'RENDER/USD': quote(1.849, 1.851)}
        for sym, row in after_index(quotes).items():
            mark, live = row.get('current_price'), [s for s in row.get('stops') or [] if not s['blocked']]
            desk = [((s['level'] - mark) if (s.get('side') or row.get('side')) == 'short' else (mark - s['level'])) / mark
                    for s in live]
            self.assertEqual(row['stop_state'] == 'through', any(d <= 0 for d in desk), sym)
            self.assertEqual([s['distance_pct'] > 0 for s in live], [d > 0 for d in desk], sym)  # the served distance too
            ref = row.get('stop_ref')
            if ref:
                self.assertEqual(ref['state'] == 'through', any(s['distance_pct_ref'] <= 0 for s in live), sym)

    def test_a_distance_under_a_millionth_keeps_its_sign(self):
        # #760 (review of #750): a mark 0.2 millionths from its stop rounds to 0.0 at 6 places, which reads as through
        # for a stop that is not; it is served as ±0.000001, so its sign is stop_state's on either side of the level
        for side, level, through in (('long', 100.00002, True), ('long', 99.99998, False),
                                     ('short', 99.99998, True), ('short', 100.00002, False)):
            stop = {'level': level, 'side': side, 'trigger': 'close', 'blocked': False}
            d = service.stop_distance(stop, 100.0)
            self.assertEqual(d, -1e-6 if through else 1e-6, (side, level))
            self.assertEqual(service.stop_state({'side': side}, [stop], 100.0) == 'through', through, (side, level))
            self.assertEqual(service.stop_state({'side': side}, [stop], 100.0) == 'through', d <= 0, (side, level))
        at = {'level': 100.0, 'side': 'long', 'trigger': 'close', 'blocked': False}
        self.assertEqual((service.stop_distance(at, 100.0), service.stop_state({'side': 'long'}, [at], 100.0)), (0.0, 'through'))

    def test_only_a_fresh_quote_newer_than_the_last_trade_is_served(self):
        cases = {'read long ago': quote(2300.0, 2304.0, read_at='2026-10-08T21:20:00Z'),
                 'older than the last trade': quote(2300.0, 2304.0, at='2026-10-08T03:00:00Z'),
                 'no time': quote(2300.0, 2304.0, at=None)}
        for why, q in cases.items():
            yfi = after_index({'YFI/USD': q})['YFIUSD']
            self.assertEqual((yfi.get('mark_ref'), yfi['stop_ref'], yfi['stop_basis_label']), (None, None, 'stale mark'), why)
        btc = after_index({'BTC/USD': quote(81600.0, 81700.0)})['BTCUSD']  # not flagged stale: its own mark, unlabelled
        self.assertEqual((btc.get('mark_ref'), btc['stop_ref'], btc['stop_basis_label']), (None, None, 'mark'))
        self.assertNotIn('stop_basis', btc)  # the draft's field: stop_state is always on the mark now

    def test_the_desk_judges_stale_coins_on_the_cached_quotes(self):
        full = {'at': AFTER['at'], 'stop_levels': AFTER['stops'],
                'accounts': {'alpaca_strategy': dict(AFTER['account']), 'alpaca_positions': AFTER['positions'],
                             'sleeves': AFTER['sleeves'], 'ai_ideas': {'ideas': AFTER['ai_ideas']}}}
        snap = {'closes': {}, 'quotes': {'YFI/USD': quote(2300.0, 2304.0)}, 'at': '2026-10-08T21:32:30Z', 'errors': {}}
        rows = by_symbol(service.light_desk(full, derived={'by_scanner': {}, 'sources': {}}, marks=snap)['accounts']['positions_index'])
        self.assertEqual((rows['YFIUSD']['stop_ref']['state'], rows['YFIUSD']['mark_ref']['price']), ('through', 2302.0))
        self.assertIsNone(rows['YFIUSD']['stop_state'])
        self.assertEqual(rows['SUSHIUSD']['stop_basis_label'], 'stale mark')


class BlockedStops(unittest.TestCase):
    """Round 4 (the 2026-10-08 review): a fired (blocked) sleeve stop is not served. The trader never checks it again
    (``check_intraday_stops`` and ``apply_exit_rule`` skip a blocked record) and lab/trading/live.py drops that sleeve's target
    in the symbol as it fires, so no served sleeve keeps one (review of #750: the draft kept it while the sleeve had a
    target, a state lab/trading/live.py never writes; tests/trading/test_live.py ``test_intraday_stop_sells_only_the_sleeves_share_and_
    blocks_reentry`` pins that the weights leave a blocked coin out)."""

    def test_eth_no_longer_serves_crypto_trends_fired_stop(self):
        self.assertEqual(AFTER['stops']['crypto-trend']['ETH/USD'], {'stop': 2490.63991062935, 'rule': TREND, 'blocked': True})
        self.assertEqual(AFTER['sleeves']['crypto-trend']['targets'], {'BTC/USD': 5045.53})  # its stop sold ETH at 15:21Z
        eth = after_index()['ETHUSD']
        self.assertEqual([(s['sleeve'], s['level'], s['blocked']) for s in eth['stops']], [('crypto-trend-basket', 2548.409, False)])
        self.assertEqual(eth['exit_rule'], BASKET)

    def test_no_fired_sleeve_stop_is_served_even_with_a_target_left(self):
        sleeves = {**AFTER['sleeves'], 'crypto-trend': {**AFTER['sleeves']['crypto-trend'],
                                                       'targets': {'BTC/USD': 5045.53, 'ETH/USD': 120.0}}}
        eth = after_index(sleeves=sleeves)['ETHUSD']
        self.assertEqual([(s['sleeve'], s['blocked']) for s in eth['stops']], [('crypto-trend-basket', False)])
        self.assertFalse([s for r in after_index().values() for s in r.get('stops') or [] if s['blocked']])  # none, anywhere


class OrderListsSince(_Service):
    """R2-BB-16 (rank 19): ``since=`` on the Alpaca and Kalshi order lists; without it, the lists are as before."""

    ALPACA = [{'symbol': 'XRP/USD', 'status': 'filled', 'submitted_at': '2026-10-08T00:11:09.159401Z'},
              {'symbol': 'UNI/USD', 'status': 'filled', 'submitted_at': '2026-10-08T00:11:08.893535Z'},
              {'symbol': 'SPY', 'status': 'filled', 'submitted_at': '2026-10-07T14:00:44.1Z'},
              {'symbol': 'GLD', 'status': 'new', 'submitted_at': None}]

    def setUp(self):
        super().setUp()
        scheduler.JOBS['account'].update(value={**scheduler.JOBS['account']['value'], 'orders': self.ALPACA})
        from lab.predmarkets import kalshi_trader
        from lab.scanners import engine as scanners
        con = scanners._db()
        kalshi_trader.schema(con)
        for i, at in enumerate(('2026-10-06T10:00:00+00:00', '2026-10-07T05:51:19+00:00', '2026-10-07T16:57:10+00:00',
                                '2026-10-08T00:01:23+00:00')):
            con.execute('INSERT INTO demo_orders(kind, at, scanner, ticker, side, contracts, status) VALUES(?,?,?,?,?,?,?)',
                        ('entry', at, 'cross_venue', f'KXT-{i}', 'yes', 1, 'filled 1/1'))
        con.commit()
        con.close()

    def page(self, query):
        code, body = service.api_list(query)
        self.assertEqual(code, 200, (query, body))
        return body

    def test_unfiltered_lists_are_unchanged(self):
        body = self.page('kind=orders&limit=100')
        self.assertEqual(([o['symbol'] for o in body['items']], body['total']), (['XRP/USD', 'UNI/USD', 'SPY', 'GLD'], 4))
        body = self.page('kind=kalshi_orders&limit=200')
        self.assertEqual(([o['ticker'] for o in body['items']], body['total']), (['KXT-3', 'KXT-2', 'KXT-1', 'KXT-0'], 4))

    def test_since_keeps_the_orders_sent_at_or_after_it(self):
        body = self.page('kind=orders&since=2026-10-08')
        self.assertEqual(([o['symbol'] for o in body['items']], body['total'], body['more']), (['XRP/USD', 'UNI/USD'], 2, False))
        body = self.page('kind=orders&since=2026-10-08T00:11:09.159401Z')
        self.assertEqual([o['symbol'] for o in body['items']], ['XRP/USD'])
        body = self.page('kind=kalshi_orders&since=2026-10-07T03:00:00%2B03:00')  # 00:00 UTC
        self.assertEqual(([o['ticker'] for o in body['items']], body['total'], body['more']), (['KXT-3', 'KXT-2', 'KXT-1'], 3, False))
        body = self.page('kind=kalshi_orders&since=2026-10-07&limit=1')
        self.assertEqual(([o['ticker'] for o in body['items']], body['total'], body['more']), (['KXT-3'], 3, True))
        self.assertEqual(self.page('kind=kalshi_orders&since=2026-10-09')['total'], 0)

    def test_bad_values_are_refused_and_other_lists_still_take_no_since(self):
        for query, error in (('kind=orders&since=today', 'bad_since'), ('kind=kalshi_orders&since=2026-13-01', 'bad_since'),
                             ('kind=positions&since=2026-10-07', 'bad_query'), ('kind=orders&symbol=SPY', 'bad_query'),
                             ('kind=kalshi_orders&exclude=scan', 'bad_query')):
            self.assertEqual(service.api_list(query), (400, {'error': error}), query)

    def test_saved_fixtures_filter_the_same_way(self):
        root = Path(self.dir.name) / 'fixtures'
        root.mkdir()
        kalshi = [{'ticker': 'K2', 'at': '2026-10-08T00:01:23+00:00'}, {'ticker': 'K1', 'at': '2026-10-07T16:57:10+00:00'}]
        (root / 'desk.json').write_text(json.dumps({'accounts': {'alpaca_orders': self.ALPACA}, 'kalshi_trading': {'orders': kalshi}}))
        code, body = service.fixture_response(root, '/api/list', 'kind=orders&since=2026-10-08')
        self.assertEqual((code, [o['symbol'] for o in body['items']], body['total']), (200, ['XRP/USD', 'UNI/USD'], 2))
        code, body = service.fixture_response(root, '/api/list', 'kind=kalshi_orders&since=2026-10-08')
        self.assertEqual((code, [o['ticker'] for o in body['items']], body['total']), (200, ['K2'], 1))
        code, body = service.fixture_response(root, '/api/list', 'kind=kalshi_orders')
        self.assertEqual(body['total'], 2)


class BinanceReference(unittest.TestCase):
    """R2-BB-15 / TV2-13 (rank 16): the Binance spot testnet has no order path, so venues[] serves it as a reference.

    Only ``venues[]`` changes. ``alphas[]`` is unaffected: lab/desk/alphas.py builds its own venue roles and never reads
    ``venues[]`` (review of #706, P2), and a research alpha still serves the venues its experiment file plans for as
    ``'execute'`` (perp-funding-carry names binance), so this test asserts nothing about ``alphas.structure``."""

    def test_binance_is_a_reference_venue_and_bybit_is_unchanged(self):
        import os
        import tempfile
        from lab.marketdata import execution, fills
        with tempfile.TemporaryDirectory() as tmp, patch.object(fills, 'DB', Path(tmp) / 'fill_quality.sqlite'), \
                patch.dict(os.environ, {'PERPS_VENUE': 'okx'}):
            venues = {v['id']: v for v in execution.venues(db=Path(tmp) / 'fill_quality.sqlite')}
        self.assertEqual({k: v['role'] for k, v in venues.items()},
                         {'alpaca': 'execute', 'kalshi': 'execute', 'okx': 'execute', 'bybit': 'execute', 'binance': 'reference'})
        self.assertEqual(venues['binance']['orders_24h'], 0)
        self.assertEqual(venues['binance']['id'], 'binance')  # it keeps its row: keys, account read, fills, readiness


if __name__ == '__main__':
    unittest.main()
