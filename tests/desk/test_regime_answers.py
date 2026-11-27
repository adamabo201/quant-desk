"""Critic round 2, slice market-read-answers (#698): the market read answers with served facts.

- ``catalysts()`` passes the calendar's ``time_basis``, ``source`` and ``source_url`` through (rank 7);
- ``market_read.answer`` is a deterministic line of at most four served clauses (rank 8);
- the bot plan's stop text is signed: a mark through its stop reads 'through', the nearest unbreached stop is named
  on its own (rank 18);
- crypto rows of a preview priced on today's unfinished UTC bar are provisional until the 00:00 UTC close (rank 4);
- ``summarize()`` says 'no Alpaca orders planned' only with a preview, 'on target' only when no sleeve waits for a
  rebalance, and 'next-session preview unavailable' without one.
- the review of #704: a crypto exit on an unfinished bar is provisional in the answer and the summary; 'on target' needs
  every sleeve planned and explained; an exit whose signal is still in is a sizing exit, never "held against its trend
  signal"; SPY's bars-path clause points at the bars' datum.

The fixtures are the production payloads of 2026-10-08 06:40 UTC (critic evidence): the calendar's rows and the crypto
basket's marks and stops, copied verbatim. The network is never touched."""
import copy
import json
import os
import unittest
from collections import deque
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from lab.desk import regime

NOW = datetime(2026, 10, 8, 6, 40, tzinfo=timezone.utc)  # Thursday 02:40 ET: claims at 08:30 ET today
QUIET = {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '0'}  # no scanner database, no perps import

# /api/desk intel.calendar on 2026-10-08 (first rows, verbatim but for the Kalshi ``estimates`` lists), plus a Kalshi
# event that settles on no listed release (``lab.desk.intel.merge_calendar``'s 'market close' row shape).
CALENDAR_1008 = [
    {'at': '2026-10-08T12:30:00Z', 'label': 'Jobless claims', 'importance': 1, 'time_basis': 'official schedule',
     'release': 'Unemployment Insurance Weekly Claims', 'release_key': 'claims', 'reference': None, 'source': 'DOL',
     'source_url': 'https://fred.stlouisfed.org/releases/calendar?rid=180&y=2026', 'retrieved': '2026-10-07T21:09Z',
     'series': 'KXJOBLESSCLAIMS', 'event': 'KXJOBLESSCLAIMS-26OCT08',
     'title': 'Initial jobless claims for the week ending October 3, 2026', 'central': 'At least 200,000', 'markets': 11},
    {'at': '2026-10-14T12:30:00Z', 'label': 'CPI', 'importance': 3, 'time_basis': 'official schedule',
     'release': 'Consumer Price Index', 'release_key': 'cpi', 'reference': 'September 2026', 'source': 'BLS',
     'source_url': 'https://www.bls.gov/schedule/news_release/cpi.htm', 'retrieved': '2026-10-07T21:06Z',
     'series': 'KXCPI', 'event': 'KXCPI-26SEP', 'title': 'CPI in September', 'central': 'Above 0.5%', 'markets': 14},
    {'at': '2026-10-15T12:30:00Z', 'label': 'PPI', 'importance': 2, 'time_basis': 'official schedule',
     'release': 'Producer Price Index', 'release_key': 'ppi', 'reference': 'September 2026', 'source': 'BLS',
     'source_url': 'https://www.bls.gov/schedule/news_release/ppi.htm', 'retrieved': '2026-10-07T21:06Z',
     'series': None, 'event': None, 'title': None, 'central': None, 'markets': None},
    {'at': '2026-10-13T18:00:00Z', 'label': 'Fed speaker market', 'importance': 1, 'time_basis': 'market close',
     'release': None, 'release_key': None, 'reference': None, 'source': 'Kalshi', 'source_url': None, 'retrieved': None,
     'series': 'KXFEDSPEAK', 'event': 'KXFEDSPEAK-26OCT13', 'title': 'Fed speaker?', 'central': 'Yes', 'markets': 2},
]

# /api/desk accounts.positions_index on 2026-10-08: the crypto basket's coins, (mark, stop) verbatim. LTC, BCH, DOGE and
# XRP are marked through their stops; DOT is the nearest one not breached (0.04% above).
BASKET_1008 = {
    'AAVE': (171.68913524, 160.842), 'ADA': (0.25303, 0.23506), 'ARB': (0.184627, 0.1829305), 'AVAX': (10.9876, 9.859),
    'BAT': (0.104193, 0.09121), 'BCH': (296.51, 300.2935), 'BONK': (3.47e-06, 3.2279999999999994e-06),
    'CRV': (0.388304, 0.33589), 'DOGE': (0.087326, 0.08803988524999999), 'DOT': (1.0862, 1.0857999999999999),
    'FIL': (1.05225, 0.9808), 'LTC': (64.3, 65.1567893), 'PEPE': (4.04e-06, 3.729e-06), 'RENDER': (2.035, 1.837),
    'SHIB': (5.4e-06, 5.272999999999999e-06), 'SOL': (114.7, 111.803), 'SUSHI': (0.2336, 0.23184999999999997),
    'XRP': (1.40234, 1.4066200000000002), 'XTZ': (0.312156, 0.28449), 'YFI': (2377.031, 2364.1)}
DAILY_RULE = 'trailing 2×ATR stop, checked at the daily close'
MINUTE_RULE = '2×ATR stop, checked every minute'


def basket_account():
    positions = [{'symbol': f'{c}USD', 'asset_class': 'crypto', 'side': 'long', 'qty': '1', 'current_price': px,
                  'market_value': str(px)} for c, (px, _) in BASKET_1008.items()]
    stops = {'crypto-trend-basket': {f'{c}/USD': {'stop': stop, 'blocked': False, 'rule': DAILY_RULE}
                                     for c, (_, stop) in BASKET_1008.items()}}
    return {'positions': positions, 'stops': stops}


def plan_rows(plan, account=None, now=NOW):
    with patch.dict(os.environ, QUIET):
        return regime.bot_plan(plan, account or {}, {}, {}, {}, None, now)


# The 2026-10-08 06:40 UTC preview's shape (``lab.trading.live.preview``): the US open, then the crypto session at 00:10 UTC on
# Oct 9, priced on Oct 8's bar (``data_through`` '2026-10-08') with today's quotes. VNQ crossed below etf-sma-trend's
# exit band but is held until the monthly rebalance (``explain`` ``pending: 'exit'``).
VNQ_EXPLAIN = {'close': 88.69, 'sma': 93.95, 'sma_window': 150, 'distance_pct': -0.056, 'signal': 'out', 'rebalance': 21,
               'pending': 'exit', 'bars_to_rebalance': 16, 'next_rebalance': '2026-10-30'}
PREVIEW = {'status': 'preview', 'session_at': '2026-10-08T10:00:00-04:00', 'computed_at': '2026-10-08T06:40:30.075163+00:00',
           'orders': [],
           'sleeves': {'etf-sma-trend': {'shares': {'SPY': 40, 'VNQ': 110}, 'weights': {'SPY': 0.5, 'VNQ': 0.5},
                                         'data_through': '2026-10-07',
                                         'explain': {'SPY': {'close': 777.22, 'distance_pct': 0.07, 'signal': 'in',
                                                             'rebalance': 21, 'pending': None, 'next_rebalance': '2026-10-30'},
                                                     'VNQ': VNQ_EXPLAIN}}},
           'crypto': {'session_at': '2026-10-09T00:10:00+00:00',
                      'orders': [{'symbol': 'ARB/USD', 'side': 'sell', 'qty': '594',
                                  'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'}],
                      'sleeves': {'crypto-trend-basket': {'notional': {'BTC/USD': 1500}, 'data_through': '2026-10-08',
                                                          'stopped': ['ARB/USD', 'BCH/USD', 'ETH/USD', 'LTC/USD'],
                                                          'explain': {'BTC/USD': {'close': 82544.4, 'distance_pct': 0.03}}},
                                  'crypto-trend': {'notional': {'BTC/USD': 4000}, 'data_through': '2026-10-08',
                                                   'explain': {'BTC/USD': {'momentum': 0.1}}}}}}
US_HOLD = {'positions': [{'symbol': 'VNQ', 'qty': '110', 'side': 'long', 'current_price': 88.69},
                         {'symbol': 'SPY', 'qty': '40', 'side': 'long', 'current_price': 777.22}]}


def spy_leaning(today_pct=-0.2512, basis='session', status='ok', session='2026-10-07'):
    return {'asset': 'SPY', 'symbol': 'SPY', 'direction': 'up', 'confidence': 'medium', 'today_pct': today_pct,
            'today_basis': basis, 'signal_session': session,
            'today_metric': {'status': status, 'inputs': [{'id': 'SPY:daily_bar', 'observed_session': session,
                                                           'observed_at_basis': 'snapshot', 'status': status}]}}


REGIME_1008 = {'label': 'neutral', 'score': 2, 'score_change': -4, 'score_prev_session': '2026-10-06'}


class Catalysts(unittest.TestCase):
    def test_official_times_keep_their_basis_source_and_link(self):
        cats = {c['event']: c for c in regime.catalysts({'calendar': CALENDAR_1008}, NOW)}
        claims, cpi = cats['Jobless claims'], cats['CPI']
        self.assertEqual((claims['time_basis'], claims['source'], claims['when']), ('official schedule', 'DOL', '08:30 ET'))
        self.assertEqual(claims['source_url'], 'https://fred.stlouisfed.org/releases/calendar?rid=180&y=2026')
        self.assertEqual((cpi['time_basis'], cpi['source']), ('official schedule', 'BLS'))
        self.assertEqual(cpi['source_url'], 'https://www.bls.gov/schedule/news_release/cpi.htm')
        kalshi = cats['Fed speaker market']
        self.assertEqual((kalshi['time_basis'], kalshi['source'], kalshi['source_url']), ('market close', 'Kalshi', None))
        # the existing fields are unchanged (additive)
        self.assertEqual((claims['importance'], claims['importance_source'], claims['today']), (1, 'calendar', True))
        self.assertIn('At least 200,000', claims['detail'])

    def test_a_row_without_a_basis_serves_nulls_not_a_guess(self):
        cats = regime.catalysts({'calendar': [{'label': 'CPI', 'at': '2026-10-14T12:30:00Z'}]}, NOW)
        self.assertEqual({k: cats[0][k] for k in ('time_basis', 'source', 'source_url')},
                         {'time_basis': None, 'source': None, 'source_url': None})


class Answer(unittest.TestCase):
    def answer(self, reg=REGIME_1008, leanings=None, preview=PREVIEW, cats=None, bars=None, now=NOW):
        cats = regime.catalysts({'calendar': CALENDAR_1008}, now) if cats is None else cats
        return regime.market_answer(reg, [spy_leaning()] if leanings is None else leanings, preview, cats, bars or {}, now)

    def test_the_1008_answer_is_four_served_clauses(self):
        a = self.answer()
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral +2 (−4 d/d)', 'VNQ held against its trend signal; exits ~Oct 30', 'SPY −0.3% (Oct 7)',
                          'Jobless claims 08:30 ET (DOL)'])
        self.assertEqual(a['text'], ' · '.join(c['text'] for c in a['clauses']))
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        self.assertEqual([c['ref'] for c in a['clauses']],
                         ['regime.score_change', 'plan.sleeves.etf-sma-trend.explain.VNQ.pending',
                          'today.leanings[symbol=SPY].today_pct', 'today.catalysts[0]'])
        self.assertEqual(a['clauses'][3]['basis'], 'official schedule (DOL)')
        self.assertEqual(a['clauses'][2]['basis'], 'session close 2026-10-07')
        for c in a['clauses']:
            self.assertEqual(set(c), {'text', 'ref', 'basis'})
        self.assertNotIn('$', a['text'])
        self.assertEqual(a, self.answer())  # deterministic

    def test_a_missing_input_drops_its_clause(self):
        unknown = self.answer(reg={'label': 'unknown', 'score': None, 'score_change': None, 'score_prev_session': None},
                              preview=None, leanings=[spy_leaning(status='stale')], cats=[])
        self.assertEqual([c['text'] for c in unknown['clauses']], ['Regime unknown'])
        no_prev = self.answer(reg={'label': 'risk-off', 'score': -31, 'score_change': None, 'score_prev_session': None})
        self.assertEqual(no_prev['clauses'][0]['text'], 'Risk-off −31')
        self.assertEqual(no_prev['clauses'][0]['ref'], 'regime.score')
        # a stopped coin, an unsized one and an 'entry' are not held against their signal
        quiet = {**PREVIEW, 'sleeves': {'etf-sma-trend': {'explain': {'VNQ': {**VNQ_EXPLAIN, 'pending': 'entry'}}}}}
        self.assertNotIn('held against', self.answer(preview=quiet)['text'])

    def test_spy_is_the_last_completed_session_never_an_unfinished_one(self):
        # 10:30 ET Thursday: the leaning's intraday move serves no time (critic round 3 shows one only with its time:
        # ``Round3Answer``), so the answer reads Wednesday's close from the daily bars
        open_now = datetime(2026, 10, 8, 14, 30, tzinfo=timezone.utc)
        bars = {'SPY': [{'d': '2026-10-06', 'o': 1, 'h': 1, 'l': 1, 'c': 780.0}, {'d': '2026-10-07', 'o': 1, 'h': 1, 'l': 1, 'c': 777.66}]}
        a = self.answer(leanings=[spy_leaning(today_pct=0.5, basis='intraday', session='2026-10-07')], bars=bars, now=open_now)
        spy = next(c for c in a['clauses'] if c['text'].startswith('SPY'))
        self.assertEqual(spy['text'], 'SPY −0.3% (Oct 7)')
        # review of #704: the move is computed here, so the ref is the bars' datum the leaning serves, and basis says so
        self.assertEqual(spy['ref'], 'today.leanings[symbol=SPY].metric.inputs[id=SPY:bar]')
        self.assertEqual(spy['basis'], 'completed daily bars through 2026-10-07: computed here from their last two closes '
                                        '(the ref is their datum)')
        # bars that stop a session short are not the last session: no clause rather than an old move
        short = {'SPY': [{'d': '2026-10-05', 'o': 1, 'h': 1, 'l': 1, 'c': 781.0}, {'d': '2026-10-06', 'o': 1, 'h': 1, 'l': 1, 'c': 780.0}]}
        stale = self.answer(leanings=[spy_leaning(basis='intraday')], bars=short, now=open_now)
        self.assertEqual([c['text'] for c in stale['clauses'] if c['text'].startswith('SPY')], [])
        # nor a stale snapshot's 'session' move
        self.assertNotIn('SPY', self.answer(leanings=[spy_leaning(status='stale')])['text'])

    def test_the_line_stays_about_120_characters(self):
        many = {'status': 'preview', 'sleeves': {'etf-sma-trend': {'explain': {
            s: {**VNQ_EXPLAIN, 'next_rebalance': d} for s, d in (('VNQ', '2026-10-30'), ('DBC', '2026-10-14'),
                                                                 ('EFA', '2026-10-30'), ('IEF', '2026-10-30'))}}}}
        long_cat = [{'time': '2026-10-08T12:30:00+00:00', 'when': 'tomorrow 08:30 ET', 'event': 'Nonfarm payrolls and unemployment',
                     'importance': 3, 'time_basis': 'official schedule', 'source': 'BLS'}]
        a = self.answer(reg={'label': 'risk-off', 'score': -31, 'score_change': -12, 'score_prev_session': '2026-10-06'},
                        leanings=[spy_leaning(today_pct=-10.3456)], preview=many, cats=long_cat)
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        self.assertLessEqual(len(a['clauses']), regime.ANSWER_CLAUSES)
        self.assertEqual(a['clauses'][0]['text'], 'Risk-off −31 (−12 d/d)')
        self.assertIn('Nonfarm payrolls and unemployment tomorrow 08:30 ET (BLS)', a['text'])
        self.assertIn('DBC +3 held against their trend signals', a['text'])  # shrunk to a count, date dropped

    def test_a_kalshi_timed_catalyst_says_so(self):
        cats = regime.catalysts({'calendar': CALENDAR_1008[3:]}, NOW)
        clause = self.answer(cats=cats, leanings=[], preview=None)['clauses'][-1]
        self.assertEqual(clause['text'], 'Fed speaker market ~Tue Oct 13 14:00 ET (Kalshi close)')
        self.assertEqual(clause['basis'], 'market close (Kalshi)')
        # critic round 4, rank 14: a release more than 2 days out keeps its date (Tue Oct 13 is 5 days out), so on a
        # full line the held clause shortens and SPY's move goes instead
        full = self.answer(cats=cats)
        self.assertEqual(full['clauses'][-1]['text'], 'Fed speaker market ~Tue Oct 13 14:00 ET (Kalshi close)')
        self.assertEqual([c['text'] for c in full['clauses']][1:], ['VNQ held against its trend signal',
                                                                    'Fed speaker market ~Tue Oct 13 14:00 ET (Kalshi close)'])
        self.assertLessEqual(len(full['text']), regime.ANSWER_CHARS)
        # two days out the weekday may still stand for the date on a full line (Sat Oct 10 from Thursday)
        sat = [{**cats[0], 'time': '2026-10-10T18:00:00+00:00', 'when': 'Sat Oct 10 14:00 ET'}]
        self.assertEqual(self.answer(cats=sat)['clauses'][-1]['text'], 'Fed speaker market ~Sat 14:00 ET (Kalshi close)')
        # after the claims release, an official release (CPI) outranks an earlier market close
        later = datetime(2026, 10, 8, 14, 30, tzinfo=timezone.utc)
        clause = self.answer(cats=regime.catalysts({'calendar': CALENDAR_1008}, later), now=later)['clauses'][-1]
        self.assertEqual((clause['text'], clause['ref']), ('CPI Wed Oct 14 08:30 ET (BLS)', 'today.catalysts[1]'))

    def test_the_read_serves_the_answer_from_data_whatever_the_brief(self):
        from tests.desk.test_regime import ACCOUNT, CARDS, HEDGE, INTEL, NOW as FRI, PLAN, RULES, inputs
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            data = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=inputs(), now=FRI)
            brief = {'source': 'analyst', 'at': '2026-09-25T15:00:00+00:00', 'headline': 'AI says $1,000 made',
                     'summary': 'Book +$1,000.', 'points': []}
            with_brief = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, brief=brief, inputs=inputs(), now=FRI)
        self.assertEqual(with_brief['today']['source'], 'analyst')
        self.assertEqual(data['answer'], with_brief['answer'])
        a = data['answer']
        json.dumps(a)
        self.assertTrue(1 <= len(a['clauses']) <= 4, a)
        self.assertNotIn('$', a['text'])
        reg = data['regime']
        score = f"{reg['score']:+d}".replace('-', '−')
        self.assertTrue(a['clauses'][0]['text'].startswith(f"{regime.REGIME_WORDS[reg['label']]} {score}"), a)
        if reg['score_change'] is not None:
            change = f"{reg['score_change']:+d}".replace('-', '−') if reg['score_change'] else '0'
            self.assertIn(f'({change} d/d)', a['clauses'][0]['text'])
        self.assertEqual(a['clauses'][-1]['text'], 'CPI Tue Sep 29 08:30 ET (time unverified)')  # INTEL's row has no basis
        self.assertEqual(regime.brief_facts(data)['answer'], [c['text'] for c in a['clauses']])  # the desk brief's facts
        # review of #704: every ref resolves to a served value; SPY's bars-path move refs the bars' datum in the read
        spy = next(c for c in a['clauses'] if c['text'].startswith('SPY'))
        self.assertEqual(spy['ref'], 'today.leanings[symbol=SPY].metric.inputs[id=SPY:bar]')
        lean = next(x for x in data['today']['leanings'] if x['symbol'] == 'SPY')
        datum = next(d for d in lean['metric']['inputs'] if d['id'] == 'SPY:bar')
        self.assertIn(f"({regime._day(datum['observed_session'])})", spy['text'])

    def test_the_brief_facts_keep_a_provisional_row_marked(self):
        rows = plan_rows(PREVIEW, US_HOLD)
        facts = regime.brief_facts({'today': {'bot_plan': rows}})['bot_plan']
        self.assertIs(next(r for r in facts if r['symbol'] == 'ARB/USD')['provisional'], True)
        self.assertNotIn('provisional', next(r for r in facts if r['action'] == 'hold'))


