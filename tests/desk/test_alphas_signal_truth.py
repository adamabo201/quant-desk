"""``alphas[]`` says what each sleeve holds against what its signal says now (critic round 2, ranks 2, 13 and 14).

The plan fixture (``tests/fixtures/plan_2026-10-08_full.json``) is the 2026-10-08 07:41 UTC full preview plan as
/api/detail?kind=plan served it, verbatim for the four sleeves (weights, shares or notional, ``stopped`` and ``explain``
with its own rebalance dates) and the AI ideas, without the orders, equity, allocation and limits. The desk side (the
sleeves' NAV and peak, the AI ideas' book, the positions and the two Kalshi scorecards) is the 06:40 UTC /api/desk.

Critic round 3 (rank 1): ``held_*`` is now what the sleeve holds (the journal's targets, ``accounts.sleeves[s].targets``,
checked against the Alpaca positions) and the plan's books are ``planned_*``. That 07:41 morning was not an ETF rebalance
day, so the ETF sleeves' planned holdings equal their journal; the journal targets and the position symbols are the
06:44 UTC /api/desk capture (critic round 2). tests/desk/test_alphas_held_planned.py has the 14:44 UTC rebalance-eve answers.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.trading import live
from lab.desk import alphas

NOW = datetime(2026, 10, 8, 7, 44, tzinfo=timezone.utc)
PLAN = json.loads((Path(__file__).parents[1] / 'fixtures' / 'plan_2026-10-08_full.json').read_text())
PLAN_AT = PLAN['value']['computed_at']  # '2026-10-08T07:41:37.875675+00:00'
ETF_NEXT = '2026-10-14'  # explain's own estimates in the real plan, passed through, never recomputed here
CRYPTO_NEXT = '2026-10-15'


def mom(close, m):
    return {'close': close, 'momentum': m, 'lookback': 126, 'side': 'long' if m > 0 else 'short' if m < 0 else 'flat'}


# ``targets``: the journal after each sleeve's last executed session, as accounts.sleeves served it at 06:44 UTC
SLEEVES = {
    'crypto-trend': {'tier': 'incubation', 'kind': 'crypto', 'capital': 9905.038, 'nav': 0.9742544897177373, 'peak': 1.0216304264905494,
                     'updated': '2026-10-08T00:10:24.387538+00:00', 'unit': 'usd', 'nav_basis': 'model',
                     'targets': {'BTC/USD': 5045.53, 'ETH/USD': 4859.51}},
    'crypto-trend-basket': {'tier': 'incubation', 'kind': 'crypto', 'capital': 9905.038, 'nav': 0.9690864930232524, 'peak': 1.021243277928667,
                            'updated': '2026-10-08T00:10:24.387538+00:00', 'unit': 'usd', 'nav_basis': 'model',
                            'targets': {'AAVE/USD': 332.71, 'ADA/USD': 355.86, 'ARB/USD': 143.5, 'AVAX/USD': 248.94, 'BAT/USD': 346.16,
                                        'BCH/USD': 222.63, 'BONK/USD': 275.36, 'BTC/USD': 665.29, 'CRV/USD': 346.35, 'DOGE/USD': 345.11,
                                        'DOT/USD': 254.7, 'ETH/USD': 640.77, 'FIL/USD': 235.24, 'LDO/USD': 245.63, 'LTC/USD': 357.56,
                                        'PEPE/USD': 259.63, 'RENDER/USD': 336.41, 'SHIB/USD': 400.82, 'SOL/USD': 438.49, 'SUSHI/USD': 194.48,
                                        'WIF/USD': 238.35, 'XRP/USD': 381.98, 'XTZ/USD': 228.43, 'YFI/USD': 505.22}},
    'etf-sma-trend': {'capital': 55509.2104, 'nav': 0.9973633143113207, 'peak': 1.0, 'updated': '2026-10-07T14:00:44.023147+00:00',
                      'unit': 'shares', 'nav_basis': 'model', 'targets': {'SPY': 11, 'EFA': 88, 'DBC': 285, 'VNQ': 102}},
    'ai-ideas': {'tier': 'ai', 'capital': 4951.9295, 'updated': '2026-10-07T19:33:09.723610+00:00', 'unit': 'shares', 'targets': {'BMY': -34}},
    'etf-tsmom-ls': {'capital': 9912.359, 'nav': 1.0049813603684823, 'peak': 1.00540683199654, 'updated': '2026-10-07T14:00:44.023147+00:00',
                     'unit': 'shares', 'nav_basis': 'model',
                     'targets': {'SPY': 1, 'IWM': 2, 'EFA': 7, 'EEM': 6, 'TLT': -13, 'IEF': -22, 'LQD': -16, 'GLD': -1, 'DBC': 15, 'VNQ': 9}}}
# the Alpaca positions at 06:43 UTC (symbol and quantity: all leanings read of them); LDO and WIF are not held
POSITIONS = [{'symbol': sym, 'qty': q} for sym, q in (
    ('AAVEUSD', 1.952044393), ('ADAUSD', 1377.527816161), ('ARBUSD', 594.414144619), ('AVAXUSD', 23.603917514), ('BATUSD', 3281.733743816),
    ('BCHUSD', 0.642955324), ('BMY', -34.0), ('BONKUSD', 64956124.47145877), ('BTCUSD', 0.068614818), ('CRVUSD', 966.853582597), ('DBC', 300.0),
    ('DOGEUSD', 3492.053551292), ('DOTUSD', 217.999735822), ('EEM', 6.0), ('EFA', 95.0), ('ETHUSD', 2.137628831), ('FILUSD', 219.634706171),
    ('GLD', -1.0), ('IEF', -22.0), ('IWM', 2.0), ('LQD', -16.0), ('LTCUSD', 4.958505657), ('PEPEUSD', 61034510.94669817),
    ('RENDERUSD', 168.329672374), ('SHIBUSD', 73785930.57873487), ('SOLUSD', 3.708746611), ('SPY', 12.0), ('SUSHIUSD', 746.495098038),
    ('TLT', -13.0), ('VNQ', 111.0), ('XRPUSD', 267.631679787), ('XTZUSD', 665.52604036), ('YFIUSD', 0.201533957))]
ACCOUNT = {'status': 'current', 'asOf': '2026-10-08T06:43:08.982093+00:00'}
CRYPTO_SESSION = PLAN['value']['crypto']['session_at']  # '2026-10-09T00:10:00+00:00'

AI_BOOK = {'realized_before': 0.0,
           'ideas': {'bmy-pipeline-downgrade-short': {'symbol': 'BMY', 'side': 'short', 'status': 'open', 'shares': 34, 'entry_price': 58.58}},
           'closed': [{'id': 'msft-copilot-drift', 'symbol': 'MSFT', 'side': 'long', 'status': 'closed', 'gross_pnl': 28.92, 'costs': 3.13,
                       'pnl': 25.79, 'exited_at': '2026-10-05T15:17:09+00:00'}]}
CARDS = {'crypto_fair': {'resolved': 7160, 'events': 1201, 'pending': 0, 'total_pnl': -34.85579999999998, 'mean_pnl': -0.004868128491620109,
                         't_stat': -0.87906058159614, 'status': 'inconclusive', 'unit': 'USD per contract'},
         'asset_fair': {'resolved': 2360, 'events': 146, 'pending': 31, 'total_pnl': -142.62, 'mean_pnl': -0.06043220338983051,
                        't_stat': -4.0895369972985405, 'status': 'failing', 'unit': 'USD per contract'}}
# book.holdings rows: the BMY short is the AI sleeve's only open position (unrealized −38.08 on the account)
ITEMS = [{'venue': 'alpaca', 'alpha': 'ai-ideas', 'symbol': 'BMY', 'underlying': 'US equity', 'instrument': 'shares', 'usd': -2029.8,
          'pnl': -38.08, 'day_pnl': 0.0}]
SPECS = {'crypto-trend': {'tier': 'incubation', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'},
         'crypto-trend-basket': {'tier': 'incubation', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'},
         'etf-sma-trend': {'tier': 'promoted', 'allocation': 0.56, 'kill': -0.2, 'kill_basis': 'rule'},
         'etf-tsmom-ls': {'tier': 'promoted', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'}}
# the leaderboard rows' selected configs (lab/results/leaderboard.json, 2026-10-08)
ROWS = [{'experiment': 'etf-sma-trend', 'strategy': 'sma_trend', 'verdict': 'PASS', 'selected': {'band': 0.02, 'rebalance': 21, 'window': 150}},
        {'experiment': 'etf-tsmom-ls', 'strategy': 'tsmom_ls', 'verdict': 'PASS',
         'selected': {'target_vol': 0.1, 'max_gross': 1.0, 'lookback': 126, 'rebalance': 5}},
        {'experiment': 'crypto-trend', 'strategy': 'crypto_trend', 'verdict': 'INCUBATE', 'selected': {'lookback': 112, 'rebalance': 14, 'target_vol': 0.4}},
        {'experiment': 'crypto-trend-basket', 'strategy': 'crypto_trend_basket', 'verdict': 'INCUBATE',
         'selected': {'vol_window': 30, 'min_history': 90, 'band': 0.0, 'rebalance': 7, 'window': 50}}]


def build(items=ITEMS, accounts=None, **kw):
    """``stops`` (keyword): the trader's stop state as the account job serves it (``live.stop_levels``); by default
    served with no coin blocked from an earlier stop (``{}``); ``stops=None``: not served."""
    kw.setdefault('stops', {})
    full = {'accounts': {'sleeves': SLEEVES, 'ai_ideas': AI_BOOK, 'alpaca_positions': POSITIONS, 'alpaca_strategy': ACCOUNT, **(accounts or {})},
            'plan': PLAN, 'scorecards': CARDS, 'hedge_job': None}
    return {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW, **kw)}


def lean(out, sleeve, asset):
    return next(x for x in out[sleeve]['leanings'] if x['asset'] == asset)


class SleeveSignalTruthTests(unittest.TestCase):
    """Rank 2: VNQ ($9.8k, the largest holding) is held long against both sleeves' signals."""

    def setUp(self):
        self.out = build()

    def test_vnq_is_held_long_by_the_sma_sleeve_while_its_signal_is_out_and_exits_at_explains_rebalance(self):
        v = lean(self.out, 'etf-sma-trend', 'VNQ')
        self.assertEqual((v['signal'], v['held_side'], v['held_qty'], v['held_unit'], v['held_basis'], v['pending']),
                         ('out', 'long', 102, 'shares', 'journal', 'exit'))
        self.assertEqual((v['planned_side'], v['planned_qty'], v['pending_at']), ('long', 102, ETF_NEXT))  # the target holds until the rebalance
        self.assertEqual((v['rebalance'], v['next_rebalance'], v['next_rebalance_note'], v['band']), (21, ETF_NEXT, None, 0.02))

    def test_vnq_is_held_long_by_the_momentum_sleeve_while_its_signal_is_short(self):
        # not a rebalance morning: the plan keeps the long, and the signal's short acts at the next rebalance (no date served)
        v = lean(self.out, 'etf-tsmom-ls', 'VNQ')
        self.assertEqual((v['signal'], v['held_side'], v['held_qty'], v['planned_qty'], v['pending'], v['pending_at']),
                         ('short', 'long', 9, 9, 'flip', None))
        self.assertEqual((v['rebalance'], v['next_rebalance'], v['band']), (5, None, None))  # explain serves no date: never estimated here
        self.assertIsInstance(v['next_rebalance_note'], str)
        self.assertIn('5', v['next_rebalance_note'])

    def test_a_long_signal_with_no_whole_share_is_below_one_share(self):
        # critic round 3, rank 30: a 5.5% weight of $9.9k is less than one QQQ share; 'unfilled' now means a journal
        # target the broker does not hold
        q = lean(self.out, 'etf-tsmom-ls', 'QQQ')
        self.assertEqual((q['signal'], q['held_qty'], q['held_side'], q['planned_qty'], q['pending'], q['in']),
                         ('long', 0, None, 0, 'below_one_share', True))

    def test_efa_is_in_and_held(self):
        e = lean(self.out, 'etf-sma-trend', 'EFA')
        self.assertEqual((e['signal'], e['held_side'], e['held_qty'], e['pending'], e['in']), ('in', 'long', 88, None, True))
        t = lean(self.out, 'etf-tsmom-ls', 'EFA')
        self.assertEqual((t['signal'], t['held_side'], t['held_qty'], t['pending']), ('long', 'long', 7, None))
        shorts = {x['asset']: (x['signal'], x['held_side'], x['pending']) for x in self.out['etf-tsmom-ls']['leanings'] if x['asset'] in ('TLT', 'GLD')}
        self.assertEqual(shorts, {'TLT': ('short', 'short', None), 'GLD': ('short', 'short', None)})
        ief = lean(self.out, 'etf-sma-trend', 'IEF')
        self.assertEqual((ief['signal'], ief['held_side'], ief['held_qty'], ief['pending'], ief['in']), ('out', None, 0, None, False))

    def test_the_existing_fields_are_unchanged(self):
        self.assertEqual({k: lean(self.out, 'etf-sma-trend', 'VNQ')[k] for k in ('asset', 'momentum', 'distance_pct', 'side', 'in')},
                         {'asset': 'VNQ', 'momentum': None, 'distance_pct': -0.0571, 'side': None, 'in': True})
        self.assertEqual({k: lean(self.out, 'etf-tsmom-ls', 'VNQ')[k] for k in ('asset', 'momentum', 'distance_pct', 'side', 'in')},
                         {'asset': 'VNQ', 'momentum': -0.0203, 'distance_pct': None, 'side': 'short', 'in': True})

    def test_crypto_holdings_come_from_the_journal_and_the_plan_from_the_notional_with_explains_cadence(self):
        b = lean(self.out, 'crypto-trend', 'BTC/USD')
        self.assertEqual((b['signal'], b['held_side'], b['held_qty'], b['held_unit'], b['pending'], b['rebalance'], b['next_rebalance'], b['band']),
                         ('in', 'long', 5045.53, 'usd', None, 14, CRYPTO_NEXT, 0.0))  # crypto_trend's band: none configured, its default 0
        self.assertEqual((b['planned_side'], b['planned_qty'], b['pending_at']), ('long', 5043.17, None))  # a resize is not pending

    def test_the_coin_basket_reads_its_signal_and_cadence_from_explain(self):
        b = lean(self.out, 'crypto-trend-basket', 'BTC/USD')
        self.assertEqual({k: b[k] for k in ('signal', 'held_side', 'held_qty', 'held_unit', 'planned_qty', 'pending', 'stopped', 'rebalance',
                                            'next_rebalance', 'next_rebalance_note', 'band')},
                         {'signal': 'in', 'held_side': 'long', 'held_qty': 665.29, 'held_unit': 'usd', 'planned_qty': 687.6, 'pending': None,
                          'stopped': False, 'rebalance': 7, 'next_rebalance': CRYPTO_NEXT, 'next_rebalance_note': None, 'band': 0.0})
        doge = lean(self.out, 'crypto-trend-basket', 'DOGE/USD')  # held by the journal, out of the next target: it exits at the session
        self.assertEqual((doge['signal'], doge['held_qty'], doge['planned_qty'], doge['pending'], doge['pending_at'], doge['stopped']),
                         ('out', 345.11, 0, 'exit', CRYPTO_SESSION, False))
        hype = lean(self.out, 'crypto-trend-basket', 'HYPE/USD')  # explain serves a close only: nothing is claimed about its signal
        self.assertEqual((hype['signal'], hype['held_qty'], hype['pending'], hype['next_rebalance']), (None, 0, None, None))

    def test_the_coins_the_exit_rule_stopped_say_so(self):
        # the real plan: ARB, BCH and LTC are in by their bands, but the exit rule stopped them this session (``stopped``);
        # the account still holds them (critic round 3, rank 1), so the next crypto session sells them
        rows = {x['asset']: x for x in self.out['crypto-trend-basket']['leanings']}
        self.assertEqual(sorted(a for a, x in rows.items() if x['stopped']), ['ARB/USD', 'BCH/USD', 'LTC/USD'])
        for a, held in (('ARB/USD', 143.5), ('BCH/USD', 222.63), ('LTC/USD', 357.56)):
            self.assertEqual((rows[a]['signal'], rows[a]['held_qty'], rows[a]['planned_qty'], rows[a]['in'], rows[a]['pending'], rows[a]['pending_at']),
                             ('in', held, 0, False, 'exit', CRYPTO_SESSION), a)
        self.assertFalse(any(x['stopped'] for k in ('etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend') for x in self.out[k]['leanings']))

    def test_an_unserved_stop_state_leaves_stopped_unknown_not_false(self):
        # the account job has not run, or its Alpaca read failed before the stop state: a coin blocked by an earlier stop
        # cannot be told from a free one, so a sleeve with an exit rule reads null, except the coins the plan stopped
        out = build(stops=None)
        basket = {x['asset']: x['stopped'] for x in out['crypto-trend-basket']['leanings']}
        self.assertEqual(sorted(a for a, v in basket.items() if v is True), ['ARB/USD', 'BCH/USD', 'LTC/USD'])  # the plan's own list
        self.assertEqual({v for a, v in basket.items() if a not in ('ARB/USD', 'BCH/USD', 'LTC/USD')}, {None})
        self.assertEqual({x['stopped'] for x in out['crypto-trend']['leanings']}, {None})  # its exit rule: unknown too
        self.assertEqual({x['stopped'] for k in ('etf-sma-trend', 'etf-tsmom-ls') for x in out[k]['leanings']}, {False})  # no exit rule
        self.assertIs(lean(self.out, 'crypto-trend-basket', 'BTC/USD')['stopped'], False)  # served, nothing blocked: a known no

    def test_every_leaning_has_the_same_fields(self):
        fields = {'asset', 'momentum', 'distance_pct', 'side', 'in', 'signal', 'held_side', 'held_qty', 'held_unit', 'pending', 'stopped',
                  'rebalance', 'next_rebalance', 'next_rebalance_note', 'band',
                  'held_basis', 'planned_side', 'planned_qty', 'pending_at',  # critic round 3, rank 1
                  'stop_status', 'stop_fill'}  # critique round 4, rank 23
        for sleeve in ('etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend', 'crypto-trend-basket'):
            self.assertTrue(self.out[sleeve]['leanings'], sleeve)
            for x in self.out[sleeve]['leanings']:
                self.assertEqual(set(x), fields, (sleeve, x['asset']))
                self.assertIn(x['pending'], (None, 'exit', 'entry', 'flip', 'unfilled', 'below_one_share', 'short_skipped'))
                self.assertIn(x['held_basis'], alphas.HELD_BASES)
                if x['pending'] is None:
                    self.assertIsNone(x['pending_at'], (sleeve, x['asset']))
                self.assertIsInstance(x['stopped'], bool)  # the stop state is served (``build``): never unknown here


