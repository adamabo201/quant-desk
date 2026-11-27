"""Expert critique round 3, backend slice desk-facts (ranks 2, 5, 6, 13, 18, 19, 26): the facts the Desk and Execution
need to reconcile, served by terminal/service.py from what the jobs already hold. No trading code changes.

The fixture is production's /api/desk at 2026-10-08 14:44 UTC, the US session open (tests/fixtures/
desk_facts_2026-10-08.json, which says what it keeps). Known answers from it:

* the BMY AI short's mandatory 6% stop: 58.58 × 1.06 = 62.0948 (62.09), on $2,009.09, the mark 4.8% below it
  (R3-BB-02: the Desk showed no stop at all);
* the US preview read the unfinished Oct 8 bar, which closes at 16:00 ET = 20:00 UTC (R3-BB-04);
* VNQ's sell of 18 is etf-tsmom-ls flipping 9 → −9, not etf-sma-trend (102 → 102); ETH's sell is the basket's
  640.77 → 0 exit, not crypto-trend's −$6.51 (R3-BB-05);
* the basket's LDO/USD (245.63) and WIF/USD (238.35) targets are not held (R3-PPX-14);
* $49,189.44 cash: $6,984.88 short proceeds, $19,344.64 of etf-sma-trend's capital with GLD and IEF out, and
  $13,846.92 the caps leave uninvested (R3-BB-13);
* intel.big_names (about 55 KB) is the intel job's own; no desk body serves it since 2026-10-24.

No network: netguard refuses it."""
import copy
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

FIXTURE = json.loads((ROOT / 'tests' / 'fixtures' / 'desk_facts_2026-10-08.json').read_text())
FULL_PLAN = json.loads((ROOT / 'tests' / 'fixtures' / 'plan_2026-10-08_full.json').read_text())
IDEAS = FIXTURE['ai_ideas']['ideas']
AI_RULE = 'AI idea stop 6%, checked every 5 minutes from the 09:30 bell to 15 minutes before the close'
AI = {'ai-ideas': {'tier': 'ai', 'targets': {}, 'unit': 'shares'}}  # the journal's live AI sleeve (accounts.sleeves)


def by_symbol(rows):
    return {r['symbol']: r for r in rows}


def full_desk():
    """The full desk payload the fixture's parts make (as ``desk()`` assembles it before ``light_desk``)."""
    return {'at': FIXTURE['at'], 'stop_levels': FIXTURE['stops'], 'plan': copy.deepcopy(FIXTURE['plan']),
            'intel': copy.deepcopy(FIXTURE['intel']),
            'accounts': {'alpaca_strategy': dict(FIXTURE['account']), 'alpaca_positions': copy.deepcopy(FIXTURE['positions']),
                         'sleeves': copy.deepcopy(FIXTURE['sleeves']), 'ai_ideas': copy.deepcopy(FIXTURE['ai_ideas'])}}


def light():
    return service.light_desk(full_desk(), derived={'by_scanner': {}, 'sources': {}})


def index(ideas=IDEAS):
    return by_symbol(service.position_index(FIXTURE['positions'], FIXTURE['stops'], FIXTURE['sleeves'], ideas))


def journal_sleeves(slim):
    """The account job's (journal) sleeves from the served slim ones: dollar targets as ``notional``."""
    return {name: {k: v for k, v in s.items() if k not in ('targets', 'unit', 'nav_basis')}
            | ({'notional': s['targets']} if s.get('unit') == 'usd' else {'shares': s['targets']}) for name, s in slim.items()}