class SignedStops(unittest.TestCase):
    def test_the_1008_basket_names_breaches_through_and_the_nearest_unbreached_apart(self):
        row = next(r for r in plan_rows({}, basket_account()) if r['action'] == 'stops')
        why = row['why']
        self.assertIn('LTC/USD 1.3% through its stop', why)
        self.assertIn('BCH/USD 1.3% through its stop', why)
        self.assertIn('XRP/USD 0.3% through its stop', why)
        self.assertIn('(each sells at the 00:10 UTC check if its close stays below)', why)
        self.assertIn('nearest unbreached DOT/USD 0.04% above its stop', why)
        self.assertNotIn('away', why)
        self.assertNotIn('-1.3%', why)
        self.assertEqual(row['when'], 'at the 00:10 UTC daily close check')

    def test_a_breached_long(self):
        acc = {'positions': [{'symbol': 'LTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': '3', 'current_price': 64.3}],
               'stops': {'crypto-trend-basket': {'LTC/USD': {'stop': 65.1567893, 'blocked': False, 'rule': DAILY_RULE}}}}
        row = next(r for r in plan_rows({}, acc) if r['action'] == 'stop')
        self.assertEqual(row['why'], 'crypto-trend-basket: sells its share at or below 65.1568; LTC/USD 1.3% through its stop '
                                     '(sells at the 00:10 UTC check if the close stays below); ' + DAILY_RULE)

    def test_a_breached_short(self):
        acc = {'positions': [{'symbol': 'LTCUSD', 'asset_class': 'crypto', 'side': 'short', 'qty': '-3', 'current_price': 66.0}],
               'stops': {'trend-ls': {'LTC/USD': {'stop': 65.1567893, 'blocked': False, 'rule': DAILY_RULE}}}}
        row = next(r for r in plan_rows({}, acc) if r['action'] == 'stop')
        self.assertEqual(row['why'], 'trend-ls: buys back its share at or above 65.1568; LTC/USD 1.3% through its stop '
                                     '(buys back at the 00:10 UTC check if the close stays above); ' + DAILY_RULE)
        # the same short below its stop is safe, on the other side
        acc['positions'][0]['current_price'] = 64.3
        row = next(r for r in plan_rows({}, acc) if r['action'] == 'stop')
        self.assertIn('(last price 1.3% below it)', row['why'])

    def test_a_stop_checked_every_minute_and_one_not_breached(self):
        acc = {'positions': [{'symbol': 'ETHUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': '1', 'current_price': 2500},
                             {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': '1', 'current_price': 82544.44}],
               'stops': {'crypto-trend': {'ETH/USD': {'stop': 2530, 'blocked': False, 'rule': MINUTE_RULE},
                                          'BTC/USD': {'stop': 79379.4, 'blocked': False, 'rule': MINUTE_RULE},
                                          'SOL/USD': {'stop': 100, 'blocked': False, 'rule': MINUTE_RULE}}}}
        rows = [r for r in plan_rows({}, acc) if r['action'] == 'stop']
        self.assertEqual([r['symbol'] for r in rows], ['ETH/USD', 'BTC/USD', 'SOL/USD'])  # breached first; no mark last
        self.assertIn("ETH/USD 1.2% through its stop (sells at the next minute's check if the price stays below)", rows[0]['why'])
        self.assertIn('(last price 4.0% above it)', rows[1]['why'])
        self.assertEqual(rows[2]['why'], f'crypto-trend: sells its share at or below 100; {MINUTE_RULE}')
        self.assertEqual({r['when'] for r in rows}, {'any time (checked every minute)'})

    def test_stop_gap_is_signed_by_side(self):
        self.assertAlmostEqual(regime.stop_gap(64.3, 65.1567893), 64.3 / 65.1567893 - 1)
        self.assertLess(regime.stop_gap(64.3, 65.1567893), 0)
        self.assertGreater(regime.stop_gap(64.3, 65.1567893, 'short'), 0)
        self.assertEqual(regime.stop_gap(65, 65), 0)
        self.assertIsNone(regime.stop_gap(None, 65))
        self.assertIsNone(regime.stop_gap(1, 0))


class ProvisionalPreview(unittest.TestCase):
    def test_crypto_rows_priced_on_todays_unfinished_bar_are_provisional(self):
        rows = plan_rows(PREVIEW, US_HOLD)
        arb = next(r for r in rows if r['symbol'] == 'ARB/USD')
        self.assertEqual(arb['why'], 'crypto-trend-basket: stopped out, waits for a fresh signal; provisional until the '
                                     "00:00 UTC close (2026-10-08's bar is unfinished)")
        self.assertIs(arb['provisional'], True)
        self.assertNotIn('provisional', next(r for r in rows if r['action'] == 'hold'))  # the US rows are not
        # no crypto orders: the hold row is provisional too
        hold = next(r for r in plan_rows({**PREVIEW, 'crypto': {**PREVIEW['crypto'], 'orders': []}}, US_HOLD)
                    if 'crypto session' in r['when'])
        self.assertIn('provisional until the 00:00 UTC close', hold['why'])

    def test_a_preview_on_a_finished_bar_is_not(self):
        # 00:05 UTC, before the 00:10 session: the preview prices Oct 7, which closed at 00:00
        early = {**PREVIEW, 'computed_at': '2026-10-08T00:05:00+00:00',
                 'crypto': {**PREVIEW['crypto'], 'session_at': '2026-10-08T00:10:00+00:00',
                            'sleeves': {k: {**v, 'data_through': '2026-10-07'} for k, v in PREVIEW['crypto']['sleeves'].items()}}}
        rows = plan_rows(early, US_HOLD, now=datetime(2026, 10, 8, 0, 6, tzinfo=timezone.utc))
        arb = next(r for r in rows if r['symbol'] == 'ARB/USD')
        self.assertEqual(arb['why'], 'crypto-trend-basket: stopped out, waits for a fresh signal')
        self.assertNotIn('provisional', arb)
        self.assertIsNone(regime.unfinished_bar(early, NOW))
        self.assertEqual(regime.unfinished_bar(PREVIEW, NOW), '2026-10-08')
        # a preview computed before midnight and read after it still priced an unfinished bar
        self.assertEqual(regime.unfinished_bar({**PREVIEW, 'computed_at': '2026-10-08T23:40:00+00:00'},
                                               datetime(2026, 10, 9, 0, 5, tzinfo=timezone.utc)), '2026-10-08')


class HonestSummary(unittest.TestCase):
    REG = {'label': 'neutral', 'score': 2, 'components': [], 'metric': {}, 'agreement': {}}

    def summary(self, preview, account=None):
        rows = plan_rows(preview or {}, account if account is not None else basket_account())
        # the fixture's own time: on the wall clock the Oct 9 00:10 UTC session read 'Fri 00:10 UTC' once it was a day
        # away, and had passed from 2026-10-09 00:10 UTC on (a time bomb on develop too)
        return regime.summarize(self.REG, {}, [], rows, [], [], {}, preview=preview, now=NOW)[1]

    def test_without_the_preview_it_never_says_no_orders(self):
        # 2026-10-08 06:40 UTC: the read had stop rows but no preview, and said "No Alpaca orders planned (the sleeves
        # are on target)"
        text = self.summary(None)
        self.assertIn('Next-session preview unavailable.', text)
        self.assertNotIn('no Alpaca orders', text.lower())
        self.assertNotIn('on target', text)
        self.assertIn('Next-session preview unavailable (no upcoming session).',
                      self.summary({'status': 'no_upcoming_session'}))

    def test_with_the_preview_on_target_only_when_nothing_waits_for_a_rebalance(self):
        waiting = self.summary({**PREVIEW, 'crypto': {}}, US_HOLD)
        self.assertIn('No Alpaca orders planned; VNQ held against its trend signal until the rebalance (~Oct 30).', waiting)
        self.assertNotIn('on target', waiting)
        settled = {**PREVIEW, 'crypto': {}, 'sleeves': {'etf-sma-trend': {**PREVIEW['sleeves']['etf-sma-trend'], 'explain': {
            'VNQ': {**VNQ_EXPLAIN, 'pending': None}}}}}
        self.assertIn('No Alpaca orders planned (the sleeves are on target).', self.summary(settled, US_HOLD))

    def test_the_hold_row_names_what_waits_for_a_rebalance(self):
        # critic round 3, rank 5: 'on target' only when nothing the row holds waits for a rebalance
        hold = next(r for r in plan_rows({**PREVIEW, 'crypto': {}}, US_HOLD) if r['action'] == 'hold')
        self.assertEqual(hold['why'], 'VNQ held against its trend signal until the rebalance (~Oct 30)')

    def test_provisional_crypto_orders_are_said_so(self):
        # critic round 3, rank 27: each session with its own time; the crypto orders on an unfinished bar are provisional
        text = self.summary(PREVIEW, US_HOLD)
        self.assertIn('Next orders 00:10 UTC: sell 594 ARB/USD (provisional).', text)


# Review of #704 (independent critic, probes P1-P4): the 06:40 UTC preview with VNQ settled and crypto-trend's BTC
# crossed out of its band, held until its 14-day rebalance (``explain`` ``pending: 'exit'``), priced on Oct 8's bar.
BTC_EXIT = {'momentum': -0.01, 'lookback': 112, 'signal': 'out', 'pending': 'exit', 'rebalance': 14,
            'bars_to_rebalance': 7, 'next_rebalance': '2026-10-15'}


def review_preview(vnq_pending=None, btc=BTC_EXIT, basket=None, early=False):
    p = copy.deepcopy(PREVIEW)
    p['sleeves']['etf-sma-trend']['explain']['VNQ'] = {**VNQ_EXPLAIN, 'pending': vnq_pending}
    p['crypto']['orders'] = []
    if btc:
        p['crypto']['sleeves']['crypto-trend']['explain'] = {'BTC/USD': btc}
    if basket:
        p['crypto']['sleeves']['crypto-trend-basket']['explain'] = basket
    if early:  # 00:05 UTC: the preview prices Oct 7, which closed at 00:00
        p['computed_at'] = '2026-10-08T00:05:00+00:00'
        for sl in p['crypto']['sleeves'].values():
            sl['data_through'] = '2026-10-07'
    return p


class ReviewOf704(unittest.TestCase):
    REG = HonestSummary.REG

    def summary(self, preview, account=US_HOLD):
        return regime.summarize(self.REG, {}, [], plan_rows(preview, account), [], [], {}, preview=preview, now=NOW)[1]

    def answer(self, preview, leanings=None, cats=None):
        cats = regime.catalysts({'calendar': CALENDAR_1008}, NOW) if cats is None else cats
        return regime.market_answer(REGIME_1008, [spy_leaning()] if leanings is None else leanings, preview, cats, {}, NOW)

    def test_a_crypto_exit_on_an_unfinished_bar_is_provisional_in_the_answer_and_the_summary(self):
        # finding 1 (P4): the answer said 'BTC held against its trend signal; exits ~Oct 15' and the summary 'BTC held
        # against its trend signal until the rebalance (~Oct 15).', both unmarked, on a bar that closes at 00:00 UTC
        p = review_preview()
        self.assertEqual(regime.unfinished_bar(p, NOW), '2026-10-08')
        a = self.answer(p)
        held = a['clauses'][1]
        self.assertEqual(held['text'], 'BTC held against its trend signal (provisional)')  # four clauses: the short form
        self.assertEqual(held['ref'], 'plan.crypto.sleeves.crypto-trend.explain.BTC/USD.pending')
        self.assertEqual(held['basis'], "next-session preview; the rebalance date is an estimate; the crypto preview prices "
                                        "2026-10-08's unfinished UTC bar, provisional until the 00:00 UTC close")
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        self.assertEqual(len(a['clauses']), 4)
        roomy = self.answer(p, leanings=[], cats=[])
        self.assertEqual(roomy['clauses'][1]['text'],
                         'BTC held against its trend signal; exits ~Oct 15; provisional until the 00:00 UTC close')
        mixed = self.answer(review_preview('exit'), leanings=[], cats=[])  # VNQ is firm, BTC is not
        # the long mark would make the line 127 characters, so the mid form keeps the date and the mark
        self.assertEqual(mixed['clauses'][1]['text'],
                         'BTC, VNQ held against their trend signals; exits from ~Oct 15 (crypto provisional)')
        self.assertIn('No Alpaca orders planned; BTC held against its trend signal until the rebalance (~Oct 15), '
                      'provisional until the 00:00 UTC close.', self.summary(p))
        both = self.summary(review_preview('exit'))
        self.assertIn('No Alpaca orders planned; VNQ held against its trend signal until the rebalance (~Oct 30); BTC held '
                      'against its trend signal until the rebalance (~Oct 15), provisional until the 00:00 UTC close.', both)
        # a preview priced on a finished bar decides: no mark anywhere
        early = review_preview(early=True)
        self.assertIsNone(regime.unfinished_bar(early, NOW))
        self.assertEqual(self.answer(early, leanings=[], cats=[])['clauses'][1]['text'],
                         'BTC held against its trend signal; exits ~Oct 15')
        self.assertNotIn('provisional', self.summary(early))

    def test_on_target_only_when_every_sleeve_was_planned_and_explained(self):
        # finding 2 (P1): explain failed on the ETF sleeve, and the read still said the sleeves were on target
        failed = review_preview(btc=None)
        failed['crypto'] = {}
        failed['sleeves']['etf-sma-trend'].update(explain=None, explain_error='ValueError: boom')
        self.assertEqual(regime.plan_gaps(failed), [{'sleeve': 'etf-sma-trend', 'crypto': False,
                                                     'reason': 'pending rebalances unknown (explain failed)',
                                                     'ref': 'plan.sleeves.etf-sma-trend.explain_error'}])
        text = self.summary(failed)
        self.assertIn('No Alpaca orders planned; etf-sma-trend pending rebalances unknown (explain failed).', text)
        self.assertNotIn('on target', text)
        hold = next(r for r in plan_rows(failed, US_HOLD) if r['action'] == 'hold')
        self.assertEqual(hold['why'], 'etf-sma-trend pending rebalances unknown (explain failed)')
        # P2: the ETF sleeve skipped on stale data
        stale = review_preview(btc=None)
        stale['crypto'] = {}
        stale['sleeves']['etf-sma-trend'] = {'skipped': 'stale_data', 'symbols': ['VNQ']}
        self.assertIn('No Alpaca orders planned; etf-sma-trend not planned (stale data).', self.summary(stale))
        # P2b: the crypto sleeves stale and killed; the ETF sleeve, planned and explained, is still on target
        coins = review_preview(btc=None)
        coins['crypto']['sleeves'] = {'crypto-trend-basket': {'skipped': 'stale_data', 'symbols': ['ARB/USD']},
                                      'crypto-trend': {'skipped': 'killed'}}
        rows = plan_rows(coins, US_HOLD)
        self.assertEqual(next(r for r in rows if 'crypto session' in r['when'])['why'],
                         'crypto-trend not planned (killed), crypto-trend-basket not planned (stale data)')
        self.assertEqual(next(r for r in rows if r['action'] == 'hold')['why'], 'on target: the sleeves’ signals have not changed')
        self.assertIn('No Alpaca orders planned; crypto-trend not planned (killed), crypto-trend-basket not planned '
                      '(stale data).', self.summary(coins))
        # every sleeve planned and explained, nothing pending: on target, as before
        settled = review_preview(btc=None)
        self.assertEqual(regime.plan_gaps(settled), [])
        self.assertIn('No Alpaca orders planned (the sleeves are on target).', self.summary(settled))

    def test_an_exit_whose_signal_is_still_in_is_a_sizing_exit_not_held_against_its_signal(self):
        # finding 4 (P3): a basket coin with no 30-day vol gets no weight while its signal is in, so ``lab.trading.live`` marks it
        # pending 'exit' without ``unsized``; the answer called it 'SOL held against its trend signal; exits ~Oct 12'
        sol = {'SOL/USD': {'close': 114.7, 'distance_pct': 0.05, 'signal': 'in', 'pending': 'exit', 'rebalance': 7,
                           'next_rebalance': '2026-10-12'}}
        p = review_preview(btc=None, basket=sol)
        self.assertEqual([(r['symbol'], r['cause']) for r in regime.plan_pending(p)], [('SOL/USD', 'sizing')])
        self.assertNotIn('held against', self.answer(p)['text'])
        self.assertNotIn('SOL', self.answer(p)['text'])
        self.assertIn('No Alpaca orders planned; SOL exits at the rebalance on its sizing, its signal still in (~Oct 12), '
                      'provisional until the 00:00 UTC close.', self.summary(p))
        hold = next(r for r in plan_rows(p, US_HOLD) if 'crypto session' in r['when'])
        # critic round 3, rank 5: a wait is named without 'on target'
        self.assertTrue(hold['why'].startswith('SOL exits at the rebalance on its sizing, its signal still in (~Oct 12); '
                                               'provisional until the 00:00 UTC close'), hold)
        # an unsized coin (its signal in, flagged by ``lab.trading.live``) reads the same way, no longer dropped
        unsized = review_preview(btc={**BTC_EXIT, 'signal': 'in', 'momentum': 0.05, 'unsized': 'vol unavailable'})
        self.assertEqual([(r['symbol'], r['cause'], r['unsized']) for r in regime.plan_pending(unsized)],
                         [('BTC/USD', 'sizing', 'vol unavailable')])
        self.assertNotIn('held against', self.answer(unsized)['text'])
        # a row that serves no signal says when, never why
        bare = review_preview(btc={k: v for k, v in BTC_EXIT.items() if k != 'signal'})
        self.assertIsNone(regime.plan_pending(bare)[0]['cause'])
        self.assertIn('BTC exits at the rebalance (~Oct 15), provisional until the 00:00 UTC close.', self.summary(bare))
        self.assertNotIn('held against', self.answer(bare)['text'])
        # the signal-driven exit is still held against it
        self.assertEqual(regime.plan_pending(review_preview())[0]['cause'], 'signal')


# The re-review of #704 (db32879): three minor findings.
KILLED = {'skipped': 'killed', 'tier': 'pass', 'at': '2026-10-07T00:10:00+00:00', 'nav': 0.79, 'peak': 1.0,
          'drawdown': -0.21}  # ``lab.trading.live``'s killed sleeve: no ``data_through``, no explain


class ReviewOf704Minor(unittest.TestCase):
    def test_a_malformed_crypto_sleeves_never_crashes_the_read(self):
        # minor 1: ``summarize`` called ``unfinished_bar`` unguarded, which took ``.values()`` of whatever
        # ``crypto.sleeves`` was, so a list there raised AttributeError and ``build`` served no read at all
        for bad in (['crypto-trend'], 'crypto-trend', 7):
            p = review_preview(btc=None)
            p['crypto']['sleeves'] = bad
            self.assertIsNone(regime.unfinished_bar(p, NOW))
            text = regime.summarize(HonestSummary.REG, {}, [], plan_rows(p, US_HOLD), [], [], {}, preview=p, now=NOW)[1]
            self.assertIn('No Alpaca orders planned', text)
        from tests.desk.test_regime import ACCOUNT, CARDS, HEDGE, INTEL, NOW as FRI, PLAN, RULES, inputs
        plan = {**PLAN, 'orders': [], 'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'orders': [],
                                                 'sleeves': ['crypto-trend']}}
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            data = regime.build(INTEL, ACCOUNT, plan, {}, HEDGE, CARDS, inputs=inputs(), now=FRI)
        self.assertIn('No Alpaca orders planned', data['today']['summary'])

    def test_a_killed_sleeve_beside_an_unfinished_bar_is_not_called_provisional(self):
        # minor 2: crypto-trend killed, crypto-trend-basket planned on Oct 8's unfinished bar with nothing waiting; the
        # hold row read 'crypto-trend not planned (killed); provisional until the 00:00 UTC close', as if the latched
        # kill could still change at the close
        p = review_preview(btc=None)
        p['crypto']['sleeves']['crypto-trend'] = KILLED
        self.assertEqual(regime.unfinished_bar(p, NOW), '2026-10-08')
        hold = next(r for r in plan_rows(p, US_HOLD) if 'crypto session' in r['when'])
        self.assertEqual(hold['why'], "crypto-trend not planned (killed); the planned crypto targets are provisional until "
                                      "the 00:00 UTC close (2026-10-08's bar is unfinished)")
        self.assertIs(hold['provisional'], True)  # the basket's targets still are
        # with a wait as well, the mark still names the planned targets, never the killed sleeve
        sol = {'SOL/USD': {'close': 114.7, 'distance_pct': 0.05, 'signal': 'in', 'pending': 'exit', 'rebalance': 7,
                           'next_rebalance': '2026-10-12'}}
        p = review_preview(btc=None, basket=sol)
        p['crypto']['sleeves']['crypto-trend'] = KILLED
        hold = next(r for r in plan_rows(p, US_HOLD) if 'crypto session' in r['when'])
        self.assertEqual(hold['why'], 'SOL exits at the rebalance on its sizing, its signal still in (~Oct 12); '
                                      'crypto-trend not planned (killed); the planned crypto targets are provisional until '
                                      "the 00:00 UTC close (2026-10-08's bar is unfinished)")
        # without a gap the row keeps its own mark
        hold = next(r for r in plan_rows(review_preview(btc=None), US_HOLD) if 'crypto session' in r['when'])
        self.assertEqual(hold['why'], "the crypto sleeves are on target; provisional until the 00:00 UTC close "
                                      "(2026-10-08's bar is unfinished)")

    def test_the_gap_overflow_counts_each_reason(self):
        # minor 3: past three gaps the rest were all called 'not planned', explain failures too
        sleeves = {f'etf-{c}': {'skipped': 'stale_data', 'symbols': ['VNQ']} for c in 'abc'}
        sleeves.update({f'etf-{c}': {'shares': {}, 'explain': None, 'explain_error': 'ValueError: boom'} for c in 'de'})
        p = {'status': 'preview', 'sleeves': sleeves}
        self.assertEqual(regime.gap_phrase(regime.plan_gaps(p)),
                         'etf-a not planned (stale data), etf-b not planned (stale data), etf-c not planned (stale data) '
                         'and 2 more sleeves pending rebalances unknown')
        sleeves['etf-e'] = {'skipped': 'killed'}
        self.assertEqual(regime.gap_phrase(regime.plan_gaps(p)),
                         'etf-a not planned (stale data), etf-b not planned (stale data), etf-c not planned (stale data) '
                         'and 1 more sleeve pending rebalances unknown and 1 more sleeve not planned')



# ----------------------------------------------------------------------------------------------------------------------
# Critic round 3, slice market-read-truth (ranks 5, 6, 14, 17, 20, 27, 31): the read says what the next sessions will do,
# and when. The fixture is production's read of 2026-10-08 14:40 UTC (10:40 ET, the US session open; critic evidence
# ``market_read.json`` and ``desk.json``): the preview computed at 14:39:43 UTC on Oct 8's unfinished bars, the account's
# 33 positions and its sleeves' targets, the calendar, the OKX demo account, the planner's events and the 12:47 UTC
# analyst brief, verbatim. The evidence's plan is the slim one (its explains serve closes only): VNQ's pending exit in
# etf-sma-trend is the order's own why ('exits at monthly rebalance ~2026-10-14') and the served answer ('VNQ held
# against its trend signal; exits ~Oct 14'), restated in the explain's own fields.

NOW_1440 = datetime(2026, 10, 8, 14, 40, 41, tzinfo=timezone.utc)  # Thursday 10:40 ET
POSITIONS_1440 = (  # accounts.positions_index: (symbol, side, qty, current_price, market_value)
    ('AAVEUSD', 'long', 1.952044393, 172.203620925, 336.149113),
    ('ADAUSD', 'long', 1377.527816161, 0.2486, 342.453415), ('ARBUSD', 'long', 594.414144619, 0.184627, 109.7449),
    ('AVAXUSD', 'long', 23.603917514, 10.58, 249.729447), ('BATUSD', 'long', 3281.733743816, 0.10596984, 347.7648),
    ('BCHUSD', 'long', 0.642955324, 297.8, 191.472095), ('BMY', 'short', -34.0, 59.091, -2009.094),
    ('BONKUSD', 'long', 64956124.47145877, 3.41e-06, 221.500384),
    ('BTCUSD', 'long', 0.068614818, 82514.64, 5661.727006), ('CRVUSD', 'long', 966.853582597, 0.376087, 363.621063),
    ('DBC', 'long', 300.0, 33.08, 9924.0), ('DOGEUSD', 'long', 3492.053551292, 0.087547, 305.718812),
    ('DOTUSD', 'long', 217.999735822, 1.114, 242.851706), ('EEM', 'long', 6.0, 66.47, 398.82),
    ('EFA', 'long', 95.0, 102.615, 9748.425), ('ETHUSD', 'long', 2.137628831, 2525.04, 5397.598303),
    ('FILUSD', 'long', 219.634706171, 1.09515, 240.532948), ('GLD', 'short', -1.0, 378.18, -378.18),
    ('IEF', 'short', -22.0, 89.04, -1958.88), ('IWM', 'long', 2.0, 275.85, 551.7),
    ('LQD', 'short', -16.0, 102.12, -1633.92), ('LTCUSD', 'long', 4.958505657, 64.541, 320.026914),
    ('PEPEUSD', 'long', 61034510.94669817, 4.05e-06, 247.189769),
    ('RENDERUSD', 'long', 168.329672374, 1.97639, 332.685081),
    ('SHIBUSD', 'long', 73785930.57873487, 5.42e-06, 399.919744),
    ('SOLUSD', 'long', 3.708746611, 112.195, 416.102826), ('SPY', 'long', 12.0, 775.94, 9311.28),
    ('SUSHIUSD', 'long', 746.495098038, 0.234501, 175.053847), ('TLT', 'short', -13.0, 77.285, -1004.705),
    ('VNQ', 'long', 111.0, 88.31, 9802.41), ('XRPUSD', 'long', 267.631679787, 1.408, 376.825405),
    ('XTZUSD', 'long', 665.52604036, 0.312156, 207.747947), ('YFIUSD', 'long', 0.201533957, 2377.031, 479.052463))
ETFS_1440 = {'BMY', 'DBC', 'EEM', 'EFA', 'GLD', 'IEF', 'IWM', 'LQD', 'SPY', 'TLT', 'VNQ'}
# accounts.sleeves targets, in the account job's journal shape (``shares`` for an ETF sleeve, ``notional`` for a crypto one)
SLEEVES_1440 = {
    'etf-sma-trend': {'shares': {'SPY': 11, 'EFA': 88, 'DBC': 285, 'VNQ': 102}},
    'etf-tsmom-ls': {'shares': {'SPY': 1, 'IWM': 2, 'EFA': 7, 'EEM': 6, 'TLT': -13, 'IEF': -22, 'LQD': -16, 'GLD': -1,
                                'DBC': 15, 'VNQ': 9}},
    'ai-ideas': {'shares': {'BMY': -34}},
    'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 5045.53, 'ETH/USD': 4859.51}},
    'crypto-trend-basket': {'kind': 'crypto', 'notional': {
        'AAVE/USD': 332.71, 'ADA/USD': 355.86, 'ARB/USD': 143.5, 'AVAX/USD': 248.94, 'BAT/USD': 346.16, 'BCH/USD': 222.63,
        'BONK/USD': 275.36, 'BTC/USD': 665.29, 'CRV/USD': 346.35, 'DOGE/USD': 345.11, 'DOT/USD': 254.7, 'ETH/USD': 640.77,
        'FIL/USD': 235.24, 'LDO/USD': 245.63, 'LTC/USD': 357.56, 'PEPE/USD': 259.63, 'RENDER/USD': 336.41,
        'SHIB/USD': 400.82, 'SOL/USD': 438.49, 'SUSHI/USD': 194.48, 'WIF/USD': 238.35, 'XRP/USD': 381.98,
        'XTZ/USD': 228.43, 'YFI/USD': 505.22}}}


def account_1440(sleeves=True):
    positions = [{'symbol': sym, 'asset_class': 'us_equity' if sym in ETFS_1440 else 'crypto', 'side': side, 'qty': qty,
                  'current_price': px, 'market_value': mv} for sym, side, qty, px, mv in POSITIONS_1440]
    return {'positions': positions, **({'sleeves': copy.deepcopy(SLEEVES_1440)} if sleeves else {})}


VNQ_WHY_1440 = 'etf-sma-trend: -6.0% below 150d SMA, below exit band, exits at monthly rebalance ~2026-10-14; etf-t…'
PLAN_1440 = {
    'status': 'preview', 'session': 'open', 'session_at': '2026-10-09T10:00:00-04:00',
    'computed_at': '2026-10-08T14:39:43.706731+00:00',
    'orders': [{'symbol': 'VNQ', 'qty': '18', 'side': 'sell', 'type': 'market', 'time_in_force': 'day',
                'sleeves': [{'name': 'etf-sma-trend', 'target': 102, 'unit': 'shares', 'weight': 0.16666666666666666},
                            {'name': 'etf-tsmom-ls', 'target': -9, 'unit': 'shares', 'weight': -0.08475645314162639}],
                'why': VNQ_WHY_1440}],
    'sleeves': {
        'etf-sma-trend': {'shares': {'SPY': 11, 'EFA': 88, 'DBC': 285, 'VNQ': 102}, 'data_through': '2026-10-08',
                          'weights': {'SPY': 1 / 6, 'EFA': 1 / 6, 'DBC': 1 / 6, 'VNQ': 1 / 6},
                          'explain': {'SPY': {'close': 776.19, 'signal': 'in', 'rebalance': 21, 'pending': None,
                                              'next_rebalance': '2026-10-14'},
                                      'EFA': {'close': 102.68, 'signal': 'in', 'rebalance': 21, 'pending': None,
                                              'next_rebalance': '2026-10-14'},
                                      'DBC': {'close': 33.05, 'signal': 'in', 'rebalance': 21, 'pending': None,
                                              'next_rebalance': '2026-10-14'},
                                      'VNQ': {'close': 88.355, 'distance_pct': -0.06, 'signal': 'out', 'rebalance': 21,
                                              'pending': 'exit', 'bars_to_rebalance': 4, 'next_rebalance': '2026-10-14'}}},
        'etf-tsmom-ls': {'shares': {'SPY': 1, 'QQQ': 0, 'IWM': 2, 'EFA': 7, 'EEM': 6, 'TLT': -13, 'IEF': -22, 'LQD': -16,
                                    'GLD': -1, 'DBC': 15, 'VNQ': -9}, 'data_through': '2026-10-08',
                         'explain': {'SPY': {'close': 776.15}, 'IWM': {'close': 275.92}, 'EFA': {'close': 102.67},
                                     'VNQ': {'close': 88.36}, 'TLT': {'close': 77.31}, 'IEF': {'close': 89.065},
                                     'LQD': {'close': 102.145}, 'DBC': {'close': 33.05}}}},
    'crypto': {
        'session_at': '2026-10-09T00:10:00+00:00',
        'orders': [
            {'symbol': 'ARB/USD', 'side': 'sell', 'qty': '594.414144619', 'sleeves': [],
             'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'},
            {'symbol': 'BCH/USD', 'side': 'sell', 'qty': '0.642955324', 'sleeves': [],
             'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'},
            {'symbol': 'BTC/USD', 'side': 'buy', 'notional': '66.11',
             'sleeves': [{'name': 'crypto-trend', 'target': 5038.76, 'unit': 'usd'},
                         {'name': 'crypto-trend-basket', 'target': 687.45, 'unit': 'usd'}],
             'why': 'crypto-trend: 112d momentum +31%; crypto-trend-basket: +2.5% above 50d SMA'},
            {'symbol': 'DOGE/USD', 'side': 'sell', 'qty': '3492.053551292', 'sleeves': [],
             'why': 'crypto-trend-basket: out (-2.2% below 50d SMA)'},
            {'symbol': 'DOT/USD', 'side': 'buy', 'notional': '58.29',
             'sleeves': [{'name': 'crypto-trend-basket', 'target': 301.14, 'unit': 'usd'}],
             'why': 'crypto-trend-basket: +5.5% above 50d SMA'},
            {'symbol': 'ETH/USD', 'side': 'sell', 'qty': '0.2178839',
             'sleeves': [{'name': 'crypto-trend', 'target': 4853.0, 'unit': 'usd'}],
             'why': 'crypto-trend: 112d momentum +48%; crypto-trend-basket: out (-0.9% below 50d SMA)'},
            {'symbol': 'LTC/USD', 'side': 'sell', 'qty': '4.958505657', 'sleeves': [],
             'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'},
            {'symbol': 'SHIB/USD', 'side': 'sell', 'qty': '73785930.578734875', 'sleeves': [],
             'why': 'crypto-trend-basket: out (-0.7% below 50d SMA)'},
            {'symbol': 'SOL/USD', 'side': 'sell', 'qty': '3.708746611', 'sleeves': [],
             'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'},
            {'symbol': 'XRP/USD', 'side': 'sell', 'qty': '267.631679787', 'sleeves': [],
             'why': 'crypto-trend-basket: out (-2.0% below 50d SMA)'}],
        'sleeves': {
            'crypto-trend': {'notional': {'BTC/USD': 5038.76, 'ETH/USD': 4853.0}, 'data_through': '2026-10-08',
                             'stopped': [], 'explain': {'BTC/USD': {'close': 82514.64}, 'ETH/USD': {'close': 2525.04}}},
            'crypto-trend-basket': {'notional': {'AAVE/USD': 321.26, 'ADA/USD': 356.66, 'AVAX/USD': 233.54,
                                                 'BAT/USD': 308.26, 'BONK/USD': 273.73, 'BTC/USD': 687.45,
                                                 'CRV/USD': 343.26, 'DOT/USD': 301.14, 'FIL/USD': 209.48,
                                                 'LDO/USD': 244.87, 'PEPE/USD': 253.69, 'RENDER/USD': 326.04,
                                                 'SUSHI/USD': 338.15, 'WIF/USD': 233.48, 'XTZ/USD': 215.93,
                                                 'YFI/USD': 472.82},
                                    'data_through': '2026-10-08', 'stopped': ['ARB/USD', 'BCH/USD', 'LTC/USD', 'SOL/USD'],
                                    'explain': {}}}}}
# The OKX demo account (accounts.okx_demo: BTC and ETH only) and the mirror the hedge row printed as holdings.
MIRROR_1440 = {'ADA-USD': 72.45, 'ARB-USD': 56.71, 'AVAX-USD': 1.186, 'BTC-USD': 0.003488, 'DOGE-USD': 199.8,
               'DOT-USD': 11.65, 'ETH-USD': 0.1097, 'FIL-USD': 10.24, 'LTC-USD': 0.2803, 'PEPE-USD': 3.26e6,
               'SHIB-USD': 3.731e6, 'SOL-USD': 0.197, 'SUSHI-USD': 41.38, 'XRP-USD': 13.74, 'XTZ-USD': 38.22,
               'YFI-USD': 0.01068}
HEDGE_1440 = {'status': 'ok', 'venue': 'okx_demo', 'exposure': {}, 'mirror': MIRROR_1440, 'trades': [],
              'account': {'venue': 'okx_demo', 'env': 'demo', 'positions': [
                  {'venue': 'okx_demo', 'symbol': 'BTC/USDT:USDT', 'coin': 'BTC', 'side': 'LONG', 'coins': 0.0035},
                  {'venue': 'okx_demo', 'symbol': 'ETH/USDT:USDT', 'coin': 'ETH', 'side': 'LONG', 'coins': 0.096}]}}
CALENDAR_1440 = [  # /api/desk intel.calendar (the rows the next 7 days can reach and the first beyond)
    {'at': '2026-10-14T12:30:00Z', 'label': 'CPI', 'importance': 3, 'time_basis': 'official schedule', 'source': 'BLS',
     'source_url': 'https://www.bls.gov/schedule/news_release/cpi.htm', 'central': 'Above 0.5%'},
    {'at': '2026-10-15T12:30:00Z', 'label': 'PPI', 'importance': 2, 'time_basis': 'official schedule', 'source': 'BLS',
     'source_url': 'https://www.bls.gov/schedule/news_release/ppi.htm', 'central': None},
    {'at': '2026-10-15T12:30:00Z', 'label': 'Jobless claims', 'importance': 1, 'time_basis': 'official schedule',
     'source': 'DOL', 'source_url': 'https://fred.stlouisfed.org/releases/calendar?rid=180&y=2026', 'central': None},
    {'at': '2026-10-22T12:30:00Z', 'label': 'Jobless claims', 'importance': 1, 'time_basis': 'official schedule',
     'source': 'DOL', 'source_url': 'https://fred.stlouisfed.org/releases/calendar?rid=180&y=2026', 'central': None},
    {'at': '2026-10-28T18:00:00Z', 'label': 'Fed decision', 'importance': 3, 'time_basis': 'official schedule',
     'source': 'Federal Reserve', 'source_url': 'https://www.federalreserve.gov/json/calendar.json', 'central': 'Hike 25bps'}]
# today.leanings[symbol=SPY] at 14:40:41 UTC, verbatim but for its signal fields
SPY_1440 = {'asset': 'SPY', 'symbol': 'SPY', 'direction': 'up', 'confidence': 'high', 'signal_session': '2026-10-07',
            'today_pct': -0.1229, 'today_basis': 'intraday', 'today_against': False,
            'today_metric': {'id': 'today_spy_chg1', 'status': 'ok', 'observed_at': '2026-10-08T14:40:33+00:00',
                             'observed_session': '2026-10-08', 'observed_at_basis': 'trade',
                             'inputs': [{'id': 'SPY:trade', 'observed_session': '2026-10-08',
                                         'observed_at': '2026-10-08T14:40:33+00:00', 'observed_at_basis': 'trade',
                                         'calendar': 'nyse', 'status': 'ok'}]}}
REGIME_1440 = {'label': 'neutral', 'score': -3, 'score_change': -8, 'score_prev_session': '2026-10-07'}
# /api/list?kind=activity: the planner's events (newest first, as ``lab.core.activity.recent`` serves them)
PLAN_EVENTS_1440 = [
    {'id': 'd2e3ed6ba24e', 'at': '2026-10-08T14:40:40+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-09T10:00: sell 18 VNQ; crypto session: 10 orders'},
    {'id': '8b933174df41', 'at': '2026-10-08T00:12:03+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-08T10:00: no orders; crypto session: 6 orders'},
    {'id': '178ef302adfa', 'at': '2026-10-08T00:00:47+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-08T10:00: no orders; crypto session: 7 orders'}]
ANALYST_AT_1440 = '2026-10-08T12:47:14+00:00'
BRIEF_1440 = {'source': 'analyst', 'at': ANALYST_AT_1440,
              'headline': 'Claims 197K beat; futures still lower as Iran strike prep lifts WTI ~5% and the 10Y to ~5.32%; '
                          '30Y auction 13:00 ET',
              'summary': 'No US orders at 10:00 ET; the 00:10 UTC Oct 9 crypto run sells ARB, BCH, LTC, DOGE, SHIB, XRP and '
                         'part of ETH, and BTC sits 0.6% above its basket stop.', 'points': []}
SCORES_1440 = [('2026-10-08T12:40:00+00:00', 2), ('2026-10-08T12:45:00+00:00', 2)]  # the reads the analyst saw: 'Regime +2'


def rows_1440(plan=PLAN_1440, account=None, hedge=None, now=NOW_1440, env=QUIET):
    with patch.dict(os.environ, env):
        return regime.bot_plan(plan, account_1440() if account is None else account, {}, hedge or {}, {}, None, now)


def cats_1440(now=NOW_1440, account=None, plan=PLAN_1440, calendar=CALENDAR_1440):
    return regime.catalysts({'calendar': calendar}, now, account=account_1440() if account is None else account, plan=plan)


class Round3Answer(unittest.TestCase):
    """Ranks 17 and 5: the answer names the next trade on a held sleeve, and SPY's intraday move with its time."""

    def answer(self, leanings=(SPY_1440,), cats=None, now=NOW_1440, plan=PLAN_1440, account=None):
        return regime.market_answer(REGIME_1440, list(leanings), plan, cats_1440(now) if cats is None else cats, {}, now,
                                    account=account_1440() if account is None else account)

    def test_the_1440_answer_names_the_vnq_trade_and_spys_intraday_move(self):
        a = self.answer()
        # review of #725: the order is undecided until the close, so ' (provisional)' outlasts the estimated tail
        # critic round 4, rank 14: CPI is 6 days out, so it keeps its date (the only change in regular hours)
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −3 (−8 d/d)', 'VNQ: momentum flips Fri 10:00 ET (provisional)',
                          'SPY −0.1% (10:40 ET)', 'CPI Wed Oct 14 08:30 ET (BLS)'])
        self.assertEqual(a['text'], 'Neutral −3 (−8 d/d) · VNQ: momentum flips Fri 10:00 ET (provisional) · '
                                    'SPY −0.1% (10:40 ET) · CPI Wed Oct 14 08:30 ET (BLS)')
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        held, spy, cpi = a['clauses'][1:]
        self.assertEqual(held['ref'], 'plan.orders[symbol=VNQ]')
        self.assertIn("provisional until the 16:00 ET close (2026-10-08's bar is unfinished)", held['basis'])
        self.assertIn('the rebalance date is an estimate', held['basis'])
        self.assertEqual((spy['ref'], spy['basis']), ('today.leanings[symbol=SPY].today_pct', 'intraday snapshot'))
        self.assertEqual((cpi['ref'], cpi['basis']), ('today.catalysts[0]', 'official schedule (BLS)'))
        self.assertEqual(a, self.answer())  # deterministic

    def test_with_room_the_trade_says_provisional(self):
        roomy = self.answer(leanings=(), cats=[])
        self.assertEqual(roomy['clauses'][1]['text'], 'VNQ: momentum flips Fri 10:00 ET; trend exits ~Oct 14 (provisional)')
        # every form of an undecided order says so (review of #725); after the close the same preview stays provisional
        self.assertEqual(regime.trade_clause(PLAN_1440, account_1440(), NOW_1440)['forms'],
                         ['VNQ: momentum flips Fri 10:00 ET; trend exits ~Oct 14 (provisional)',
                          'VNQ: momentum flips Fri 10:00 ET (provisional)'])
        decided = {**PLAN_1440, 'computed_at': '2026-10-08T20:40:00+00:00'}  # priced after the 16:00 ET close
        self.assertEqual(regime.trade_clause(decided, account_1440(), datetime(2026, 10, 8, 20, 41, tzinfo=timezone.utc))['forms'],
                         ['VNQ: momentum flips Fri 10:00 ET; trend exits ~Oct 14', 'VNQ: momentum flips Fri 10:00 ET'])
        # without the account's sleeve targets nothing says which sleeve trades: the held-against-signal clause stays
        bare = self.answer(leanings=(), cats=[], account=account_1440(sleeves=False))
        self.assertEqual(bare['clauses'][1]['text'], 'VNQ held against its trend signal; exits ~Oct 14')

    def test_a_crypto_rebalance_never_hides_the_held_against_signal_exit(self):
        # review of #725: the 14:40 preview without VNQ's US order. BTC's $66 buy only re-sizes (the basket adds $665 →
        # $687), so it is no trade for the answer; VNQ's ≈$9.0k etf-sma-trend exit held against its signal stays named
        quiet = copy.deepcopy(PLAN_1440)
        quiet['orders'] = []
        btc_only = copy.deepcopy(quiet)
        btc_only['crypto']['orders'] = [o for o in quiet['crypto']['orders'] if o['symbol'] == 'BTC/USD']
        self.assertIsNone(regime.trade_clause(btc_only, account_1440(), NOW_1440))
        a = self.answer(plan=btc_only)
        self.assertEqual(a['clauses'][1]['text'], 'VNQ held against its trend signal; exits ~Oct 14')
        self.assertEqual(a['clauses'][1]['ref'], 'plan.sleeves.etf-sma-trend.explain.VNQ.pending')
        # with every crypto order: ETH's basket exit ($550) is a trade, but smaller than VNQ's exit, so it gives way
        self.assertEqual(regime.trade_clause(quiet, account_1440(), NOW_1440)['text'], 'ETH: basket exits 00:10 UTC (provisional)')
        self.assertEqual(self.answer(plan=quiet)['clauses'][1]['text'], 'VNQ held against its trend signal; exits ~Oct 14')
        # with nothing held against its signal elsewhere the coin exit names the clause
        settled = copy.deepcopy(quiet)
        settled['sleeves']['etf-sma-trend']['explain']['VNQ'].update(pending=None, signal='in')
        self.assertEqual(self.answer(plan=settled)['clauses'][1]['text'], 'ETH: basket exits 00:10 UTC (provisional)')
        # a US order names the clause whatever its size: VNQ's $1.6k flip beside an EFA exit (≈$9.0k) held against its signal
        efa = copy.deepcopy(PLAN_1440)
        efa['sleeves']['etf-sma-trend']['explain']['EFA'].update(signal='out', pending='exit')
        self.assertEqual(self.answer(plan=efa)['clauses'][1]['text'], 'VNQ: momentum flips Fri 10:00 ET (provisional)')

    def test_spy_is_intraday_only_during_regular_hours(self):
        # 17:00 ET: the session has closed, so the intraday print is never the answer's move
        evening = datetime(2026, 10, 8, 21, 0, tzinfo=timezone.utc)
        self.assertIsNone(regime.spy_move([SPY_1440], {}, evening))
        session = {**spy_leaning(today_pct=-0.1229, session='2026-10-08')}
        self.assertEqual(regime.spy_move([session], {}, evening)['text'], 'SPY −0.1% (Oct 8)')
        # during the session an intraday move without its trade's time falls back to the last completed session
        untimed = {**SPY_1440, 'today_metric': {**SPY_1440['today_metric'], 'observed_at': None}}
        bars = {'SPY': [{'d': '2026-10-06', 'o': 1, 'h': 1, 'l': 1, 'c': 780.0}, {'d': '2026-10-07', 'o': 1, 'h': 1, 'l': 1, 'c': 777.66}]}
        self.assertEqual(regime.spy_move([untimed], bars, NOW_1440)['text'], 'SPY −0.3% (Oct 7)')
        # a stale intraday print is not shown either
        stale = {**SPY_1440, 'today_metric': {**SPY_1440['today_metric'], 'status': 'stale'}}
        self.assertEqual(regime.spy_move([stale], bars, NOW_1440)['text'], 'SPY −0.3% (Oct 7)')