class LeaningRuleTests(unittest.TestCase):
    """The pending rules on their own, from a plan's sleeve entry."""

    def rows(self, sleeve, config=None, name='s', journal=None, broker=None):
        return {x['asset']: x for x in alphas.leanings({'value': {'sleeves': {name: sleeve}}}, name, config, journal=journal, broker=broker)}

    def test_momentum_sides_against_holdings(self):
        # between rebalances the plan keeps the journal's targets: what the signal says acts at the next rebalance
        sleeve = {'weights': {'A': 0.1, 'B': -0.1, 'C': 0.0, 'D': 0.1, 'E': -0.2},
                  'shares': {'A': 5, 'B': -3, 'C': 0, 'D': 4, 'E': -2},
                  'explain': {'A': mom(10, 0.0), 'B': mom(10, 0.2), 'C': mom(10, 0.1), 'D': mom(10, 0.05), 'E': mom(10, -0.05)}}
        out = self.rows(sleeve, {'rebalance': 5, 'band': None}, journal={'targets': {'A': 5, 'B': -3, 'D': 4, 'E': -2}, 'unit': 'shares'})
        self.assertEqual({k: (v['held_side'], v['signal'], v['pending'], v['pending_at']) for k, v in out.items()},
                         {'A': ('long', 'flat', 'exit', None),  # held, momentum exactly 0: the target leaves it at the rebalance
                          'B': ('short', 'long', 'flip', None),
                          'C': (None, 'long', 'entry', None),  # the target has no weight in it yet: it enters at the rebalance
                          'D': ('long', 'long', None, None), 'E': ('short', 'short', None, None)})
        self.assertEqual({v['held_basis'] for v in out.values()}, {'journal_unverified'})  # no Alpaca read passed

    def test_without_a_holdings_book_nothing_is_claimed(self):
        sleeve = {'weights': {'A': 0.1}, 'explain': {'A': mom(10, -0.1)}}
        a = self.rows(sleeve)['A']
        self.assertEqual((a['held_qty'], a['held_side'], a['held_unit'], a['pending'], a['rebalance'], a['band']), (None, None, None, None, None, None))
        self.assertEqual((a['held_basis'], a['planned_qty'], a['planned_side'], a['pending_at']), (None, None, None, None))

    def test_a_cadence_sleeve_passes_explains_pending_through_and_never_estimates_a_date(self):
        x = {'close': 10, 'distance_pct': 0.05, 'signal': 'in', 'rebalance': 21, 'pending': 'entry', 'bars_to_rebalance': 3}
        a = self.rows({'weights': {}, 'shares': {}, 'explain': {'A': x}}, {'rebalance': 21, 'band': 0.02}, journal={'targets': {}, 'unit': 'shares'})['A']
        self.assertEqual((a['signal'], a['pending'], a['held_qty'], a['rebalance'], a['next_rebalance']), ('in', 'entry', 0, 21, None))
        self.assertIsInstance(a['next_rebalance_note'], str)
        daily = self.rows({'weights': {'A': 0.5}, 'shares': {'A': 1}, 'explain': {'A': {'close': 10, 'distance_pct': 0.05, 'signal': 'in'}}},
                          {'rebalance': 1, 'band': 0.0}, journal={'targets': {'A': 1}, 'unit': 'shares'})['A']
        self.assertEqual((daily['pending'], daily['rebalance'], daily['next_rebalance']), (None, 1, None))
        self.assertIn('daily', daily['next_rebalance_note'])

    def test_a_refused_short_is_held_at_what_the_trader_kept_not_at_the_refused_target(self):
        sleeve = {'weights': {'UP': 0.5, 'DOWN': -0.3, 'KEPT': -0.2}, 'shares': {'UP': 388, 'DOWN': -222, 'KEPT': -50},
                  'shorts_skipped': {'DOWN': 'hard to borrow at Alpaca', 'KEPT': 'hard to borrow at Alpaca; holding the existing 30-share short'},
                  'explain': {'UP': mom(10, 0.2), 'DOWN': mom(10, -0.2), 'KEPT': mom(10, -0.1)}}
        # the trader journals what it kept: UP, no DOWN short, the existing 30-share KEPT short
        out = self.rows(sleeve, {'rebalance': 1, 'band': None}, journal={'targets': {'UP': 388, 'KEPT': -30}, 'unit': 'shares'})
        self.assertEqual({k: (v['signal'], v['held_side'], v['held_qty'], v['planned_qty'], v['pending'], v['in']) for k, v in out.items()},
                         {'UP': ('long', 'long', 388, 388, None, True),
                          'DOWN': ('short', None, 0, 0, 'short_skipped', True),  # no short was opened: the sleeve holds none
                          'KEPT': ('short', 'short', -30, -30, 'short_skipped', True)})  # the existing short is kept, not enlarged

    def test_a_kept_short_shared_by_several_sleeves_is_split_as_the_trader_splits_it(self):
        # live.run: each sharing sleeve keeps int(q * keep / total) of the existing short, by its refused target q
        reason = 'not shortable at Alpaca; holding the existing 30-share short'

        def sleeve(q):
            return {'weights': {'X': -0.2}, 'shares': {'X': q}, 'shorts_skipped': {'X': reason}, 'explain': {'X': mom(10, -0.1)}}
        plan = {'value': {'sleeves': {'big': sleeve(-222), 'small': sleeve(-1)}}}
        held = {n: (x['planned_side'], x['planned_qty'], x['held_unit'], x['pending']) for n in ('big', 'small') for x in alphas.leanings(plan, n)}
        self.assertEqual(held, {'big': ('short', -29, 'shares', 'short_skipped'),  # int(-222 * -30 / -223) = -29
                                'small': (None, 0, 'shares', 'short_skipped')})  # int(-0.13) = 0: the trader dropped its part
        self.assertEqual(alphas._skipped_short(reason + '; this sleeve keeps 30', -222, [-222, -1]), -30)  # #2677: named, read as is
        # a sharer whose refused target the plan does not serve (the AI sleeve): the split is unknown, nothing is claimed
        shared = {'value': {'sleeves': {'a': sleeve(-40), 'ai-ideas': {'shorts_skipped': {'X': reason}}}}}
        x = alphas.leanings(shared, 'a')[0]
        self.assertEqual((x['planned_side'], x['planned_qty'], x['held_unit'], x['pending']), (None, None, 'shares', 'short_skipped'))

    def test_a_stopped_coin_holds_none_and_explains_exit_is_not_passed_through(self):
        # explain reads the strategy's targets before the exit rule: ARB's band crossed out after its stop
        sleeve = {'weights': {'BTC/USD': 0.5}, 'notional': {'BTC/USD': 500.0}, 'stopped': ['ARB/USD'],
                  'explain': {'BTC/USD': {'close': 1, 'distance_pct': 0.03, 'signal': 'in', 'rebalance': 7, 'pending': None,
                                          'next_rebalance': '2026-10-15'},
                              'ARB/USD': {'close': 1, 'distance_pct': -0.02, 'signal': 'out', 'rebalance': 7, 'pending': 'exit',
                                          'next_rebalance': '2026-10-15'}}}
        out = {x['asset']: x for x in alphas.leanings({'value': {'crypto': {'sleeves': {'b': sleeve}}}}, 'b', {'band': 0.0, 'rebalance': 7},
                                                      journal={'targets': {'BTC/USD': 500.0}, 'unit': 'usd'})}  # the stop sold ARB
        self.assertEqual((out['ARB/USD']['held_qty'], out['ARB/USD']['pending'], out['ARB/USD']['stopped']), (0, None, True))
        self.assertEqual((out['BTC/USD']['held_qty'], out['BTC/USD']['pending'], out['BTC/USD']['stopped']), (500.0, None, False))

    def test_a_coin_blocked_by_an_earlier_stop_is_stopped_until_its_target_resets(self):
        x = {'close': 1, 'distance_pct': 0.1, 'signal': 'in', 'rebalance': 7, 'pending': None, 'next_rebalance': '2026-10-15'}
        sleeve = {'weights': {'BTC/USD': 1.0}, 'notional': {'BTC/USD': 900.0}, 'stopped': [],
                  'explain': {'GRT/USD': x, 'BTC/USD': x, 'UNI/USD': {**x, 'signal': 'in', 'pending': 'entry'}}}
        stops = {'GRT/USD': {'blocked': True}, 'BTC/USD': {'blocked': False}, 'UNI/USD': {'blocked': True}}
        out = {r['asset']: r for r in alphas.leanings({'value': {'crypto': {'sleeves': {'b': sleeve}}}}, 'b', None, stops,
                                                      journal={'targets': {'BTC/USD': 900.0}, 'unit': 'usd'})}
        self.assertEqual((out['GRT/USD']['stopped'], out['GRT/USD']['held_qty'], out['GRT/USD']['pending']), (True, 0, None))
        self.assertFalse(out['BTC/USD']['stopped'])
        # explain says the strategy's own target left UNI: the exit rule unblocks it, so the plan's 'entry' stands
        self.assertEqual((out['UNI/USD']['stopped'], out['UNI/USD']['pending']), (False, 'entry'))

    def test_the_config_comes_from_the_selected_row_over_the_experiment_file(self):
        self.assertEqual(alphas.sleeve_config('etf-sma-trend', ROWS[0]), {'band': 0.02, 'rebalance': 21})
        self.assertEqual(alphas.sleeve_config('etf-tsmom-ls', ROWS[1]), {'band': None, 'rebalance': 5})  # no band: the sign picks the side
        self.assertEqual(alphas.sleeve_config('crypto-trend', ROWS[2]), {'band': 0.0, 'rebalance': 14})  # band: the strategy's default
        self.assertEqual(alphas.sleeve_config('no-such-sleeve', None), {'band': None, 'rebalance': None})