class IdeaStop(unittest.TestCase):
    """R3-BB-02 / R3-TV-03 (rank 2): an open AI idea's mandatory stop is a served stop."""

    def test_the_bmy_short_carries_its_six_percent_stop(self):
        bmy = index()['BMY']
        served = [{k: v for k, v in s.items() if k != 'distance_pct'} for s in bmy['stops']]  # round 4 added distance_pct
        self.assertEqual(served, [{'sleeve': 'ai-ideas', 'level': 62.0948, 'rule': AI_RULE, 'trigger': 'trader_pass',
                                   'share_usd': 2009.09, 'blocked': False, 'side': 'short'}])
        self.assertEqual(round(bmy['stops'][0]['level'], 2), 62.09)  # 58.58 × 1.06, where lab/trading/live.py exits it
        self.assertIsNone(bmy['stop_state'])  # the mark 59.091 is 4.8% below it
        self.assertAlmostEqual(bmy['stops'][0]['distance_pct'], (62.0948 - 59.091) / 59.091, places=6)  # room left, a short
        self.assertEqual(bmy['exit_rule'], AI_RULE)
        self.assertEqual(index(None)['BMY']['stops'], [])  # what was served before: the authoritative [] hid it

    def test_a_position_with_no_stop_still_serves_an_empty_list(self):
        rows = index()
        self.assertEqual((rows['SPY']['stops'], rows['SPY']['stop_state']), ([], None))
        self.assertEqual([s['sleeve'] for s in rows['ETHUSD']['stops']], ['crypto-trend', 'crypto-trend-basket'])  # unchanged

    def idea(self, **kw):
        return {'x': {'id': 'x', 'symbol': 'SPY', 'side': 'long', 'status': 'open', 'venue': 'alpaca', 'shares': 2,
                      'entry_price': 100.0, 'stop_pct': 4.0} | kw}

    def test_a_long_ideas_stop_is_below_its_entry_and_counts_as_near(self):
        row = {'symbol': 'SPY', 'side': 'long', 'current_price': 96.5, 'market_value': 9650.0}
        stops = service.position_stops('SPY', {}, AI, self.idea(), row)
        self.assertEqual([(s['level'], s['trigger'], s['share_usd']) for s in stops], [(96.0, 'trader_pass', 193.0)])  # 2 × 96.5
        self.assertEqual(service.stop_state(row, stops), 'near')  # 0.5% above the stop, checked each pass
        self.assertEqual(service.stop_state({**row, 'current_price': 95.9}, stops), 'through')
        self.assertIsNone(service.stop_state({**row, 'current_price': 98.0}, stops))
        short = service.position_stops('BMY', {}, AI, IDEAS, {'current_price': 61.6, 'side': 'short'})
        self.assertEqual(service.stop_state({'current_price': 61.6, 'side': 'short'}, short), 'near')  # 0.8% below 62.0948

    def test_only_an_open_alpaca_idea_has_a_live_stop(self):
        row = {'symbol': 'SPY', 'current_price': 100.0}
        for kw in ({'status': 'pending'}, {'status': 'exiting'}, {'status': 'closed'}, {'venue': 'kalshi'}, {'stop_pct': None},
                   {'entry_price': None}, {'side': 'flat'}, {'symbol': 'QQQ'}):
            self.assertEqual(service.position_stops('SPY', {}, AI, self.idea(**kw), row), [], kw)
        # review of #722: an idea without a status is one lab/trading/live_ai.py ``refresh_ai_sleeve`` books as pending (an old
        # snapshot-priced record, confirmed from fills first), and no stop is checked on it
        unlabelled = {'x': {k: v for k, v in self.idea()['x'].items() if k != 'status'}}
        self.assertEqual(service.position_stops('SPY', {}, AI, unlabelled, row), [])
        self.assertEqual(len(service.position_stops('SPY', {}, AI, self.idea(), row)), 1)  # the same idea, open
        self.assertEqual(service.position_stops('BMY', FIXTURE['stops'], None, IDEAS), [])  # unknown sleeves: nothing claimed
        self.assertEqual(service.position_stops('SPY', {}, {}, self.idea(), row), [])  # no live AI sleeve, as for any sleeve

    def test_the_share_is_the_ideas_own_shares_not_a_co_held_position(self):
        row = {'symbol': 'SPY', 'current_price': 500.0, 'market_value': 6000.0}  # 12 held, 2 of them the idea's
        self.assertEqual(service.position_stops('SPY', {}, AI, self.idea(), row)[0]['share_usd'], 1000.0)
        self.assertEqual(service.position_stops('SPY', {}, AI, self.idea(shares=None), row)[0]['share_usd'], 6000.0)  # |MV|

    def test_a_co_held_ideas_stop_is_judged_on_the_ideas_own_side(self):
        # review of #722: an AI idea may trade an ETF a strategy sleeve holds the other way (lab/analyst/documents.py admits the
        # OVERVIEW ETFs; lab/trading/live.py nets AI shorts against the other sleeves), so the row's net side is not the idea's
        spy = {'symbol': 'SPY', 'side': 'long', 'qty': 10, 'current_price': 775.94, 'market_value': 7759.4}
        short = {'s': {'id': 's', 'symbol': 'SPY', 'side': 'short', 'status': 'open', 'venue': 'alpaca', 'shares': 1,
                       'entry_price': 770.0, 'stop_pct': 6.0}}
        sleeves = {'etf-sma-trend': {'unit': 'shares', 'targets': {'SPY': 11}}, **AI}
        state = lambda row: service.position_index([row], {}, sleeves, short)[0]
        row = state(spy)
        self.assertEqual([(s['level'], s['side']) for s in row['stops']], [(816.2, 'short')])  # 770 × 1.06, above the mark
        self.assertIsNone(row['stop_state'])  # the mark is 4.9% below the short's stop: not through
        self.assertEqual(state({**spy, 'current_price': 810.0})['stop_state'], 'near')  # 0.8% below it
        self.assertEqual(state({**spy, 'current_price': 830.0})['stop_state'], 'through')  # above the short's stop
        ief = {'symbol': 'IEF', 'side': 'short', 'qty': -17, 'current_price': 96.5, 'market_value': -1640.5}
        long = {'l': {'id': 'l', 'symbol': 'IEF', 'side': 'long', 'status': 'open', 'venue': 'alpaca', 'shares': 5,
                      'entry_price': 96.0, 'stop_pct': 3.0}}
        sleeves = {'etf-tsmom-ls': {'unit': 'shares', 'targets': {'IEF': -22}}, **AI}
        state = lambda row: service.position_index([row], {}, sleeves, long)[0]
        row = state(ief)
        self.assertEqual([(s['level'], s['side']) for s in row['stops']], [(93.12, 'long')])  # 96 × 0.97, below the mark
        self.assertIsNone(row['stop_state'])  # 3.5% above the long's stop: not through
        self.assertEqual(state({**ief, 'current_price': 93.9})['stop_state'], 'near')
        self.assertEqual(state({**ief, 'current_price': 93.0})['stop_state'], 'through')  # below the long's stop

    def test_a_sleeve_stop_is_a_long_stop_and_a_stop_without_a_side_takes_the_rows(self):
        stops = {'crypto-trend': {'BTC/USD': {'stop': 90.0, 'rule': 'x, checked every minute', 'blocked': False}}}
        served = service.position_stops('BTCUSD', stops, {'crypto-trend': {}})
        self.assertEqual([s['side'] for s in served], ['long'])  # lab/trading/exits.py's overlay is long only: it sells
        row = {'current_price': 91.0, 'side': 'short'}  # a row side the stop does not share: its own side decides
        self.assertIsNone(service.stop_state(row, served))  # 1.1% above a long stop: neither through nor near
        bare = [{k: v for k, v in served[0].items() if k != 'side'}]  # a stop without a side (a saved payload)
        self.assertEqual(service.stop_state(row, bare), 'through')  # takes the row's: a short above its stop

    def test_sleeve_stops_lead_by_trigger(self):
        stops = {'crypto-trend-basket': {'SPY': {'stop': 90.0, 'rule': 'x, checked at the daily close', 'blocked': False}},
                 'crypto-trend': {'SPY': {'stop': 91.0, 'rule': 'x, checked every minute', 'blocked': False}}}
        sleeves = {'crypto-trend': {}, 'crypto-trend-basket': {}, **AI}
        self.assertEqual([s['trigger'] for s in service.position_stops('SPY', stops, sleeves, self.idea(), {'current_price': 100.0})],
                         ['intraday', 'trader_pass', 'daily_close'])


