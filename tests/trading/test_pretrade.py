"""The pre-trade checklist (``lab.trading.pretrade``) on invented quotes, bars, assets and accounts, with the three defects of
2026-10-28/29 as known answers: NOW's 130.00 reference against a 143.46 / 156.45 quote, a daily series one session
behind the quotes, and shorts that are restricted, hard to borrow or fractional. Nothing reaches a broker."""
from __future__ import annotations

import unittest
from datetime import date, datetime, timezone

from hypothesis import HealthCheck, given, settings, strategies as st

from lab.trading import pretrade as P

BOUNDED = settings(derandomize=True, max_examples=200, database=None, deadline=None,
                   suppress_health_check=[HealthCheck.too_slow])
ASSET = {'shortable': True, 'easy_to_borrow': True, 'marginable': True, 'fractionable': True}
ACCOUNT = {'shorting_enabled': True, 'multiplier': '2'}
# Thu 2026-10-29 10:30 ET (14:30 UTC): the last completed session is Wed 2026-10-28
THU = datetime(2026, 10, 29, 14, 30, tzinfo=timezone.utc)


class PrintCurrent(unittest.TestCase):
    """#3540: one staleness rule for a stock's last trade: on or after the newest session that has opened."""

    def test_a_print_is_current_from_its_session_until_the_next_bell(self):
        at = lambda s: datetime.fromisoformat(s)
        friday_close = '2026-09-25T19:59:59.5Z'
        cases = [('2026-09-25T21:00:00+00:00', True),   # Friday after the close
                 ('2026-09-26T15:00:00+00:00', True),   # Saturday
                 ('2026-09-28T13:29:00+00:00', True),   # Monday 09:29 New York, before the bell
                 ('2026-09-28T13:30:00+00:00', False),  # Monday's bell: a Friday print is not Monday's price
                 ('2026-09-29T15:00:00+00:00', False)]
        for now, want in cases:
            with self.subTest(now=now):
                self.assertIs(P.print_current(friday_close, at(now)), want)
        self.assertTrue(P.print_current('2026-09-28T12:00:00Z', at('2026-09-28T14:00:00+00:00')))  # pre-market today
        self.assertTrue(P.print_current('2026-11-25T20:59:00Z', at('2026-11-26T16:00:00+00:00')))  # Thanksgiving
        for t in (None, '', 'garbage', '2026-09-28T14:00:00'):  # no readable, zoned time: not current
            with self.subTest(t=t):
                self.assertFalse(P.print_current(t, at('2026-09-28T14:05:00+00:00')))


class Dislocation(unittest.TestCase):
    def test_the_now_case_blocks(self):
        c = P.price_dislocation(130.00, 143.46, 156.45, bar_close=150.13 * 0.97)
        self.assertEqual(c.status, 'block')
        self.assertIn('outside the quote', c.reason)
        self.assertEqual(c.detail['mid'], 149.955)

    def test_agreeing_reference_passes(self):
        self.assertEqual(P.price_dislocation(100.02, 100.00, 100.04, bar_close=99.5).status, 'pass')

    def test_far_from_mid_inside_a_wide_quote_blocks(self):
        c = P.price_dislocation(91, 90, 110)  # inside the touch, but 900 bp under the mid
        self.assertEqual(c.status, 'block')
        self.assertIn('from the mid', c.reason)

    def test_wide_spread_warns(self):
        c = P.price_dislocation(100, 98.5, 101.5)
        self.assertEqual((c.status, round(c.detail['spread_bp'])), ('warn', 305))

    def test_far_from_the_daily_bar_blocks(self):
        c = P.price_dislocation(100, 99.99, 100.01, bar_close=140)
        self.assertEqual(c.status, 'block')
        self.assertIn('daily close', c.reason)

    def test_missing_or_stale_inputs_are_unknown(self):
        self.assertEqual(P.price_dislocation(None, 1, 2).status, 'unknown')
        self.assertEqual(P.price_dislocation(1.5, None, 2).status, 'unknown')
        self.assertEqual(P.price_dislocation(1.5, 2, 1).status, 'unknown')
        self.assertEqual(P.price_dislocation(1.5, 0, 2).status, 'unknown')
        self.assertEqual(P.price_dislocation(float('nan'), 1, 2).status, 'unknown')
        self.assertEqual(P.price_dislocation(100, 99.99, 100.01, quote_age_s=3600).status, 'unknown')

    @BOUNDED
    @given(st.floats(1, 1e4), st.floats(0, 0.009))
    def test_mid_with_a_tight_quote_always_passes(self, mid, half):
        self.assertEqual(P.price_dislocation(mid, mid * (1 - half), mid * (1 + half)).status, 'pass')

    @BOUNDED
    @given(st.floats(1, 1e4), st.floats(0, 0.05), st.floats(1.02, 5))
    def test_outside_the_touch_always_blocks(self, mid, half, k):
        bid, ask = mid * (1 - half), mid * (1 + half)
        self.assertEqual(P.price_dislocation(ask * k, bid, ask).status, 'block')
        self.assertEqual(P.price_dislocation(bid / k, bid, ask).status, 'block')