class ForwardTruthTests(unittest.TestCase):
    """Rank 13: AI ideas net of their open mark-to-market; scanners' mean per contract next to the summed P&L."""

    def setUp(self):
        self.out = build()

    def test_ai_ideas_forward_adds_the_open_mark_and_the_net(self):
        f = self.out['ai-ideas']['forward']
        self.assertEqual((f['usd']['realized'], f['n'], f['unit']), (25.79, 1, 'return'))  # the closed, fill-priced ideas; pnl is net over budget (#3008)
        self.assertAlmostEqual(f['pnl'], f['net'] / f['usd']['budget'], places=6)
        self.assertEqual((f['open_pl'], f['n_open'], f['n_closed'], f['net']), (-38.08, 1, 1, -12.29))
        self.assertEqual(f['open_pl'], self.out['ai-ideas']['open_pl'])

    def test_a_partial_open_mark_gives_no_net(self):
        full = {'accounts': {'sleeves': SLEEVES, 'ai_ideas': AI_BOOK}, 'plan': PLAN, 'scorecards': {}, 'hedge_job': None}
        items = [{**ITEMS[0], 'pnl': None}]
        f = {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW)}['ai-ideas']['forward']
        self.assertEqual((f['usd']['realized'], f['open_pl'], f['net'], f['pnl']), (25.79, None, None, None))  # never realized alone presented as the net

    def test_a_failed_positions_read_gives_no_open_mark_or_net(self):
        # live.status serves no positions when the broker read fails, so the service passes [] to book.holdings, which
        # sums nothing to 0; the open BMY idea is still in the journal: the net is unknown, never the realized +$25.79
        f = build(items=[])['ai-ideas']['forward']
        self.assertEqual((f['usd']['realized'], f['n_closed'], f['n_open'], f['open_pl'], f['net']), (25.79, 1, 1, None, None))

    def test_a_failed_account_read_gives_no_open_mark_even_with_rows(self):
        failed = {'alpaca_strategy': {'status': 'failed', 'error': 'ReadTimeout: read timed out', 'failed_at': '2026-10-08T07:40:00+00:00',
                                      'last_good_at': '2026-10-08T07:39:00+00:00'}}
        f = build(accounts=failed)['ai-ideas']['forward']
        self.assertEqual((f['usd']['realized'], f['open_pl'], f['net']), (25.79, None, None))
        current = build(accounts={'alpaca_strategy': {'status': 'current', 'equity': 99002.33}})['ai-ideas']['forward']
        self.assertEqual((current['open_pl'], current['net']), (-38.08, -12.29))

    def test_an_open_idea_without_its_own_holdings_row_gives_no_net(self):
        other = [{**ITEMS[0], 'symbol': 'PFE'}]  # the sleeve's only row is not the open idea's symbol: the mark is not whole
        f = build(items=other)['ai-ideas']['forward']
        self.assertEqual((f['open_pl'], f['net']), (None, None))

    def test_with_no_open_idea_the_net_is_the_realized_record(self):
        done = {**AI_BOOK, 'ideas': {'bmy-pipeline-downgrade-short': {**AI_BOOK['ideas']['bmy-pipeline-downgrade-short'], 'status': 'closed'}}}
        f = build(items=[], accounts={'ai_ideas': done})['ai-ideas']['forward']
        self.assertEqual((f['n_open'], f['open_pl'], f['net']), (0, 0.0, 25.79))

    def test_scanners_serve_the_mean_per_contract_beside_the_sum(self):
        cf, af = self.out['crypto_fair']['forward'], self.out['asset_fair']['forward']
        self.assertEqual((cf['pnl'], cf['n'], cf['t'], cf['unit']), (-34.8558, 7160, -0.88, 'USD per contract'))  # pnl unchanged: the sum
        self.assertAlmostEqual(cf['mean'], -0.0049, places=4)
        self.assertEqual((af['pnl'], af['n'], af['t']), (-142.62, 2360, -4.09))
        self.assertAlmostEqual(af['mean'], -0.0604, places=4)

    def test_a_scorecard_without_a_mean_is_null_not_derived(self):
        card = {k: v for k, v in CARDS['crypto_fair'].items() if k != 'mean_pnl'}
        a = alphas.scanner_alpha('crypto_fair', card, [], {'crypto_fair': 'inconclusive'}, None, [])
        self.assertIsNone(a['forward']['mean'])


