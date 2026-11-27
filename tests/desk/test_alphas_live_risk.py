"""``risk.live`` counts what a sleeve realized since its NAV point, and an executed stop reads as executed (critique
round 4, ranks 2 and 23).

The fixture (``tests/fixtures/desk_2026-10-08_2132.json``) is the 2026-10-08 21:32 UTC /api/desk, trimmed by
``tests/fixtures/make_desk_2026-10-08_2132.py``, whose docstring lists what is kept and what is reconstructed (the
fills' splits, the journal's marks, weights and notional, the stop state). crypto-trend's ETH minute stop sold
1.887818844 ETH at 2,486.07 at 15:21:24Z, after its 00:10 UTC NAV point; the served estimate (used_est 0.2187) read only
the BTC leg it still holds.

Review of #747: a stop the ledger has not attributed yet (or not synced yet) is counted at the trader's own booking, or
the estimate is null, never the pre-fix 0.2187 (finding 1); the desk and the bell read one entry point,
``alphas.live_risk`` (finding 2); production prices a session fill against the prior UTC close, not its fill price
(finding 4).
"""
from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path

from lab.desk import alphas, book

FIXTURE = json.loads((Path(__file__).parents[1] / 'fixtures' / 'desk_2026-10-08_2132.json').read_text())
NOW = datetime(2026, 10, 8, 21, 32, 46, tzinfo=timezone.utc)
SPECS = {'crypto-trend': {'tier': 'incubation', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'},
         'crypto-trend-basket': {'tier': 'incubation', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'},
         'etf-sma-trend': {'tier': 'promoted', 'allocation': 0.56, 'kill': -0.2, 'kill_basis': 'rule'},
         'etf-tsmom-ls': {'tier': 'promoted', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'}}
SLEEVES = tuple(SPECS)
SERVED = FIXTURE['served']
STOP = {'at': '2026-10-08T15:21:24.893992Z', 'price': 2486.07, 'qty': 1.887818844}  # ledger.recent_fills, ref lab-stop-202610081521-crypto-trend-ETHUSD


def build(fills=..., journal=..., sleeves=None):
    """``alphas[]`` by id, as the service builds it: ``fills`` (``lab.accounting.ledger.sleeve_fills``) and ``journal`` (the account
    job's journal sleeves) default to the fixture's."""
    acc = {**FIXTURE['accounts'], **({'sleeves': sleeves} if sleeves is not None else {})}
    items = book.holdings(acc['alpaca_positions'], acc['sleeves'], None, {}, {}, None)
    full = {'at': FIXTURE['at'], 'accounts': acc, 'plan': FIXTURE['plan']}
    out = alphas.build(full, items, {'coins': []}, specs=SPECS, rows=[], now=NOW, stops=FIXTURE['stops'],
                       fills=FIXTURE['fills'] if fills is ... else fills, journal=FIXTURE['journal'] if journal is ... else journal)
    return {a['id']: a for a in out}


def lean(out, sleeve, asset):
    return next(x for x in out[sleeve]['leanings'] if x['asset'] == asset)


class KnownAnswerTests(unittest.TestCase):
    """Rank 2: crypto-trend reads 22% of its kill after its ETH stop; about 28.5% with the realized loss."""

    def setUp(self):
        self.out = build()

    def test_the_fixture_reproduces_the_served_day_pl(self):
        for s in SLEEVES:  # the open legs' part is the served one: only the realized part is new
            self.assertEqual(self.out[s]['today_pl'], SERVED[s]['today_pl'], s)
        self.assertEqual((SERVED['crypto-trend']['today_pl'], SERVED['crypto-trend']['risk']['live']['used_est']), (-86.26, 0.2187))

    def test_crypto_trend_counts_its_eth_stop(self):
        live = self.out['crypto-trend']['risk']['live']
        # 1.887818844 ETH sold at 2,486.07 against the 00:11Z session price 2,570.50, plus the $11.73 fee
        self.assertAlmostEqual(live['realized_since_usd'], 1.887818844 * (2486.07 - 2570.5) - 11.733124, delta=0.01)
        self.assertAlmostEqual(live['realized_since_usd'], -171.12, delta=0.01)
        self.assertAlmostEqual(live['used_est'], 0.285, delta=0.02)
        s = FIXTURE['accounts']['sleeves']['crypto-trend']  # nav 0.97425, peak 1.02163, capital 9,905
        self.assertAlmostEqual(live['drawdown_est'], s['nav'] * (1 + (-86.26 - 171.12) / s['capital']) / s['peak'] - 1, places=5)
        self.assertGreater(live['used_est'], SERVED['crypto-trend']['risk']['live']['used_est'] + 0.05)  # was 0.2187

    def test_the_basket_has_no_realized_loss_since_its_nav_point(self):
        live = self.out['crypto-trend-basket']['risk']['live']
        self.assertAlmostEqual(live['used_est'], 0.375, delta=0.02)
        self.assertAlmostEqual(live['pp_left'], 0.156, delta=0.005)
        self.assertAlmostEqual(live['realized_since_usd'], -0.14, delta=0.01)  # its 00:11 XRP buy: the fee, at its own price

    def test_etf_sleeves_had_no_fill_since_their_session(self):
        for s in ('etf-sma-trend', 'etf-tsmom-ls'):
            live, was = self.out[s]['risk']['live'], SERVED[s]['risk']['live']
            self.assertEqual(live['realized_since_usd'], 0.0, s)  # the 15:31 SPY fills are a probe's, not the sleeves'
            self.assertAlmostEqual(live['used_est'], was['used_est'], delta=0.01)
            self.assertAlmostEqual(live['drawdown_est'], was['drawdown_est'], delta=0.01)

    def test_the_rule_fields_and_kill_are_unchanged(self):
        for s in SLEEVES:
            risk, was = self.out[s]['risk'], SERVED[s]['risk']
            self.assertEqual({k: risk[k] for k in ('drawdown', 'kill', 'kill_basis', 'used', 'as_of')},
                             {k: was[k] for k in ('drawdown', 'kill', 'kill_basis', 'used', 'as_of')}, s)

    def test_the_estimate_serves_both_parts_and_the_distance_left(self):
        for s in SLEEVES:
            live = self.out[s]['risk']['live']
            self.assertEqual(set(live), {'drawdown_est', 'used_est', 'realized_since_usd', 'pp_left', 'at', 'basis'}, s)
            self.assertEqual(live['pp_left'], round(live['drawdown_est'] - self.out[s]['risk']['kill'], 6), s)
            self.assertEqual(live['at'], FIXTURE['accounts']['alpaca_strategy']['asOf'])
        basis = self.out['crypto-trend']['risk']['live']['basis']
        for part in ('estimate', "open legs' paper day P&L", 'unrealized_intraday_pl', 'realized P&L since risk.as_of',
                     'up to that Alpaca read', 'realized_since_usd', 'attributed by split record', 'the prior UTC close',
                     'fees included', 'the kill rule still checks at the session, on closes'):
            self.assertIn(part, basis)
        self.assertEqual(basis, alphas.LIVE_BASIS)  # every fill attributed: no booking stands in

    def test_without_the_ledger_or_the_marks_there_is_no_estimate_not_a_partial_one(self):
        self.assertIsNone(build(fills=None)['crypto-trend']['risk']['live'])
        out = build(journal=None)  # the marks unread: the stop cannot be priced
        self.assertIsNone(out['crypto-trend']['risk']['live'])
        self.assertIsNone(out['crypto-trend-basket']['risk']['live'])
        # a sleeve with no fill since its NAV point needs no mark
        self.assertEqual(out['etf-sma-trend']['risk']['live']['realized_since_usd'], 0.0)
        # marks journalled for another NAV point (a later session) never price this one's fills
        later = copy.deepcopy(FIXTURE['journal'])
        later['crypto-trend']['updated'] = '2026-10-09T00:10:24.000000+00:00'
        self.assertIsNone(build(journal=later)['crypto-trend']['risk']['live'])
        # a sleeve with a minute stop needs the journal record that says which coins it stopped (weights vs notional)
        bare = copy.deepcopy(FIXTURE['journal'])
        del bare['crypto-trend']['weights']
        self.assertIsNone(build(journal=bare)['crypto-trend']['risk']['live'])


class ExecutedStopTests(unittest.TestCase):
    """Rank 23: the ETH stop filled at 15:21:24Z; its leaning read 'stopped' with nothing to say it had executed."""

    def setUp(self):
        self.out = build()

    def test_crypto_trend_eth_stop_is_executed_with_its_fill(self):
        eth = lean(self.out, 'crypto-trend', 'ETH/USD')
        self.assertEqual((eth['stop_status'], eth['stopped'], eth['held_qty'], eth['planned_qty'], eth['pending']), ('executed', True, 0, 0, None))
        self.assertEqual(eth['stop_fill'], STOP)
        self.assertEqual((eth['stop_fill']['at'][:19], eth['stop_fill']['price']), ('2026-10-08T15:21:24', 2486.07))
        self.assertAlmostEqual(eth['stop_fill']['qty'], 1.8878, places=4)

    def test_stopped_keeps_its_meaning(self):
        for s in ('crypto-trend', 'crypto-trend-basket'):
            served = {x['asset']: x['stopped'] for x in SERVED[s]['leanings']}
            self.assertEqual({x['asset']: x['stopped'] for x in self.out[s]['leanings']}, served, s)

    def test_a_preview_stop_is_a_preview_and_no_stop_is_null(self):
        basket = {x['asset']: x for x in self.out['crypto-trend-basket']['leanings']}
        listed = FIXTURE['plan']['value']['crypto']['sleeves']['crypto-trend-basket']['stopped']
        self.assertEqual(listed, ['ARB/USD', 'BCH/USD', 'BTC/USD', 'LDO/USD', 'LTC/USD', 'SOL/USD'])
        blocked = {c for c, s in FIXTURE['stops']['crypto-trend-basket'].items() if s['blocked']}
        self.assertEqual(blocked, {'GRT/USD', 'LINK/USD', 'ONDO/USD', 'POL/USD', 'SKY/USD', 'UNI/USD'})  # stopped at earlier sessions
        for coin, x in basket.items():
            want = 'preview' if coin in listed else 'executed' if coin in blocked else None
            self.assertEqual((x['stop_status'], x['stop_fill']), (want, None), coin)  # daily-close stops: no intraday stop fill
        btc = lean(self.out, 'crypto-trend', 'BTC/USD')
        self.assertEqual((btc['stopped'], btc['stop_status'], btc['stop_fill']), (False, None, None))
        for x in self.out['etf-sma-trend']['leanings']:  # no exit rule: never stopped
            self.assertEqual((x['stop_status'], x['stop_fill']), (None, None), x['asset'])

    def test_an_earlier_stop_is_executed_without_a_fill(self):
        # the trader still blocks ETH; a later session moved the NAV point past the fill: no fill since that session
        sleeves = copy.deepcopy(FIXTURE['accounts']['sleeves'])
        sleeves['crypto-trend']['updated'] = '2026-10-09T00:10:24.000000+00:00'
        eth = lean(build(sleeves=sleeves), 'crypto-trend', 'ETH/USD')
        self.assertEqual((eth['stopped'], eth['stop_status'], eth['stop_fill']), (True, 'executed', None))
        eth = lean(build(fills=None), 'crypto-trend', 'ETH/USD')  # the ledger unread: the trader's block still says it fired
        self.assertEqual((eth['stop_status'], eth['stop_fill']), ('executed', None))

    def test_the_ledger_alone_says_a_stop_executed(self):
        out = {a['id']: a for a in alphas.build(
            {'at': FIXTURE['at'], 'accounts': FIXTURE['accounts'], 'plan': FIXTURE['plan']},
            book.holdings(FIXTURE['accounts']['alpaca_positions'], FIXTURE['accounts']['sleeves'], None, {}, {}, None),
            {'coins': []}, specs=SPECS, rows=[], now=NOW, stops=None, fills=FIXTURE['fills'], journal=FIXTURE['journal'])}
        eth = lean(out, 'crypto-trend', 'ETH/USD')  # no stop state served: stopped unknown, the fill still known
        self.assertEqual((eth['stopped'], eth['stop_status'], eth['stop_fill']), (None, 'executed', STOP))


# The trader books a minute stop at the last trade that fired it (lab.trading.live.check_intraday_stops: notional × (price / mark
# − 1), before fees). /api/desk serves neither that trade nor the booking; the stop level 2,490.64 stands in for it here.
ETH_NOTIONAL = 1.887818844 * 2570.5
BOOKED = round(ETH_NOTIONAL * (2490.63991062935 / 2570.5 - 1), 2)


def unattributed(fills, path='intraday_stop', status='unattributed'):
    """``fills`` with those of split path ``path`` as ``lab.accounting.ledger.sleeve_fills`` serves them before ``attribute`` joins
    their split record (``status`` None) or while it cannot (``'unattributed'``): no path, no sleeves."""
    out = copy.deepcopy(fills)
    for f in out:
        if f['path'] == path:
            f.update(status=status, path=None, sleeves={})
    return out


def booked_journal(realized_pnl=BOOKED):
    journal = copy.deepcopy(FIXTURE['journal'])
    if realized_pnl is not None:
        journal['crypto-trend']['realized_pnl'] = realized_pnl
    return journal


class StopNotInTheLedgerYetTests(unittest.TestCase):
    """Review of #747, finding 1: before the ledger attributes the ETH stop fill (status None until ``attribute`` runs,
    ``'unattributed'`` until its split record is read) or before it syncs it at all (every 5 minutes), the open legs have
    already dropped ETH (the trader pops it from the journal at once). The estimate then reads the trader's own booking of
    its minute stops, labelled so, or is null; it never falls back to the pre-fix 0.2187."""

    def live(self, out, sleeve='crypto-trend'):
        return out[sleeve]['risk']['live']

    def test_an_unattributed_stop_fill_reads_the_traders_booking(self):
        for status in (None, 'unattributed'):
            out = build(fills=unattributed(FIXTURE['fills'], status=status), journal=booked_journal())
            live = self.live(out)
            self.assertEqual(live['realized_since_usd'], BOOKED, status)
            self.assertEqual(live['basis'], alphas.LIVE_BASIS_BOOKED, status)
            self.assertIn("at the trader's own booking", live['basis'])
            self.assertGreater(live['used_est'], SERVED['crypto-trend']['risk']['live']['used_est'] + 0.05, status)  # not 0.2187
            s = FIXTURE['accounts']['sleeves']['crypto-trend']
            self.assertAlmostEqual(live['drawdown_est'], s['nav'] * (1 + (-86.26 + BOOKED) / s['capital']) / s['peak'] - 1, places=5)

    def test_a_stop_the_ledger_has_not_synced_yet_reads_the_traders_booking(self):
        fills = [f for f in FIXTURE['fills'] if f['path'] != 'intraday_stop']  # the 5-minute gap after the stop
        live = self.live(build(fills=fills, journal=booked_journal()))
        self.assertEqual((live['realized_since_usd'], live['basis']), (BOOKED, alphas.LIVE_BASIS_BOOKED))

    def test_without_the_traders_booking_it_is_null_not_the_open_legs_alone(self):
        # the critic's probe: an unattributed ETH stop fill served used_est 0.2187, the pre-fix value
        self.assertIsNone(self.live(build(fills=unattributed(FIXTURE['fills']))))
        self.assertIsNone(self.live(build(fills=[f for f in FIXTURE['fills'] if f['path'] != 'intraday_stop'])))

    def test_once_attributed_the_fill_replaces_the_booking(self):
        live = self.live(build(journal=booked_journal()))  # the journal still holds the booking: never counted twice
        self.assertAlmostEqual(live['realized_since_usd'], -171.12, delta=0.01)
        self.assertEqual(live['basis'], alphas.LIVE_BASIS)

    def test_the_other_sleeves_do_not_wait_for_crypto_trends_stop(self):
        out = build(fills=unattributed(FIXTURE['fills']), journal=booked_journal(None))
        self.assertIsNone(self.live(out))
        # the basket has no minute stop, so a lab-stop- fill is never its own; the ETF sleeves trade no crypto
        self.assertAlmostEqual(self.live(out, 'crypto-trend-basket')['realized_since_usd'], -0.14, delta=0.01)
        self.assertEqual(self.live(out, 'crypto-trend-basket')['basis'], alphas.LIVE_BASIS)
        for s in ('etf-sma-trend', 'etf-tsmom-ls'):
            self.assertEqual(self.live(out, s)['realized_since_usd'], 0.0, s)

    def test_a_session_fill_not_attributed_yet_is_null_for_every_crypto_sleeve(self):
        out = build(fills=unattributed(FIXTURE['fills'], path='crypto_session', status=None), journal=booked_journal())
        self.assertIsNone(self.live(out, 'crypto-trend-basket'))  # the 00:11 XRP buy: whose is not known yet
        self.assertIsNone(self.live(out))  # it could be crypto-trend's as well
        self.assertEqual(self.live(out, 'etf-sma-trend')['realized_since_usd'], 0.0)  # a crypto fill is never an ETF's
        probe = copy.deepcopy(FIXTURE['fills'])
        for f in probe:
            if f['status'] == 'direct':
                f['status'] = None  # a probe not attributed yet: bot False, never a sleeve's
        self.assertAlmostEqual(self.live(build(fills=probe), 'crypto-trend')['realized_since_usd'], -171.12, delta=0.01)

    def test_a_fill_after_the_alpaca_read_is_still_in_the_open_legs(self):
        later = {**FIXTURE['fills'][4], 'id': 'later', 'symbol': 'BTC/USD', 'qty': 0.06, 'price': 80000.0, 'fee': 12.0,
                 'at': '2026-10-08T21:31:42Z', 'path': 'crypto_session', 'client_order_id': 'lab-x'}  # 1 s after asOf
        live = self.live(build(fills=FIXTURE['fills'] + [later]))
        self.assertAlmostEqual(live['realized_since_usd'], -171.12, delta=0.01)


class SharedEntryPointTests(unittest.TestCase):
    """Review of #747, finding 2: the desk and the bell (lab.core.notifications' kill_near on the estimate, draft #745) read
    ``risk.live`` through one function, ``alphas.live_risk``, from the same inputs; the old six-argument ``risk_live``
    call fails loudly instead of serving the open legs alone."""

    def test_the_bell_reads_what_the_desk_serves(self):
        out = build()
        acc = FIXTURE['accounts']
        items = book.holdings(acc['alpaca_positions'], acc['sleeves'], None, {}, {}, None)
        for name in SLEEVES:
            served = acc['sleeves'][name]
            # the account job's own record, as the bell holds it: the served fields and the journal's marks, weights, notional
            record = {**{k: served[k] for k in ('tier', 'kind', 'capital', 'nav', 'peak', 'updated') if k in served},
                      **FIXTURE['journal'][name]}
            got = alphas.live_risk(name, record, SPECS[name]['kill'], items, acc['alpaca_strategy'], fills=FIXTURE['fills'], journal=record)
            self.assertEqual(got, out[name]['risk']['live'], name)
        self.assertIsNone(alphas.live_risk(name, record, SPECS[name]['kill'], items, acc['alpaca_strategy'], fills=None, journal=record))

    def test_the_old_call_fails_loudly(self):
        with self.assertRaises(TypeError):
            alphas.risk_live(0.97, 1.0, -0.25, -10.0, 1000.0, {'status': 'current'})  # #745's call before this review
        with self.assertRaises(TypeError):
            alphas.risk_live(0.97, 1.0, -0.25, -10.0, 1000.0, {'status': 'current'}, 0.0)  # realized is keyword-only


class RealizedRuleTests(unittest.TestCase):
    """``realized_since`` on its own: a sale books the leg's move from its mark, a buy what it paid over it, fees split
    by absolute fraction; unknown is null, never 0."""

    AS_OF = '2026-10-08T00:10:00+00:00'

    def fill(self, side, qty, price, fee=0.0, sleeves=None, at='2026-10-08T12:00:00Z', symbol='ETH/USD', **kw):
        return {'id': f'{side}{qty}{price}', 'symbol': symbol, 'side': side, 'qty': qty, 'price': price, 'fee': fee, 'at': at,
                'status': 'split', 'path': 'crypto_session', 'sleeves': {'a': 1.0} if sleeves is None else sleeves,
                'client_order_id': 'lab-2026-10-08-crypto-0010-ETHUSD', 'bot': True, **kw}

    def realized(self, fills, marks=None, name='a', as_of=AS_OF, **kw):
        return alphas.realized_since(name, as_of, fills, {'marks': {'ETHUSD': 100.0} if marks is None else marks}, **kw)

    def test_a_sale_books_the_move_from_the_mark_and_a_buy_what_it_paid_over_it(self):
        self.assertAlmostEqual(self.realized([self.fill('sell', 2, 90.0, fee=1.0)]), -21.0)
        self.assertAlmostEqual(self.realized([self.fill('buy', 2, 101.0, fee=0.5)]), -2.5)
        self.assertAlmostEqual(self.realized([self.fill('sell', 2, 90.0, fee=1.0), self.fill('buy', 2, 101.0, fee=0.5)]), -23.5)

    def test_a_session_fill_is_priced_against_the_prior_close_not_its_own_price(self):
        # Review of #747, finding 4. The 00:10 UTC session's marks are the 00:00 UTC closes (lab.trading.live: the completed
        # bar); its orders fill about a minute later, at other prices. crypto-trend's 00:11 ETH buy, 0.075677453 at
        # 2,570.50, against a close of 2,560.00 (an example: /api/desk serves no close of that bar), less its 25 bp fee.
        buy = self.fill('buy', 0.075677453, 2570.5, fee=0.075677453 * 2570.5 * 0.0025, at='2026-10-08T00:11:07.837098Z')
        self.assertAlmostEqual(self.realized([buy], marks={'ETHUSD': 2560.0}), -0.075677453 * 10.5 - 0.4863, places=3)
        self.assertAlmostEqual(self.realized([buy], marks={'ETHUSD': 2570.5}), -0.4863, places=3)  # the fixture's stand-in
        # the same on the 21:32 desk: the ETH stop against a close of 2,560.00 instead of the 00:11 fill price 2,570.50
        journal = copy.deepcopy(FIXTURE['journal'])
        journal['crypto-trend']['marks']['ETH/USD'] = 2560.0
        live = build(journal=journal)['crypto-trend']['risk']['live']
        self.assertAlmostEqual(live['realized_since_usd'], 1.887818844 * (2486.07 - 2560.0) - 11.733124, delta=0.01)

    def test_a_netted_order_gives_each_sleeve_its_signed_part_and_fee_share(self):
        f = self.fill('sell', 1.0, 110.0, fee=1.2, sleeves={'a': 0.9, 'b': -0.3})  # b's part was crossed: it bought
        self.assertAlmostEqual(self.realized([f], name='a'), 0.9 * 10 - 1.2 * 0.9 / 1.2)
        self.assertAlmostEqual(self.realized([f], name='b'), -0.3 * 10 - 1.2 * 0.3 / 1.2)

    def test_only_the_sleeves_own_fills_in_the_window_count(self):
        fills = [self.fill('sell', 2, 90.0, at='2026-10-08T00:09:59Z'),  # before the NAV point
                 self.fill('sell', 2, 90.0, sleeves={'b': 1.0}),        # another sleeve's
                 self.fill('sell', 2, 90.0, sleeves={}, status='direct', bot=False, client_order_id='probe-crypto-1-sell'),  # a probe's
                 self.fill('sell', 2, 90.0, sleeves={}, status='unattributed', bot=False),  # an order the bot did not place
                 self.fill('sell', 2, 90.0, at='2026-10-08T21:31:42Z')]  # after the Alpaca read: still in the open legs
        self.assertEqual(self.realized(fills, until='2026-10-08T21:31:41+00:00'), 0.0)
        self.assertEqual(self.realized([]), 0.0)
        self.assertEqual(self.realized([], marks={}), 0.0)  # nothing to price: no mark needed

    def test_a_fill_whose_sleeves_are_not_known_yet_is_null_never_0(self):
        # Review of #747, finding 1: status None (attribute has not reached it) or 'unattributed' (no split record read)
        # with sleeves {}: it may be this sleeve's, so the realized part cannot be told
        for status in (None, 'unattributed'):
            for bot in (True, None):  # a lab- order, or one whose lookup has not succeeded
                f = self.fill('sell', 2, 90.0, sleeves={}, status=status, bot=bot)
                self.assertIsNone(self.realized([f]), (status, bot))
        f = self.fill('sell', 2, 90.0, sleeves={}, status=None)
        self.assertEqual(self.realized([f], crypto=False), 0.0)  # an equity sleeve: a crypto fill is never its own
        self.assertIsNone(self.realized([f], crypto=True))
        self.assertEqual(self.realized([{**f, 'at': '2026-10-08T00:09:00Z'}]), 0.0)  # before the NAV point
        # a stop's fill is a minute-stop sleeve's: one without a minute stop ('a') never waits for it
        self.assertEqual(self.realized([{**f, 'client_order_id': 'lab-stop-202610081521-crypto-trend-ETHUSD'}]), 0.0)

    def test_a_fill_whose_split_record_names_no_sleeve_is_no_sleeves(self):
        # #760 (review of #747): the ledger joined the fill's split record and its split is empty (lab.accounting.fill_nav books it to
        # no sleeve, for good); it held risk.live null for every sleeve of its asset class until the next session
        empty = self.fill('buy', 4, 2.5, sleeves={}, status='unattributed', symbol='XRP/USD', split_empty=True)
        self.assertEqual(self.realized([empty], crypto=True), 0.0)
        sale = self.fill('sell', 2, 90.0, fee=1.0)
        self.assertAlmostEqual(self.realized([empty, sale], crypto=True), -21.0)  # the sleeve's own fill still counts
        for missing in ({'split_empty': False}, {'split_empty': False, 'path': None}, {'split_empty': None}):  # mismatched, none
            self.assertIsNone(self.realized([{**empty, **missing}], crypto=True), missing)

    def test_a_session_exit_with_no_mark_counts_its_fee_only(self):
        # the journal marks only the session's new targets: a symbol the target left is sold by the session's order
        exit_ = self.fill('sell', 2, 90.0, fee=0.45)  # path crypto_session
        self.assertAlmostEqual(self.realized([exit_], marks={'BTCUSD': 1.0}), -0.45)
        self.assertAlmostEqual(self.realized([{**exit_, 'path': 'equity_session'}], marks={}), -0.45)
        self.assertIsNone(self.realized([{**exit_, 'path': 'intraday_stop'}], marks={}))  # a stop sells a marked leg: no mark, no answer
        self.assertIsNone(self.realized([{**exit_, 'path': 'reconcile'}], marks={}))

    def test_what_cannot_be_told_is_null(self):
        sale = {**self.fill('sell', 2, 90.0), 'path': 'intraday_stop'}
        self.assertIsNone(self.realized([sale], marks={'BTCUSD': 1.0}))  # no mark for the symbol
        self.assertIsNone(alphas.realized_since('a', self.AS_OF, [sale], None))  # the journal's marks unread
        self.assertIsNone(self.realized(None))  # the ledger unread
        self.assertIsNone(self.realized([sale], as_of=None))  # no NAV point
        self.assertIsNone(self.realized([{**sale, 'at': 'not a time'}]))

    def test_a_minute_stop_sleeve_reads_its_stops_from_the_journal(self):
        # crypto-trend has the only minute stop (lab.trading.exits.rule_for); its journal record says what fired since the NAV point
        self.assertTrue(alphas.minute_stops('crypto-trend'))
        self.assertFalse(alphas.minute_stops('crypto-trend-basket'))  # stopped at the daily close, by the session's order
        self.assertFalse(alphas.minute_stops('etf-sma-trend'))
        record = {'marks': {'ETH/USD': 100.0, 'BTC/USD': 1000.0}, 'weights': {'ETH/USD': 0.5, 'BTC/USD': 0.5},
                  'notional': {'BTC/USD': 500.0}, 'realized_pnl': -30.0}
        self.assertEqual(alphas.stopped_since(record), {'ETHUSD'})
        self.assertIsNone(alphas.stopped_since({'marks': {}}))
        stop = self.fill('sell', 3.0, 90.0, fee=0.5, sleeves={'crypto-trend': 1.0}, path='intraday_stop',
                         client_order_id='lab-stop-202610081200-crypto-trend-ETHUSD')
        parts = lambda fills, rec=record: alphas.realized_parts('crypto-trend', self.AS_OF, fills, rec)
        self.assertEqual(parts([stop]), (-30.5, False))  # its fill, attributed: 3 x (90 - 100) - 0.5
        self.assertEqual(parts([]), (-30.0, True))  # not in the ledger yet: the trader's booking
        self.assertEqual(parts([{**stop, 'status': None, 'sleeves': {}, 'path': None}]), (-30.0, True))  # not attributed yet
        self.assertEqual(parts([], {**record, 'notional': {'ETH/USD': 500.0, 'BTC/USD': 500.0}, 'realized_pnl': None}), (0.0, False))
        self.assertEqual(parts([], {k: v for k, v in record.items() if k != 'realized_pnl'}), (None, False))  # no booking
        self.assertEqual(parts([], {'marks': record['marks']}), (None, False))  # which coins it stopped cannot be told
        self.assertEqual(parts([], None), (None, False))

    def test_risk_live_needs_the_realized_part(self):
        current = {'status': 'current', 'asOf': '2026-10-08T21:31:41+00:00'}
        self.assertIsNone(alphas.risk_live(0.97, 1.0, -0.25, -10.0, 1000.0, current, realized=None))
        live = alphas.risk_live(0.97, 1.0, -0.25, -10.0, 1000.0, current, realized=-20.0)
        self.assertEqual(live['drawdown_est'], round(0.97 * (1 - 30.0 / 1000.0) - 1, 6))
        self.assertEqual((live['realized_since_usd'], live['pp_left']), (-20.0, round(live['drawdown_est'] + 0.25, 6)))
        self.assertEqual(alphas.risk_live(0.99, 1.0, -0.25, 100.0, 1000.0, current, realized=0.0)['pp_left'], 0.25)  # above the peak

    def test_nav_marks_name_the_same_nav_point(self):
        sleeve = {'updated': '2026-10-08T00:10:24+00:00'}
        self.assertEqual(alphas.nav_marks(sleeve, {'updated': sleeve['updated'], 'marks': {'ETH/USD': 2570.5, 'X': None}}), {'ETHUSD': 2570.5})
        self.assertIsNone(alphas.nav_marks(sleeve, {'updated': '2026-10-09T00:10:24+00:00', 'marks': {'ETH/USD': 1.0}}))
        self.assertIsNone(alphas.nav_marks(sleeve, None))
        self.assertIsNone(alphas.nav_marks({}, {'marks': {'ETH/USD': 1.0}}))

    def test_ledger_fills_reads_from_the_earliest_nav_point(self):
        from unittest.mock import patch
        from lab.accounting import ledger
        sleeves = {'a': {'updated': '2026-10-08T14:00:52+00:00'}, 'b': {'updated': '2026-10-08T00:10:24+00:00'}, 'c': {}}
        with patch.object(ledger, 'sleeve_fills', return_value=[]) as read:
            self.assertEqual(alphas.ledger_fills(sleeves), [])
        read.assert_called_once_with('2026-10-08T00:10:24+00:00')
        self.assertIsNone(alphas.ledger_fills({'c': {}}))
        with patch.object(ledger, 'sleeve_fills', side_effect=OSError('disk')):
            self.assertIsNone(alphas.ledger_fills(sleeves))


if __name__ == '__main__':
    unittest.main()