class UsBar(unittest.TestCase):
    """R3-BB-04 / R3-TV-05 (rank 6): the ETF preview on today's unfinished US bar reads provisional."""

    def bar(self, at, computed_at=None, through='2026-10-08'):
        plan = {'at': computed_at, 'value': {'computed_at': computed_at, 'orders': [],
                                             'sleeves': {'a': {'data_through': through}, 'b': {'data_through': '2026-01-02'}}}}
        return service.slim_plan(plan, {}, at)['value']['bar']

    def test_the_fixtures_preview_read_the_unfinished_oct_8_bar(self):
        bar = service.slim_plan(FIXTURE['plan'], {}, FIXTURE['at'])['value']['bar']
        self.assertEqual(bar, {'data_through': '2026-10-08', 'closes_at': '2026-10-08T20:00:00Z', 'complete': False})

    def test_complete_after_the_close_only_for_a_plan_computed_after_it(self):
        self.assertTrue(self.bar('2026-10-08T20:30:00Z', '2026-10-08T20:05:00+00:00')['complete'])
        self.assertFalse(self.bar('2026-10-08T20:30:00Z', '2026-10-08T14:39:43+00:00')['complete'])  # computed in the session
        self.assertFalse(self.bar('2026-10-08T19:59:59Z')['complete'])  # no computed time: the response time

    def test_the_close_follows_the_nyse_calendar(self):
        self.assertEqual(self.bar('2026-11-27T19:00:00Z', through='2026-11-27')['closes_at'], '2026-11-27T18:00:00Z')  # 13:00 EST
        self.assertEqual(self.bar('2026-11-30T19:00:00Z', through='2026-11-30')['closes_at'], '2026-11-30T21:00:00Z')  # 16:00 EST
        self.assertEqual(self.bar('2028-01-05T22:00:00Z', through='2028-01-05'),
                         {'data_through': '2028-01-05', 'closes_at': None, 'complete': None})  # beyond the calendar: unknown
        self.assertEqual(self.bar('2026-11-26T22:00:00Z', through='2026-11-26')['closes_at'], None)  # Thanksgiving: no session

    def test_no_readable_bar_is_null(self):
        self.assertIsNone(service.us_bar({'a': {'data_through': None}, 'b': 'x'}, datetime.now(timezone.utc)))
        self.assertIsNone(service.slim_plan({'value': {'computed_at': None}}, {}, FIXTURE['at'])['value']['bar'])