class TraderShortSkipTests(unittest.TestCase):
    """Rank 2 follow-up: a short the trader refuses (``live.check_shorts``) is read as the journal holds it, through the
    trader's own session report, so the reason's wording and ``leanings`` stay in step."""

    def run_trader(self, api, allocations=(('ls', 0.5),)):
        from tests.trading import test_live as tl
        config = {'lookback': 60, 'rebalance': 1, 'target_vol': 0.1, 'max_gross': 1.0}
        exps = [tl.experiment(name, 'tsmom_ls', ['UP', 'DOWN'], config, allocation) for name, allocation in allocations]
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live.data, 'panel', tl.trend_panel), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc))
            journal = live._journal()
        # held_*: the journal the trader wrote (accounts.sleeves[s].targets is its ``shares``); planned_*: its session report
        held = lambda n: {'targets': journal['sleeves'][n].get('shares') or {}, 'unit': 'shares'}
        if len(exps) > 1:
            return report, journal, {e.name: {x['asset']: x for x in alphas.leanings({'value': {'sleeves': report['sleeves']}}, e.name,
                                                                                    {'band': None, 'rebalance': 1}, journal=held(e.name))}
                                     for e in exps}
        rows = {x['asset']: x for x in alphas.leanings({'value': {'sleeves': report['sleeves']}}, 'ls', {'band': None, 'rebalance': 1},
                                                       journal=held('ls'))}
        return report['sleeves']['ls'], journal['sleeves']['ls']['shares'], rows

    def test_a_hard_to_borrow_short_is_not_held(self):
        from tests.trading import test_live as tl
        plan, held, rows = self.run_trader(tl.ShortingAlpaca(assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}}))
        self.assertLess(plan['shares']['DOWN'], 0)  # the plan keeps the refused target...
        self.assertNotIn('DOWN', held)  # ...the trader opened no short
        self.assertEqual((rows['DOWN']['signal'], rows['DOWN']['held_side'], rows['DOWN']['held_qty'], rows['DOWN']['pending']),
                         ('short', None, 0, 'short_skipped'))
        self.assertEqual((rows['DOWN']['planned_side'], rows['DOWN']['planned_qty']), (None, 0))  # the plan's split agrees with the journal
        self.assertEqual((rows['UP']['held_qty'], rows['UP']['planned_qty'], rows['UP']['pending']), (held['UP'], held['UP'], None))

    def test_a_refused_enlargement_is_held_at_the_existing_short(self):
        from tests.trading import test_live as tl
        plan, held, rows = self.run_trader(tl.ShortingAlpaca(positions={'DOWN': -30}, assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}}))
        self.assertLess(plan['shares']['DOWN'], -30)
        self.assertEqual(held['DOWN'], -30)
        self.assertEqual((rows['DOWN']['held_side'], rows['DOWN']['held_qty'], rows['DOWN']['pending']), ('short', -30, 'short_skipped'))
        self.assertEqual((rows['DOWN']['planned_side'], rows['DOWN']['planned_qty']), ('short', -30))

    def test_a_kept_short_shared_by_two_sleeves_is_held_as_the_trader_split_it(self):
        from tests.trading import test_live as tl
        api = tl.ShortingAlpaca(positions={'DOWN': -30}, assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}})
        report, journal, rows = self.run_trader(api, (('big', 0.5), ('small', 0.004)))
        self.assertEqual({n: report['sleeves'][n]['shares']['DOWN'] for n in ('big', 'small')}, {'big': -222, 'small': -1})  # refused
        held = {n: journal['sleeves'][n]['shares'].get('DOWN', 0) for n in ('big', 'small')}
        self.assertEqual(held, {'big': -30, 'small': 0})  # whole shares net to the held -30 (#2677: the remainder goes to the largest short, no 1-share cover)
        self.assertEqual({n: (rows[n]['DOWN']['held_side'], rows[n]['DOWN']['held_qty'], rows[n]['DOWN']['pending']) for n in held},
                         {'big': ('short', -30, 'short_skipped'), 'small': (None, 0, 'short_skipped')})
        self.assertEqual({n: rows[n]['DOWN']['planned_qty'] for n in held}, held)  # the plan's split is the trader's