class Round3BotPlan(unittest.TestCase):
    """Ranks 5, 6, 27 and 31: drivers lead the order's why, ETF rows on the unfinished US bar are provisional, the hold row
    lists only names without an order, the OKX row counts targets and names holdings, every row has its ISO time."""

    def test_the_vnq_order_leads_with_the_momentum_flip_and_is_provisional(self):
        vnq = next(r for r in rows_1440() if r['symbol'] == 'VNQ')
        self.assertEqual(vnq['action'], 'sell 18')
        self.assertTrue(vnq['why'].startswith('ETF momentum L/S flips +9 → −9; ETF trend holds 102 until ~Oct 14'), vnq)
        self.assertEqual(vnq['why'], 'ETF momentum L/S flips +9 → −9; ETF trend holds 102 until ~Oct 14; provisional until '
                                     "the 16:00 ET close (2026-10-08's bar is unfinished)")
        self.assertIs(vnq['provisional'], True)
        self.assertEqual(vnq['drivers'], [
            {'sleeve': 'etf-tsmom-ls', 'held': 9, 'planned': -9, 'delta': -18, 'unit': 'shares'},
            {'sleeve': 'etf-sma-trend', 'held': 102, 'planned': 102, 'delta': 0, 'unit': 'shares'}])
        self.assertEqual(vnq['plan_why'], VNQ_WHY_1440)  # the plan's own text stays served, verbatim
        self.assertEqual(vnq['at'], '2026-10-09T14:00:00+00:00')

    def test_the_hold_row_lists_only_names_without_an_order(self):
        rows = rows_1440()
        hold = next(r for r in rows if r['action'] == 'hold' and 'market day' in r['when'])
        self.assertEqual(hold['symbol'], 'DBC, EEM, EFA, GLD, IEF, IWM, LQD, SPY, TLT')
        self.assertEqual(hold['why'], 'on target: the sleeves’ signals have not changed; provisional until the 16:00 ET close '
                                      "(2026-10-08's bar is unfinished)")
        # review of #725: BMY, the AI-ideas sleeve's short and no rule sleeve's, is not decided by the close
        bmy = next(r for r in rows if r['symbol'] == 'BMY')
        self.assertEqual((bmy['action'], bmy['at']), ('hold', None))
        self.assertNotIn('provisional', bmy)
        self.assertTrue(bmy['why'].startswith('held by the AI ideas sleeve (unproven, 5% paper sleeve), no rule sleeve'), bmy)
        # its booked idea's own row says it instead, once; without the account's sleeves nothing is set apart
        booked = {**account_1440(), 'ai_ideas': {'ideas': {'b': {'symbol': 'BMY', 'side': 'short', 'status': 'open', 'stop_pct': 6,
                                                                 'horizon_days': 5, 'thesis': 'guidance cut'}}}}
        self.assertEqual([r['action'] for r in rows_1440(account=booked) if r['symbol'] == 'BMY'], ['hold short'])
        bare = next(r for r in rows_1440(account=account_1440(sleeves=False)) if r['action'] == 'hold' and 'market day' in r['when'])
        self.assertEqual(bare['symbol'], 'BMY, DBC, EEM, EFA, GLD, IEF, IWM, LQD, SPY, TLT')
        # without VNQ's order, VNQ is held and waits for its rebalance: named, and never called on target
        quiet = {**PLAN_1440, 'orders': []}
        hold = next(r for r in rows_1440(quiet) if r['action'] == 'hold' and 'market day' in r['when'])
        self.assertIn('VNQ', hold['symbol'])
        self.assertEqual(hold['why'], 'VNQ held against its trend signal until the rebalance (~Oct 14); provisional until the '
                                      "16:00 ET close (2026-10-08's bar is unfinished)")

    def test_a_preview_on_a_closed_us_session_is_not_provisional(self):
        after = {**PLAN_1440, 'computed_at': '2026-10-08T20:40:00+00:00'}  # 16:40 ET: Oct 8's bar has closed
        later = datetime(2026, 10, 8, 20, 41, tzinfo=timezone.utc)
        self.assertIsNone(regime.us_unfinished_bar(after, later))
        vnq = next(r for r in rows_1440(after, now=later) if r['symbol'] == 'VNQ')
        self.assertNotIn('provisional', vnq)
        self.assertEqual(vnq['why'], 'ETF momentum L/S flips +9 → −9; ETF trend holds 102 until ~Oct 14')
        # a pre-open preview prices yesterday's bar: decided
        early = {**PLAN_1440, 'computed_at': '2026-10-08T06:40:00+00:00',
                 'sleeves': {k: {**v, 'data_through': '2026-10-07'} for k, v in PLAN_1440['sleeves'].items()}}
        self.assertIsNone(regime.us_unfinished_bar(early, NOW_1440))
        self.assertEqual(regime.us_unfinished_bar(PLAN_1440, NOW_1440), '2026-10-08')
        # an early close: the mark names 13:00 ET (2026-11-27, the day after Thanksgiving)
        self.assertEqual(regime.us_provisional('2026-11-27'), "provisional until the 13:00 ET close (2026-11-27's bar is unfinished)")

    def test_crypto_orders_lead_with_the_sleeve_whose_target_changes(self):
        rows = {r['symbol']: r for r in rows_1440() if 'crypto session' in r['when']}
        eth = rows['ETH/USD']
        # the basket's $641 exit makes the ETH sell, not crypto-trend's $6.51 trim (round 3, R3-BB-05); #840: the drift
        # row (the broker's $5,397.60 against the sleeves' $5,500.28) sits between them and makes the deltas sum
        self.assertEqual([d['sleeve'] for d in eth['drivers']], ['crypto-trend-basket', 'drift', 'crypto-trend'])
        self.assertEqual(eth['drivers'][0], {'sleeve': 'crypto-trend-basket', 'held': 640.77, 'planned': 0.0, 'delta': -640.77,
                                             'unit': 'usd'})
        self.assertEqual(eth['drivers'][1], {'sleeve': 'drift', 'held': 5397.6, 'planned': 5500.28, 'delta': 102.68, 'unit': 'usd'})
        self.assertEqual(eth['why'], 'Coin basket exits $641 → 0: out (-0.9% below 50d SMA); sells $103 less for drift: the broker '
                                     'holds $5,398 against the sleeves’ $5,500; BTC/ETH trend trims $4,860 → $4,853: 112d momentum '
                                     "+48%; provisional until the 00:00 UTC close (2026-10-08's bar is unfinished)")
        # a stop-out keeps its own reason (round 1, rank 19), now behind the sleeve that sells
        self.assertTrue(rows['ARB/USD']['why'].startswith('Coin basket exits $144 → 0: stopped out, waits for a fresh signal'))
        # #840: a buy leads with its drift when that is the largest change, and a sleeve lowering its target on a buy says so
        # (never 'trims' on a buy, as never 'adds' on a sell)
        self.assertTrue(rows['BTC/USD']['why'].startswith('tops up $49 of drift: the broker holds $5,662 against the sleeves’ $5,711; '
                                                          'Coin basket adds $665 → $687: +2.5% above 50d SMA; BTC/ETH trend '
                                                          'lowers its target $5,046 → $5,039: 112d momentum +31%'), rows['BTC/USD'])
        self.assertEqual({r['at'] for r in rows.values()}, {'2026-10-09T00:10:00+00:00'})
        self.assertTrue(all(r['provisional'] for r in rows.values()))
        # review of #725: one zone for the crypto session, as today.next_orders says it, never '20:10 ET'
        self.assertEqual({r['when'] for r in rows.values()}, {'00:10 UTC crypto session'})
        quiet = {**PLAN_1440, 'crypto': {**PLAN_1440['crypto'], 'orders': []}}
        self.assertEqual(next(r for r in rows_1440(quiet) if r['action'] == 'hold' and 'crypto' in r['when'])['when'],
                         '00:10 UTC crypto session')
        untimed = {**PLAN_1440, 'crypto': {**PLAN_1440['crypto'], 'orders': [], 'session_at': None}}
        self.assertEqual(next(r for r in rows_1440(untimed) if r['action'] == 'hold' and 'crypto' in r['when'])['when'],
                         'next crypto session')

    def test_a_rule_sleeves_order_on_an_ai_idea_name_leads_with_its_drivers_and_is_provisional(self):
        # review of #725: SPY buy 6 is etf-sma-trend's 11 → 17 while an AI idea is open on SPY
        plan = copy.deepcopy(PLAN_1440)
        own = 'etf-sma-trend: +3.1% above 150d SMA; etf-tsmom-ls: weight +2%; ai-ideas: long idea, stop 6%: breadth'
        plan['orders'] = [{'symbol': 'SPY', 'qty': '6', 'side': 'buy', 'why': own,
                           'sleeves': [{'name': 'etf-sma-trend', 'target': 17, 'unit': 'shares'},
                                       {'name': 'etf-tsmom-ls', 'target': 1, 'unit': 'shares'}]}]
        ideas = {'items': [{'symbol': 'SPY', 'venue': 'alpaca', 'side': 'long', 'status': 'open', 'thesis': 'breadth'}]}
        with patch.dict(os.environ, QUIET):
            rows = regime.bot_plan(plan, account_1440(), {}, {}, {}, ideas, NOW_1440)
        spy = next(r for r in rows if r['symbol'] == 'SPY')
        self.assertEqual(spy['why'], 'ETF trend adds 11 → 17: +3.1% above 150d SMA; ETF momentum L/S holds 1; AI idea (unproven, '
                                     '5% paper sleeve, open); ai-ideas: long idea, stop 6%: breadth; provisional until the '
                                     "16:00 ET close (2026-10-08's bar is unfinished)")
        self.assertIs(spy['provisional'], True)
        self.assertEqual(spy['drivers'][0]['sleeve'], 'etf-sma-trend')
        self.assertEqual(spy['plan_why'], own)
        # critic round 4: the groups run in time order, so the 00:10 UTC session comes before Friday's open
        self.assertEqual([g['text'] for g in regime.next_orders(plan, NOW_1440)][1], 'Fri 10:00 ET: buy 6 SPY (provisional)')
        # an order the AI idea itself makes keeps the idea's label first and is booked whatever the close
        plan['orders'] = [{'symbol': 'XLE', 'qty': '10', 'side': 'buy', 'why': 'ai-ideas: long idea, stop 6%: oil',
                           'sleeves': [{'name': 'ai-ideas', 'target': 10, 'unit': 'shares'}]}]
        ideas = {'items': [{'symbol': 'XLE', 'venue': 'alpaca', 'side': 'long', 'status': 'pending', 'thesis': 'oil'}]}
        with patch.dict(os.environ, QUIET):
            xle = next(r for r in regime.bot_plan(plan, account_1440(), {}, {}, {}, ideas, NOW_1440) if r['symbol'] == 'XLE')
        self.assertEqual(xle['why'], 'AI idea (unproven, 5% paper sleeve, pending); ai-ideas: long idea, stop 6%: oil')
        self.assertNotIn('provisional', xle)

    def test_without_the_account_sleeves_an_order_keeps_its_own_why(self):
        vnq = next(r for r in rows_1440(account=account_1440(sleeves=False)) if r['symbol'] == 'VNQ')
        self.assertEqual(vnq['why'], f"{VNQ_WHY_1440}; provisional until the 16:00 ET close (2026-10-08's bar is unfinished)")
        self.assertNotIn('drivers', vnq)
        self.assertNotIn('plan_why', vnq)

    def test_every_row_serves_its_iso_time(self):
        acc = {**account_1440(), 'stops': {
            'crypto-trend': {'BTC/USD': {'stop': 79379.4, 'blocked': False, 'rule': MINUTE_RULE}},
            'crypto-trend-basket': {'LTC/USD': {'stop': 65.1567893, 'blocked': False, 'rule': DAILY_RULE}}}}
        rows = rows_1440(account=acc, hedge=HEDGE_1440, env={'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '1'})
        self.assertTrue(all('at' in r for r in rows))
        by = {(r['action'], r['symbol']): r['at'] for r in rows}
        self.assertEqual(by[('stop', 'LTC/USD')], '2026-10-09T00:10:00+00:00')  # the next daily-close check
        self.assertIsNone(by[('stop', 'BTC/USD')])  # checked every minute: no one time
        self.assertIsNone(by[('hedge', 'OKX demo perps')])
        self.assertEqual(regime.next_daily_check(datetime(2026, 10, 9, 0, 5, tzinfo=timezone.utc)),
                         datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc))

    def test_the_okx_row_counts_targets_and_names_what_the_demo_account_holds(self):
        live = {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '1'}
        row = next(r for r in rows_1440(hedge=HEDGE_1440, env=live) if r['action'] == 'hedge')
        self.assertEqual(row['why'], 'mirrors the crypto trend sleeves: targets 16 coins; holds BTC, ETH (demo) (a risk overlay, '
                                     'not a strategy)')
        self.assertNotIn('ADA', row['why'])
        none = {**HEDGE_1440, 'account': {'venue': 'okx_demo', 'positions': []}}
        self.assertIn('targets 16 coins; holds nothing yet (demo)', next(r for r in rows_1440(hedge=none, env=live)
                                                                         if r['action'] == 'hedge')['why'])
        failed = {**HEDGE_1440, 'account': {'venue': 'okx_demo', 'error': 'NetworkError', 'positions': []}}
        self.assertIn('targets 16 coins; holdings not served (demo)', next(r for r in rows_1440(hedge=failed, env=live)
                                                                           if r['action'] == 'hedge')['why'])


class Round3NextOrders(unittest.TestCase):
    """Rank 27: the summary and the brief's facts group the next orders by session, each with its own time."""
    REG = HonestSummary.REG

    def test_the_summary_groups_orders_by_session_with_each_ones_time(self):
        rows = rows_1440()
        text = regime.summarize(self.REG, {}, [], rows, [], [], {}, preview=PLAN_1440, now=NOW_1440)[1]
        # critic round 4, rank 14: in time order, the 00:10 UTC session (Oct 9 00:10 UTC) before Friday's 10:00 ET open
        self.assertIn('Next orders 00:10 UTC: 8 sells, 2 buys (provisional) · Fri 10:00 ET: sell 18 VNQ (provisional).', text)
        self.assertNotIn('tomorrow 10:00 ET', text)  # the crypto orders no longer carry the US session's time
        groups = regime.next_orders(PLAN_1440, NOW_1440)
        self.assertEqual([g['at'] for g in groups], sorted(g['at'] for g in groups))
        groups = groups[::-1]  # the US open is the later session
        self.assertEqual(groups[0], {'session': 'us_open', 'at': '2026-10-09T14:00:00+00:00', 'when': 'Fri 10:00 ET', 'count': 1,
                                     'orders': ['sell 18 VNQ'], 'provisional': True,
                                     'text': 'Fri 10:00 ET: sell 18 VNQ (provisional)'})
        self.assertEqual({k: groups[1][k] for k in ('session', 'at', 'when', 'count', 'provisional', 'text')},
                         {'session': 'crypto', 'at': '2026-10-09T00:10:00+00:00', 'when': '00:10 UTC', 'count': 10,
                          'provisional': True, 'text': '00:10 UTC: 8 sells, 2 buys (provisional)'})

    def test_the_read_and_the_brief_facts_serve_the_groups(self):
        from tests.desk.test_regime import RULES
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            read = regime.build({'calendar': CALENDAR_1440}, account_1440(), PLAN_1440, {}, {}, {}, offline=True, now=NOW_1440)
        today = read['today']
        self.assertEqual([g['text'] for g in today['next_orders']],
                         ['00:10 UTC: 8 sells, 2 buys (provisional)', 'Fri 10:00 ET: sell 18 VNQ (provisional)'])
        self.assertEqual(today['plan_clause'], 'next orders 00:10 UTC: 8 sells, 2 buys (provisional) · Fri 10:00 ET: sell 18 '
                                               'VNQ (provisional)')
        self.assertIn('Next orders 00:10 UTC: 8 sells, 2 buys (provisional) · Fri 10:00 ET: sell 18 VNQ (provisional); next '
                      'catalyst CPI Wed Oct 14 08:30 ET', today['summary'])
        facts = regime.brief_facts(read)
        self.assertEqual([g['text'] for g in facts['next_orders']], [g['text'] for g in today['next_orders']])
        self.assertEqual(facts['plan_clause'], today['plan_clause'])
        self.assertEqual(next(r for r in facts['bot_plan'] if r['symbol'] == 'VNQ')['at'], '2026-10-09T14:00:00+00:00')
        self.assertEqual(read['answer']['clauses'][1]['text'], 'VNQ: momentum flips Fri 10:00 ET; trend exits ~Oct 14 (provisional)')
        json.dumps(read)


class Round3Superseded(unittest.TestCase):
    """Rank 14: the 12:47 UTC analyst read is flagged once the 14:40 plan added an order and the regime moved."""

    def test_the_1440_plan_change_and_regime_move_supersede_the_1247_brief(self):
        got = regime.analyst_superseded(ANALYST_AT_1440, PLAN_1440, PLAN_EVENTS_1440, -3, SCORES_1440)
        # critic round 4, rank 13, and its review: the 00:12 and 14:40 events count 6 and then 10 orders for the Oct 9
        # 00:10 UTC session, but the 00:12 count is 12.5 hours older than the 12:47 read: the hourly planner may have
        # moved it to 10 at 03:00 without a row (it logs 'New plan' only when the US orders change), so no crypto change
        self.assertEqual(got, {'plan_at': '2026-10-08T14:39:43+00:00', 'changes': ['+ sell 18 VNQ'], 'crypto_changes': [],
                               'regime_now': -3, 'regime_then': 2, 'regime_then_at': '2026-10-08T12:45:00+00:00',
                               'reasons': ['plan', 'regime']})

    def test_each_trigger_alone_and_neither(self):
        plan_only = regime.analyst_superseded(ANALYST_AT_1440, PLAN_1440, PLAN_EVENTS_1440, 1, SCORES_1440)
        self.assertEqual((plan_only['reasons'], plan_only['changes'], plan_only['regime_now']), (['plan'], ['+ sell 18 VNQ'], 1))
        regime_only = regime.analyst_superseded(ANALYST_AT_1440, PLAN_1440, [], -3, SCORES_1440)
        self.assertEqual((regime_only['reasons'], regime_only['changes']), (['regime'], []))
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_1440, PLAN_1440, [], 0, SCORES_1440))  # 2 points: not enough
        # a plan computed before the brief, an order added and removed again, no event before the brief: no plan change
        before = {**PLAN_1440, 'computed_at': '2026-10-08T12:40:00+00:00'}
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_1440, before, PLAN_EVENTS_1440, None, []))
        undone = PLAN_EVENTS_1440 + [{'at': '2026-10-08T14:50:00+00:00', 'kind': 'plan',
                                      'message': 'New plan. US session 2026-10-09T10:00: no orders; crypto session: 10 orders'}]
        self.assertEqual(regime.plan_changes(undone, regime._when(ANALYST_AT_1440)), [])
        self.assertEqual(regime.plan_changes(PLAN_EVENTS_1440[:1], regime._when(ANALYST_AT_1440)), [])
        removed = [*PLAN_EVENTS_1440[:2], {'at': '2026-10-08T12:00:00+00:00', 'kind': 'plan',
                                           'message': 'New plan. US session 2026-10-09T10:00: buy 5 EFA'}]
        self.assertEqual(regime.plan_changes(removed, regime._when(ANALYST_AT_1440)), ['+ sell 18 VNQ', '− buy 5 EFA'])
        # review of #725: Thursday's sell traded at the open and the preview rolled to Friday with no orders. The order
        # is not removed: compared within one session, nothing changed
        sell_thu = {'at': '2026-10-08T00:12:03+00:00', 'kind': 'plan',
                    'message': 'New plan. US session 2026-10-08T10:00: sell 18 VNQ; crypto session: 6 orders'}
        none_fri = {'at': '2026-10-08T14:40:40+00:00', 'kind': 'plan',
                    'message': 'New plan. US session 2026-10-09T10:00: no orders; crypto session: 10 orders'}
        quiet = {**PLAN_1440, 'orders': []}
        self.assertEqual(regime.plan_changes([sell_thu, none_fri], regime._when(ANALYST_AT_1440)), [])
        # critic round 4, rank 13: the US orders are unchanged, and the crypto count for the read's session differs, but
        # 00:12's count is 12.5 hours older than the read (review of the slice): no change is claimed
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_1440, quiet, [sell_thu, none_fri], None, []))
        # a count logged within the planner's hour before the read stood at the read, so its change is the plan's
        fresh = {'at': '2026-10-08T12:10:00+00:00', 'kind': 'plan',
                 'message': 'New plan. US session 2026-10-09T10:00: no orders; crypto session: 6 orders'}
        crypto_only = regime.analyst_superseded(ANALYST_AT_1440, quiet, [sell_thu, fresh, none_fri], None, [])
        self.assertEqual((crypto_only['changes'], crypto_only['crypto_changes'], crypto_only['reasons']),
                         (['00:10 UTC: 6 → 10 orders'], ['00:10 UTC: 6 → 10 orders'], ['plan']))
        same = {**none_fri, 'message': none_fri['message'].replace('10 orders', '6 orders')}
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_1440, quiet, [sell_thu, fresh, same], None, []))
        # a change to Thursday's orders before its open still counts, and Friday's orders are new to the 08:47 ET read
        dropped = {'at': '2026-10-08T13:20:00+00:00', 'kind': 'plan',
                   'message': 'New plan. US session 2026-10-08T10:00: no orders; crypto session: 6 orders'}
        self.assertEqual(regime.plan_changes([sell_thu, dropped, none_fri], regime._when(ANALYST_AT_1440)), ['− sell 18 VNQ'])
        efa_fri = {**none_fri, 'message': 'New plan. US session 2026-10-09T10:00: buy 5 EFA; crypto session: 10 orders'}
        self.assertEqual(regime.plan_changes([sell_thu, efa_fri], regime._when(ANALYST_AT_1440)), ['+ buy 5 EFA'])
        # a score recorded more than 30 minutes before the brief does not stand for it (a restart in between)
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_1440, PLAN_1440, [], -3, [('2026-10-08T12:00:00+00:00', 2)]))
        self.assertIsNone(regime.analyst_superseded(None, PLAN_1440, PLAN_EVENTS_1440, -3, SCORES_1440))

    def test_the_read_serves_it_beside_an_unchanged_freshness(self):
        from tests.desk.test_regime import RULES
        args = ({'calendar': CALENDAR_1440}, account_1440(), PLAN_1440, {}, {}, {})
        n = len(regime._SCORE_LOG)
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            plain = regime.build(*args, brief=BRIEF_1440, offline=True, now=NOW_1440)
            read = regime.build(*args, brief=BRIEF_1440, offline=True, now=NOW_1440, plan_events=PLAN_EVENTS_1440,
                                score_history=SCORES_1440)
            none = regime.build(*args, offline=True, now=NOW_1440, plan_events=PLAN_EVENTS_1440)
        today = read['today']
        self.assertEqual(today['analyst_superseded']['changes'], ['+ sell 18 VNQ'])
        self.assertEqual(today['analyst_superseded']['plan_at'], '2026-10-08T14:39:43+00:00')
        self.assertEqual((today['analyst_at'], today['analyst_freshness']), (ANALYST_AT_1440, plain['today']['analyst_freshness']))
        self.assertIsNone(plain['today']['analyst_superseded'])  # an offline read reads no events of its own
        self.assertNotIn('analyst_superseded', none['today'])  # no brief, nothing to supersede
        self.assertEqual(len(regime._SCORE_LOG), n)  # an offline read records no score