class Drivers(unittest.TestCase):
    """R3-BB-05 / R3-TV-02 / R3-PPX-01 (rank 5): which sleeve's target each planned order changes. #840: with the
    positions, a ``drift`` row (the broker's holding against the sleeves' targets) makes the deltas sum to the order."""

    def orders(self, sleeves=FIXTURE['sleeves'], positions=None):
        v = service.slim_plan(FIXTURE['plan'], {}, FIXTURE['at'], sleeves, positions)['value']
        return v['orders'], v['crypto']['orders']

    def test_the_fixtures_orders_name_the_sleeve_that_moves(self):
        us, crypto = self.orders()
        orders = by_symbol(us + crypto)
        self.assertEqual(orders['VNQ']['drivers'], [
            {'sleeve': 'etf-tsmom-ls', 'held': 9, 'planned': -9, 'delta': -18, 'unit': 'shares'},
            {'sleeve': 'etf-sma-trend', 'held': 102, 'planned': 102, 'delta': 0, 'unit': 'shares'}])
        self.assertEqual(orders['ETH/USD']['drivers'], [
            {'sleeve': 'crypto-trend-basket', 'held': 640.77, 'planned': 0, 'delta': -640.77, 'unit': 'usd'},
            {'sleeve': 'crypto-trend', 'held': 4859.51, 'planned': 4853.0, 'delta': -6.51, 'unit': 'usd'}])
        self.assertEqual(orders['SOL/USD']['drivers'], [
            {'sleeve': 'crypto-trend-basket', 'held': 438.49, 'planned': 0, 'delta': -438.49, 'unit': 'usd'}])
        self.assertEqual(len(us + crypto), len(FIXTURE['plan']['value']['orders']) + len(FIXTURE['plan']['value']['crypto']['orders']))
        self.assertTrue(all(o['drivers'] for o in us + crypto))
        self.assertFalse([o for o in us + crypto if any(d['sleeve'] == 'drift' for d in o['drivers'])])  # no positions: no drift claimed

    def test_with_the_positions_a_drift_row_makes_the_deltas_sum_to_the_order(self):
        # #840: VNQ's 111 shares are the sleeves' 102 + 9 exactly (no drift row); ETH's $5,397.60 is $102.68 under the
        # sleeves' $5,500.28, so the basket's exit sells that much less; SOL likewise. Σ delta = Σ planned − broker.
        us, crypto = self.orders(positions=FIXTURE['positions'])
        orders = by_symbol(us + crypto)
        self.assertEqual([d['sleeve'] for d in orders['VNQ']['drivers']], ['etf-tsmom-ls', 'etf-sma-trend'])
        self.assertEqual(orders['ETH/USD']['drivers'], [
            {'sleeve': 'crypto-trend-basket', 'held': 640.77, 'planned': 0, 'delta': -640.77, 'unit': 'usd'},
            {'sleeve': 'drift', 'held': 5397.6, 'planned': 5500.28, 'delta': 102.68, 'unit': 'usd'},
            {'sleeve': 'crypto-trend', 'held': 4859.51, 'planned': 4853.0, 'delta': -6.51, 'unit': 'usd'}])
        self.assertAlmostEqual(sum(d['delta'] for d in orders['ETH/USD']['drivers']), 4853.0 - 5397.598303, places=2)
        self.assertEqual(orders['SOL/USD']['drivers'][1], {'sleeve': 'drift', 'held': 416.1, 'planned': 438.49, 'delta': 22.39, 'unit': 'usd'})
        self.assertAlmostEqual(sum(d['delta'] for d in orders['SOL/USD']['drivers']), -416.102826, places=2)
        self.assertEqual(light()['plan']['value']['crypto']['orders'][5]['drivers'][1]['sleeve'], 'drift')  # /api/desk serves it
        self.assertNotIn('drivers', FIXTURE['plan']['value']['crypto']['orders'][5])  # the job's plan is not changed

    def test_the_btc_sell_of_2026_10_13_sums_with_its_drift_row(self):
        # the product critic's case (#840): one planned order, a BTC sell of 0.001021, explained as crypto-trend
        # +$3.34 while the broker held $5,168 against the sleeve's $5,052.12: the drift row is the missing driver
        order = {'symbol': 'BTC/USD', 'side': 'sell', 'qty': '0.001021', 'sleeves': [{'name': 'crypto-trend', 'target': 5055.46, 'unit': 'usd'}]}
        sleeves = {'crypto-trend': {'targets': {'BTC/USD': 5052.12}, 'unit': 'usd'}}
        positions = [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': 0.001021 + 5052.12 / 110225.27,
                      'market_value': 5168.0, 'current_price': 110225.27}]
        drivers = service.order_drivers(order, sleeves, positions, crypto=True)
        self.assertEqual(drivers, [{'sleeve': 'drift', 'held': 5168.0, 'planned': 5052.12, 'delta': -115.88, 'unit': 'usd'},
                                   {'sleeve': 'crypto-trend', 'held': 5052.12, 'planned': 5055.46, 'delta': 3.34, 'unit': 'usd'}])
        self.assertAlmostEqual(sum(d['delta'] for d in drivers), -0.001021 * 110225.27, places=2)  # the sell, to the cent
        self.assertEqual(service.order_drivers(order, sleeves, None, crypto=True), drivers[1:])  # no positions: no drift row
        self.assertEqual(service.order_drivers(order, sleeves, [], crypto=True)[0]['delta'], 5052.12)  # held nowhere: all drift
        self.assertIsNone(service.order_drivers(order, None, positions, crypto=True))

    def test_why_and_sleeves_are_as_the_preview_wrote_them(self):
        us, crypto = self.orders()
        saved = by_symbol(FIXTURE['plan']['value']['orders'] + FIXTURE['plan']['value']['crypto']['orders'])
        for o in us + crypto:
            self.assertEqual((o['why'], o['sleeves']), (saved[o['symbol']]['why'], saved[o['symbol']]['sleeves']))
        self.assertNotIn('drivers', FIXTURE['plan']['value']['orders'][0])  # the job's plan is not changed

    def test_without_the_sleeves_no_driver_is_claimed(self):
        us, crypto = self.orders(None)
        self.assertFalse([o for o in us + crypto if 'drivers' in o])

    def test_a_new_sleeve_holds_nothing(self):
        order = {'symbol': 'QQQ', 'sleeves': [{'name': 'etf-tsmom-ls', 'target': 3, 'unit': 'shares'}]}
        self.assertEqual(service.order_drivers(order, FIXTURE['sleeves']),
                         [{'sleeve': 'etf-tsmom-ls', 'held': 0, 'planned': 3, 'delta': 3, 'unit': 'shares'}])