class Sessions(unittest.TestCase):
    def test_calendar(self):
        self.assertFalse(P.is_session(date(2026, 11, 26)))  # Thanksgiving
        self.assertFalse(P.is_session(date(2026, 10, 31)))  # Saturday
        self.assertEqual(P.previous_session(date(2026, 11, 2)), date(2026, 10, 30))
        self.assertEqual(P.previous_session(date(2026, 11, 27)), date(2026, 11, 25))

    def test_last_completed_session(self):
        self.assertEqual(P.last_completed_session(THU), date(2026, 10, 28))
        self.assertEqual(P.last_completed_session(datetime(2026, 10, 29, 20, 0, tzinfo=timezone.utc)), date(2026, 10, 29))
        # the day after Thanksgiving closes at 13:00 ET (18:00 UTC)
        self.assertEqual(P.last_completed_session(datetime(2026, 11, 27, 18, 5, tzinfo=timezone.utc)), date(2026, 11, 27))
        self.assertEqual(P.last_completed_session(datetime(2026, 11, 27, 17, 55, tzinfo=timezone.utc)), date(2026, 11, 25))
        # Monday before the open: Friday
        self.assertEqual(P.last_completed_session(datetime(2026, 11, 2, 13, 0, tzinfo=timezone.utc)), date(2026, 10, 30))


class BarLag(unittest.TestCase):
    def test_current_bars_pass(self):
        self.assertEqual(P.bar_lag('2026-10-28', THU).status, 'pass')

    def test_one_session_behind_blocks(self):
        c = P.bar_lag(date(2026, 10, 27), THU)
        self.assertEqual((c.status, c.detail['sessions_behind']), ('block', 1))
        self.assertEqual(c.reason, 'daily bars lag the quote by 1 session')

    def test_weekends_and_holidays_are_not_lag(self):
        mon = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(P.bar_lag('2026-10-30', mon).status, 'pass')
        self.assertEqual(P.bar_lag('2026-10-29', mon).detail['sessions_behind'], 1)
        fri = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(P.bar_lag('2026-11-25', fri).status, 'pass')

    def test_partial_bar_warns_and_missing_is_unknown(self):
        self.assertEqual(P.bar_lag('2026-10-29', THU).status, 'warn')
        self.assertEqual(P.bar_lag(None, THU).status, 'unknown')
        self.assertEqual(P.bar_lag('junk', THU).status, 'unknown')
        self.assertEqual(P.bar_lag('2026-10-28', datetime(2026, 10, 29, 14, 30)).status, 'unknown')
        self.assertEqual(P.bar_lag('2030-01-02', datetime(2030, 1, 3, 15, tzinfo=timezone.utc)).status, 'unknown')