class Round3LiveRead(unittest.TestCase):
    """Review of #725: whether a read is live (it gathers its own inputs) decides whether it reads the planner's events
    and records its score, never whether its quotes arrived."""

    def setUp(self):
        from tests.desk import test_regime as T
        self.T = T
        self.brief = {'source': 'analyst', 'at': '2026-09-25T15:30:00+00:00', 'headline': 'x', 'summary': 'y', 'points': []}

    def build(self, log, events, **kw):
        T = self.T
        with patch.object(regime, 'rules', return_value=T.RULES), patch.object(regime, '_SCORE_LOG', log), \
                patch.object(regime, '_recent_plan_events', events), patch.dict(os.environ, QUIET):
            return regime.build(T.INTEL, T.ACCOUNT, T.PLAN, {}, T.HEDGE, T.CARDS, brief=self.brief, now=T.NOW, **kw)

    def test_a_read_from_given_inputs_with_quotes_reads_no_events_and_records_no_score(self):
        given = self.T.inputs()
        given['live'] = {'SPY': {'price': 500.0, 'prev_close': 499.0, 'at': '2026-09-25T16:10:00+00:00'}}
        log, events = deque(maxlen=600), Mock(return_value=PLAN_EVENTS_1440)
        read = self.build(log, events, inputs=given)
        self.assertIsInstance(read['regime']['score'], int)  # a score a live read would record
        events.assert_not_called()
        self.assertEqual(list(log), [])
        self.assertIsNone(read['today']['analyst_superseded'])

    def test_a_live_read_without_quotes_reads_the_events_and_records_its_score(self):
        gathered = self.T.inputs()
        self.assertEqual(gathered['live'], {})  # the quotes fetch missed its deadline
        log, events = deque(maxlen=600), Mock(return_value=[])
        with patch.object(regime, 'gather', return_value=gathered):
            read = self.build(log, events)
        events.assert_called_once_with()
        self.assertEqual(list(log), [(self.T.NOW, read['regime']['score'])])
        self.assertIsInstance(read['regime']['score'], int)