class RiskUsedTests(unittest.TestCase):
    """Rank 14: the share of each kill used, and the NAV point the drawdown reads."""

    def setUp(self):
        self.out = build()

    def test_share_of_kill_used(self):
        used = {k: round(self.out[k]['risk']['used'], 2) for k in ('crypto-trend-basket', 'crypto-trend', 'ai-ideas', 'etf-sma-trend', 'etf-tsmom-ls')}
        self.assertEqual(used, {'crypto-trend-basket': 0.20, 'crypto-trend': 0.19, 'ai-ideas': 0.02, 'etf-sma-trend': 0.01, 'etf-tsmom-ls': 0.0})
        self.assertGreater(self.out['crypto-trend-basket']['risk']['used'], self.out['ai-ideas']['risk']['used'])  # closest kill by share, not points

    def test_as_of_is_the_nav_point_the_drawdown_reads(self):
        self.assertEqual(self.out['crypto-trend-basket']['risk']['as_of'], '2026-10-08T00:10:24.387538+00:00')
        self.assertEqual(self.out['etf-sma-trend']['risk']['as_of'], '2026-10-07T14:00:44.023147+00:00')
        self.assertEqual(self.out['ai-ideas']['risk']['as_of'], PLAN_AT)  # the plan's realised + unrealised read

    def test_rows_without_a_kill_have_no_share(self):
        for name in ('crypto_fair', 'asset_fair'):
            self.assertEqual({k: self.out[name]['risk'][k] for k in ('used', 'as_of')}, {'used': None, 'as_of': None}, name)
        self.assertIsNone(alphas.risk_used(-0.1, None))
        self.assertIsNone(alphas.risk_used(None, -0.25))
        self.assertEqual(alphas.risk_used(0.004, -0.15), 0.0)  # a gain uses none of the kill
        self.assertEqual(alphas.risk_used(-0.26, -0.25), 1.04)  # past the kill: above 1, never capped


if __name__ == '__main__':
    unittest.main()