class Shorts(unittest.TestCase):
    def check(self, qty=10, asset=ASSET, account=ACCOUNT, **kw):
        kw.setdefault('on', date(2026, 10, 29))
        kw.setdefault('prior_close', 100)
        kw.setdefault('low_today', 97)
        return P.short_restriction(qty, asset=asset, account=account, **kw)

    def test_clean_short_passes(self):
        self.assertEqual(self.check().status, 'pass')

    def test_rule_201_blocks_today_and_next_session(self):
        c = self.check(low_today=89.99)
        self.assertEqual(c.status, 'block')
        self.assertIn('Rule 201', c.reason)
        self.assertEqual(self.check(low_today=90.0).status, 'block')  # exactly 10% triggers
        self.assertEqual(self.check(low_today=90.01).status, 'pass')
        nxt = self.check(on=date(2026, 10, 30), ssr_triggered_on=date(2026, 10, 29), low_today=99)
        self.assertEqual(nxt.status, 'block')
        # over a weekend the next session is Monday
        mon = self.check(on=date(2026, 11, 2), ssr_triggered_on=date(2026, 10, 30), low_today=99)
        self.assertEqual(mon.status, 'block')
        later = self.check(on=date(2026, 11, 3), ssr_triggered_on=date(2026, 10, 30), low_today=99)
        self.assertEqual(later.status, 'pass')

    def test_rule_201_lets_a_non_marketable_limit_through_with_a_warning(self):
        self.assertEqual(self.check(low_today=80, marketable=False).status, 'warn')

    def test_borrow_and_account_flags_block(self):
        self.assertEqual(self.check(asset={**ASSET, 'shortable': False}).reason, 'not shortable at Alpaca')
        self.assertEqual(self.check(asset={**ASSET, 'easy_to_borrow': False}).reason, 'hard to borrow at Alpaca')
        self.assertEqual(self.check(asset={**ASSET, 'marginable': False}).reason, 'not marginable at Alpaca')
        self.assertEqual(self.check(account={**ACCOUNT, 'shorting_enabled': False}).status, 'block')
        self.assertEqual(self.check(account={**ACCOUNT, 'multiplier': '1'}).status, 'block')

    def test_fractional_and_zero_sizes_block(self):
        self.assertIn('size_zero', self.check(qty=0.25).reason)
        self.assertIn('size_zero', self.check(qty=0).reason)
        self.assertIn('size_zero', self.check(qty=None).reason)
        frac = self.check(qty=2.75)
        self.assertEqual((frac.status, frac.detail['whole_shares']), ('block', 2))

    def test_missing_records_are_unknown(self):
        self.assertEqual(self.check(asset=None).status, 'unknown')
        self.assertEqual(self.check(asset={'error': 'HTTPError'}).status, 'unknown')
        self.assertEqual(self.check(account=None).status, 'unknown')
        self.assertEqual(self.check(on=None).status, 'unknown')
        self.assertEqual(self.check(prior_close=None).status, 'unknown')


class Checklist(unittest.TestCase):
    def market(self, **kw):
        base = dict(bid=99.99, ask=100.01, quote_at=THU, last_bar='2026-10-28', bar_close=99.0, prior_close=99.0,
                    low_today=98.0, asset=ASSET, account=ACCOUNT)
        return P.Market(**{**base, **kw})

    def test_clean_long_entry(self):
        out = P.checklist(P.Intent('SPY', 'buy', 10, 100.0), self.market(), now=THU)
        self.assertTrue(out['allowed'])
        self.assertEqual([c['name'] for c in out['checks']], ['price_dislocation', 'bar_lag'])

    def test_the_now_short_is_blocked_three_ways(self):
        m = self.market(bid=143.46, ask=156.45, last_bar='2026-10-27', prior_close=150.13, low_today=130.0)
        out = P.checklist(P.Intent('NOW', 'sell', 0.25, 130.0, opens_short=True), m, now=THU)
        self.assertFalse(out['allowed'])
        self.assertEqual(out['blocked_by'], ['price_dislocation', 'bar_lag', 'short_restriction'])
        whole = P.checklist(P.Intent('NOW', 'sell', 3, 150.0, opens_short=True), self.market(
            bid=149.9, ask=150.1, bar_close=151.0, prior_close=150.13 / 0.95, low_today=130.0), now=THU)
        self.assertEqual(whole['blocked_by'], ['short_restriction'])
        self.assertIn('Rule 201', whole['reasons'][0])

    def test_unknown_blocks_an_entry_but_never_an_exit(self):
        m = self.market(bid=None, ask=None, last_bar=None)
        self.assertFalse(P.checklist(P.Intent('SPY', 'buy', 1, 100.0), m, now=THU)['allowed'])
        out = P.checklist(P.Intent('SPY', 'sell', 1, 100.0, reduces=True), m, now=THU)
        self.assertTrue(out['allowed'])
        self.assertEqual({c['status'] for c in out['checks']}, {'unknown'})

    def test_stale_quote_blocks_entry(self):
        out = P.checklist(P.Intent('SPY', 'buy', 1, 100.0), self.market(), now=THU.replace(hour=16))
        self.assertEqual(out['blocked_by'], ['price_dislocation'])