class Unfilled(unittest.TestCase):
    """R3-PPX-14 (rank 19): journal targets the broker does not hold."""

    def test_the_baskets_ldo_and_wif_are_unfilled_and_no_other_target(self):
        sleeves = light()['accounts']['sleeves']
        self.assertEqual(sleeves['crypto-trend-basket']['unfilled'],
                         [{'symbol': 'LDO/USD', 'target': 245.63}, {'symbol': 'WIF/USD', 'target': 238.35}])
        self.assertEqual({n: s['unfilled'] for n, s in sleeves.items() if n != 'crypto-trend-basket'},
                         {'crypto-trend': [], 'etf-sma-trend': [], 'ai-ideas': [], 'etf-tsmom-ls': []})
        self.assertNotIn('unfilled', FIXTURE['sleeves']['crypto-trend-basket'])  # the input is not changed

    def test_a_netted_symbol_is_not_unfilled(self):
        sleeves = {'a': {'targets': {'XLE': 5}}, 'b': {'targets': {'XLE': -5, 'XLF': 3}}}
        out = service.sleeves_unfilled(sleeves, [])
        self.assertEqual((out['a']['unfilled'], out['b']['unfilled']), ([], [{'symbol': 'XLF', 'target': 3}]))

    def test_a_read_that_is_not_current_serves_no_unfilled(self):
        full = full_desk()
        full['accounts']['alpaca_strategy'] = {'status': 'failed', 'error': 'x', 'failed_at': FIXTURE['at']}
        out = service.light_desk(full, derived={'by_scanner': {}, 'sources': {}})
        self.assertFalse([n for n, s in out['accounts']['sleeves'].items() if 'unfilled' in s])
        self.assertNotIn('cash_parts', out['accounts']['alpaca_strategy'])


