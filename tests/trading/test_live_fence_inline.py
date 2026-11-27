"""#446: while the restore fence stands, another sleeve's add never takes over a kill's, a retirement's or a cut's shares.

Before, the fence judged only the plan's net order for a symbol: an order that was in line or a reduction went out as
planned even when a sleeve inside it opened or added, so that sleeve took the shares over and a latched kill's shares
were never sold (account SPY 25 = trend 15 + a latched kill's 10: trend at 24 sold 1, at 25 nothing, at 26 the kill's
10). Now, when any sleeve opens or adds, the larger reduction goes out: the plan's order, or develop's order with no
sleeve opening or adding (``live._fence_exit``). The adding sleeve's increase is withheld and recorded.

Also the other-side corner from the issue's comment: a holding on the account's other side whose sleeve leaves the
journal in the same fenced run (killed that session, or retired) is netted into the exit as develop nets it, so the
fence no longer sells up to that holding more than develop's no-add order.

With no fence the orders are what develop (f4917ae) sends: ``UNFENCED`` below."""
import contextlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from lab.trading import live
from lab.analyst import documents as analyst
import tests.trading.test_live as TL
import tests.trading.test_live_fence_shortfall as SF
from tests.trading.test_live import FakeAlpaca, ShortingAlpaca, experiment, fence_marker, synthetic_panel

OPEN = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)      # 10:05 New York: the open session
CLOSE = datetime(2026, 9, 24, 19, 40, tzinfo=timezone.utc)    # 15:40 New York: the close session
REC = datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc)      # 10:30 New York: the reconciler
CRYPTO = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)    # the crypto session
LATCHED = {'credit-spread-equity-filter': {'at': '2026-09-22T14:05:00+00:00', 'nav': 0.7, 'peak': 1.0, 'drawdown': -0.3}}
OPENED = [{'id': '2026-09-24-open', 'executed': True}]