class Round3Catalysts(unittest.TestCase):
    """Rank 20: the releases name the holdings they move and the bot sessions right after them."""

    def test_cpi_hits_our_rate_sensitive_holdings_and_lands_before_the_vnq_exit(self):
        cats = cats_1440()
        cpi = cats[0]
        self.assertEqual(cpi['event'], 'CPI')
        self.assertEqual(cpi['hits'], [
            {'symbol': 'VNQ', 'sleeve': 'etf-sma-trend', 'usd': 9008}, {'symbol': 'SPY', 'sleeve': 'etf-sma-trend', 'usd': 8535},
            {'symbol': 'IEF', 'sleeve': 'etf-tsmom-ls', 'usd': -1959}, {'symbol': 'LQD', 'sleeve': 'etf-tsmom-ls', 'usd': -1634},
            {'symbol': 'TLT', 'sleeve': 'etf-tsmom-ls', 'usd': -1005}, {'symbol': 'VNQ', 'sleeve': 'etf-tsmom-ls', 'usd': 795},
            {'symbol': 'SPY', 'sleeve': 'etf-tsmom-ls', 'usd': 776}])
        self.assertEqual(cpi['near_sessions'], [{
            'session': 'etf-sma-trend rebalance', 'sleeve': 'etf-sma-trend', 'at': '2026-10-14T14:00:00+00:00',
            'when': '~Oct 14 10:00 ET', 'usd': 9012, 'basis': 'estimated', 'what': 'VNQ exit', 'after_min': 90,
            'text': 'etf-sma-trend rebalance ~Oct 14 10:00 ET (VNQ exit ≈$9.0k)'}])
        claims = next(c for c in cats if c['event'] == 'Jobless claims')
        self.assertEqual([(h['symbol'], h['sleeve']) for h in claims['hits']],
                         [('SPY', 'etf-sma-trend'), ('SPY', 'etf-tsmom-ls'), ('IWM', 'etf-tsmom-ls')])
        self.assertEqual(claims['near_sessions'], [])  # no bot session within 4 hours after Oct 15 08:30 ET
        json.dumps(cats)

    def test_the_fed_moves_every_sleeve_etf_and_oil_the_commodity_basket(self):
        fed = regime.catalyst_hits('Fed decision', account_1440())
        self.assertEqual(sorted({h['symbol'] for h in fed}), ['DBC', 'EEM', 'EFA', 'GLD', 'IEF', 'IWM', 'LQD', 'SPY', 'TLT', 'VNQ'])
        self.assertNotIn('BMY', {h['symbol'] for h in fed})  # the AI idea's short is no sleeve ETF
        self.assertEqual(regime.catalyst_hits('WTI crude inventories', account_1440()),
                         [{'symbol': 'DBC', 'sleeve': 'etf-sma-trend', 'usd': 9428}, {'symbol': 'DBC', 'sleeve': 'etf-tsmom-ls', 'usd': 496}])
        self.assertEqual(regime.catalyst_hits('GDP', account_1440()), [])
        # a held name no sleeve target covers keeps its own signed value
        lone = {'positions': [{'symbol': 'TLT', 'side': 'short', 'qty': -13, 'current_price': 77.285, 'market_value': -1004.705}]}
        self.assertEqual(regime.catalyst_hits('CPI', lone), [{'symbol': 'TLT', 'sleeve': None, 'usd': -1005}])

    def test_a_release_right_before_the_planned_sessions(self):
        cal = [{'at': '2026-10-09T12:30:00Z', 'label': 'Jobless claims', 'time_basis': 'official schedule', 'source': 'DOL'},
               {'at': '2026-10-08T21:00:00Z', 'label': 'Crude oil inventories', 'time_basis': 'official schedule', 'source': 'EIA'}]
        cats = {c['event']: c for c in cats_1440(calendar=cal)}
        self.assertEqual([s['text'] for s in cats['Jobless claims']['near_sessions']],
                         ['US session Fri 10:00 ET (sell 18 VNQ $1.6k planned)'])
        crude = cats['Crude oil inventories']['near_sessions']
        self.assertEqual([(s['session'], s['after_min'], s['basis']) for s in crude], [('crypto session', 190, 'planned')])
        self.assertTrue(crude[0]['text'].startswith('crypto session 00:10 UTC (8 sells, 2 buys $'), crude)

    def test_without_an_account_or_a_plan_the_lists_are_empty(self):
        cats = regime.catalysts({'calendar': CALENDAR_1440}, NOW_1440)
        self.assertEqual({(len(c['hits']), len(c['near_sessions'])) for c in cats}, {(0, 0)})