if __name__ == '__main__':
    unittest.main()


class Snapshots(unittest.TestCase):
    NOW_SNAP = {'latestTrade': {'p': 130.0, 't': '2026-10-28T23:59:58.123456789Z'},
                'latestQuote': {'bp': 143.46, 'ap': 156.45, 't': '2026-10-28T23:59:59.5Z'},
                'dailyBar': {'o': 151, 'h': 152, 'l': 145.6, 'c': 145.6, 't': '2026-10-28T04:00:00Z'},
                'prevDailyBar': {'c': 150.13, 't': '2026-10-27T04:00:00Z'}}

    def test_the_now_print_is_flagged(self):
        out = P.snapshot_check(self.NOW_SNAP, datetime(2026, 10, 29, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(out['status'], 'block')
        self.assertIs(out['ssr'], False)  # the regular-session low was 3% down, no Rule 201 trigger

    def test_rule_201_from_the_daily_low(self):
        snap = {**self.NOW_SNAP, 'latestTrade': {'p': 130.0}, 'latestQuote': {'bp': 129.9, 'ap': 130.1, 't': '2026-10-29T14:30:00Z'},
                'dailyBar': {'l': 128.0, 'c': 130.0, 't': '2026-10-29T04:00:00Z'}, 'prevDailyBar': {'c': 150.13}}
        out = P.snapshot_check(snap, THU)
        self.assertEqual((out['status'], out['ssr']), ('pass', True))

    def test_empty_or_bad_snapshots_never_raise(self):
        for snap in (None, {}, {'latestQuote': {'t': 'junk'}}, {'dailyBar': {'t': 5}}):
            out = P.snapshot_check(snap, THU)
            self.assertEqual(out['status'], 'unknown')
            self.assertIsNone(out['ssr'])

    def test_datetime_last_bar_same_day_ssr_and_bad_iso_stamp(self):
        self.assertEqual(P.bar_lag(datetime(2026, 10, 28, 20, 0, tzinfo=timezone.utc), THU).status, 'pass')
        on = date(2026, 10, 29)
        restricted, why = P.rule_201(100.0, 99.0, on, triggered_on=on)
        self.assertTrue(restricted)
        self.assertIn('triggered today', why)
        self.assertIsNone(P._stamp('2026-10-29Tnot-a-time'))
        self.assertIsNone(P._stamp('2026-10-29T12:00:00.123456789+bad'))

    def test_the_daily_range_binds_only_inside_its_own_session(self):
        quote = {'bp': 140.0, 'ap': 141.0, 't': '2026-10-29T14:30:00Z'}
        today = {'latestTrade': {'p': 140.5}, 'latestQuote': quote,
                 'dailyBar': {'l': 145.0, 'h': 150.0, 'c': 146.0, 't': '2026-10-29T04:00:00Z'}}
        out = P.snapshot_check(today, THU)
        self.assertEqual(out['status'], 'block')
        self.assertIn('outside the daily bar 145 - 150', out['reason'])
        gap = {**today, 'dailyBar': {**today['dailyBar'], 't': '2026-10-28T04:00:00Z'}}  # yesterday's bar: a gap is fine
        self.assertEqual(P.snapshot_check(gap, THU)['status'], 'pass')
        self.assertEqual(P.snapshot_check(today, THU, reference=147.0)['reason'], 'reference 147 is outside the quote 140 / 141')
        self.assertEqual(P.price_dislocation(147.0, 146.0, 148.0, bar_low=145.0, bar_high=150.0).status, 'pass')


class ShortLimits(unittest.TestCase):
    """ADR 0019 OD3 on a $100,000 account, every name at $100 with a 1,000,000-share ADV (1% = 10,000 shares)."""
    EQ = 100_000.0

    def limits(self, orders, positions=None, adv=None, prices=None):
        names = {o[0] for o in orders} | set(positions or {})
        return P.short_limits([{'symbol': s, 'side': side, 'qty': str(q)} for s, side, q in orders], positions or {},
                              self.EQ, {s: 1e6 for s in names} if adv is None else adv,
                              {s: 100.0 for s in names} if prices is None else prices)

    def test_a_short_inside_every_limit_passes(self):
        self.assertEqual(self.limits([('B', 'sell', 60)], {'A': -180}), {})  # gross 24%, net -24%, B 6%

    def test_net_below_minus_25_percent_withholds(self):
        out = self.limits([('B', 'sell', 60)], {'A': -200, 'E': -10})
        self.assertEqual((out['B']['limit'], out['B']['net']), ('net', -0.27))

    def test_short_gross_over_50_percent_withholds_even_with_net_inside(self):
        out = self.limits([('B', 'sell', 60)], {'L': 400, 'A': -450})
        self.assertEqual((out['B']['limit'], out['B']['short_gross'], out['B']['net']), ('short_gross', 0.51, -0.11))

    def test_a_name_over_10_percent_of_equity_withholds_the_whole_order_never_trims(self):
        out = self.limits([('B', 'sell', 60)], {'B': -50})  # enlarges -50 to -110: $11,000
        self.assertEqual((out['B']['limit'], out['B']['after']), ('name_equity', -110.0))

    def test_a_name_over_1_percent_of_its_adv_withholds(self):
        out = self.limits([('B', 'sell', 60)], adv={'B': 5_000})
        self.assertEqual(out['B']['limit'], 'name_adv')
        self.assertIn('1.20% of the 20-day ADV', out['B']['reason'])

    def test_a_missing_adv_withholds(self):
        for adv in ({}, {'B': None}, {'B': 0}, {'B': float('nan')}):
            self.assertEqual(self.limits([('B', 'sell', 60)], adv=adv)['B']['limit'], 'adv_unknown')

    def test_a_missing_price_or_equity_withholds(self):
        self.assertEqual(self.limits([('B', 'sell', 60)], {'A': -10}, prices={'B': 100.0})['B']['limit'], 'price_unknown')
        self.assertEqual(P.short_limits([{'symbol': 'B', 'side': 'sell', 'qty': '1'}], {}, None, {'B': 1e6}, {'B': 1.0})
                         ['B']['limit'], 'equity_unknown')

    def test_a_reduction_of_a_short_or_a_long_order_always_passes(self):
        over = {'A': -600, 'B': -300}  # 90% short gross, net -90%: past every limit already
        self.assertEqual(self.limits([('A', 'buy', 100), ('C', 'buy', 50), ('B', 'buy', 300)], over, adv={}), {})
        self.assertEqual(self.limits([('L', 'sell', 100)], {'L': 100, **over}), {})  # sells a long to flat: no short

    def test_an_unfilled_buy_never_counts_toward_the_net(self):
        out = self.limits([('D', 'buy', 300), ('B', 'sell', 60)], {'A': -200, 'E': -10})
        self.assertEqual(out['B']['limit'], 'net')  # counting D's buy would put the net at +3%

    def test_openers_are_judged_in_order_on_the_book_the_passed_ones_leave(self):
        out = self.limits([('B', 'sell', 60), ('C', 'sell', 60)], {'L': 400, 'A': -400})  # B: gross 46%; C: 52%
        self.assertEqual(sorted(out), ['C'])
        self.assertEqual(out['C']['limit'], 'short_gross')
