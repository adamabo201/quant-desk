"""``alphas[]`` says what each sleeve holds now, what the next session plans and when that changes (critic round 3,
ranks 1, 9, 10, 12, 19 and 30).

The fixture (``tests/fixtures/desk_2026-10-08_1444.json``) is the 2026-10-08 14:44 UTC /api/desk, trimmed: the journal
(``accounts.sleeves``, updated by the 14:00 UTC ETF session and the 00:10 UTC crypto session), every Alpaca position
(``positions_index``), the OKX demo perps, the preview for Fri 2026-10-09 (the ETF open session sells 18 VNQ: the
momentum sleeve flips from +9 to -9) with its crypto session, the scorecards and the fill ledger's per-scanner book. The
served plan is slimmed to closes, so its ``explain`` is reconstructed from the served ``alphas[].leanings``, which pass
explain's own values through: not the full plan (``pending`` only where round 2 served it; no ``unsized`` or
``bars_to_rebalance``). ``tests/fixtures/make_desk_2026-10-08_1444.py`` writes the fixture from the capture and its
docstring lists what is kept and what is reconstructed; the known answers rest on neither lost field.
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.desk import alphas, book

FIXTURE = json.loads((Path(__file__).parents[1] / 'fixtures' / 'desk_2026-10-08_1444.json').read_text())
NOW = datetime(2026, 10, 8, 14, 44, 49, tzinfo=timezone.utc)
ETF_SESSION = FIXTURE['plan']['value']['session_at']  # '2026-10-09T10:00:00-04:00'
CRYPTO_SESSION = FIXTURE['plan']['value']['crypto']['session_at']  # '2026-10-09T00:10:00+00:00'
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
SLEEVES = ('etf-sma-trend', 'etf-tsmom-ls', 'crypto-trend', 'crypto-trend-basket')


def desk(**accounts):
    """The full desk the service hands ``alphas.build`` (``accounts`` overrides parts of the accounts), and the
    positions split by owner as the service splits them (``book.holdings``)."""
    acc = {**FIXTURE['accounts'], **accounts}
    items = book.holdings(acc['alpaca_positions'], acc['sleeves'], acc['kalshi_demo'], {}, FIXTURE['snaps'], FIXTURE['hedge_job'])
    full = {'at': FIXTURE['at'], 'accounts': acc, 'plan': FIXTURE['plan'], 'scorecards': FIXTURE['scorecards'], 'ledger': FIXTURE['ledger'],
            'hedge_job': FIXTURE['hedge_job']}
    return full, items


def journal_of(sleeves):
    """The account job's journal records as far as the capture tells them: a crypto sleeve's ``notional`` is its served
    ``targets`` and its ``weights`` those over its capital (no minute stop had fired by 14:44: crypto-trend's ETH stop
    is at 15:21), so ``lab.desk.alphas.stopped_since`` reads none. No marks: none is served, and no fill needs one."""
    return {n: {'updated': s.get('updated'), 'marks': {},
                **({'notional': dict(s['targets']), 'weights': {c: v / s['capital'] for c, v in s['targets'].items()}}
                   if s.get('unit') == 'usd' else {})} for n, s in sleeves.items() if isinstance(s, dict)}


def build(stops=FIXTURE['stops'], fills=(), **accounts):
    """``alphas[]`` by id. ``fills``: the ledger's fills since the NAV points (``lab.accounting.ledger.sleeve_fills``); the 14:44
    capture serves none, so none are passed and ``risk.live``'s realized part is 0. Its 00:11 crypto session fills are
    left out: production prices them against the journal's marks, the 00:00 UTC closes about 11 minutes before them,
    worth their fees and a few dollars of drift (tests/desk/test_alphas_live_risk.py has the 21:32 desk, with a stop)."""
    full, items = desk(**accounts)
    return {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW, stops=stops,
                                             fills=list(fills) if fills is not None else None,
                                             journal=journal_of(full['accounts']['sleeves']))}


def lean(out, sleeve, asset):
    return next(x for x in out[sleeve]['leanings'] if x['asset'] == asset)


def row(x):
    return {k: x[k] for k in ('held_side', 'held_qty', 'planned_side', 'planned_qty', 'pending', 'pending_at')}


class HeldVsPlannedTests(unittest.TestCase):
    """Rank 1: held is the journal after the last executed session; planned is the preview; a flip shows as pending."""

    def setUp(self):
        self.out = build()

    def test_momentum_vnq_holds_long_and_flips_short_at_the_next_session(self):
        v = lean(self.out, 'etf-tsmom-ls', 'VNQ')
        self.assertEqual(row(v), {'held_side': 'long', 'held_qty': 9, 'planned_side': 'short', 'planned_qty': -9, 'pending': 'flip',
                                  'pending_at': ETF_SESSION})
        self.assertEqual((v['held_basis'], v['held_unit'], v['signal']), ('journal', 'shares', 'short'))
        # the plan's order sells 18 VNQ at that session: +9 to -9 for this sleeve, the trend sleeve's 102 unchanged
        order = FIXTURE['plan']['value']['orders'][0]
        self.assertEqual((order['symbol'], order['side'], order['qty']), ('VNQ', 'sell', '18'))

    def test_trend_vnq_holds_102_with_its_signal_out_and_exits_at_explains_rebalance(self):
        v = lean(self.out, 'etf-sma-trend', 'VNQ')
        self.assertEqual(row(v), {'held_side': 'long', 'held_qty': 102, 'planned_side': 'long', 'planned_qty': 102, 'pending': 'exit',
                                  'pending_at': '2026-10-14'})
        self.assertEqual((v['signal'], v['next_rebalance']), ('out', '2026-10-14'))

    def test_basket_coins_out_of_the_next_target_are_held_and_exit_at_the_crypto_session(self):
        rows = {x['asset']: x for x in self.out['crypto-trend-basket']['leanings']}
        self.assertEqual(row(rows['ETH/USD']), {'held_side': 'long', 'held_qty': 640.77, 'planned_side': None, 'planned_qty': 0, 'pending': 'exit',
                                                'pending_at': CRYPTO_SESSION})
        self.assertEqual((rows['SHIB/USD']['held_qty'], rows['SHIB/USD']['pending']), (400.82, 'exit'))
        sol = rows['SOL/USD']
        self.assertEqual((sol['held_qty'], sol['stopped'], sol['pending'], sol['pending_at']), (438.49, True, 'exit', CRYPTO_SESSION))
        # round 3 evidence: these seven read 0 ("not held") while the journal held them; they are held, and exit
        targets = FIXTURE['accounts']['sleeves']['crypto-trend-basket']['targets']
        for coin in ('SHIB/USD', 'XRP/USD', 'DOGE/USD', 'BCH/USD', 'LTC/USD', 'SOL/USD', 'ARB/USD'):
            self.assertEqual((rows[coin]['held_qty'], rows[coin]['held_basis'], rows[coin]['pending']), (targets[coin], 'journal', 'exit'), coin)

    def test_journal_targets_the_broker_does_not_hold_are_unfilled(self):
        # rank 19: LDO and WIF are basket targets with no Alpaca position: held 0, never "held long"
        held = {book._sym(p['symbol']) for p in FIXTURE['accounts']['alpaca_positions']}
        for coin, planned in (('LDO/USD', 244.87), ('WIF/USD', 233.48)):
            self.assertNotIn(book._sym(coin), held)
            x = lean(self.out, 'crypto-trend-basket', coin)
            self.assertEqual(row(x), {'held_side': None, 'held_qty': 0, 'planned_side': 'long', 'planned_qty': planned, 'pending': 'unfilled',
                                      'pending_at': CRYPTO_SESSION}, coin)
            self.assertEqual(x['held_basis'], 'broker_none')

    def test_a_weight_below_one_share_says_so(self):
        # rank 30: QQQ's 5.5% of $9.9k is less than one share: not 'unfilled'
        q = lean(self.out, 'etf-tsmom-ls', 'QQQ')
        self.assertEqual(row(q), {'held_side': None, 'held_qty': 0, 'planned_side': None, 'planned_qty': 0, 'pending': 'below_one_share',
                                  'pending_at': None})  # tsmom's explain serves no rebalance date
        self.assertTrue(q['in'])

    def test_a_holding_the_plan_keeps_has_nothing_pending(self):
        self.assertEqual(row(lean(self.out, 'etf-tsmom-ls', 'IWM')),
                         {'held_side': 'long', 'held_qty': 2, 'planned_side': 'long', 'planned_qty': 2, 'pending': None, 'pending_at': None})
        btc = lean(self.out, 'crypto-trend', 'BTC/USD')  # a resize is not a pending change
        self.assertEqual(row(btc), {'held_side': 'long', 'held_qty': 5045.53, 'planned_side': 'long', 'planned_qty': 5038.76, 'pending': None,
                                    'pending_at': None})

    def test_every_journal_target_is_held_unless_the_broker_holds_none(self):
        held = {book._sym(p['symbol']) for p in FIXTURE['accounts']['alpaca_positions']}
        for s in SLEEVES:
            targets = FIXTURE['accounts']['sleeves'][s]['targets']
            for x in self.out[s]['leanings']:
                want = targets.get(x['asset'], 0)
                if want and book._sym(x['asset']) not in held:
                    want = 0
                self.assertEqual(x['held_qty'], want, (s, x['asset']))
                self.assertEqual(x['pending'] == 'unfilled', x['held_basis'] == 'broker_none', (s, x['asset']))

    def test_an_unread_account_never_calls_a_target_unfilled(self):
        failed = {'status': 'failed', 'error': 'ReadTimeout: read timed out', 'failed_at': '2026-10-08T14:43:00+00:00'}
        for out in (build(alpaca_strategy=failed, alpaca_positions=[]), build(alpaca_strategy=None)):
            x = lean(out, 'crypto-trend-basket', 'LDO/USD')
            self.assertEqual((x['held_qty'], x['held_basis'], x['pending']), (245.63, 'journal_unverified', None))  # not checked: not unfilled
            v = lean(out, 'etf-tsmom-ls', 'VNQ')
            self.assertEqual((v['held_qty'], v['held_basis'], v['pending'], v['pending_at']), (9, 'journal_unverified', 'flip', ETF_SESSION))
            self.assertIsNone(out['crypto-trend']['risk']['live'])  # no current read: no day P&L to estimate from

    def test_without_a_journal_nothing_held_is_claimed(self):
        out = build(sleeves={})
        v = lean(out, 'etf-tsmom-ls', 'VNQ')
        self.assertEqual((v['held_qty'], v['held_side'], v['held_basis'], v['planned_qty'], v['pending'], v['pending_at']),
                         (None, None, None, -9, None, None))
        self.assertEqual(lean(out, 'etf-tsmom-ls', 'QQQ')['pending'], 'below_one_share')  # a plan fact alone

    def test_without_a_journal_the_plan_only_exit_is_still_served(self):
        # a cold start (accounts.sleeves not served before the account job's first run): the signal rule reads the plan's
        # holding, as before round 3, so the trend sleeve's VNQ exit at explain's rebalance does not read "nothing pending"
        out = build(sleeves={})
        self.assertEqual(row(lean(out, 'etf-sma-trend', 'VNQ')),
                         {'held_side': None, 'held_qty': None, 'planned_side': 'long', 'planned_qty': 102, 'pending': 'exit',
                          'pending_at': '2026-10-14'})
        ldo = lean(out, 'crypto-trend-basket', 'LDO/USD')  # no journal: nothing is called unfilled
        self.assertEqual((ldo['held_qty'], ldo['held_basis'], ldo['pending']), (None, None, None))


class LeaningRuleTests(unittest.TestCase):
    """The held-vs-planned rules on their own."""

    PLAN = {'value': {'session_at': '2026-10-09T10:00:00-04:00',
                      'sleeves': {'s': {'weights': {'A': 0.1, 'B': 0.0, 'C': 0.1, 'D': -0.1},
                                        'shares': {'A': -3, 'B': 0, 'C': 4, 'D': -2},
                                        'explain': {k: {'close': 10, 'momentum': m, 'side': side} for k, m, side in
                                                    (('A', -0.1, 'short'), ('B', -0.1, 'short'), ('C', 0.1, 'long'), ('D', -0.1, 'short'))}}}}}
    CURRENT = {'status': 'current', 'asOf': '2026-10-08T14:00:00+00:00'}

    def rows(self, targets, positions, others=None):
        accounts = {'alpaca_strategy': self.CURRENT, 'alpaca_positions': [{'symbol': s, 'qty': q} for s, q in positions.items()],
                    'sleeves': {'s': {'targets': targets, 'unit': 'shares'}, **(others or {})}}
        return {x['asset']: x for x in alphas.leanings(self.PLAN, 's', journal=accounts['sleeves']['s'], broker=alphas.broker_holdings(accounts))}

    def test_the_planned_change_is_pending_at_the_session(self):
        out = self.rows({'A': 3, 'B': 5, 'D': -2}, {'A': 3, 'B': 5, 'D': -2})
        self.assertEqual({k: (v['pending'], v['pending_at']) for k, v in out.items()},
                         {'A': ('flip', '2026-10-09T10:00:00-04:00'),  # held +3, planned -3
                          'B': ('exit', '2026-10-09T10:00:00-04:00'),  # held 5, planned 0
                          'C': ('entry', '2026-10-09T10:00:00-04:00'),  # held 0, planned 4
                          'D': (None, None)})

    def test_sleeves_that_net_to_zero_hold_their_targets_with_no_broker_position(self):
        # the sleeves share one account: +2 and -2 D net to none, so the broker holding none is not a missed fill
        other = {'o': {'targets': {'D': 2}, 'unit': 'shares'}}
        d = self.rows({'D': -2}, {}, other)['D']
        self.assertEqual((d['held_qty'], d['held_basis'], d['pending']), (-2, 'journal', None))
        d = self.rows({'D': -2}, {})['D']  # alone, the same target unheld is unfilled
        self.assertEqual((d['held_qty'], d['held_basis'], d['pending']), (0, 'broker_none', 'unfilled'))

    def cadence(self, explain, shares, targets, journal=True, weight=0.2):
        """One cadence-sleeve asset 'A' (explain's pending and its date), held at ``targets``, planned at ``shares`` with
        target ``weight``."""
        plan = {'value': {'session_at': '2026-10-09T10:00:00-04:00',
                          'sleeves': {'c': {'weights': {'A': weight}, 'shares': {'A': shares},
                                            'explain': {'A': {'close': 10, 'rebalance': 21, 'next_rebalance': '2026-10-14', **explain}}}}}}
        accounts = {'alpaca_strategy': self.CURRENT, 'alpaca_positions': [{'symbol': 'A', 'qty': 10}],
                    'sleeves': {'c': {'targets': targets, 'unit': 'shares'}} if journal else {}}
        x = alphas.leanings(plan, 'c', {'rebalance': 21}, journal=accounts['sleeves'].get('c'), broker=alphas.broker_holdings(accounts))[0]
        return {k: x[k] for k in ('held_qty', 'planned_qty', 'pending', 'pending_at')}

    def test_explains_exit_holds_whatever_the_signal_says(self):
        # explain's 'exit' is its daily target leaving the asset: the signal out, or the sizing giving it none (signal in,
        # 'unsized'); either way the sleeve sells it at the rebalance, so the exit is served with explain's date
        unsized = self.cadence({'signal': 'in', 'distance_pct': 0.05, 'unsized': 'vol unavailable', 'pending': 'exit'}, 10, {'A': 10})
        self.assertEqual(unsized, {'held_qty': 10, 'planned_qty': 10, 'pending': 'exit', 'pending_at': '2026-10-14'})
        out = self.cadence({'signal': 'out', 'distance_pct': -0.05, 'pending': 'exit'}, 10, {'A': 10})
        self.assertEqual(out, unsized)

    def test_a_resize_at_the_session_keeps_explains_exit_date(self):
        # planned 12 against held 10 is a resize, not a change of side: the exit still acts at the rebalance, not the session
        self.assertEqual(self.cadence({'signal': 'out', 'distance_pct': -0.05, 'pending': 'exit'}, 12, {'A': 10}),
                         {'held_qty': 10, 'planned_qty': 12, 'pending': 'exit', 'pending_at': '2026-10-14'})
        self.assertEqual(self.cadence({'signal': 'in', 'distance_pct': 0.05, 'pending': None}, 12, {'A': 10}),
                         {'held_qty': 10, 'planned_qty': 12, 'pending': None, 'pending_at': None})

    def test_without_a_journal_the_signal_rule_reads_the_plan(self):
        self.assertEqual(self.cadence({'signal': 'out', 'distance_pct': -0.05, 'pending': 'exit'}, 10, {}, journal=False),
                         {'held_qty': None, 'planned_qty': 10, 'pending': 'exit', 'pending_at': '2026-10-14'})
        # the band crossed in between rebalances: the planned target has no weight in it yet, so it enters at the rebalance
        self.assertEqual(self.cadence({'signal': 'in', 'distance_pct': 0.05, 'pending': 'entry'}, 0, {}, journal=False, weight=0.0),
                         {'held_qty': None, 'planned_qty': 0, 'pending': 'entry', 'pending_at': '2026-10-14'})
        # tsmom_ls: planned +4 C against a short signal flips at the rebalance; A planned -3 with a short signal holds
        rows = {x['asset']: x for x in alphas.leanings(self.PLAN, 's', journal=None, broker=None)}
        plan = dict(self.PLAN['value']['sleeves']['s'], explain={**self.PLAN['value']['sleeves']['s']['explain'],
                                                                 'C': {'close': 10, 'momentum': -0.1, 'side': 'short'}})
        flipped = {x['asset']: x for x in alphas.leanings({'value': {'sleeves': {'s': plan}}}, 's', journal=None, broker=None)}
        self.assertEqual((rows['A']['pending'], rows['C']['pending'], flipped['C']['pending'], flipped['C']['pending_at']),
                         (None, None, 'flip', None))  # tsmom's explain serves no rebalance date
        self.assertEqual({rows[k]['held_basis'] for k in rows}, {None})

    def test_no_journal_and_no_book_claims_nothing_pending(self):
        # #735 (#723 item): a plan that serves explain but neither shares nor notional, with no journal served, claims no
        # change: without the guard a tsmom 'long' side with no weight read 'entry', and a cadence row explain's 'entry'
        plan = {'value': {'session_at': '2026-10-09T10:00:00-04:00', 'sleeves': {
            't': {'weights': {'A': 0.0}, 'explain': {'A': {'close': 10, 'momentum': 0.1, 'side': 'long'}}},
            'c': {'weights': {'A': 0.0}, 'explain': {'A': {'close': 10, 'distance_pct': 0.05, 'signal': 'in', 'pending': 'entry',
                                                           'rebalance': 21, 'next_rebalance': '2026-10-14'}}}}}}
        for sleeve, signal in (('t', 'long'), ('c', 'in')):
            (x,) = alphas.leanings(plan, sleeve, journal=None, broker=None)
            self.assertEqual((x['signal'], x['held_qty'], x['planned_qty'], x['pending'], x['pending_at']), (signal, None, None, None, None), sleeve)

    def test_broker_holdings_need_a_current_read(self):
        self.assertIsNone(alphas.broker_holdings({'alpaca_strategy': {'status': 'failed'}, 'alpaca_positions': []}))
        self.assertIsNone(alphas.broker_holdings({'alpaca_positions': []}))  # not read yet
        held = alphas.broker_holdings({'alpaca_strategy': self.CURRENT, 'alpaca_positions': [{'symbol': 'BTCUSD', 'qty': 0.1}, {'symbol': 'X', 'qty': 0}],
                                       'sleeves': {'a': {'targets': {'BTC/USD': 10.0}}, 'b': {'targets': {'BTC/USD': 5.0, 'X': 1}}}})
        self.assertEqual(held, {'held': {'BTCUSD'}, 'net': {'BTCUSD': 15.0, 'X': 1.0}})


class MoneyTests(unittest.TestCase):
    """Rank 10: a sleeve's money is the paper account's; the demo perps are demo_usd, never summed in."""

    def setUp(self):
        self.out = build()

    def test_known_answers(self):
        ct, basket, sma = self.out['crypto-trend'], self.out['crypto-trend-basket'], self.out['etf-sma-trend']
        self.assertEqual(ct['exposure_usd'], 9770.95)  # was 10,240.31 with the OKX demo legs
        self.assertAlmostEqual(ct['demo_usd'], 469.36, delta=0.011)  # the served legs, each rounded, sum to 469.36
        self.assertEqual(basket['exposure_usd'], 7194.52)  # was 7,256.41
        self.assertAlmostEqual(basket['demo_usd'], 61.89, delta=0.011)
        self.assertEqual(sma['exposure_usd'], 36000.88)
        self.assertEqual((sma['demo_usd'], sma['demo_open_pl']), (0.0, 0.0))
        # the perps carry no day P&L, which nulled both crypto sleeves' today_pl; paper only, it is Alpaca's
        self.assertEqual((ct['today_pl'], basket['today_pl']), (-138.62, -118.77))
        self.assertEqual(self.out['etf-tsmom-ls']['gross_usd'], 8711.44)  # longs and shorts both add
        self.assertEqual(self.out['etf-tsmom-ls']['exposure_usd'], -1239.93)

    def test_sleeve_exposures_add_up_to_the_paper_book(self):
        full, items = desk()
        sleeves = round(sum(self.out[s]['exposure_usd'] for s in (*SLEEVES, 'ai-ideas')), 2)
        self.assertAlmostEqual(sleeves, FIXTURE['served']['book_paper_net'], delta=0.05)  # 49,717.31, the served book
        self.assertEqual(FIXTURE['served']['book_paper_net'], 49717.31)
        view = book.book_view(items, {'coins': []}, FIXTURE['hedge_job'], full['accounts']['alpaca_positions'], FIXTURE['snaps'],
                              full['accounts']['kalshi_demo'])
        self.assertAlmostEqual(sleeves, sum(c['paper_usd'] for c in view['classes']), delta=0.05)
        demo = round(sum(self.out[s]['demo_usd'] for s in SLEEVES), 2)
        self.assertAlmostEqual(demo, FIXTURE['served']['book_demo_usd'], delta=0.02)  # 531.26: the demo book, apart

    def test_a_demo_leg_without_a_value_nulls_only_the_demo_side(self):
        full, items = desk()
        items = [{**i, 'usd': None, 'pnl': None} if i['venue'] == 'okx' else i for i in items]
        out = {a['id']: a for a in alphas.build(full, items, {'coins': []}, specs=SPECS, rows=ROWS, now=NOW, stops=FIXTURE['stops'])}
        ct = out['crypto-trend']
        self.assertEqual((ct['exposure_usd'], ct['today_pl'], ct['demo_usd'], ct['demo_open_pl']), (9770.95, -138.62, None, None))


class LiveRiskTests(unittest.TestCase):
    """Rank 12: the kill read 14.5 h old at 00:10 UTC; at current marks both crypto sleeves are about 24-25% of the way."""

    def setUp(self):
        self.out = build()

    def test_known_answers(self):
        basket, ct = self.out['crypto-trend-basket']['risk'], self.out['crypto-trend']['risk']
        self.assertAlmostEqual(basket['live']['used_est'], 0.25, delta=0.02)
        self.assertAlmostEqual(ct['live']['used_est'], 0.24, delta=0.02)
        # risk.used and risk.drawdown are unchanged: the 00:10 UTC session's model NAV against its peak
        self.assertEqual((basket['drawdown'], basket['used'], basket['as_of']), (-0.051072, 0.2043, '2026-10-08T00:10:24.387538+00:00'))
        self.assertEqual((ct['drawdown'], ct['used']), (-0.046373, 0.1855))
        self.assertGreater(basket['live']['used_est'], basket['used'])  # down since the session

    def test_the_estimate_is_labelled_and_dated(self):
        live = self.out['crypto-trend-basket']['risk']['live']
        self.assertEqual(set(live), {'drawdown_est', 'used_est', 'realized_since_usd', 'pp_left', 'at', 'basis'})  # round 4: +2
        self.assertEqual(live['at'], FIXTURE['accounts']['alpaca_strategy']['asOf'])
        self.assertIn('estimate', live['basis'])
        self.assertIn('kill rule still checks at the session, on closes', live['basis'])
        # nav x (1 + (today_pl + realized) / capital) / peak - 1, from the served journal and the paper day P&L
        s = FIXTURE['accounts']['sleeves']['crypto-trend-basket']
        self.assertEqual(live['realized_since_usd'], 0.0)
        self.assertAlmostEqual(live['drawdown_est'], s['nav'] * (1 - 118.77 / s['capital']) / s['peak'] - 1, places=5)
        self.assertIsNone(build(fills=None)['crypto-trend-basket']['risk']['live'])  # the ledger unread: no estimate

    def test_every_sleeve_with_a_kill_and_a_paper_day_pl_has_one(self):
        for s in SLEEVES:
            self.assertIsNotNone(self.out[s]['risk']['live'], s)
        self.assertIsNone(self.out['ai-ideas']['risk']['live'])  # its drawdown is the kill rule's own measure, from the plan
        for s in alphas.SCANNERS:
            self.assertIsNone(self.out[s]['risk']['live'], s)
        self.assertIsNone(alphas.risk_live(0.97, 1.0, None, -10.0, 1000.0, {'status': 'current'}, realized=0.0))  # no kill rule
        self.assertIsNone(alphas.risk_live(0.97, 1.0, -0.25, None, 1000.0, {'status': 'current'}, realized=0.0))  # no paper day P&L
        self.assertEqual(alphas.risk_live(0.99, 1.0, -0.25, 100.0, 1000.0, {'status': 'current'}, realized=0.0)['drawdown_est'], 0.0)  # above the peak


class ScannerForwardTests(unittest.TestCase):
    """Rank 9: a scanner's forward says its settled events and, with demo fills, those fills as the headline."""

    def setUp(self):
        self.out = build()

    def test_cross_venue_headline_is_its_demo_fills(self):
        f = self.out['cross_venue']['forward']
        self.assertEqual(f['fills'], {'trades': 8, 'net_usd': -22.14, 'fees_usd': 5.57, 'wins': 1})
        self.assertEqual(f['basis'], 'fills')
        self.assertEqual((f['signals']['n'], f['signals']['events'], f['signals']['t']), (16, 2, None))
        self.assertAlmostEqual(f['signals']['mean'], 0.1499, places=4)
        self.assertEqual((f['n'], f['pnl'], f['events']), (16, 2.3989, 2))  # the scorecard fields stay as they were

    def test_every_scanner_serves_its_events(self):
        for name in alphas.SCANNERS:
            f = self.out[name]['forward']
            self.assertEqual(f['events'], FIXTURE['scorecards'][name]['events'], name)
            self.assertEqual(f['signals'], {'n': f['n'], 'events': f['events'], 'mean': f['mean'], 't': f['t']}, name)
            fills = FIXTURE['ledger']['by'].get(f'kalshi:{name}')
            self.assertEqual(f['basis'], 'fills' if fills else 'scorecard', name)
            self.assertEqual(f['fills'] is None, fills is None, name)
        self.assertEqual(self.out['ai_forecast']['forward']['basis'], 'scorecard')  # was 'fills' by its state: no demo fill closed yet

    def test_the_promising_gate_is_untouched(self):
        gate = {g['label']: (g['value'], g['ok']) for g in self.out['cross_venue']['gate']}
        self.assertEqual(gate, {'settled events': (2, False), 'net > 0': (2.3989, True), 't ≥ 2': (None, False)})  # the scorecard's net
        self.assertEqual(alphas.scanner_fills({'by': {'kalshi:x': {'trades': 0}}}, 'x'), None)
        self.assertIsNone(alphas.scanner_fills(None, 'cross_venue'))


if __name__ == '__main__':
    unittest.main()