class Round3Of716(unittest.TestCase):
    """#716's #704 items: a sleeves map that is not a dict is a named gap, and a skipped ETF sleeve leaves the crypto hold
    row's plain provisional mark."""
    REG = HonestSummary.REG

    def test_a_sleeves_map_that_is_not_a_dict_is_a_named_gap(self):
        arb = PREVIEW['crypto']['orders'][0]
        etf = review_preview(btc=None)
        etf['sleeves'] = ['etf-sma-trend']
        etf['crypto']['orders'] = [arb]
        self.assertIn({'sleeve': 'ETF sleeves', 'crypto': False, 'reason': 'unreadable', 'ref': 'plan.sleeves'}, regime.plan_gaps(etf))
        rows = plan_rows(etf, US_HOLD)
        text = regime.summarize(self.REG, {}, [], rows, [], [], {}, preview=etf, now=NOW)[1]
        self.assertIn('Next orders 00:10 UTC: sell 594 ARB/USD (provisional).', text)
        for t in [text] + [r['why'] for r in rows]:
            self.assertNotIn('No Alpaca orders planned', t)
            self.assertNotIn('on target', t)
        self.assertEqual(next(r for r in rows if r['action'] == 'hold')['why'], 'ETF sleeves unreadable')
        # the crypto map as a list with an order that has no why of its own: the reason lookup no longer crashes the plan
        coins = review_preview(btc=None)
        coins['crypto']['sleeves'] = ['crypto-trend']
        coins['crypto']['orders'] = [{'symbol': 'BTC/USD', 'side': 'buy', 'notional': '66.11'}]
        self.assertIn({'sleeve': 'crypto sleeves', 'crypto': True, 'reason': 'unreadable', 'ref': 'plan.crypto.sleeves'},
                      regime.plan_gaps(coins))
        self.assertEqual(regime._sleeve_reason(coins, 'BTC/USD'), '')
        from tests.desk.test_regime import RULES
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            read = regime.build({}, US_HOLD, coins, {}, {}, {}, offline=True, now=NOW)
        self.assertNotIn('errors', read)
        self.assertIn('Next orders 00:10 UTC: buy $66 BTC/USD.', read['today']['summary'])
        self.assertNotIn('No Alpaca orders planned', read['today']['summary'])
        self.assertNotIn('on target', read['today']['summary'])
        no_orders = review_preview(btc=None)
        no_orders['crypto']['sleeves'] = ['crypto-trend']
        self.assertIn('No Alpaca orders planned; crypto sleeves unreadable.',
                      regime.summarize(self.REG, {}, [], plan_rows(no_orders, US_HOLD), [], [], {}, preview=no_orders, now=NOW)[1])

    def test_a_skipped_etf_sleeve_keeps_the_crypto_rows_plain_provisional_mark(self):
        p = review_preview(btc=None)
        p['sleeves']['etf-sma-trend'] = {'skipped': 'stale_data', 'symbols': ['VNQ']}
        rows = plan_rows(p, US_HOLD)
        self.assertEqual(next(r for r in rows if r['action'] == 'hold' and 'market day' in r['when'])['why'],
                         'etf-sma-trend not planned (stale data)')
        hold = next(r for r in rows if 'crypto session' in r['when'])
        # no crypto gap: the row keeps '; provisional …', never 'the planned crypto targets are provisional …'
        self.assertEqual(hold['why'], "the crypto sleeves are on target; provisional until the 00:00 UTC close (2026-10-08's bar "
                                      'is unfinished)')
        self.assertIs(hold['provisional'], True)



# ----------------------------------------------------------------------------------------------------------------------
# Critic round 4, slice market-read-overnight (ranks 13, 14; #735's #725 items): after the US close the read talks about
# the market still moving and the next bot session, in time order. The fixture is production's read of 2026-10-08
# 21:28 UTC (17:28 ET; critic evidence ``market_read.json``, ``desk.json`` and ``list_positions.json`` of round 4): the
# preview computed at 21:11:49 UTC, the account's 33 positions at 21:32 UTC with their broker marks and its sleeves'
# targets, the leanings of SPY and BTC, the planner's events and the 20:43 UTC analyst brief, verbatim. The evidence's
# plan is the slim one: VNQ's pending etf-sma-trend exit is restated in the explain's own fields from the order's own why
# ('exits at monthly rebalance ~2026-10-14'), as the 14:40 fixture does.

NOW_2128 = datetime(2026, 10, 8, 21, 28, 11, tzinfo=timezone.utc)  # Thursday 17:28 ET: the US session has closed
POSITIONS_2128 = (  # /api/list?kind=positions at 21:32:52 UTC: (symbol, asset_class, side, qty, current_price, market_value)
    ('EFA', 'us_equity', 'long', 95.0, 102.7, 9756.5), ('BTCUSD', 'crypto', 'long', 0.068614818, 81687.556, 5604.976788),
    ('VNQ', 'us_equity', 'long', 111.0, 89.61, 9946.71), ('ETHUSD', 'crypto', 'long', 0.249809987, 2471.856, 617.494315),
    ('SPY', 'us_equity', 'long', 12.0, 773.99, 9287.88), ('SHIBUSD', 'crypto', 'long', 73785930.57873487, 5.22e-06, 385.162558),
    ('DOGEUSD', 'crypto', 'long', 3492.053551292, 0.083931, 293.091547), ('XRPUSD', 'crypto', 'long', 267.631679787, 1.381, 369.59935),
    ('PEPEUSD', 'crypto', 'long', 61034510.94669817, 3.77e-06, 230.100106), ('BCHUSD', 'crypto', 'long', 0.642955324, 281.9, 181.249106),
    ('LTCUSD', 'crypto', 'long', 4.958505657, 63.229, 313.521354), ('BONKUSD', 'crypto', 'long', 64956124.47145877, 3.18e-06, 206.560476),
    ('BMY', 'us_equity', 'short', -34.0, 59.58, -2025.72), ('RENDERUSD', 'crypto', 'long', 168.329672374, 1.782, 299.963476),
    ('XTZUSD', 'crypto', 'long', 665.52604036, 0.2854, 189.941132), ('SOLUSD', 'crypto', 'long', 3.708746611, 110.0, 407.962127),
    ('ARBUSD', 'crypto', 'long', 594.414144619, 0.169841, 100.955893), ('AAVEUSD', 'crypto', 'long', 1.952044393, 164.685, 321.472431),
    ('SUSHIUSD', 'crypto', 'long', 746.495098038, 0.2224, 166.02051), ('ADAUSD', 'crypto', 'long', 1377.527816161, 0.2347, 323.305778),
    ('LQD', 'us_equity', 'short', -16.0, 102.47, -1639.52), ('DOTUSD', 'crypto', 'long', 217.999735822, 1.089, 237.401712),
    ('CRVUSD', 'crypto', 'long', 966.853582597, 0.330541871, 319.585592), ('YFIUSD', 'crypto', 'long', 0.201533957, 2377.031, 479.052463),
    ('TLT', 'us_equity', 'short', -13.0, 77.83, -1011.79), ('BATUSD', 'crypto', 'long', 3281.733743816, 0.0951909, 312.391189),
    ('AVAXUSD', 'crypto', 'long', 23.603917514, 10.0843, 238.028985), ('EEM', 'us_equity', 'long', 6.0, 66.01, 396.06),
    ('IWM', 'us_equity', 'long', 2.0, 277.7, 555.4), ('IEF', 'us_equity', 'short', -22.0, 89.49, -1968.78),
    ('GLD', 'us_equity', 'short', -1.0, 378.8, -378.8), ('FILUSD', 'crypto', 'long', 219.634706171, 1.02, 224.0274),
    ('DBC', 'us_equity', 'long', 300.0, 32.9, 9870.0))
SLEEVES_2128 = {  # /api/desk accounts.sleeves (the journal's ``targets``)
    'crypto-trend': {'kind': 'crypto', 'targets': {'BTC/USD': 5045.53}},
    'crypto-trend-basket': {'kind': 'crypto', 'targets': {
        'AAVE/USD': 332.71, 'ADA/USD': 355.86, 'ARB/USD': 143.5, 'AVAX/USD': 248.94, 'BAT/USD': 346.16, 'BCH/USD': 222.63,
        'BONK/USD': 275.36, 'BTC/USD': 665.29, 'CRV/USD': 346.35, 'DOGE/USD': 345.11, 'DOT/USD': 254.7, 'ETH/USD': 640.77,
        'FIL/USD': 235.24, 'LDO/USD': 245.63, 'LTC/USD': 357.56, 'PEPE/USD': 259.63, 'RENDER/USD': 336.41,
        'SHIB/USD': 400.82, 'SOL/USD': 438.49, 'SUSHI/USD': 194.48, 'WIF/USD': 238.35, 'XRP/USD': 381.98,
        'XTZ/USD': 228.43, 'YFI/USD': 505.22}},
    'etf-sma-trend': {'targets': {'SPY': 11, 'EFA': 88, 'DBC': 285, 'VNQ': 102}},
    'ai-ideas': {'targets': {'BMY': -34}},
    'etf-tsmom-ls': {'targets': {'SPY': 1, 'IWM': 2, 'EFA': 7, 'EEM': 6, 'TLT': -13, 'IEF': -22, 'LQD': -16, 'GLD': -1,
                                 'DBC': 15, 'VNQ': 9}}}


def account_2128(sleeves=True, drop=()):
    positions = [{'symbol': sym, 'asset_class': cls, 'side': side, 'qty': qty, 'current_price': px, 'market_value': mv}
                 for sym, cls, side, qty, px, mv in POSITIONS_2128 if sym not in drop]
    return {'positions': positions, **({'sleeves': copy.deepcopy(SLEEVES_2128)} if sleeves else {})}


def _crypto_order(symbol, side, size, sleeves, why):
    return {'symbol': symbol, 'side': side, 'type': 'market', 'time_in_force': 'gtc',
            **({'notional': size} if side == 'buy' else {'qty': size}),
            'sleeves': [{'name': n, 'target': t, 'unit': 'usd'} for n, t in sleeves], 'why': why}


STOPPED = 'crypto-trend-basket: stopped out, waits for a fresh signal'
PLAN_2128 = {  # /api/desk plan.value at 21:28 UTC (the preview computed 21:11:49 UTC)
    'status': 'preview', 'session': 'open', 'session_at': '2026-10-09T10:00:00-04:00',
    'computed_at': '2026-10-08T21:11:49.422467+00:00',
    'orders': [
        {'symbol': 'IEF', 'qty': '1', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'position_effect': 'buy_to_cover',
         'sleeves': [{'name': 'etf-tsmom-ls', 'target': -21, 'unit': 'shares', 'weight': -0.19755101072300715}],
         'why': 'etf-tsmom-ls: 126d momentum -4%; etf-sma-trend: out (-3.2% below 150d SMA)'},
        {'symbol': 'VNQ', 'qty': '18', 'side': 'sell', 'type': 'market', 'time_in_force': 'day',
         'sleeves': [{'name': 'etf-sma-trend', 'target': 102, 'unit': 'shares', 'weight': 0.16666666666666666},
                     {'name': 'etf-tsmom-ls', 'target': -9, 'unit': 'shares', 'weight': -0.0846350658115689}],
         'why': 'etf-sma-trend: -5.0% below 150d SMA, below exit band, exits at monthly rebalance ~2026-10-14; etf-t…'}],
    'sleeves': {
        'etf-sma-trend': {'shares': {'SPY': 11, 'EFA': 88, 'DBC': 285, 'VNQ': 102}, 'data_through': '2026-10-08',
                          'explain': {'SPY': {'close': 773.93}, 'EFA': {'close': 102.7}, 'IEF': {'close': 89.45},
                                      'DBC': {'close': 32.91}, 'GLD': {'close': 378.62},
                                      'VNQ': {'close': 89.35, 'signal': 'out', 'rebalance': 21, 'pending': 'exit',
                                              'next_rebalance': '2026-10-14'}}},
        'etf-tsmom-ls': {'shares': {'SPY': 1, 'QQQ': 0, 'IWM': 2, 'EFA': 7, 'EEM': 6, 'TLT': -13, 'IEF': -21, 'LQD': -16,
                                    'GLD': -1, 'DBC': 15, 'VNQ': -9}, 'data_through': '2026-10-08',
                         'explain': {'IEF': {'close': 89.45}, 'VNQ': {'close': 89.35}, 'TLT': {'close': 77.87}}}},
    'crypto': {
        'session_at': '2026-10-09T00:10:00+00:00',
        'orders': [
            _crypto_order('ARB/USD', 'sell', '594.414144619', [], STOPPED),
            _crypto_order('BCH/USD', 'sell', '0.642955324', [], STOPPED),
            _crypto_order('BTC/USD', 'sell', '0.007121926', [('crypto-trend', 5017.82)],
                          'crypto-trend: 112d momentum +30%; crypto-trend-basket: stopped out, waits for a fresh signal'),
            _crypto_order('CRV/USD', 'sell', '966.853582597', [], 'crypto-trend-basket: out (-3.2% below 50d SMA)'),
            _crypto_order('DOGE/USD', 'sell', '3492.053551292', [], 'crypto-trend-basket: out (-5.4% below 50d SMA)'),
            _crypto_order('DOT/USD', 'buy', '71.09', [('crypto-trend-basket', 306.66)], 'crypto-trend-basket: +3.7% above 50d SMA'),
            _crypto_order('ETH/USD', 'sell', '0.249809987', [],
                          'crypto-trend: stopped out, waits for a fresh signal; crypto-trend-basket: out (-3.1% below 50d SMA)'),
            _crypto_order('LTC/USD', 'sell', '4.958505657', [], STOPPED),
            _crypto_order('PEPE/USD', 'sell', '61034510.946698166', [], 'crypto-trend-basket: out (-1.7% below 50d SMA)'),
            _crypto_order('SHIB/USD', 'sell', '73785930.578734875', [], 'crypto-trend-basket: out (-3.2% below 50d SMA)'),
            _crypto_order('SOL/USD', 'sell', '3.708746611', [], STOPPED),
            _crypto_order('SUSHI/USD', 'sell', '746.495098038', [], 'crypto-trend-basket: out (-1.5% below 50d SMA)'),
            _crypto_order('XRP/USD', 'sell', '267.631679787', [], 'crypto-trend-basket: out (-3.7% below 50d SMA)'),
            _crypto_order('YFI/USD', 'sell', '0.201533957', [], 'crypto-trend-basket: out (-0.4% below 50d SMA)')],
        'sleeves': {
            'crypto-trend': {'notional': {'BTC/USD': 5017.82}, 'data_through': '2026-10-08', 'stopped': [],
                             'explain': {'BTC/USD': {'close': 81744.01}, 'ETH/USD': {'close': 2473.39}}},
            'crypto-trend-basket': {
                'notional': {'AAVE/USD': 321.92, 'ADA/USD': 341.47, 'AVAX/USD': 231.58, 'BAT/USD': 310.57, 'BONK/USD': 272.19,
                             'DOT/USD': 306.66, 'FIL/USD': 214.57, 'RENDER/USD': 309.72, 'XTZ/USD': 216.6},
                'data_through': '2026-10-08', 'stopped': ['ARB/USD', 'BCH/USD', 'BTC/USD', 'LDO/USD', 'LTC/USD', 'SOL/USD'],
                # the explain's closes as served: PEPE's and SHIB's round to 0.0, so they price nothing
                'explain': {'ARB/USD': {'close': 0.1728}, 'BCH/USD': {'close': 282.7}, 'CRV/USD': {'close': 0.337},
                            'DOGE/USD': {'close': 0.0842}, 'DOT/USD': {'close': 1.085}, 'ETH/USD': {'close': 2472.45},
                            'LTC/USD': {'close': 63.04}, 'PEPE/USD': {'close': 0.0}, 'SHIB/USD': {'close': 0.0},
                            'SOL/USD': {'close': 109.89}, 'SUSHI/USD': {'close': 0.2254}, 'XRP/USD': {'close': 1.3781},
                            'YFI/USD': {'close': 2302.0}}}}}}