class CashParts(unittest.TestCase):
    """R3-BB-13 / R3-TV-12 / R3-PPX-04 (rank 13): the cash, split into what is computed and the rest."""

    def test_the_fixtures_cash_splits_exactly(self):
        parts = light()['accounts']['alpaca_strategy']['cash_parts']
        self.assertEqual(parts['short_proceeds'], 6984.88)
        out = {r['sleeve']: r for r in parts['sleeves_out']}
        self.assertEqual(out['etf-sma-trend'], {'sleeve': 'etf-sma-trend', 'usd': 19344.64, 'symbols': ['GLD', 'IEF']})
        self.assertEqual(parts['caps_usd'], 13846.92)  # 14% of $98,906.55
        exact = (Decimal(repr(parts['short_proceeds'])) + sum(Decimal(repr(r['usd'])) for r in parts['sleeves_out'])
                 + Decimal(repr(parts['caps_usd'])) + Decimal(repr(parts['ai_cash_usd'])) + Decimal(repr(parts['unbudgeted_usd']))
                 + Decimal(repr(parts['residual'])))
        self.assertEqual(exact, Decimal(repr(FIXTURE['account']['cash'])))  # what JSON carries adds up to the cent
        self.assertEqual(out['crypto-trend-basket']['usd'], 1905.42)  # capital 9,905.04 less 7,999.62 of dollar targets

    def test_no_part_names_a_cause_it_did_not_compute(self):
        parts = light()['accounts']['alpaca_strategy']['cash_parts']
        self.assertEqual(sorted(r['sleeve'] for r in parts['sleeves_out']), ['crypto-trend-basket', 'etf-sma-trend'])  # no short sleeve
        self.assertIn('not attributed to any cause', parts['note'])
        bare = service.cash_parts(FIXTURE['account'], FIXTURE['positions'], FIXTURE['sleeves'], None)  # no preview
        self.assertEqual((bare['sleeves_out'], bare['caps_usd'], bare['unbudgeted_usd']), ([], None, None))
        self.assertEqual(bare['residual'], round(FIXTURE['account']['cash'] - 6984.88 - bare['ai_cash_usd'], 2))
        marks = [p for p in FIXTURE['positions'] if p['symbol'] != 'VNQ']  # a target without a mark: the sleeve is left out
        self.assertNotIn('etf-sma-trend', [r['sleeve'] for r in service.sleeves_out(FIXTURE['sleeves'], marks, FIXTURE['plan']['value'])])

    def test_a_failed_or_unknown_read_has_no_parts(self):
        self.assertIsNone(service.cash_parts({'status': 'failed', 'error': 'x'}, [], {}, None))
        self.assertIsNone(service.cash_parts({**FIXTURE['account'], 'cash': None}, [], {}, None))
        self.assertIsNone(service.cash_parts(None, [], {}, None))


class RuleLevels(unittest.TestCase):
    """R3-TV-08 (rank 18): the chart's rule levels stay in the slim plan."""

    def test_vnq_exit_below_is_served_for_etf_sma_trend(self):
        v = service.slim_plan(FULL_PLAN, {}, FULL_PLAN['at'])['value']
        vnq = v['sleeves']['etf-sma-trend']['explain']['VNQ']
        self.assertEqual(vnq, {'close': 88.69, 'sma': 94.0593, 'sma_window': 150, 'exit_below': 92.1781, 'enter_above': 95.9405})
        self.assertEqual(v['sleeves']['etf-tsmom-ls']['explain']['VNQ'], {'close': 88.69, 'momentum': -0.0203, 'lookback': 126})
        self.assertEqual(v['crypto']['sleeves']['crypto-trend']['explain']['BTC/USD'], {'close': 83130.0, 'momentum': 0.3204, 'lookback': 112})
        self.assertIn('signal', FULL_PLAN['value']['sleeves']['etf-sma-trend']['explain']['VNQ'])  # the input keeps the rest