TREND = SF.FenceShortfall.trend             # etf-sma-trend, SPY and GLD, open session
KILLED = SF.FenceShortfall.killed           # credit-spread-equity-filter
TSMOM = SF.FenceShortfall.tsmom
TSMOM2 = experiment('tsmom2', 'sma_trend', ['SPY'], {'window': 50}, 0.2, 'promoted')
IBS = experiment('etf-sma-trend', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8}, 0.5)  # close session
CRYPTO_X = experiment('crypto-x', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.05, 'incubation')
CRYPTO_B = experiment('crypto-b', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')


def sleeve(qty, symbol='SPY'):
    return SF.FenceShortfall.sleeve(None, [symbol], qty)


def killed_now(qty, symbol='SPY'):
    """A sleeve 40% down since its mark: this session kills credit-spread-equity-filter holding ``qty``."""
    return TL.RestoreFence.killed_sleeve(None, symbol, qty)


def flat_crypto(symbols, refresh=False, price=100.0):
    """Coins at ``price`` every day; $100 is the price the fake broker marks the account at."""
    idx = pd.date_range('2025-01-01', '2026-09-24', freq='D')
    close = pd.DataFrame({s: np.full(len(idx), price) for s in symbols}, idx)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def pinned_usd(pins):
    """``sleeve_targets`` for crypto sleeves: weights that plan exactly ``pins[name]`` dollars."""
    def f(exp, prices):
        return {s: usd / (100000.0 * exp.allocation) for s, usd in pins[exp.name].items()}
    return f


def crypto_journal(sleeve_usd: float | None, killed_coins: float) -> dict:
    """crypto-x was killed at an earlier session and its fill book still holds ``killed_coins`` of BTC; crypto-b holds
    ``sleeve_usd`` of it at $100 (None: nothing)."""
    doc = TL.RestoreFence.latched_kill(None, {'BTC/USD': killed_coins}, kind='crypto')
    if sleeve_usd is not None:
        doc['sleeves']['crypto-b'] = {'kind': 'crypto', 'notional': {'BTC/USD': sleeve_usd}, 'marks': {'BTC/USD': 100.0},
                                      'capital': 10000.0, 'nav': 1.0, 'peak': 1.0}
    return doc


def play(journal, exps, pins, positions, now, fenced, holds=None, open_orders=None, panel=synthetic_panel, then=(),
         targets=SF.pinned, broker=ShortingAlpaca):
    """A run at ``now`` (and one at each of ``then``) in a fresh state dir. ``holds``: this fence's hold record,
    {symbol: {sleeve: holding}}. Returns (orders sent, reports, the journal after)."""
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as ideas, contextlib.ExitStack() as st:
        st.enter_context(patch.object(live, 'STATE_DIR', Path(tmp)))
        st.enter_context(patch.object(analyst, 'STATE', Path(ideas)))
        st.enter_context(patch.object(live.data, 'panel', panel))
        st.enter_context(patch.object(live, 'sleeve_targets', targets(pins)))
        st.enter_context(patch.object(live, 'crypto_buy_holds', return_value={}))
        api = broker(positions=dict(positions), open_orders=list(open_orders or []))
        st.enter_context(patch.object(live, 'Alpaca', return_value=api))
        st.enter_context(patch.object(live, 'passing', return_value=exps))
        doc = json.loads(json.dumps(journal))
        if fenced:
            (Path(tmp) / 'restore-fence.json').write_text(json.dumps(fence_marker()))
            if holds:
                doc[live.FENCE_HOLDS] = {'fence': live._fence_id(live.restore_fence()), 'shares': holds}
        live._save(doc)
        reports = [live.run(execute=True, now=at) for at in (now, *then)]
        # the receipt (``checks``) joins the row after the request, like ``result``, and names the fence it ran
        # under: the body as posted is what these tables compare
        return json.loads(json.dumps([{k: v for k, v in o.items() if k != 'checks'} for o in api.orders])), reports, live._journal()


def brief(orders):
    return [(o['symbol'], o['side'], o.get('qty') or o.get('notional')) for o in orders]


def rows(report):
    return [(o['symbol'], o.get('side'), o['qty'] if 'qty' in o else o.get('notional'), o['held'], o['want'],
             o.get('adds'), o.get('exit_leg')) for o in report['restore_fence']['withheld']]


def holds(journal, kind='shares'):
    return (journal.get(live.FENCE_HOLDS) or {}).get(kind)


# The table's account: SPY 25 = trend 15 + the 10 of a kill latched at an earlier session (no journal holding claims them).
TABLE = {'runs': [], 'sleeves': {'etf-sma-trend': sleeve(15)}, 'killed': LATCHED}
LEG10 = {'side': 'sell', 'qty': '10', 'sleeves': {}, 'unowned': 10.0}


def scenarios():
    """name -> play() arguments, fenced or not: every case below, with the same inputs."""
    out = {}
    for t in (15, 24, 25, 26, 222):
        out[f'table open {t}'] = (TABLE, [TREND], {'etf-sma-trend': {'SPY': t}}, {'SPY': 25}, OPEN)
        out[f'table close {t}'] = (TABLE, [IBS], {'etf-sma-trend': {'SPY': t}}, {'SPY': 25}, CLOSE)
        out[f'table reconcile {t}'] = ({**TABLE, 'runs': OPENED, 'sleeves': {'etf-sma-trend': {'shares': {'SPY': t}}}},
                                       [], {}, {'SPY': 25}, REC)
    for t in (15, 24, 25):
        out[f'kill now {t}'] = ({'runs': [], 'sleeves': {'etf-sma-trend': sleeve(15), 'credit-spread-equity-filter': killed_now(10)}},
                                [KILLED, TREND], {'etf-sma-trend': {'SPY': t}}, {'SPY': 25}, OPEN)
    for t in (15, 20, 21):
        out[f'cut {t}'] = ({'runs': [], 'sleeves': {'etf-sma-trend': sleeve(15), 'tsmom': sleeve(10)}}, [TSMOM, TREND],
                           {'etf-sma-trend': {'SPY': t}, 'tsmom': {'SPY': 4}}, {'SPY': 25}, OPEN)
    for opens in (0, 100):
        pins = {'etf-sma-trend': {'SPY': 10}, 'tsmom2': {'SPY': opens}, 'tsmom': {'SPY': 0}}
        out[f'other side retired {opens}'] = ({'runs': [], 'sleeves': {'etf-sma-trend': sleeve(23), 'old-sleeve': sleeve(-3)}},
                                              [TREND, TSMOM2], pins, {'SPY': 20}, OPEN)
        out[f'other side killed now {opens}'] = ({'runs': [], 'sleeves': {'etf-sma-trend': sleeve(23),
                                                                         'credit-spread-equity-filter': killed_now(-3)}},
                                                 [TREND, KILLED, TSMOM2], pins, {'SPY': 20}, OPEN)
        out[f'other side live {opens}'] = ({'runs': [], 'sleeves': {'etf-sma-trend': sleeve(23), 'tsmom': sleeve(-3)}},
                                           [TREND, TSMOM, TSMOM2], pins, {'SPY': 20}, OPEN)
    for label, journal, usd, coins in (('crypto in line', crypto_journal(None, 0.2), 30.0, 0.2),
                                       ('crypto sell', crypto_journal(20.0, 0.8), 40.0, 1.0),
                                       ('crypto dust', crypto_journal(20.0, 0.05), 30.0, 0.25),
                                       ('crypto no add', crypto_journal(20.0, 0.8), 20.0, 1.0),
                                       ('crypto plan sells more', crypto_journal(20.0, 0.8), 15.0, 1.0)):
        out[label] = (journal, [CRYPTO_X, CRYPTO_B], {'crypto-b': {'BTC/USD': usd}}, {'BTCUSD': coins}, CRYPTO)
    return out


def run(name, fenced, **kw):
    journal, exps, pins, positions, now = scenarios()[name]
    if name.startswith('crypto'):
        kw = {'panel': flat_crypto, 'targets': pinned_usd, 'broker': FakeAlpaca, **kw}  # it reports coins as crypto
    if name == 'crypto plan sells more':  # crypto-b's model marks at $50 while the broker's price is $100
        kw['panel'] = lambda symbols, refresh=False: flat_crypto(symbols, refresh, 50.0)
    return play(journal, exps, pins, positions, now, fenced, **kw)


class InLine(unittest.TestCase):
    """The issue's table: whatever trend's target, the latched kill's 10 are sold and trend keeps its 15."""

    def check(self, session):
        develop, _, _ = run(f'table {session} 15', fenced=False)  # develop's no-add order: trend holds its 15
        self.assertEqual(brief(develop), [('SPY', 'sell', '10')])
        for t in (15, 24, 25, 26, 222):
            with self.subTest(session=session, target=t):
                kw = {'holds': {'SPY': {'etf-sma-trend': 15.0}}} if session == 'reconcile' and t != 15 else {}
                orders, (report,), journal = run(f'table {session} {t}', fenced=True, **kw)
                self.assertEqual(orders, develop)  # the body develop sends for the no-add order, byte for byte
                withheld = [r for r in rows(report) if r[0] == 'SPY']
                if t == 15:  # no sleeve adds: the plan's sale goes out as develop sends it
                    self.assertEqual(withheld, [])
                    self.assertEqual(holds(journal), {})
                    continue
                planned = {24: ('sell', '1'), 25: (None, '0'), 26: ('buy', '1'), 222: ('buy', '197')}[t]
                self.assertEqual(withheld, [('SPY', *planned, 25, t, {'etf-sma-trend': float(t - 15)}, LEG10)])
                self.assertEqual(holds(journal), {'SPY': {'etf-sma-trend': 15.0}})  # trend's increase is not held

    def test_the_open_session_sells_the_latched_kills_shares_for_every_target(self):
        self.check('open')

    def test_the_close_session_sells_the_latched_kills_shares_for_every_target(self):
        self.check('close')

    def test_the_reconciler_sells_the_latched_kills_shares_for_every_target(self):
        self.check('reconcile')

    def test_the_reconciler_resends_an_exit_that_did_not_fill_and_leaves_a_working_one(self):
        # The open session: trend 15 -> 25 is in line, so the fence sells the kill's 10 and records trend at 15. The sale
        # does not fill. The reconciler, in line on the journal's 25, sends it again, as develop's no-add order would.
        orders, (session, rec), journal = run('table open 25', fenced=True, then=(REC,))
        self.assertEqual(rec['session'], 'reconcile')
        self.assertEqual([(o['side'], o['qty'], o['client_order_id']) for o in orders],
                         [('sell', '10', 'lab-2026-09-24-open-SPY'), ('sell', '10', 'lab-rec-2026-09-24-1030-SPY')])
        self.assertEqual(rows(rec), [('SPY', None, '0', 25, 25, {'etf-sma-trend': 10.0}, LEG10)])
        self.assertEqual(journal['reconcile_tries']['SPY']['want'], 15)
        # With the session's sale still working, the reconciler sends nothing and keeps trend at 15.
        journal, exps, pins, positions, _ = scenarios()['table reconcile 25']
        working = [{'id': 'a', 'symbol': 'SPY', 'client_order_id': 'lab-2026-09-24-open-SPY', 'time_in_force': 'day',
                    'submitted_at': '2026-09-24T14:05:00Z'}]
        orders, (rec,), after = play(journal, exps, pins, positions, REC, True, holds={'SPY': {'etf-sma-trend': 15.0}},
                                     open_orders=working)
        self.assertEqual((orders, rec['restore_fence']['withheld']), ([], []))
        self.assertEqual(holds(after), {'SPY': {'etf-sma-trend': 15.0}})


class KillAndCut(unittest.TestCase):
    """A kill of this session, and another sleeve's cut, sell their shares whatever the adding sleeve wants."""

    def test_a_kill_this_session_is_sold_when_the_adding_sleeve_nets_it_in_line(self):
        develop, _, _ = run('kill now 15', fenced=False)
        self.assertEqual(brief(develop), [('SPY', 'sell', '10')])
        for t, planned in ((24, ('sell', '1')), (25, (None, '0'))):
            with self.subTest(target=t):
                orders, (report,), journal = run(f'kill now {t}', fenced=True)
                self.assertEqual(report['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
                self.assertEqual(orders, develop)
                self.assertEqual(rows(report), [('SPY', *planned, 25, t, {'etf-sma-trend': float(t - 15)},
                                                 {'side': 'sell', 'qty': '10', 'sleeves': {'credit-spread-equity-filter': 10.0}, 'unowned': 0.0})])
                self.assertEqual(journal['fill_book']['pending']['lab-2026-09-24-open-SPY']['split'], {'credit-spread-equity-filter': 1.0})
                self.assertEqual(holds(journal), {'SPY': {'etf-sma-trend': 15.0}})

    def test_a_cut_is_sold_when_another_sleeves_add_nets_it_down(self):
        # tsmom cuts 10 -> 4 while trend adds 15 -> 20 (the plan sells 1) or 15 -> 21 (in line): the fence sells tsmom's
        # 6, as develop's no-add order does, and trend keeps its 15.
        develop, _, _ = run('cut 15', fenced=False)
        self.assertEqual(brief(develop), [('SPY', 'sell', '6')])
        for t, planned in ((20, ('sell', '1')), (21, (None, '0'))):
            with self.subTest(target=t):
                orders, (report,), journal = run(f'cut {t}', fenced=True)
                self.assertEqual(orders, develop)
                self.assertEqual(rows(report), [('SPY', *planned, 25, t + 4, {'etf-sma-trend': float(t - 15)},
                                                 {'side': 'sell', 'qty': '6', 'sleeves': {'tsmom': 6.0}, 'unowned': 0.0})])
                self.assertEqual(holds(journal), {'SPY': {'etf-sma-trend': 15.0}})

    def test_the_plans_order_goes_out_when_it_reduces_as_much_or_more(self):
        # No sleeve adds, or the plan sells more than the no-add order (another sleeve opens a short against the long):
        # the plan's order goes out as develop sends it, and nothing is recorded.
        for name in ('cut 15', 'table open 15', 'kill now 15', 'other side live 0'):  # the last: a live short's cover
            # waits in the exit (it would sell 13), but with no sleeve adding the plan's 10 go out
            with self.subTest(name):
                develop, _, _ = run(name, fenced=False)
                orders, (report,), journal = run(name, fenced=True)
                self.assertEqual((orders, [r for r in rows(report) if r[0] == 'SPY'], holds(journal)), (develop, [], {}))
        orders, (report,), journal = play(TABLE, [TREND, TSMOM2], {'etf-sma-trend': {'SPY': 15}, 'tsmom2': {'SPY': -5}},
                                          {'SPY': 25}, OPEN, True)
        self.assertEqual((brief(orders), rows(report), holds(journal)), ([('SPY', 'sell', '15')], [], {}))

    def test_the_rule(self):
        self.assertEqual(live._fence_adds({'a': 15, 'k': 10, 's': -3, 'f': 5}, {'a': 25, 's': -1, 'f': -2, 'n': 4, 'm': -6}),
                         {'a': 10, 'f': 2, 'm': 6, 'n': 4})  # a flip withholds its open part; cuts and exits add nothing


class OtherSide(unittest.TestCase):
    """The issue's comment: a holding on the account's other side whose sleeve leaves the journal in the same fenced run
    (killed that session, or retired) while another sleeve adds. Develop nets its cover into the sale; so does the fence."""

    def test_a_short_that_leaves_the_journal_is_netted_as_develop_nets_it(self):
        # The account holds SPY 20 = trend 23 + a short of 3. trend cuts to 10 while tsmom2 opens 100: the buy of 90 is
        # withheld and develop's no-add order sells 10. Before, the fence sold 13 and the journal claimed 10 of the 7 left.
        for kind in ('retired', 'killed now'):
            with self.subTest(kind):
                develop, _, after = run(f'other side {kind} 0', fenced=False)
                self.assertEqual(brief(develop), [('SPY', 'sell', '10')])
                orders, (report,), journal = run(f'other side {kind} 100', fenced=True)
                self.assertEqual(orders, develop)
                self.assertEqual(rows(report), [('SPY', 'buy', '90', 20, 110, {'tsmom2': 100.0},
                                                 {'side': 'sell', 'qty': '10', 'sleeves': {'etf-sma-trend': 13.0}, 'unowned': 0.0})])
                claims = {n: s['shares']['SPY'] for n, s in journal['sleeves'].items() if s.get('shares', {}).get('SPY')}
                claims.update(holds(journal)['SPY'])
                self.assertEqual(sum(claims.values()), 20 - 10)  # the journal claims what the account holds after the sale

    def test_a_live_short_still_waits_in_the_hold_record(self):
        # A live sleeve's cover would add to the long: it waits, recorded at its -3, and the fence sells trend's 13.
        orders, (report,), journal = run('other side live 100', fenced=True)
        self.assertEqual(brief(orders), [('SPY', 'sell', '13')])
        self.assertEqual(holds(journal), {'SPY': {'tsmom': -3.0, 'tsmom2': 0.0}})

    def test_the_rule_nets_a_leaving_holding_and_never_buys(self):
        prior, target = {'trend': 23, 'old': -3}, {'trend': 10, 'tsmom2': 100}
        self.assertEqual(live._fence_exit(20, prior, target, live={'trend', 'tsmom2'})[0], 10)
        self.assertEqual(live._fence_exit(20, prior, target, live={'trend', 'tsmom2', 'old'})[0], 13)  # it waits
        self.assertEqual(live._fence_exit(20, prior, target)[0], 13)  # no live set: every sleeve counts as live
        self.assertEqual(live._fence_exit(20, prior, {'trend': 23, 'tsmom2': 100}, live={'trend', 'tsmom2'})[0], 0)
        self.assertEqual(live._fence_exit(-20, {'trend': -23, 'old': 3}, {'trend': -10}, live={'trend'})[0], 10)


class Crypto(unittest.TestCase):
    """A latched crypto kill in a coin another sleeve buys: its coins are sold from MIN_CRYPTO_ORDER, whatever the plan."""

    def test_a_latched_crypto_kill_is_sold_when_the_plan_is_in_line_or_sells_less(self):
        for name, sold, planned, adds in (('crypto in line', '0.2', (None, '0'), 0.3),
                                          ('crypto sell', '0.8', ('sell', '0.6'), 0.2)):
            with self.subTest(name):
                orders, (report,), journal = run(name, fenced=True)
                self.assertEqual(report['sleeves']['crypto-x']['skipped'], 'killed')
                self.assertEqual(brief(orders), [('BTC/USD', 'sell', sold)])
                (row,) = rows(report)
                self.assertEqual(row[:3], ('BTC/USD', *planned))
                self.assertAlmostEqual(row[5]['crypto-b'], adds)
                self.assertEqual(row[6], {'side': 'sell', 'qty': sold, 'sleeves': {}, 'unowned': float(sold)})
                self.assertEqual(journal['fill_book']['pending'][orders[0]['client_order_id']]['split'], {'crypto-x': 1.0})
                self.assertEqual(set(holds(journal, 'crypto')), {'BTC/USD'})

    def test_dust_a_plan_with_no_add_and_a_larger_planned_sale_go_out_as_planned(self):
        # 'crypto plan sells more': crypto-b adds ($20 at $100 is 0.2 coins; $15 at its $50 mark is 0.3), but the plan
        # sells 0.85 of the account's coins at the broker's $100, more than the exit's 0.8: the plan's sale goes out.
        for name in ('crypto dust', 'crypto no add', 'crypto plan sells more'):
            with self.subTest(name):
                develop, _, _ = run(name, fenced=False)
                orders, (report,), journal = run(name, fenced=True)
                self.assertEqual((orders, report['restore_fence']['withheld'], holds(journal, 'crypto')), (develop, [], {}))


# What develop (f4917ae, before #446) sends with no fence in each scenario above: the orders must stay these bodies.
UNFENCED = {
    'table open 15': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'table close 15': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-SPY'}],
    'table reconcile 15': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'result': 'accepted'}],
    'table open 24': [{'symbol': 'SPY', 'qty': '1', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'table close 24': [{'symbol': 'SPY', 'qty': '1', 'side': 'sell', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-SPY'}],
    'table reconcile 24': [{'symbol': 'SPY', 'qty': '1', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'result': 'accepted'}],
    'table open 25': [],
    'table close 25': [],
    'table reconcile 25': [],
    'table open 26': [{'symbol': 'SPY', 'qty': '1', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'table close 26': [{'symbol': 'SPY', 'qty': '1', 'side': 'buy', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-SPY'}],
    'table reconcile 26': [{'symbol': 'SPY', 'qty': '1', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'result': 'accepted'}],
    'table open 222': [{'symbol': 'SPY', 'qty': '197', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'table close 222': [{'symbol': 'SPY', 'qty': '197', 'side': 'buy', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-SPY'}],
    'table reconcile 222': [{'symbol': 'SPY', 'qty': '197', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'result': 'accepted'}],
    'kill now 15': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'kill now 24': [{'symbol': 'SPY', 'qty': '1', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'kill now 25': [],
    'cut 15': [{'symbol': 'SPY', 'qty': '6', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'cut 20': [{'symbol': 'SPY', 'qty': '1', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'cut 21': [],
    'other side retired 0': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'other side killed now 0': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'other side live 0': [{'symbol': 'SPY', 'qty': '10', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'other side retired 100': [{'symbol': 'SPY', 'qty': '90', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'other side killed now 100': [{'symbol': 'SPY', 'qty': '90', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'other side live 100': [{'symbol': 'SPY', 'qty': '90', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'}],
    'crypto in line': [],
    'crypto sell': [{'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': 'lab-2026-09-25-crypto-0015-BTCUSD', 'qty': '0.6', 'result': 'accepted'}],
    'crypto dust': [],
    'crypto no add': [{'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': 'lab-2026-09-25-crypto-0015-BTCUSD', 'qty': '0.8', 'result': 'accepted'}],
    'crypto plan sells more': [{'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': 'lab-2026-09-25-crypto-0015-BTCUSD', 'qty': '0.85', 'result': 'accepted'}],
}


class Unfenced(unittest.TestCase):
    def test_without_a_fence_the_orders_are_what_develop_sends(self):
        self.assertEqual(set(UNFENCED), set(scenarios()))
        with patch.object(live, '_fence_exit', side_effect=AssertionError('the fence rule ran without a fence')):
            for name, want in UNFENCED.items():
                with self.subTest(name):
                    orders, reports, journal = run(name, fenced=False)
                    self.assertEqual(orders, want)
                    self.assertFalse(any('restore_fence' in r for r in reports))
                    self.assertNotIn(live.FENCE_HOLDS, journal)


if __name__ == '__main__':
    unittest.main()