# today.leanings[symbol=SPY|BTC/USD] at 21:28:11 UTC: the moves and their provenance, verbatim but for the signal fields
SPY_2128 = {'asset': 'SPY', 'symbol': 'SPY', 'direction': 'up', 'confidence': 'high', 'signal_session': '2026-10-07',
            'today_pct': -0.4208, 'today_basis': 'session',
            'today_metric': {'id': 'today_spy_chg1', 'status': 'ok', 'observed_at': '2026-10-08T21:28:11+00:00',
                             'observed_session': '2026-10-08', 'observed_at_basis': 'snapshot',
                             'inputs': [{'id': 'SPY:daily_bar', 'observed_session': '2026-10-08',
                                         'observed_at': '2026-10-08T21:28:11+00:00', 'observed_at_basis': 'snapshot',
                                         'calendar': 'nyse', 'status': 'ok'}]}}
BTC_2128 = {'asset': 'BTC', 'symbol': 'BTC/USD', 'direction': 'up', 'confidence': 'medium', 'signal_session': '2026-10-07',
            'today_pct': -1.9132, 'today_basis': 'intraday', 'today_against': False,
            'today_metric': {'id': 'today_btc_chg1', 'status': 'ok', 'observed_at': '2026-10-08T21:24:16+00:00',
                             'observed_session': '2026-10-08', 'observed_at_basis': 'trade',
                             'inputs': [{'id': 'BTC/USD:trade', 'observed_session': '2026-10-08',
                                         'observed_at': '2026-10-08T21:24:16+00:00', 'observed_at_basis': 'trade',
                                         'calendar': 'utc', 'status': 'ok'}]}}
REGIME_2128 = {'label': 'neutral', 'score': -6, 'score_change': -11, 'score_prev_session': '2026-10-07'}
ANSWER_2128 = ('Neutral −6 (−11 d/d) · BTC −1.9% UTC day; 00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional) · '
               'VNQ: momentum flips Fri 10:00 ET')


def answer_2128(now=NOW_2128, plan=PLAN_2128, account=None, leanings=(SPY_2128, BTC_2128)):
    return regime.market_answer(REGIME_2128, list(leanings), plan, cats_1440(now, account_2128(), plan), {}, now,
                                account=account_2128() if account is None else account)


class Round4OvernightAnswer(unittest.TestCase):
    """Rank 14: after the US close the answer names crypto (the only open market) and the next bot session, in time
    order, priced at the broker's marks; during regular hours it is unchanged."""

    def test_the_2128_answer_names_bitcoin_and_the_0010_session_before_the_us_open(self):
        a = answer_2128()
        self.assertEqual(a['text'], ANSWER_2128)
        # five clauses: SPY's Oct 8 close goes (the oldest), then on the full line VNQ's estimated tail, the catalyst
        # (Oct 14, after both sessions) and the move's parentheses, in that order
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6 (−11 d/d)', 'BTC −1.9% UTC day; 00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)',
                          'VNQ: momentum flips Fri 10:00 ET'])
        self.assertEqual(regime.crypto_clause([BTC_2128], PLAN_2128, account_2128(), NOW_2128)['forms'],
                         ['BTC −1.9% (UTC day); 00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)',
                          'BTC −1.9% UTC day; 00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)',
                          '00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)'])
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        self.assertLessEqual(len(a['clauses']), regime.ANSWER_CLAUSES)
        crypto = a['clauses'][1]
        self.assertEqual(crypto['ref'], 'today.next_orders[session=crypto]')
        self.assertIn("BTC/USD's move on the UTC day since the 00:00 UTC close, trade at 21:24 UTC", crypto['basis'])
        self.assertIn('13 sells ≈$4,446; 1 buy ≈$71, at the broker\'s marks', crypto['basis'])
        self.assertIn("provisional until the 00:00 UTC close (2026-10-08's bar is unfinished)", crypto['basis'])
        for c in a['clauses']:
            self.assertEqual(set(c), {'text', 'ref', 'basis'})
        self.assertEqual(a, answer_2128())  # deterministic

    def test_the_sells_are_priced_at_broker_marks_never_at_a_zero_close(self):
        # the explain closes give PEPE and SHIB $0 (0.0); the marks give $230 and $385. Without PEPE's position (no mark)
        # its sell cannot be priced, so the sells carry no dollars rather than a total that leaves PEPE out
        text = regime.crypto_clause([BTC_2128], PLAN_2128, account_2128(), NOW_2128)['text']
        self.assertIn('13 sells ≈$4.4k', text)
        unpriced = regime.crypto_clause([BTC_2128], PLAN_2128, account_2128(drop={'PEPEUSD'}), NOW_2128)['text']
        self.assertEqual(unpriced, 'BTC −1.9% (UTC day); 00:10 UTC: 13 sells, 1 buy (provisional)')
        self.assertEqual(regime.broker_usd(PLAN_2128['crypto']['orders'][8], PLAN_2128, {}, True), None)  # PEPE: close 0.0
        self.assertAlmostEqual(regime.broker_usd(PLAN_2128['crypto']['orders'][8], PLAN_2128, account_2128(), True),
                               61034510.946698166 * 3.77e-06)
        self.assertIsNone(regime._price(PLAN_2128, {}, 'PEPE/USD', True))  # nor any dollar estimate of the read

    def test_a_crypto_block_without_a_plan_says_unavailable(self):
        # #3049: waiting for the Bybit baseline, the block carries ``error`` and ``orders: []``; the clause was the BTC
        # move alone, as if the 00:10 session had nothing to do
        plan = copy.deepcopy(PLAN_2128)
        plan['crypto'] |= {'orders': [], 'status': 'waiting_baseline', 'error': 'waiting for the bybit baseline'}
        clause = regime.crypto_clause([BTC_2128], plan, account_2128(), NOW_2128)
        self.assertEqual(clause['text'], 'BTC −1.9% (UTC day); 00:10 UTC: crypto plan unavailable')
        self.assertEqual(clause['ref'], 'plan.crypto')
        self.assertIn('the crypto session has no plan (plan.crypto): waiting for the bybit baseline', clause['basis'])

    def test_regular_hours_answers_are_unchanged(self):
        # 10:40 ET: a BTC move and a crypto plan change nothing; the US market is the one moving
        btc = {**BTC_2128, 'today_metric': {**BTC_2128['today_metric'], 'observed_at': '2026-10-08T14:40:00+00:00'}}
        rth = lambda leanings: regime.market_answer(REGIME_1440, leanings, PLAN_1440, cats_1440(), {}, NOW_1440,
                                                    account=account_1440())
        self.assertEqual(rth([SPY_1440, btc]), rth([SPY_1440]))
        self.assertNotIn('UTC day', rth([SPY_1440, btc])['text'])
        self.assertIsNone(regime.crypto_clause([BTC_2128], PLAN_1440, account_1440(), NOW_1440))

    def test_before_the_open_the_us_session_comes_first(self):
        # Friday 02:40 ET: Thursday's 00:10 UTC session has run and the next bot session is the 10:00 ET open, so the
        # crypto clause is the move alone; the time order still puts it before the US open
        early = datetime(2026, 10, 9, 6, 40, tzinfo=timezone.utc)
        btc = {**BTC_2128, 'today_pct': 0.5123, 'today_metric': {**BTC_2128['today_metric'], 'observed_at': '2026-10-09T06:39:00+00:00'}}
        plan = {**PLAN_2128, 'computed_at': '2026-10-09T06:10:00+00:00'}
        clause = regime.crypto_clause([btc], plan, account_2128(), early)
        self.assertEqual((clause['text'], clause['ref']), ('BTC +0.5% (UTC day)', 'today.leanings[symbol=BTC/USD].today_pct'))
        self.assertFalse(regime.next_is_crypto(plan, early))
        a = answer_2128(now=early, plan=plan, leanings=(SPY_2128, btc))
        self.assertEqual([c['text'] for c in a['clauses']][:2], ['Neutral −6 (−11 d/d)', 'BTC +0.5% (UTC day)'])
        # on a weekend the crypto session is the next one, timed in UTC
        sat = datetime(2026, 10, 10, 16, 0, tzinfo=timezone.utc)
        weekend = copy.deepcopy(PLAN_2128)
        weekend.update(session_at='2026-10-12T10:00:00-04:00', computed_at='2026-10-10T15:40:00+00:00')
        weekend['crypto']['session_at'] = '2026-10-11T00:10:00+00:00'
        for sl in weekend['crypto']['sleeves'].values():
            sl['data_through'] = '2026-10-10'
        text = regime.crypto_clause([], weekend, account_2128(), sat)['text']
        self.assertEqual(text, '00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)')
        # no orders and no move: no clause, never an empty one
        quiet = copy.deepcopy(PLAN_2128)
        quiet['crypto']['orders'] = []
        self.assertIsNone(regime.crypto_clause([], quiet, account_2128(), NOW_2128))

    def test_with_five_clauses_spys_closed_session_goes_first(self):
        # five clauses that would fit: regime (no prior session), one coin buy, IEF's trim at the open, SPY and CPI; SPY's
        # Oct 8 close is the oldest, so it goes and the line keeps the sessions and the catalyst
        plan = copy.deepcopy(PLAN_2128)
        plan['orders'] = [o for o in plan['orders'] if o['symbol'] == 'IEF']
        plan['sleeves']['etf-sma-trend']['explain']['VNQ'].update(pending=None, signal='in')
        plan['crypto']['orders'] = plan['crypto']['orders'][5:6]  # DOT's buy: an add, no trade for the held clause
        reg = {'label': 'neutral', 'score': -6, 'score_change': None, 'score_prev_session': None}
        a = regime.market_answer(reg, [SPY_2128], plan, cats_1440(NOW_2128, account_2128(), plan), {}, NOW_2128,
                                 account=account_2128())
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6', '00:10 UTC: 1 buy ≈$71 (provisional)', 'IEF: momentum trims Fri 10:00 ET',
                          'CPI Wed Oct 14 08:30 ET (BLS)'])
        self.assertNotIn('SPY', a['text'])
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        # in regular hours the same clauses keep SPY (no crypto clause, four clauses)
        rth = regime.market_answer(reg, [SPY_1440], plan, cats_1440(NOW_1440, account_2128(), plan), {}, NOW_1440,
                                   account=account_2128())
        self.assertIn('SPY −0.1% (10:40 ET)', rth['text'])
        self.assertNotIn('UTC', rth['text'])


    def test_spys_closed_session_comes_before_the_crypto_clause(self):
        # review of the slice: on a quiet night (no US order, nothing held against its signal) SPY's Oct 8 close stays on
        # the line, and it closed before the crypto clause's now and 00:10 UTC session; it read after them
        plan = copy.deepcopy(PLAN_2128)
        plan['orders'] = []
        plan['sleeves']['etf-sma-trend']['explain']['VNQ'].update(pending=None, signal='in')
        plan['crypto']['orders'] = plan['crypto']['orders'][5:6]  # DOT's buy
        reg = {'label': 'neutral', 'score': -6, 'score_change': None, 'score_prev_session': None}
        a = regime.market_answer(reg, [SPY_2128, BTC_2128], plan, cats_1440(NOW_2128, account_2128(), plan), {}, NOW_2128,
                                 account=account_2128())
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6', 'SPY −0.4% (Oct 8)', 'BTC −1.9% (UTC day); 00:10 UTC: 1 buy ≈$71 (provisional)',
                          'CPI Wed Oct 14 08:30 ET (BLS)'])
        # Friday 02:40 ET, before the open: the session that closed, then BTC's UTC day
        early = datetime(2026, 10, 9, 6, 40, tzinfo=timezone.utc)
        btc = {**BTC_2128, 'today_pct': 0.5123, 'today_metric': {**BTC_2128['today_metric'], 'observed_at': '2026-10-09T06:39:00+00:00'}}
        plan = {**plan, 'computed_at': '2026-10-09T06:10:00+00:00'}
        a = regime.market_answer(reg, [SPY_2128, btc], plan, cats_1440(early, account_2128(), plan), {}, early,
                                 account=account_2128())
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6', 'SPY −0.4% (Oct 8)', 'BTC +0.5% (UTC day)', 'CPI Wed Oct 14 08:30 ET (BLS)'])

    def test_a_release_before_the_open_comes_before_the_open(self):
        # the clauses after the regime run in time order: the 00:10 UTC session, PPI at 08:30 ET, the 10:00 ET open
        ppi = [{'at': '2026-10-09T12:30:00Z', 'label': 'PPI', 'importance': 2, 'time_basis': 'official schedule',
                'source': 'BLS', 'source_url': 'https://www.bls.gov/schedule/news_release/ppi.htm', 'central': None}]
        reg = {'label': 'neutral', 'score': -6, 'score_change': None, 'score_prev_session': None}
        a = regime.market_answer(reg, [SPY_2128], PLAN_2128, cats_1440(NOW_2128, account_2128(), PLAN_2128, calendar=ppi), {},
                                 NOW_2128, account=account_2128())
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6', '00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)', 'PPI tomorrow 08:30 ET (BLS)',
                          'VNQ: momentum flips Fri 10:00 ET'])
        self.assertLessEqual(len(a['text']), regime.ANSWER_CHARS)
        # a name held against its signal is a state of now: it follows the crypto clause's now, before the 00:10 session
        now_first = regime._clause_time({'key': 'held'}, NOW_2128)
        self.assertLess(regime._clause_time({'key': 'spy'}, NOW_2128), now_first)
        self.assertLess(now_first, regime._clause_time({'key': 'crypto', 'start': datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc)},
                                                       NOW_2128))
        self.assertLess(now_first, regime._clause_time({'key': 'catalyst', 'at': None}, NOW_2128))


class Round4TimeOrder(unittest.TestCase):
    """Rank 14: the next orders run in time order, crypto is timed in UTC everywhere, a why is cut at a word."""

    def test_next_orders_and_the_plan_clause_run_in_time_order(self):
        groups = regime.next_orders(PLAN_2128, NOW_2128, account_2128())
        self.assertEqual([g['text'] for g in groups], ['00:10 UTC: 13 sells, 1 buy (provisional)', 'Fri 10:00 ET: cover 1 IEF, sell 18 VNQ'])
        self.assertEqual([g['at'] for g in groups], ['2026-10-09T00:10:00+00:00', '2026-10-09T14:00:00+00:00'])
        self.assertEqual(regime.plan_clause([], PLAN_2128, NOW_2128, account_2128()),
                         'next orders 00:10 UTC: 13 sells, 1 buy (provisional) · Fri 10:00 ET: cover 1 IEF, sell 18 VNQ')

    def test_a_leanings_crypto_action_is_timed_in_utc(self):
        orders = regime.planned_orders(PLAN_2128)
        positions = regime.positions_by_symbol(account_2128())
        self.assertEqual(regime.bot_side('ETH/USD', positions, orders, NOW_2128),
                         {'position': 'long $617', 'action': 'sell 0.2498 at the crypto session, 00:10 UTC'})
        self.assertEqual(regime.bot_side('VNQ', positions, orders, NOW_2128),
                         {'position': 'long 111 sh', 'action': 'sell 18 at the open, tomorrow 10:00 ET'})

    def test_a_thesis_is_cut_at_a_word_with_an_ellipsis(self):
        # the BMY idea's why read '…readouts due over the ne' (cut at 160 characters)
        thesis = ('Leerink, a healthcare specialist, cut BMY to market perform this morning and its target from $73 to $59 '
                  'after re-modelling the pipeline readouts due over the next two quarters; short with a 6% stop.')
        account = {**account_2128(), 'ai_ideas': {'ideas': {'bmy-1008': {
            'symbol': 'BMY', 'side': 'short', 'status': 'open', 'stop_pct': 6.0, 'target_pct': 6.0, 'horizon_days': 7,
            'thesis': thesis}}}}
        with patch.dict(os.environ, QUIET):
            bmy = next(r for r in regime.bot_plan(PLAN_2128, account, {}, {}, {}, None, NOW_2128) if r['symbol'] == 'BMY')
        self.assertTrue(bmy['why'].endswith('pipeline readouts due over the…'), bmy['why'])
        self.assertEqual(regime.clip_words('short thesis'), 'short thesis')
        self.assertEqual(regime.clip_words('a' * 200, 10), 'a' * 9 + '…')
        self.assertEqual(regime.clip_words('one two three', 8), 'one two…')
        self.assertLessEqual(len(regime.clip_words(thesis)), regime.THESIS_CHARS)

    def test_a_catalyst_more_than_two_days_out_keeps_its_date(self):
        cats = cats_1440(NOW_2128, account_2128(), PLAN_2128)
        self.assertEqual(regime._catalyst_clause(cats, NOW_2128)['forms'], ['CPI Wed Oct 14 08:30 ET (BLS)'])
        mon = datetime(2026, 10, 12, 12, 0, tzinfo=timezone.utc)  # Monday: CPI on Wednesday is two days out
        self.assertEqual(regime._catalyst_clause(regime.catalysts({'calendar': CALENDAR_1440}, mon), mon)['forms'],
                         ['CPI Wed Oct 14 08:30 ET (BLS)', 'CPI Wed 08:30 ET (BLS)'])