class CoreView(unittest.TestCase):
    """R3-BB-15 / R3-PPX-19 (rank 26): /api/desk?view=core leaves out what no page reads; the default body is unchanged.
    Since 2026-10-24 neither body serves intel.big_names (the job's 100-row table nothing reads)."""

    def test_core_is_the_default_without_what_no_page_reads(self):
        default = light()
        core = service.desk_core(default)
        self.assertIn('big_names', FIXTURE['intel'])  # the job builds it
        self.assertNotIn('big_names', default['intel'])  # no body serves it
        expected = copy.deepcopy(default)
        for path in service.DESK_CORE_DROPS:  # the core drops what no page reads
            parent = expected
            for key in path[:-1]:
                parent = parent.get(key) if isinstance(parent, dict) else None
            if isinstance(parent, dict):
                parent.pop(path[-1], None)
        self.assertEqual(core, expected)  # every other key, and value, as served
        self.assertNotIn('closed', core['accounts']['ai_ideas'])  # the raw book's closed ideas: ai_ideas.closed serves them
        self.assertIn('ideas', core['accounts']['ai_ideas'])
        self.assertLess(len(json.dumps(default, default=str)), 500_000)  # the body the routines read, without the table

    def test_a_bad_view_is_refused(self):
        for query, error in (('view=full', 'bad_view'), ('view=core&view=core', 'bad_query'), ('x=1', 'bad_query')):
            self.assertEqual(service.api_desk(query, lambda: {'intel': {}}), (400, {'error': error}), query)
        self.assertEqual(service.api_desk('view=core', lambda: {'intel': {'overview': [1], 'counts': {}}, 'at': 'x'}),
                         (200, {'intel': {'counts': {}}, 'at': 'x'}))
        self.assertEqual(service.desk_core({'intel': None}), {'intel': None})

    def test_a_saved_desk_is_served_in_both_views(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'desk.json').write_text(json.dumps(full_desk()))
            code, default = service.fixture_response(Path(tmp), '/api/desk', '')
            core_code, core = service.fixture_response(Path(tmp), '/api/desk', 'view=core')
            self.assertEqual(service.fixture_response(Path(tmp), '/api/desk', 'view=all'), (400, {'error': 'bad_view'}))
        self.assertEqual((code, core_code, 'big_names' in default['intel'], 'big_names' in core['intel']), (200, 200, False, False))
        self.assertEqual(core, service.desk_core(default))


