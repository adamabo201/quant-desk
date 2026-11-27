"""The perps cap, deploy review a8f2eff items 2 and 3 (issue #101).

Item 2: a reserve (a position this job cannot trade, or a held coin without a price) squeezes only the MIRROR part.
The Kalshi-bet hedge keeps the size it has without the reserve, so a delisted coin at the whole cap no longer flattens
the hedges it exists to protect, and the settle-window unwind still goes out.

Item 3: the 1x cap binds on what is held after this cycle's orders, not only on the targets. The 30% band let a coin
sit above its target, so held gross could reach ~1.3x the budget; now coins above their target get reduce-only orders
down to the target, largest excess first, until the gross fits. Never below the target, never across zero."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from lab.trading import perps
from tests.trading.test_perps import BOOKS, INSTRUMENTS
from tests.trading.test_perps_minors import MIRROR, _Minors, held

CAP_WHY = 'held gross over the cap: reduced toward the target'


def planned(rows):
    return {r['product']: (r['side'], r['count'], r['reduce_only']) for r in rows if r.get('status') == 'planned'}


def gross_after(rows, have, budget_reserve=0.0):
    """reserve + sum |position after the planned orders| x mid (the books' mid)."""
    pos = dict(have)
    for r in rows:
        if r.get('status') == 'planned':
            pos[r['product']] = pos.get(r['product'], 0.0) + (r['count'] if r['side'] == 'buy' else -r['count'])
    mid = lambda p: (BOOKS[p].bids[0][0] + BOOKS[p].asks[0][0]) / 2
    return budget_reserve + sum(abs(q) * INSTRUMENTS[p].contract_size * mid(p) for p, q in pos.items())


class ReserveSqueezesOnlyTheMirror(unittest.TestCase):
    def test_a_whole_cap_reserve_leaves_the_btc_hedge_unchanged(self):
        """The review's case: a delisted coin whose notional is the whole cap. The held BTC hedge (-5 for 0.05 BTC of
        bets) was flattened (buy 5); now it is left as it is, exactly as with no reserve."""
        for have in ({}, {'BTC-USD': -5.0}, {'BTC-USD': -3.0}):
            with self.subTest(have=have):
                base = perps.plan({'BTC-USD': 0.05}, {}, have, INSTRUMENTS, BOOKS, 5000, whole=True)
                for outside in (2500.0, 5000.0, 20000.0):
                    got = perps.plan({'BTC-USD': 0.05}, {}, have, INSTRUMENTS, BOOKS, 5000, whole=True, outside=outside)
                    self.assertEqual(planned(got), planned(base), outside)
        self.assertEqual(planned(perps.plan({'BTC-USD': 0.05}, {}, {'BTC-USD': -5.0}, INSTRUMENTS, BOOKS, 5000, whole=True,
                                            outside=5000.0)), {})

    def test_the_settle_unwind_still_goes_out_under_a_full_reserve(self):
        # the bets entered their settle window (exposure 0): the -5 hedge is unwound, reserve or not
        rows = perps.plan({}, {}, {'BTC-USD': -5.0}, INSTRUMENTS, BOOKS, 5000, whole=True, outside=5000.0)
        self.assertEqual(planned(rows), {'BTC-USD': ('buy', 5.0, True)})

    def test_the_mirror_gets_what_the_reserve_leaves_and_is_cut_reduce_only(self):
        # a 0.04 BTC mirror ($3,359, 4 contracts) on a $5,000 budget
        mirror = lambda outside, have=None: planned(perps.plan({}, {'BTC-USD': 0.04}, have or {}, INSTRUMENTS, BOOKS, 5000,
                                                               whole=False, outside=outside))
        self.assertEqual(mirror(0.0), {'BTC-USD': ('buy', 4.0, False)})
        self.assertEqual(mirror(1640.0), {'BTC-USD': ('buy', 4.0, False)})   # $3,360 left: it just fits
        self.assertEqual(mirror(3000.0), {'BTC-USD': ('buy', 2.38, False)})  # $2,000 left / $839.77 a contract
        self.assertEqual(mirror(5000.0), {})                                  # nothing left: nothing opens
        self.assertEqual(mirror(5000.0, {'BTC-USD': 4.0}), {'BTC-USD': ('sell', 4.0, True)})  # held: cut to flat, reduce-only
        self.assertEqual(mirror(3000.0, {'BTC-USD': 4.0}), {'BTC-USD': ('sell', 1.62, True)})

    def test_on_one_coin_the_reserve_cuts_the_mirror_part_not_the_hedge_part(self):
        # ETH: mirror +0.3, BTC: bets 0.05 (hedge -5). $3,000 outside leaves $2,000: the hedge ($4,199) alone is over it,
        # so the mirror goes to 0 and the hedge stays at its unreserved target
        rows = perps.plan({'BTC-USD': 0.05}, {'ETH-USD': 0.3}, {}, INSTRUMENTS, BOOKS, 5000, whole=False, outside=3000.0)
        by = {r['product']: r for r in rows}
        base = {r['product']: r for r in perps.plan({'BTC-USD': 0.05}, {'ETH-USD': 0.3}, {}, INSTRUMENTS, BOOKS, 5000, whole=False)}
        self.assertEqual(by['BTC-USD']['target'], base['BTC-USD']['target'])
        self.assertNotIn('ETH-USD', by)  # target 0, nothing held: no order

    def test_a_mirror_that_offsets_the_hedge_on_the_same_coin_is_kept(self):
        # BTC: bets 0.05 (hedge -0.05) and the mirror +0.02 net to -0.03. Cutting the mirror would ADD venue exposure
        # (-0.05), so under a reserve it is kept: the least gross is the netted -3 contracts
        base = planned(perps.plan({'BTC-USD': 0.05}, {'BTC-USD': 0.02}, {}, INSTRUMENTS, BOOKS, 5000, whole=True))
        for outside in (0.0, 4000.0, 5000.0):
            got = planned(perps.plan({'BTC-USD': 0.05}, {'BTC-USD': 0.02}, {}, INSTRUMENTS, BOOKS, 5000, whole=True, outside=outside))
            self.assertEqual(got, base, outside)
        self.assertEqual(base, {'BTC-USD': ('sell', 3.0, False)})

    def test_mirror_scale_is_the_largest_that_fits(self):
        mids = {'BTC-USD': 100.0, 'ETH-USD': 10.0}
        # gross(sm) = |sm x 10| x 100 + |0 - 1 x 5| x 10 = 1000 sm + 50
        self.assertAlmostEqual(perps.mirror_scale({'BTC-USD': 10.0}, {'ETH-USD': 5.0}, {'BTC-USD', 'ETH-USD'}, mids, 550.0, 1.0), 0.5)
        self.assertEqual(perps.mirror_scale({'BTC-USD': 10.0}, {'ETH-USD': 5.0}, {'BTC-USD', 'ETH-USD'}, mids, 5000.0, 1.0), 1.0)
        self.assertEqual(perps.mirror_scale({'BTC-USD': 10.0}, {'ETH-USD': 5.0}, {'BTC-USD', 'ETH-USD'}, mids, 10.0, 1.0), 0.0)
        # the hedge alone is over the room left and the mirror offsets it: keep the scale with the least gross
        self.assertEqual(perps.mirror_scale({'BTC-USD': 2.0}, {'BTC-USD': 5.0}, {'BTC-USD'}, mids, 10.0, 1.0), 1.0)


class HeldGrossBindsTheCap(unittest.TestCase):
    def test_a_coin_above_its_target_inside_the_band_is_cut_when_held_gross_is_over_the_cap(self):
        # mirror 0.04 BTC -> target 4 contracts; held 5 is inside the 30% band (gap 1 < 1.2). $5,000: $4,199 held fits,
        # nothing to do. $4,000: the $4,199 held is over the cap, so a reduce-only sell of 1 goes out
        self.assertEqual(planned(perps.plan({}, {'BTC-USD': 0.04}, {'BTC-USD': 5.0}, INSTRUMENTS, BOOKS, 5000, whole=True)), {})
        rows = perps.plan({}, {'BTC-USD': 0.04}, {'BTC-USD': 5.0}, INSTRUMENTS, BOOKS, 4000, whole=True)
        self.assertEqual(planned(rows), {'BTC-USD': ('sell', 1.0, True)})
        self.assertEqual((rows[0]['target'], rows[0]['why'], rows[0]['limit']), (4.0, CAP_WHY, BOOKS['BTC-USD'].asks[0][0]))
        # the row carries what the cycle logs and labels (owners come from exposure_coins / mirror_coins)
        self.assertEqual((rows[0]['mirror_coins'], rows[0]['exposure_coins'], rows[0]['symbol']), (0.04, 0.0, 'BTC/USDT:USDT'))
        self.assertLessEqual(gross_after(rows, {'BTC-USD': 5.0}), 4000.0)

    def test_a_hedge_above_its_target_is_cut_only_to_its_target(self):
        rows = perps.plan({'BTC-USD': 0.04}, {}, {'BTC-USD': -5.0}, INSTRUMENTS, BOOKS, 4000, whole=True)
        self.assertEqual(planned(rows), {'BTC-USD': ('buy', 1.0, True)})  # to -4, never past it and never across zero
        self.assertEqual(rows[0]['target'], -4.0)

    def test_the_largest_excess_is_cut_first_and_cutting_stops_once_it_fits(self):
        # targets BTC 4 ($3,359) and ETH 4 ($1,077) fit either budget; held BTC 5 and ETH 5 ($5,545) sit inside their bands
        have = {'BTC-USD': 5.0, 'ETH-USD': 5.0}
        cuts = lambda budget: [(r['product'], r['side'], r['count'], r['reduce_only'])
                               for r in perps.plan({}, {'BTC-USD': 0.04, 'ETH-USD': 0.4}, have, INSTRUMENTS, BOOKS, budget, whole=True)
                               if r.get('why') == CAP_WHY]
        self.assertEqual(cuts(4800), [('BTC-USD', 'sell', 1.0, True)])  # $4,705 after the BTC cut: fits, ETH is left alone
        self.assertEqual(cuts(4500), [('BTC-USD', 'sell', 1.0, True), ('ETH-USD', 'sell', 1.0, True)])  # $4,436 after both
        self.assertEqual(cuts(6000), [])
        for budget in (4500, 4800):
            rows = perps.plan({}, {'BTC-USD': 0.04, 'ETH-USD': 0.4}, have, INSTRUMENTS, BOOKS, budget, whole=True)
            self.assertLessEqual(gross_after(rows, have), budget)

    def test_the_reserves_count_and_held_in_place_coins_are_never_cut(self):
        have = {'BTC-USD': 5.0, 'ETH-USD': 3.0}
        # BTC held in place (bets unknown): it reserves its $4,199 and gets no order; ETH (mirror 0.2 -> target 2, held 3)
        # is cut to its target because the $4,199 + $808 held is over the $5,000 cap
        rows = perps.plan({}, {'BTC-USD': 0.05, 'ETH-USD': 0.2}, have, INSTRUMENTS, BOOKS, 5000, whole=True, hold={'BTC-USD'})
        self.assertEqual(planned(rows), {'ETH-USD': ('sell', 1.0, True)})
        self.assertEqual({r['product']: r['side'] for r in rows}['BTC-USD'], 'hold')

    def test_under_the_cap_the_band_still_avoids_churn(self):
        # held 5 against a target of 4.x on a roomy budget: no order (the band), as before
        self.assertEqual(planned(perps.plan({}, {'BTC-USD': 0.045}, {'BTC-USD': 5.0}, INSTRUMENTS, BOOKS, 10000, whole=True)), {})


def held_gross(have):
    return gross_after([], have)


class IncreasesNeverCountOnAReductionFilling(unittest.TestCase):
    """Issue #3546 item 3: every order is a resting maker, so this cycle's reduction may not fill before its increase.
    An increase gets at most the cap left if no reduction fills: budget - reserves - sum |held| x mid."""

    def test_a_rotation_caps_the_eth_buy_at_the_budget_less_the_held_btc(self):
        # $5,000 of BTC (5.95 contracts) rotates into $4,982 of ETH (1.85 ETH = 18.5 contracts) under a $5,000 budget.
        # Before: sell 5.95 BTC and buy all 18.5 ETH, so gross was ~$10k until the BTC sell filled.
        have = {'BTC-USD': 5.95}
        rows = perps.plan({}, {'ETH-USD': 1.85}, have, INSTRUMENTS, BOOKS, 5000, whole=False)
        self.assertEqual(planned(rows), {'BTC-USD': ('sell', 5.95, True)})  # the reduction goes out, sized as before
        eth = {r['product']: r for r in rows}['ETH-USD']
        self.assertEqual((eth['side'], eth['target']), ('hold', 18.5))       # $3 of room: below the minimum, it waits
        self.assertEqual(eth['status'], "held: waits for this cycle's reductions to fill (gross cap)")
        # $3,359 of BTC (4 contracts): the ETH buy gets the $1,641 left, not the $4,982 it wants
        have = {'BTC-USD': 4.0}
        rows = perps.plan({}, {'ETH-USD': 1.85}, have, INSTRUMENTS, BOOKS, 5000, whole=False)
        self.assertEqual(planned(rows), {'BTC-USD': ('sell', 4.0, True), 'ETH-USD': ('buy', 6.09, False)})
        eth = {r['product']: r for r in rows}['ETH-USD']
        self.assertLessEqual(eth['notional'], 5000 - held_gross(have))
        self.assertEqual(eth['target'], 18.5)  # the target is unchanged: the rest goes out once the BTC sell has filled
        self.assertTrue(eth['capped'])
        self.assertEqual(perps.order_reason(eth, None), 'mirror')  # still the mirror's order, not a held-gross cut
        # the worst case (no reduction fills) is within the cap
        unfilled = [r for r in rows if not r.get('reduce_only')]
        self.assertLessEqual(gross_after(unfilled, have), 5000)
        # next cycle, BTC sold: the ETH buy goes out in full toward the same target
        rows = perps.plan({}, {'ETH-USD': 1.85}, {'ETH-USD': 6.09}, INSTRUMENTS, BOOKS, 5000, whole=False)
        self.assertEqual(planned(rows), {'ETH-USD': ('buy', 12.41, False)})

    def test_at_steady_state_nothing_changes(self):
        # no reduction pending: held gross plus the increases is the planned gross, so the cut is a no-op
        cases = [({}, {'BTC-USD': 0.03, 'ETH-USD': 0.6}, {}),
                 ({}, {'BTC-USD': 0.03, 'ETH-USD': 0.6}, {'BTC-USD': 1.0, 'ETH-USD': 2.0}),
                 ({'BTC-USD': 0.05}, {'BTC-USD': 0.02, 'ETH-USD': 0.5}, {}),
                 ({'ETH-USD': 0.4}, {'BTC-USD': 0.05, 'SOL-USD': 3.0}, {'SOL-USD': 1.0}),
                 ({}, {'BTC-USD': 0.1, 'ETH-USD': 1.0}, {})]  # over the cap: gross_scale scales the targets, as before
        for exposure, mirror, have in cases:
            for whole in (True, False):
                with self.subTest(exposure=exposure, mirror=mirror, have=have, whole=whole):
                    got = perps.plan(exposure, mirror, have, INSTRUMENTS, BOOKS, 5000, whole=whole)
                    with patch.object(perps, '_increase_cuts', lambda *a, **k: None):
                        before = perps.plan(exposure, mirror, have, INSTRUMENTS, BOOKS, 5000, whole=whole)
                    self.assertEqual(got, before)
                    self.assertTrue(planned(got))

    def test_the_kalshi_bet_hedge_is_exempt(self):
        # $5,000 of BTC mirror is being sold off while new bets need a short 1 ETH hedge (10 contracts, $2,693):
        # the hedge goes out in full though no reduction has filled yet, as a reserve never cuts a hedge
        have = {'BTC-USD': 5.95}
        rows = perps.plan({'ETH-USD': 1.0}, {}, have, INSTRUMENTS, BOOKS, 5000, whole=False)
        self.assertEqual(planned(rows), {'BTC-USD': ('sell', 5.95, True), 'ETH-USD': ('sell', 10.0, False)})
        # on the same coin the hedge part is exempt and the mirror part (another -0.5 ETH) waits; on another coin a
        # mirror increase waits too
        rows = perps.plan({'ETH-USD': 1.0}, {'ETH-USD': -0.5, 'SOL-USD': 5.0}, have, INSTRUMENTS, BOOKS, 7500, whole=False)
        got = planned(rows)
        self.assertEqual(got['BTC-USD'], ('sell', 5.95, True))
        self.assertEqual(got['ETH-USD'][:2], ('sell', 10.0))
        self.assertEqual({r['product']: r for r in rows}['ETH-USD']['target'], -15.0)
        self.assertNotIn('SOL-USD', got)

    def test_a_reserve_that_the_hedges_overshoot_holds_a_mirror_buy_on_another_coin(self):
        # Issue #3593 (risk verdict on #3590, point 5): $4,500 reserved, a 1 ETH bet hedge netted with a +0.5 ETH
        # mirror (sell 5 contracts, exempt) and a +0.01 BTC mirror. Before: buy 1 BTC, worst case $6,686 on a $5,000
        # cap. Now the BTC buy is held, and with no reduction pending the hold names the reserve, not a reduction.
        for whole in (True, False):
            with self.subTest(whole=whole):
                rows = perps.plan({'ETH-USD': 1.0}, {'ETH-USD': 0.5, 'BTC-USD': 0.01}, {}, INSTRUMENTS, BOOKS, 5000,
                                  whole=whole, outside=4500)
                self.assertEqual(planned(rows), {'ETH-USD': ('sell', 5.0, False)})  # the hedge still goes out
                btc = {r['product']: r for r in rows}['BTC-USD']
                self.assertEqual(btc['side'], 'hold')
                self.assertEqual(btc['status'], 'held: $4,500 reserved (held in place, outside this plan or unpriced) '
                                                'leaves no room after the hedges (gross cap)')


class InACycle(_Minors):
    def test_a_delisted_coin_at_the_whole_cap_leaves_the_held_hedge_alone(self):
        """Full cycle on the recorded OKX demo replies: DOGE delisted with $5,000 of notional (the whole cap), BTC -5 held
        as the hedge of 0.05 BTC of bets. Before: buy 5 (flatten the hedge). Now: no BTC order."""
        listed = self.okx.instruments()
        without_doge = {p: i for p, i in listed.items() if p != 'DOGE-USD'}
        with patch.object(self.okx, 'instruments', return_value=without_doge):
            self.http.positions = held(DOGE=(-2, '5000'), BTC=(-5, '4198.86'))
            out = self.run_cycle({'BTC-USD': 0.05})
        self.assertEqual(out['outside_notional'], 5000.0)
        self.assertNotIn('BTC-USD', {t['product'] for t in out['trades'] if t.get('client_id')})
        self.assertEqual([o for o in self.orders() if o['instId'] == 'BTC-USDT-SWAP'], [])

    def test_the_mirror_is_cut_reduce_only_by_a_reserve_in_a_cycle(self):
        listed = self.okx.instruments()
        without_doge = {p: i for p, i in listed.items() if p != 'DOGE-USD'}
        with patch.object(self.okx, 'instruments', return_value=without_doge):
            self.http.positions = held(DOGE=(-2, '5000'), BTC=(4, '3359'))  # the mirror's 4 BTC, the whole cap reserved
            self.run_cycle({}, MIRROR)
        btc = [o for o in self.orders() if o['instId'] == 'BTC-USDT-SWAP']
        self.assertEqual([(o['side'], o['sz'], o.get('reduceOnly')) for o in btc], [('sell', '4', True)])


if __name__ == '__main__':
    unittest.main()