class Round4AiIdeaRules(unittest.TestCase):
    """#735's #725 items: an order only the AI idea changes is never provisional on a rule sleeve's bar, and the idea's
    reason is not repeated when the drivers' lead already gives it."""

    def plan(self, qty, sleeves, why):
        plan = copy.deepcopy(PLAN_1440)
        plan['orders'] = [{'symbol': 'SPY', 'qty': str(qty), 'side': 'buy', 'why': why,
                           'sleeves': [{'name': n, 'target': t, 'unit': 'shares'} for n, t in sleeves]}]
        return plan

    def test_an_order_only_the_ai_idea_changes_is_not_provisional(self):
        # the review's probe: SPY buy 5, drivers ai-ideas +5, etf-sma-trend 11 → 11, etf-tsmom-ls 1 → 1, during the session
        plan = self.plan(5, [('etf-sma-trend', 11), ('etf-tsmom-ls', 1), ('ai-ideas', 5)], 'ai-ideas: long idea, stop 6%: breadth')
        ideas = {'items': [{'symbol': 'SPY', 'venue': 'alpaca', 'side': 'long', 'status': 'pending', 'thesis': 'breadth'}]}
        with patch.dict(os.environ, QUIET):
            spy = next(r for r in regime.bot_plan(plan, account_1440(), {}, {}, {}, ideas, NOW_1440) if r['symbol'] == 'SPY')
        self.assertEqual([(d['sleeve'], d['delta']) for d in spy['drivers']], [('ai-ideas', 5), ('etf-sma-trend', 0), ('etf-tsmom-ls', 0)])
        self.assertNotIn('provisional', spy)
        self.assertNotIn('16:00 ET close', spy['why'])
        us = next(g for g in regime.next_orders(plan, NOW_1440, account_1440()) if g['session'] == 'us_open')
        self.assertEqual((us['provisional'], us['text']), (False, 'Fri 10:00 ET: buy 5 SPY'))
        held = regime.trade_clause(plan, account_1440(), NOW_1440)
        self.assertEqual(held['forms'], ['SPY: AI idea enters Fri 10:00 ET'])
        # without the account's sleeve targets nothing says the rule sleeves hold: ``decided_by_bar`` (order.sleeves)
        self.assertTrue(next(g for g in regime.next_orders(plan, NOW_1440) if g['session'] == 'us_open')['provisional'])
        with patch.dict(os.environ, QUIET):
            bare = next(r for r in regime.bot_plan(plan, account_1440(sleeves=False), {}, {}, {}, ideas, NOW_1440)
                        if r['symbol'] == 'SPY')
        self.assertIs(bare['provisional'], True)
        # a rule sleeve's change beside the idea's is provisional, as before
        both = self.plan(9, [('etf-sma-trend', 17), ('etf-tsmom-ls', 1), ('ai-ideas', 3)], 'x')
        self.assertTrue(next(g for g in regime.next_orders(both, NOW_1440, account_1440()) if g['session'] == 'us_open')['provisional'])

    def test_the_ideas_reason_is_given_once(self):
        # the review's probe: SPY buy 9 with etf-sma-trend 11 → 17 and ai-ideas 0 → 3; the reason read twice
        own = 'etf-sma-trend: +3.1% above 150d SMA; ai-ideas: long idea, stop 6%: breadth'
        plan = self.plan(9, [('etf-sma-trend', 17), ('etf-tsmom-ls', 1), ('ai-ideas', 3)], own)
        ideas = {'items': [{'symbol': 'SPY', 'venue': 'alpaca', 'side': 'long', 'status': 'pending', 'thesis': 'breadth'}]}
        with patch.dict(os.environ, QUIET):
            spy = next(r for r in regime.bot_plan(plan, account_1440(), {}, {}, {}, ideas, NOW_1440) if r['symbol'] == 'SPY')
        self.assertEqual(spy['why'], 'ETF trend adds 11 → 17: +3.1% above 150d SMA; AI ideas enters 0 → 3: long idea, stop 6%: '
                                     'breadth; ETF momentum L/S holds 1; AI idea (unproven, 5% paper sleeve, pending); '
                                     "provisional until the 16:00 ET close (2026-10-08's bar is unfinished)")
        self.assertEqual(spy['why'].count('long idea, stop 6%: breadth'), 1)
        self.assertIs(spy['provisional'], True)


# /api/list?kind=activity at 21:30 UTC: the planner's events around the 20:43:26 UTC analyst read, verbatim
PLAN_EVENTS_2128 = [
    {'id': 'f191542f86bc', 'at': '2026-10-08T21:12:44+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-09T10:00: buy 1 IEF, sell 18 VNQ; crypto session: 14 orders'},
    {'id': 'c6cfc848630d', 'at': '2026-10-08T16:40:00+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-09T10:00: buy 1 IEF, sell 18 VNQ; crypto session: 15 orders'},
    {'id': 'c8271c8feb54', 'at': '2026-10-08T15:38:49+00:00', 'kind': 'plan',
     'message': 'New plan. US session 2026-10-09T10:00: sell 11 DBC, sell 18 VNQ; crypto session: 17 orders'}]
ANALYST_AT_2128 = '2026-10-08T20:43:26+00:00'


class Round4CryptoSuperseded(unittest.TestCase):
    """Rank 13: the 20:43 UTC read put ADA and DOT in tonight's sell list; the 21:12 plan's crypto session differed and
    nothing flagged it, because only the US orders were compared."""

    def test_the_2043_read_is_superseded_by_the_crypto_count(self):
        since = regime._when(ANALYST_AT_2128)
        self.assertEqual(regime.plan_changes(PLAN_EVENTS_2128, since), [])  # the US orders held
        # review of the slice: the 16:40 count (15) is four hours older than the 20:43 read. The planner runs hourly and
        # logs 'New plan' only when the US orders change (the 21:12 row repeats 16:40's US orders: it was a process's
        # first plan, after the 21:02 release), so its runs at 17:40 to 20:40 logged nothing and the read's count is
        # unknown: no crypto change is claimed from these rows alone
        self.assertEqual(regime.crypto_plan_changes(PLAN_EVENTS_2128, since), [])
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_2128, PLAN_2128, PLAN_EVENTS_2128, -6, []))
        # a count the planner logged within the hour before the read stood at the read: 15 → 14 is a change after it
        hourly = {'at': '2026-10-08T20:12:40+00:00', 'kind': 'plan',
                  'message': 'New plan. US session 2026-10-09T10:00: buy 1 IEF; crypto session: 15 orders'}
        events = PLAN_EVENTS_2128 + [hourly]
        got = regime.analyst_superseded(ANALYST_AT_2128, PLAN_2128, events, -6, [])
        self.assertEqual(got, {'plan_at': '2026-10-08T21:11:49+00:00', 'changes': ['+ sell 18 VNQ', '00:10 UTC: 15 → 14 orders'],
                               'crypto_changes': ['00:10 UTC: 15 → 14 orders'], 'regime_now': -6, 'regime_then': None,
                               'regime_then_at': None, 'reasons': ['plan']})
        # the overnight-risk planner's event (#749) says what changed whatever the counts' age, and the read serves it
        # beside its freshness
        changed = {'at': '2026-10-08T21:12:44+00:00', 'kind': 'plan',
                   'message': 'Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA; − sell DOT (14 orders)'}
        brief = {'source': 'analyst', 'at': ANALYST_AT_2128, 'headline': 'AI selloff closes the day', 'summary': 'x', 'points': []}
        from tests.desk.test_regime import RULES
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(os.environ, QUIET):
            read = regime.build({'calendar': CALENDAR_1440}, account_2128(), PLAN_2128, {}, {}, {}, brief=brief, offline=True,
                                now=NOW_2128, plan_events=PLAN_EVENTS_2128 + [changed])
        self.assertEqual(read['today']['analyst_superseded']['crypto_changes'],
                         ['00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA', '00:10 UTC: − sell DOT'])
        self.assertEqual(read['today']['analyst_superseded']['reasons'], ['plan'])

    def test_crypto_plan_changed_events_by_side_and_symbol(self):
        since = regime._when(ANALYST_AT_2128)
        # the overnight-risk slice's planner event (terminal/scheduler.py ``crypto_plan_change``), logged at 21:12 UTC
        ev = [{'at': '2026-10-08T21:12:44+00:00', 'kind': 'plan',
               'message': 'Crypto plan changed for 2026-10-09T00:10Z: + buy DOT; − sell ADA (14 orders)'}]
        self.assertEqual(regime.crypto_event(ev[0]['message']),
                         {'session': datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc),
                          'changes': [(1, 'buy', 'DOT'), (-1, 'sell', 'ADA')], 'counts': (None, 14)})
        # its count alone says nothing of what it changed from, nor does the 16:40 'New plan' count, four hours older
        # than the read (review of the slice)
        self.assertEqual(regime.crypto_plan_changes(ev, since), ['00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA'])
        got = regime.analyst_superseded(ANALYST_AT_2128, PLAN_2128, PLAN_EVENTS_2128 + ev, None, [])
        self.assertEqual(got['crypto_changes'], ['00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA'])
        self.assertEqual(got['changes'], got['crypto_changes'])  # the US orders held
        # a 'Crypto plan changed' event is logged on every change, so its count stands at the read however old it is
        logged = [{'at': '2026-10-08T18:00:00+00:00', 'kind': 'plan',
                   'message': 'Crypto plan changed for 2026-10-09T00:10Z: + sell ADA (15 orders)'}]
        self.assertEqual(regime.crypto_plan_changes(PLAN_EVENTS_2128 + logged + ev, since),
                         ['00:10 UTC: 15 → 14 orders', '00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA'])
        self.assertIsNone(regime.plan_event(ev[0]['message']))  # never read as a US plan
        # the forms the event may take, and a kind of its own; a pair is compared by its coin
        for msg in ('Crypto plan changed. Crypto session 2026-10-09T00:10: − sell 1,377 ADA/USD, + buy ≈$71 DOT/USD; 15 → 14 orders',
                    'Crypto plan changed (00:10 UTC session): removed: sell ADA/USD; added: buy DOT/USD',
                    'Crypto plan changed: sells: −ADA/USD; buys: +DOT/USD'):
            got = regime.crypto_plan_changes([{'at': '2026-10-08T21:12:50+00:00', 'kind': 'crypto_plan', 'message': msg}], since)
            self.assertEqual(sorted(x for x in got if 'orders' not in x),
                             ['00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA'], msg)
        self.assertEqual(regime.crypto_event('Crypto plan changed. 15 → 14 orders'),
                         {'session': None, 'changes': [], 'counts': (15, 14)})
        self.assertEqual(regime.crypto_plan_changes([{'at': '2026-10-08T21:12:50+00:00', 'kind': 'plan',
                                                      'message': 'Crypto plan changed. 15 → 14 orders'}], since),
                         ['00:10 UTC: 15 → 14 orders'])
        # a change undone later nets out; an event before the read, or for the next night's session, is not compared
        undone = ev + [{'at': '2026-10-08T22:12:50+00:00', 'kind': 'plan',
                        'message': 'Crypto plan changed for 2026-10-09T00:10Z: + sell ADA (15 orders)'}]
        self.assertEqual(regime.crypto_plan_changes(undone, since), ['00:10 UTC: + buy DOT'])
        early = [{**ev[0], 'at': '2026-10-08T20:00:00+00:00'}]
        self.assertEqual(regime.crypto_plan_changes(early, since), [])
        later = [{'at': '2026-10-09T01:00:00+00:00', 'kind': 'plan',
                  'message': 'Crypto plan changed for 2026-10-10T00:10Z: + buy BTC (1 orders)'}]
        self.assertEqual(regime.crypto_plan_changes(later, since), [])
        nameless = [{**ev[0], 'message': 'Crypto plan changed for the next session: + buy DOT; − sell ADA (14 orders)'}]
        self.assertEqual(regime.crypto_plan_changes(nameless, since), ['00:10 UTC: + buy DOT', '00:10 UTC: − sell ADA'])
        self.assertIsNone(regime.crypto_event('New plan. US session 2026-10-09T10:00: no orders'))

    def test_the_crypto_count_compares_one_session(self):
        since = regime._when(ANALYST_AT_2128)
        # 23:50 UTC: 14 orders for the 00:10 session; 00:20 UTC: 9 for the next night's: the session ran, nothing changed
        across = [{'at': '2026-10-08T23:50:00+00:00', 'kind': 'plan', 'message': 'New plan. US session 2026-10-09T10:00: '
                   'buy 1 IEF, sell 18 VNQ; crypto session: 14 orders'},
                  {'at': '2026-10-09T00:20:00+00:00', 'kind': 'plan', 'message': 'New plan. US session 2026-10-09T10:00: '
                   'buy 1 IEF; crypto session: 9 orders'}]
        self.assertEqual(regime.crypto_plan_changes(across, regime._when('2026-10-08T23:55:00+00:00')), [])
        self.assertEqual(regime.crypto_plan_changes(PLAN_EVENTS_2128[1:], since), [])  # no event after the read
        self.assertEqual(regime.crypto_plan_changes(PLAN_EVENTS_2128[:1], since), [])  # none before it


class Round4Of760(unittest.TestCase):
    """#760's #748 items: the answer's time order after trimming, and a crypto count from before a process start."""

    def test_a_crypto_clause_cut_to_its_session_keeps_the_sessions_time(self):
        # the review's probe: the 21:28 read with an official release at 23:00 UTC (19:00 ET). Trimming cut the crypto
        # clause to its session alone, which still sorted at now (BTC's move), before the 19:00 ET release
        fed = [{'at': '2026-10-08T23:00:00Z', 'label': 'Fed speaker', 'importance': 2, 'time_basis': 'official schedule',
                'source': 'Fed', 'source_url': 'https://www.federalreserve.gov/newsevents/calendar.htm', 'central': None}]
        reg = {'label': 'neutral', 'score': -6, 'score_change': None, 'score_prev_session': None}
        texts = [[c['text'] for c in regime.market_answer(reg, leanings, PLAN_2128,
                                                          cats_1440(NOW_2128, account_2128(), PLAN_2128, calendar=fed), {},
                                                          NOW_2128, account=account_2128())['clauses']]
                 for leanings in ([SPY_2128, BTC_2128], [SPY_2128])]
        self.assertEqual(texts[0], ['Neutral −6', 'Fed speaker 19:00 ET (Fed)', '00:10 UTC: 13 sells ≈$4.4k, 1 buy (provisional)',
                                    'VNQ: momentum flips Fri 10:00 ET'])
        self.assertEqual(texts[0], texts[1])  # the same inputs without BTC's leaning give the same order
        # a crypto clause that keeps BTC's move is still a state of now, before the release
        quiet = copy.deepcopy(PLAN_2128)
        quiet['orders'] = []
        quiet['sleeves']['etf-sma-trend']['explain']['VNQ'].update(pending=None, signal='in')
        quiet['crypto']['orders'] = quiet['crypto']['orders'][5:6]  # DOT's buy
        a = regime.market_answer(reg, [SPY_2128, BTC_2128], quiet, cats_1440(NOW_2128, account_2128(), quiet, calendar=fed), {},
                                 NOW_2128, account=account_2128())
        self.assertEqual([c['text'] for c in a['clauses']],
                         ['Neutral −6', 'SPY −0.4% (Oct 8)', 'BTC −1.9% (UTC day); 00:10 UTC: 1 buy ≈$71 (provisional)',
                          'Fed speaker 19:00 ET (Fed)'])

    def test_a_crypto_count_from_before_a_process_start_does_not_stand(self):
        since = regime._when(ANALYST_AT_2128)
        # 14:00: 'Crypto plan changed' (14 orders); 18:00 a restart, whose first plan (15 orders) logged nothing; the 20:43
        # read describes the 15; the 21:12 'New plan' row carries 15 too. The 14 had been trusted as the read's count
        logged = {'at': '2026-10-08T14:00:00+00:00', 'kind': 'crypto_plan',
                  'message': 'Crypto plan changed for 2026-10-09T00:10Z: − sell ADA (14 orders)'}
        start = {'at': '2026-10-08T18:00:00+00:00', 'kind': 'system', 'message': 'Bot started (source 1e25c60)'}
        plan = {'at': '2026-10-08T21:12:44+00:00', 'kind': 'plan',
                'message': 'New plan. US session 2026-10-09T10:00: buy 1 IEF, sell 18 VNQ; crypto session: 15 orders'}
        self.assertEqual(regime.crypto_plan_changes([logged, start, plan], since), [])
        self.assertIsNone(regime.analyst_superseded(ANALYST_AT_2128, PLAN_2128, [logged, start, plan], None, []))
        # the same process (no start since the count, or a start before it) keeps the count, as before
        self.assertEqual(regime.crypto_plan_changes([logged, plan], since), ['00:10 UTC: 14 → 15 orders'])
        early = {**start, 'at': '2026-10-08T13:00:00+00:00'}
        self.assertEqual(regime.crypto_plan_changes([early, logged, plan], since), ['00:10 UTC: 14 → 15 orders'])
        # nor a 'from' count logged after a start that followed the read: it is the new process's previous plan
        moved = {'at': '2026-10-08T22:00:00+00:00', 'kind': 'crypto_plan', 'message': 'Crypto plan changed. 15 → 14 orders'}
        self.assertEqual(regime.crypto_plan_changes([moved], since), ['00:10 UTC: 15 → 14 orders'])
        self.assertEqual(regime.crypto_plan_changes([{**start, 'at': '2026-10-08T21:00:00+00:00'}, moved], since), [])
        # another system row is no start
        backup = {**start, 'message': 'Volume backup x to y: 3 files, 1 MB'}
        self.assertEqual(regime.crypto_plan_changes([logged, backup, plan], since), ['00:10 UTC: 14 → 15 orders'])
        # a live read loads the process starts with the planner's events
        with patch('lab.core.activity.recent', return_value=[]) as recent:
            regime._recent_plan_events()
        self.assertEqual(recent.call_args[0][1], {'plan', 'crypto_plan', 'system'})


if __name__ == '__main__':
    unittest.main()