class Desk(_Service):
    """The facts through ``desk()``, built from the account and preview jobs' values as production holds them."""

    def setUp(self):
        super().setUp()
        value = {'account': FIXTURE['account'], 'positions': FIXTURE['positions'], 'stops': FIXTURE['stops'],
                 'sleeves': journal_sleeves(FIXTURE['sleeves']), 'ai_ideas': FIXTURE['ai_ideas'], 'orders': [], 'configured': True}
        scheduler.JOBS['account'].update(value=value, at=FIXTURE['at'], error=None)
        scheduler.JOBS['preview'].update(value=FIXTURE['plan']['value'], at=FIXTURE['plan']['at'], error=None)
        scheduler.JOBS['intel'].update(value=FIXTURE['intel'], at=FIXTURE['at'], error=None)

    def test_the_desk_serves_the_facts(self):
        desk = service.desk()
        acc = desk['accounts']
        self.assertEqual([(s['sleeve'], s['level'], s['share_usd']) for s in by_symbol(acc['positions_index'])['BMY']['stops']],
                         [('ai-ideas', 62.0948, 2009.09)])
        self.assertEqual(desk['plan']['value']['bar']['closes_at'], '2026-10-08T20:00:00Z')
        self.assertEqual(by_symbol(desk['plan']['value']['orders'])['VNQ']['drivers'][0]['sleeve'], 'etf-tsmom-ls')
        self.assertEqual([u['symbol'] for u in acc['sleeves']['crypto-trend-basket']['unfilled']], ['LDO/USD', 'WIF/USD'])
        self.assertEqual(acc['alpaca_strategy']['cash_parts']['short_proceeds'], 6984.88)
        self.assertNotIn('big_names', desk['intel'])

    def test_core_through_the_route_function(self):
        code, core = service.api_desk('view=core')
        self.assertEqual(code, 200)
        self.assertNotIn('overview', core['intel'])
        self.assertEqual(set(core) | {'short_costs'}, set(service.desk()))  # the one top-level core drop

    def test_book_risk_is_the_risk_jobs_value_or_null(self):
        without = {k: v for k, v in scheduler.JOBS.items() if k != 'risk'}  # as before the book-risk-job slice adds the job
        with patch.dict(scheduler.JOBS, without, clear=True):
            desk = service.desk()
        self.assertIn('risk', desk['book'])
        self.assertIsNone(desk['book']['risk'])
        job = {'value': {'var_95': 1234.5}, 'at': '2026-10-08T14:40:00+00:00', 'error': None, 'ok_at': '2026-10-08T14:40:00+00:00'}
        with patch.dict(scheduler.JOBS, {'risk': job}):
            self.assertEqual(service.desk()['book']['risk'],
                             {'var_95': 1234.5, 'status': 'current', 'ok_at': '2026-10-08T14:40:00+00:00'})
        with patch.dict(scheduler.JOBS, {'risk': {**job, 'value': None}}):
            self.assertIsNone(service.desk()['book']['risk'])  # no value yet
        self.assertEqual(service.book_risk({'risk': {**job, 'value': [1]}}),
                         {'value': [1], 'status': 'current', 'ok_at': '2026-10-08T14:40:00+00:00'})

    def test_a_failed_or_restored_risk_job_never_reads_as_current(self):
        # review of #722: run_job keeps the last good value on a failure and records only ``at`` and ``error``, and a
        # warm restart restores a value no run of this process made; neither is served as a current risk view (#129)
        good = {'value': {'var_95': 1234.5}, 'at': '2026-10-08T14:40:00+00:00', 'error': None, 'ok_at': '2026-10-08T14:40:00+00:00'}
        failed = {**good, 'at': '2026-10-08T15:10:00+00:00', 'error': 'ReadFailed:\n  positions -> HTTP 500'}
        self.assertEqual(service.book_risk({'risk': failed}),
                         {'status': 'failed', 'error': 'ReadFailed: positions -> HTTP 500', 'failed_at': '2026-10-08T15:10:00+00:00',
                          'ok_at': '2026-10-08T14:40:00+00:00'})  # the last good figures are not served as now
        self.assertEqual(service.book_risk({'risk': {**failed, 'value': None, 'ok_at': None}})['ok_at'], None)  # never good
        with patch.dict(scheduler.JOBS, {'risk': failed}):
            self.assertEqual(service.desk()['book']['risk']['status'], 'failed')
        restored = {'value': {'var_95': 1000.0}, 'at': None, 'error': None, 'ok_at': None,
                    'restored': {'ok_at': '2026-10-08T13:00:00+00:00', 'source': 'abc1234', 'at': '2026-10-08T14:00:00+00:00'}}
        self.assertEqual(service.book_risk({'risk': restored}),
                         {'var_95': 1000.0, 'status': 'restored', 'ok_at': '2026-10-08T13:00:00+00:00',
                          'restored': {'ok_at': '2026-10-08T13:00:00+00:00', 'source': 'abc1234', 'at': '2026-10-08T14:00:00+00:00'}})
        self.assertEqual(service.book_risk({'risk': {**good, 'restored': None}})['status'], 'current')  # a run replaced it

    def test_a_restored_then_failed_risk_job_serves_the_restored_ok_at(self):
        # #735 (review of #722): a warm restore is no run, so the record's own ``ok_at`` stays null (scheduler.py
        # ``restore_warm``), and a failed first run keeps it null; the last good value's time is ``restored.ok_at``
        restored = {'value': {'var_95': 1000.0}, 'at': '2026-10-08T14:05:00+00:00', 'error': 'StillRunning: x', 'ok_at': None,
                    'restored': {'ok_at': '2026-10-08T13:00:00+00:00', 'source': 'abc1234', 'at': '2026-10-08T14:00:00+00:00'}}
        self.assertEqual(service.book_risk({'risk': restored}),
                         {'status': 'failed', 'error': 'StillRunning: x', 'failed_at': '2026-10-08T14:05:00+00:00',
                          'ok_at': '2026-10-08T13:00:00+00:00'})
        later = {**restored, 'ok_at': '2026-10-08T14:02:00+00:00'}  # a run of this process succeeded, then one failed
        self.assertEqual(service.book_risk({'risk': later})['ok_at'], '2026-10-08T14:02:00+00:00')
        self.assertIsNone(service.book_risk({'risk': {**restored, 'restored': {'source': 'abc1234'}}})['ok_at'])  # no time known


if __name__ == '__main__':
    unittest.main()
