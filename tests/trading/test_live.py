import contextlib
import io
import json
import math
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd

from lab.trading import live
from lab.research import registry


class FakeAlpaca:
    configured = True

    def __init__(self, positions=None, open_orders=None):
        self.orders, self.positions, self.open_orders, self.cancelled = [], positions or {}, open_orders or [], []
        self.account = {'equity': '100000'}  # no last_equity: the daily-loss breaker never trips on the develop scenarios

    def cancel(self, order_id):
        self.cancelled.append(order_id)

    trades = {}

    def _call(self, url, method='GET', body=None):
        if 'latest/trades' in url:
            # Every asked coin trades on this fake (no stale quote); it has a price only when ``trades`` names one.
            asked = parse_qs(urlparse(url).query)['symbols'][0].split(',')
            return {'trades': {**{s: {} for s in asked}, **{s: {'p': p} for s, p in self.trades.items()}}}
        raise AssertionError(url)

    def get(self, path):
        if path.startswith('/v2/calendar'):
            return [{'date': '2026-09-23', 'open': '09:30', 'close': '16:00'},
                    {'date': '2026-09-24', 'open': '09:30', 'close': '16:00'}]
        if path == '/v2/account':
            return dict(self.account)
        if path.startswith('/v2/orders?status=open'):
            return self.open_orders
        if path == '/v2/positions':
            return [{'symbol': s, 'qty': str(q), 'market_value': str(q * 100), 'asset_class': 'crypto' if s.endswith('USD') else 'us_equity'}
                    for s, q in self.positions.items()]
        raise AssertionError(path)

    def snapshots(self, symbols):
        return {s: {'dailyBar': {'o': 100, 'h': 101, 'l': 90, 'v': 1}, 'latestTrade': {'p': 90.5}} for s in symbols}

    def order(self, body):
        self.orders.append(body)
        return {'status': 'accepted'}


class FillingAlpaca(FakeAlpaca):
    """Orders fill at once at ``fill_price``; the orders endpoint reports them with their fills."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.sent, self.clock, self.last, self.fill_price = [], None, 200.0, 200.4

    def order(self, body):
        super().order(body)
        qty = float(body['qty'])
        self.sent.append({**body, 'filled_qty': body['qty'], 'filled_avg_price': str(self.fill_price), 'status': 'filled',
                          'submitted_at': self.clock.isoformat(), 'filled_at': self.clock.isoformat()})
        self.positions[body['symbol']] = self.positions.get(body['symbol'], 0) + (qty if body['side'] == 'buy' else -qty)
        return {'status': 'accepted'}

    def get(self, path):
        if path.startswith('/v2/orders?') and 'status=all' in path:
            return list(self.sent)
        return super().get(path)

    def snapshots(self, symbols):  # a two-sided quote at the trade: the price check passes (#2005 holds an unquoted one)
        return {s: {'latestTrade': {'p': self.last, 't': PRINTED}, 'latestQuote': {'bp': self.last, 'ap': self.last}, **history(self.last)}
                for s in symbols}


# A stock print stamped after every test clock, so a fake's last trade is current at any test time
# (``pretrade.print_current``, #3540); a test of a stale print stamps its own.
PRINTED = '2100-01-01T00:00:00Z'


def market_fill(orders, path):
    """A fake broker's answer to a client-id lookup of a market stop it accepted: filled (#3540: a fresh-mark market stop
    is followed like the stale-mark limit, so a fake that answers 404 or canceled for every id would re-send it)."""
    cid = parse_qs(urlparse(path).query)['client_order_id'][0]
    o = next((o for o in orders if o.get('client_order_id') == cid and o.get('type') == 'market'), None)
    return {'id': cid, 'status': 'filled', 'filled_qty': o['qty']} if o else None


def history(p, on='2026-09-28'):
    """A snapshot's daily bars at ``p``: a prior-session close (a name with history, #3062) and a session bar whose low
    reads Rule 201 as not triggered."""
    return {'dailyBar': {'c': p, 'l': p, 't': f'{on}T04:00:00Z'}, 'prevDailyBar': {'c': p}}


def synthetic_panel(symbols, refresh=False):
    idx = pd.bdate_range('2020-01-01', '2026-09-23')
    rng = np.random.default_rng(0)
    close = pd.DataFrame(100 * np.cumprod(1 + rng.normal(0.0004, 0.01, (len(idx), len(symbols))), axis=0),
                         idx, symbols)
    return {'open': close, 'high': close * 1.01, 'low': close * 0.99, 'close': close, 'volume': close * 0 + 1e6}


def experiment(name, strategy, universe, config, allocation=1.0, tier='promoted'):
    exp = registry.Experiment(name=name, hypothesis='', strategy=strategy, universe=universe, benchmark='SPY',
                              dev=('2020-01-01', '2021-01-01'), holdout=('2022-01-01', None))
    exp.fixed = config
    exp.allocation, exp.tier = allocation, tier
    return exp


class Freshness(unittest.TestCase):
    def test_missing_latest_bar_blocks_trading(self):
        idx = pd.bdate_range('2026-09-21', '2026-09-23')
        close = pd.DataFrame({'SPY': [1.0, 1.1, 1.2], 'EFA': [2.0, 2.1, np.nan]}, idx)
        self.assertEqual(live.stale_symbols(close, pd.Timestamp('2026-09-23')), ['EFA'])
        self.assertEqual(live.stale_symbols(close.iloc[:2], pd.Timestamp('2026-09-23')), ['SPY', 'EFA'])
        self.assertEqual(live.stale_symbols(close.fillna(2.2), pd.Timestamp('2026-09-23')), [])


def crypto_panel(symbols, refresh=False):
    idx = pd.date_range('2025-01-01', '2026-09-24', freq='D')
    close = pd.DataFrame({s: 100 * np.exp(np.linspace(0, 0.8, len(idx))) for s in symbols}, idx)  # steady uptrend
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def live_marketdata():
    """``lab.marketdata`` with its ``board`` and ``cross`` modules loaded (the crypto buy guard's Coinbase reference)."""
    from lab import marketdata
    from lab.marketdata import board, cross  # noqa: F401
    return marketdata


LOOKED = {'stress': {'sharpe': 0.0}}  # a holdout result: live.passing() trades a PASS or INCUBATE only with one (#3635)


class Tiers(unittest.TestCase):
    def test_incubation_gets_fixed_share_and_promoted_split_the_rest(self):
        states = {n: {'verdict': v, 'selected': {}, 'holdout': LOOKED}
                  for n, v in (('a', 'PASS'), ('b', 'INCUBATE'), ('c', 'INCUBATE'), ('d', 'FAIL'))}
        load = lambda n: experiment(n, 'sma_trend', ['SPY'], {})
        with patch.object(registry, 'list_experiments', return_value=list(states)), \
                patch.object(registry, 'load_state', side_effect=states.get), \
                patch.object(registry.Experiment, 'load', side_effect=load):
            sleeves = {e.name: (e.tier, round(e.allocation, 3)) for e in live.passing()}
        self.assertEqual(sleeves, {'a': ('promoted', 0.8), 'b': ('incubation', 0.1), 'c': ('incubation', 0.1)})


class Retired(unittest.TestCase):
    """Owner, 2026-11-23 (#3011): a retired sleeve has one home, ``live.RETIRED``, and comes back only by a PR."""

    def test_a_retired_name_stays_out_of_passing_even_with_a_pass_verdict(self):
        states = {n: {'verdict': 'PASS', 'selected': {}, 'holdout': LOOKED} for n in ('etf-tsmom-ls', 'trend')}
        with patch.object(registry, 'list_experiments', return_value=list(states)), \
                patch.object(registry, 'load_state', side_effect=states.get), \
                patch.object(registry.Experiment, 'load', side_effect=lambda n: experiment(n, 'sma_trend', ['SPY'], {})):
            self.assertEqual([e.name for e in live.passing()], ['trend'])

    def test_every_entry_has_a_date_an_owner_and_a_reason(self):
        self.assertIn('etf-tsmom-ls', live.RETIRED)
        for name, entry in live.RETIRED.items():
            date.fromisoformat(entry['decided'])
            self.assertIn(entry['by'], ('user', 'risk-officer'), name)
            self.assertTrue(entry['reason'].strip(), name)
            self.assertNotIn(name, live.ALLOCATION_CAPS)  # a retired sleeve's cap is dead weight

    def test_every_retired_name_is_a_real_experiment(self):
        names = set(registry.list_experiments())
        for name in live.RETIRED:
            self.assertIn(name, names)  # a typo here would retire nothing and say it did


class RecordedCaps(unittest.TestCase):
    """Every user cap as the trader holds it: dated, reasoned, freeing weight only to real experiments, and served by
    ``plan_limits()`` exactly as recorded (the risk review of #3377: this replaces the etf-tsmom-ls cap's own test)."""

    def test_every_cap_is_recorded_names_real_experiments_and_is_served_as_recorded(self):
        names = set(registry.list_experiments())
        served = live.plan_limits()['allocation_caps']
        self.assertTrue(live.ALLOCATION_CAPS)
        for name, cap in live.ALLOCATION_CAPS.items():
            self.assertIn(name, names)
            date.fromisoformat(cap['decided'])
            self.assertIn(cap['by'], ('user', 'risk-officer'), name)
            self.assertTrue(cap['reason'].strip(), name)
            self.assertTrue(0 < cap['max'] <= live.MAX_SLEEVE_SHARE, name)
            self.assertTrue(cap['freed_to'], name)
            self.assertLessEqual(set(cap['freed_to']), names, name)  # freed weight goes to experiments that exist
            self.assertEqual(served[name], cap, name)
        self.assertEqual(set(served), set(live.ALLOCATION_CAPS))
        json.dumps(live.plan_limits())  # served as JSON


TSMOM_CAP = {'tsmom': {'max': 0.10, 'decided': '2026-09-26', 'by': 'user', 'reason': 'CPCV PBO 0.89',
                       'freed_to': ['trend', 'trend-vm']}}


def sleeves_with(sharpes: dict, verdicts: dict | None = None, caps: dict | None = None):
    """``live.passing()`` over fake experiments with the given stressed holdout Sharpes and user caps."""
    verdicts = verdicts or {}
    states = {n: {'verdict': verdicts.get(n, 'PASS'), 'selected': {}, 'holdout': {'stress': {'sharpe': s}}}
              for n, s in sharpes.items()}
    with patch.object(registry, 'list_experiments', return_value=list(states)), \
            patch.object(registry, 'load_state', side_effect=states.get), \
            patch.object(registry.Experiment, 'load', side_effect=lambda n: experiment(n, 'sma_trend', ['SPY', 'GLD'], {})), \
            patch.object(live, 'ALLOCATION_CAPS', TSMOM_CAP if caps is None else caps):
        return live.passing()


class AllocationCaps(unittest.TestCase):
    """User decision 2026-09-26: etf-tsmom-ls is capped at 10% of equity after the Sharpe rule; the freed weight
    goes to the ETF trend sleeve within the 70% limit and the rest stays in cash."""

    def alloc(self, sleeves):
        return {e.name: round(e.allocation, 6) for e in sleeves}

    def test_monday_book_cap_binds_the_trend_sleeve_at_70pct_and_the_rest_is_cash(self):
        # The live book on 2026-09-26: two 10% incubation sleeves, trend (0.969) and tsmom (0.419) share 80%.
        sleeves = sleeves_with({'trend': 0.968833, 'tsmom': 0.418658, 'c1': 1.0, 'c2': 1.0},
                               {'c1': 'INCUBATE', 'c2': 'INCUBATE'})
        uncapped = sleeves_with({'trend': 0.968833, 'tsmom': 0.418658, 'c1': 1.0, 'c2': 1.0},
                                {'c1': 'INCUBATE', 'c2': 'INCUBATE'}, caps={})
        self.assertEqual(self.alloc(uncapped), {'trend': 0.55861, 'tsmom': 0.24139, 'c1': 0.1, 'c2': 0.1})
        self.assertEqual(self.alloc(sleeves), {'trend': 0.56, 'tsmom': 0.1, 'c1': 0.1, 'c2': 0.1})
        view = live.allocation_view(sleeves)
        self.assertAlmostEqual(view['cash'], 0.14, places=9)
        self.assertAlmostEqual(view['cap_cash'], 0.14, places=9)
        self.assertEqual(view['cash_reason'], '70% single-sleeve cap binds; freed by the tsmom cap')
        self.assertEqual(live.plan_limits(view)['cash_share'], {'share': 0.14, 'reason': view['cash_reason']})
        self.assertNotIn('kill', view['sleeves']['tsmom']['cap'])  # this test's cap carries no kill; the real one does
        self.assertAlmostEqual(view['sleeves']['trend']['allocation'], live.MAX_SLEEVE_SHARE * 0.8)  # the 70% limit binds
        self.assertAlmostEqual(view['sleeves']['trend']['freed_in'], 0.56 - 0.55861, places=5)
        self.assertEqual(view['sleeves']['trend']['freed_from'], ['tsmom'])
        cap = view['sleeves']['tsmom']['cap']
        self.assertAlmostEqual(cap['to_cash'], 0.14, places=9)
        self.assertAlmostEqual(cap['freed'], 0.24139 - 0.10, places=5)
        self.assertEqual({k: cap[k] for k in ('max', 'decided', 'by', 'reason')},
                         {'max': 0.10, 'decided': '2026-09-26', 'by': 'user', 'reason': 'CPCV PBO 0.89'})
        self.assertEqual(view['sleeves']['tsmom']['rule'], 'sharpe')
        self.assertAlmostEqual(view['sleeves']['tsmom']['rule_allocation'], 0.24139, places=5)
        self.assertEqual(view['sleeves']['c1']['rule'], 'incubation')
        self.assertNotIn('cap', view['sleeves']['c1'])

    def test_freed_weight_goes_to_the_trend_sleeves_pro_rata_when_they_have_room(self):
        sleeves = sleeves_with({'trend': 1.0, 'trend-vm': 1.0, 'tsmom': 1.0, 'other': 1.0})
        a = self.alloc(sleeves)
        self.assertEqual(a['tsmom'], 0.1)
        self.assertEqual(a['other'], 0.25)  # not a recipient: unchanged
        self.assertEqual((a['trend'], a['trend-vm']), (0.325, 0.325))  # 0.15 freed, split by rule weight
        self.assertAlmostEqual(live.allocation_view(sleeves)['cash'], 0.0, places=12)

    def test_a_recipient_at_the_limit_passes_the_rest_to_the_next(self):
        # tsmom 0.35 -> 0.10 frees 0.25; trend 0.6 has 0.1 of room, trend-vm takes the rest.
        sleeves = sleeves_with({'trend': 0.6, 'trend-vm': 0.05, 'tsmom': 0.35})
        a = self.alloc(sleeves)
        self.assertEqual(a, {'trend': 0.7, 'trend-vm': 0.2, 'tsmom': 0.1})
        self.assertLessEqual(max(a.values()), live.MAX_SLEEVE_SHARE + 1e-9)
        self.assertAlmostEqual(live.allocation_view(sleeves)['cash'], 0.0, places=12)

    def test_no_live_recipient_leaves_the_freed_weight_in_cash(self):
        sleeves = sleeves_with({'tsmom': 0.4, 'other': 0.6})
        self.assertEqual(self.alloc(sleeves), {'tsmom': 0.1, 'other': 0.6})
        self.assertAlmostEqual(live.allocation_view(sleeves)['cash'], 0.3, places=12)

    def test_a_cap_never_raises_a_weight(self):
        sleeves = sleeves_with({'trend': 0.6, 'tsmom': 0.05, 'other': 0.35})
        self.assertEqual(self.alloc(sleeves), {'trend': 0.6, 'tsmom': 0.05, 'other': 0.35})
        self.assertNotIn('cap', sleeves[1].allocation_rule)
        self.assertEqual(live.allocation_view(sleeves)['cash'], 0.0)

    def test_the_alpha_rows_carry_the_cap_and_its_kill(self):
        from lab.desk import alphas
        real = {'credit-spread-equity-filter': live.ALLOCATION_CAPS['credit-spread-equity-filter']}
        sleeves = sleeves_with({'etf-sma-trend': 0.968833, 'credit-spread-equity-filter': 0.418658, 'c1': 1.0}, {'c1': 'INCUBATE'}, caps=real)
        with patch.object(live, 'passing', return_value=sleeves), patch.dict(alphas._CACHE, clear=True):
            specs = alphas.sleeve_specs()
        cap = {k: real['credit-spread-equity-filter'][k] for k in ('max', 'decided', 'by', 'reason')}
        self.assertEqual(specs['credit-spread-equity-filter'], {'tier': 'promoted', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule', 'cap': cap})
        self.assertEqual(specs['etf-sma-trend'], {'tier': 'promoted', 'allocation': round(live.MAX_SLEEVE_SHARE * 0.9, 6),
                                                  'kill': -0.20, 'kill_basis': 'rule'})  # the user's sleeve kill, no cap
        self.assertEqual(specs['c1'], {'tier': 'incubation', 'allocation': 0.1, 'kill': -0.25, 'kill_basis': 'rule'})
        now = datetime(2026, 9, 26, tzinfo=timezone.utc)
        row = lambda n: alphas.sleeve_alpha(n, spec=specs[n], killed=None, sleeve=None, history=None, row=None, items=[],
                                            plan=None, hedge_value=None, now=now)
        capped, trend = row('credit-spread-equity-filter'), row('etf-sma-trend')
        self.assertEqual((capped['state'], capped['allocation'], capped['risk']['kill'], capped['cap']), ('PASS', 0.1, -0.25, cap))
        self.assertEqual((trend['risk']['kill'], trend['cap']), (-0.20, None))  # shown on Alpha as its kill rule
        self.assertEqual((capped['risk']['kill_basis'], trend['risk']['kill_basis']), ('rule', 'rule'))  # #538 B2

    def test_freed_weight_routes_to_named_incubating_takers_up_to_limit(self):
        cap = {'capped_p': {'max': 0.10, 'decided': '2026-10-27', 'by': 'user', 'reason': 'ADR 0030',
                            'freed_to': ['inc_trend'], 'incubating_taker_limit': 0.35}}
        sleeves = sleeves_with({'capped_p': 1.0, 'inc_trend': 1.0}, {'inc_trend': 'INCUBATE'}, caps=cap)
        a = self.alloc(sleeves)
        self.assertEqual(a, {'capped_p': 0.10, 'inc_trend': 0.35})
        view = live.allocation_view(sleeves)
        self.assertAlmostEqual(view['cash'], 0.55, places=12)
        self.assertAlmostEqual(view['cap_cash'], 0.55, places=12)
        self.assertEqual(view['sleeves']['inc_trend']['tier'], 'incubation')
        self.assertEqual(view['sleeves']['inc_trend']['rule'], 'incubation')
        self.assertEqual(view['sleeves']['inc_trend']['rule_allocation'], 0.10)
        self.assertAlmostEqual(view['sleeves']['inc_trend']['freed_in'], 0.25, places=12)
        self.assertEqual(view['sleeves']['inc_trend']['freed_from'], ['capped_p'])
        self.assertAlmostEqual(view['sleeves']['capped_p']['cap']['to_cash'], 0.55, places=12)

    def test_incubating_taker_limit_is_strictly_enforced(self):
        # When limit is 0.20, an incubating sleeve taking freed weight stops at 0.20
        cap_20 = {'capped_p': {'max': 0.10, 'decided': '2026-10-27', 'by': 'user', 'reason': 'test',
                               'freed_to': ['inc_trend'], 'incubating_taker_limit': 0.20}}
        sleeves_20 = sleeves_with({'capped_p': 1.0, 'inc_trend': 1.0}, {'inc_trend': 'INCUBATE'}, caps=cap_20)
        self.assertEqual(self.alloc(sleeves_20), {'capped_p': 0.10, 'inc_trend': 0.20})
        self.assertAlmostEqual(live.allocation_view(sleeves_20)['cash'], 0.70, places=12)

        # When limit is 0.10 (equal to base incubation allocation), it receives nothing
        cap_10 = {'capped_p': {'max': 0.10, 'decided': '2026-10-27', 'by': 'user', 'reason': 'test',
                               'freed_to': ['inc_trend'], 'incubating_taker_limit': 0.10}}
        sleeves_10 = sleeves_with({'capped_p': 1.0, 'inc_trend': 1.0}, {'inc_trend': 'INCUBATE'}, caps=cap_10)
        self.assertEqual(self.alloc(sleeves_10), {'capped_p': 0.10, 'inc_trend': 0.10})
        self.assertAlmostEqual(live.allocation_view(sleeves_10)['cash'], 0.80, places=12)
        self.assertNotIn('freed_in', live.allocation_view(sleeves_10)['sleeves']['inc_trend'])

    def test_freed_weight_waterfills_across_multiple_incubating_takers(self):
        cap = {'capped_p': {'max': 0.10, 'decided': '2026-10-27', 'by': 'user', 'reason': 'test',
                            'freed_to': ['inc1', 'inc2'], 'incubating_taker_limit': 0.25}}
        sleeves = sleeves_with({'capped_p': 1.0, 'inc1': 1.0, 'inc2': 1.0},
                               {'inc1': 'INCUBATE', 'inc2': 'INCUBATE'}, caps=cap)
        # Budget = 1 - 0.20 = 0.80. capped_p gets 0.80 -> frees 0.70.
        # inc1 & inc2 start at 0.10, each has 0.15 room to reach 0.25.
        # Both take 0.15 (total 0.30); remaining 0.40 goes to cash.
        self.assertEqual(self.alloc(sleeves), {'capped_p': 0.10, 'inc1': 0.25, 'inc2': 0.25})
        view = live.allocation_view(sleeves)
        self.assertAlmostEqual(view['cash'], 0.40, places=12)
        self.assertAlmostEqual(view['sleeves']['inc1']['freed_in'], 0.15, places=12)
        self.assertAlmostEqual(view['sleeves']['inc2']['freed_in'], 0.15, places=12)

    def test_promoted_takers_take_priority_before_incubating_takers(self):
        cap = {'capped_p': {'max': 0.10, 'decided': '2026-10-27', 'by': 'user', 'reason': 'test',
                            'freed_to': ['promoted_trend', 'inc_trend'], 'incubating_taker_limit': 0.35}}
        sleeves = sleeves_with({'capped_p': 0.5, 'promoted_trend': 0.5, 'inc_trend': 1.0},
                               {'inc_trend': 'INCUBATE'}, caps=cap)
        # Budget = 0.90. promoted_weights for 2 equal sharpes: 0.45 each.
        # capped_p frees 0.45 - 0.10 = 0.35.
        # promoted_trend limit = 0.90 * 0.70 = 0.63. Room = 0.63 - 0.45 = 0.18.
        # promoted_trend takes 0.18 -> reaches 0.63.
        # Remaining freed = 0.35 - 0.18 = 0.17 spills into inc_trend (starts 0.10, room 0.25).
        # inc_trend takes 0.17 -> reaches 0.27.
        # Remaining freed = 0.0 -> cash = 0.0.
        self.assertEqual(self.alloc(sleeves), {'capped_p': 0.10, 'promoted_trend': 0.63, 'inc_trend': 0.27})
        view = live.allocation_view(sleeves)
        self.assertAlmostEqual(view['cash'], 0.0, places=12)
        self.assertAlmostEqual(view['sleeves']['promoted_trend']['freed_in'], 0.18, places=12)
        self.assertAlmostEqual(view['sleeves']['inc_trend']['freed_in'], 0.17, places=12)
        self.assertEqual(view['sleeves']['inc_trend']['freed_from'], ['capped_p'])

    def test_credit_spread_equity_filter_cap_definition_and_routing_to_incubating_trend(self):
        cs_cap = live.ALLOCATION_CAPS['credit-spread-equity-filter']
        self.assertEqual((cs_cap['max'], cs_cap['decided'], cs_cap['by']), (0.10, '2026-10-23', 'user'))
        self.assertEqual(cs_cap['incubating_taker_limit'], 0.35)
        self.assertIn('etf-sma-trend', cs_cap['freed_to'])

        # Test routing when etf-sma-trend is in INCUBATE tier
        sleeves = sleeves_with({'credit-spread-equity-filter': 1.0, 'etf-sma-trend': 1.0},
                               {'etf-sma-trend': 'INCUBATE'}, caps=live.ALLOCATION_CAPS)
        a = self.alloc(sleeves)
        self.assertEqual(a, {'credit-spread-equity-filter': 0.10, 'etf-sma-trend': 0.35})
        view = live.allocation_view(sleeves)
        self.assertAlmostEqual(view['cash'], 0.55, places=12)
        self.assertAlmostEqual(view['sleeves']['etf-sma-trend']['freed_in'], 0.25, places=12)
        self.assertEqual(view['sleeves']['etf-sma-trend']['freed_from'], ['credit-spread-equity-filter'])



class LiveTrader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # The crypto buy guard (fresh Alpaca price vs the Coinbase mid, #261) has its own tests (CryptoBuyGuard); here
        # it passes every buy, so these tests keep testing the session itself.
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, 'crypto_buy_holds', return_value={})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def at(self, hh, mm):  # 2026-09-24 in New York (UTC-4)
        return datetime(2026, 9, 24, hh + 4, mm, tzinfo=timezone.utc)

    def test_session_windows_follow_calendar(self):
        day = {'open': '09:30', 'close': '13:00'}  # early close
        self.assertEqual(live.due_session(self.at(10, 5), day), 'open')
        self.assertEqual(live.due_session(self.at(12, 40), day), 'close')
        self.assertIsNone(live.due_session(self.at(15, 40), day))
        self.assertIsNone(live.due_session(self.at(10, 5), None))

    def test_close_session_submits_moc_orders_once(self):
        api = FakeAlpaca(positions={'XYZ': 5, 'BTCUSD': 0.5})
        exps = [experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=self.at(15, 40))
            again = live.run(execute=True, now=self.at(15, 42))
        self.assertEqual(report['session'], 'close')
        # Today's bar closes at 90.5 of a 90-101 range (IBS ~0.05): both ETFs are bought.
        bought = {o['symbol']: o for o in api.orders if o['side'] == 'buy'}
        self.assertEqual(set(bought), {'SPY', 'QQQ'})
        self.assertTrue(all(o['time_in_force'] == 'cls' for o in api.orders))
        # A position outside every sleeve is flattened; the strategy account belongs to the lab.
        self.assertIn({'symbol': 'XYZ', 'side': 'sell', 'qty': '5'},
                      [{k: o[k] for k in ('symbol', 'side', 'qty')} for o in api.orders])
        self.assertNotIn('BTCUSD', [o['symbol'] for o in api.orders])  # crypto is not managed here
        self.assertEqual(again['status'], 'already_ran')

    def test_dry_run_submits_nothing(self):
        api = FakeAlpaca()
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=False, now=self.at(10, 5))
        self.assertEqual(report['session'], 'open')
        self.assertEqual(api.orders, [])
        self.assertTrue(all(o['time_in_force'] == 'day' for o in report['orders']))  # market orders after the bell

    def test_stale_sleeve_is_skipped_not_traded(self):
        api = FakeAlpaca()
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50})]
        stale = lambda symbols, refresh=False: {k: v.loc[:'2026-09-22'] for k, v in synthetic_panel(symbols).items()}
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', stale):
            report = live.run(execute=True, now=self.at(10, 5))
        self.assertEqual(report['sleeves']['trend']['skipped'], 'stale_data')
        self.assertEqual(api.orders, [])

    def test_preview_plans_next_open_without_orders(self):
        api = FakeAlpaca()
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02})]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            view = live.preview(now=self.at(3, 0))
        self.assertEqual(view['status'], 'preview')
        self.assertTrue(view['session_at'].startswith('2026-09-24T10:00'))  # orders go out at 10:00 ET
        self.assertEqual(api.orders, [])
        why = view['sleeves']['trend']['explain']['SPY']
        self.assertAlmostEqual(why['enter_above'], why['sma'] * 1.02, places=3)
        self.assertEqual(view['sleeves']['trend']['data_through'], '2026-09-23')
        self.assertFalse((Path(self.tmp.name) / 'state.json').exists())

    def test_preview_orders_carry_their_sleeves_and_a_short_why(self):
        api = FakeAlpaca(positions={'XYZ': 5})
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.8),
                experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        panel = lambda symbols, refresh=False: (crypto_panel if all('/' in s for s in symbols) else synthetic_panel)(symbols)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel):
            view = live.preview(now=self.at(3, 0))
        orders = {o['symbol']: o for o in view['orders']}
        spy = view['sleeves']['trend']['explain']['SPY']
        self.assertEqual(orders['SPY']['sleeves'], [{'name': 'trend', 'target': view['sleeves']['trend']['shares']['SPY'], 'unit': 'shares',
                                                     'weight': view['sleeves']['trend']['weights']['SPY']}])
        d = spy['distance_pct']
        self.assertEqual(orders['SPY']['why'], f"trend: {d:+.1%} {'above' if d >= 0 else 'below'} 50d SMA")
        self.assertEqual(orders['XYZ']['sleeves'], [])  # a position no sleeve owns is sold, and says so
        self.assertTrue(orders['XYZ']['why'].startswith('no sleeve wants it'))
        btc = view['crypto']['orders'][0]
        self.assertEqual((btc['symbol'], btc['sleeves'][0]['name'], btc['sleeves'][0]['unit']), ('BTC/USD', 'crypto-trend', 'usd'))
        self.assertRegex(btc['why'], r'^crypto-trend: 28d momentum [+-]\d+%$')
        self.assertTrue(all(len(o['why']) <= live.WHY_MAX for o in view['orders'] + view['crypto']['orders']))
        self.assertEqual(view['limits'], {'incubation': {'allocation': registry.INCUBATION['allocation'],
                                                         'kill_drawdown': registry.INCUBATION['kill_drawdown']},
                                          'max_sleeve_share': live.MAX_SLEEVE_SHARE,
                                          'allocation_caps': live.ALLOCATION_CAPS, 'sleeve_kills': live.SLEEVE_KILLS,
                                          'sleeve_pauses': live.SLEEVE_PAUSES,
                                          'cash_share': {'share': 0.0, 'reason': None}})  # no cap binds here
        self.assertEqual(api.orders, [])

    def test_preview_sizes_sleeves_by_the_capped_allocation_and_shows_why(self):
        sleeves = sleeves_with({'trend': 0.968833, 'tsmom': 0.418658})  # rule: 69.8% / 30.2%
        for e in sleeves:
            e.fixed = {'window': 50, 'band': 0.02}
        api = FakeAlpaca()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=sleeves):
            view = live.preview(now=self.at(3, 0))
        self.assertEqual(api.orders, [])
        self.assertAlmostEqual(view['sleeves']['tsmom']['capital'], 100000 * 0.10)
        self.assertAlmostEqual(view['sleeves']['trend']['capital'], 100000 * live.MAX_SLEEVE_SHARE)
        self.assertAlmostEqual(view['sleeves']['trend']['allocation'], live.MAX_SLEEVE_SHARE)
        self.assertEqual(view['allocation'], live.allocation_view(sleeves))
        self.assertAlmostEqual(view['allocation']['cash'], 1 - 0.1 - live.MAX_SLEEVE_SHARE)
        self.assertEqual(view['allocation']['sleeves']['tsmom']['cap']['decided'], '2026-09-26')
        # Sizes follow the capital: with nothing held, each order is the two sleeves' whole shares.
        self.assertTrue(view['orders'])
        for o in view['orders']:
            self.assertEqual(int(o['qty']), sum(view['sleeves'][n]['shares'].get(o['symbol'], 0) for n in ('trend', 'tsmom')))
            self.assertEqual(o['side'], 'buy')
        for n in ('trend', 'tsmom'):
            sl = view['sleeves'][n]
            last = {s: v['close'] for s, v in sl['explain'].items()}
            self.assertEqual(sl['shares'], {s: live.whole_shares(sl['capital'] * w / last[s]) for s, w in sl['weights'].items()})
        self.assertIn('credit-spread-equity-filter', view['limits']['allocation_caps'])
        self.assertEqual(view['limits']['cash_share'], {'share': round(1 - 0.1 - live.MAX_SLEEVE_SHARE, 6),
                                                        'reason': '70% single-sleeve cap binds; freed by the tsmom cap'})

    def test_crypto_session_buys_by_notional_and_sells_by_quantity(self):
        api = FakeAlpaca(positions={'ETHUSD': 2.0, 'SPY': 10})  # ETH worth $200 in the fake; not in any sleeve
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel):
            report = live.run(execute=True, now=at)
            again = live.run(execute=True, now=at.replace(minute=20))
        self.assertEqual(report['session'], 'crypto')
        orders = {o['symbol']: o for o in api.orders}
        self.assertEqual(orders['BTC/USD']['side'], 'buy')
        self.assertAlmostEqual(float(orders['BTC/USD']['notional']), 100000 * 0.1 * report['sleeves']['crypto-trend']['weights']['BTC/USD'], places=0)
        self.assertEqual((orders['ETH/USD']['side'], orders['ETH/USD']['qty']), ('sell', '2'))
        self.assertNotIn('SPY', orders)  # equities are never touched by the crypto session
        self.assertTrue(all(o['time_in_force'] == 'gtc' for o in api.orders))
        self.assertEqual(report['sleeves']['crypto-trend']['data_through'], '2026-09-24')
        self.assertNotEqual(again.get('session'), 'crypto')  # once per UTC day
        self.assertEqual(len(api.orders), 2)

    def run_with_explain(self, exps, now, raising, positions=None, panel=None):
        """One executed session in a fresh state dir; ``raising`` makes the display-only ``explain`` fail."""
        with tempfile.TemporaryDirectory() as tmp:
            api = FakeAlpaca(positions=positions or {})
            broken = patch.object(live, 'explain', side_effect=KeyError('SPY')) if raising else patch.object(live, 'explain', live.explain)
            with patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api), \
                    patch.object(live, 'passing', return_value=exps), patch.object(live.data, 'panel', panel or synthetic_panel), \
                    broken, self.assertLogs(live.log, 'DEBUG') as logs:
                live.log.debug('run')  # assertLogs needs one record when nothing else logs
                report = live.run(execute=True, now=now)
            journal = json.loads((Path(tmp) / 'state.json').read_text())
            lines = [r.getMessage() for r in logs.records if r.getMessage().startswith('explain:')]
            self.assertEqual(len(lines), len(exps) if raising else 0)  # one log line per failed sleeve
        return report, api.orders, journal['sleeves']

    def test_a_failing_explain_still_sends_the_equity_sessions_orders(self):
        # Deploy review 2026-09-26-2203: explain ran unguarded after the journal write, so a raise aborted every sleeve's orders.
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5),
                experiment('tsmom', 'tsmom_ls', ['QQQ', 'TLT'], {'lookback': 28}, 0.3)]
        good, good_orders, good_sleeves = self.run_with_explain(exps, self.at(10, 5), raising=False, positions={'XYZ': 5})
        bad, bad_orders, bad_sleeves = self.run_with_explain(exps, self.at(10, 5), raising=True, positions={'XYZ': 5})
        self.assertTrue(good_orders)
        self.assertEqual(bad_orders, good_orders)  # same orders, sent
        self.assertEqual(bad['orders'], good['orders'])
        self.assertEqual(bad_sleeves, good_sleeves)  # same journal
        self.assertIsInstance(good['sleeves']['trend']['explain'], dict)
        strip = lambda r: {k: v for k, v in r.items() if k not in ('explain', 'explain_error')}
        for name in ('trend', 'tsmom'):  # every sleeve still plans; only its explain is missing
            self.assertNotIn('explain_error', good['sleeves'][name])
            row = bad['sleeves'][name]
            self.assertEqual((row['explain'], row['explain_error']), (None, "KeyError: 'SPY'"))
            self.assertEqual(strip(row), strip(good['sleeves'][name]))  # weights, shares, nav unchanged

    def test_a_failing_explain_still_sends_the_crypto_sessions_orders(self):
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        kw = dict(positions={'ETHUSD': 2.0}, panel=crypto_panel)
        good, good_orders, good_sleeves = self.run_with_explain(exps, at, raising=False, **kw)
        bad, bad_orders, bad_sleeves = self.run_with_explain(exps, at, raising=True, **kw)
        self.assertEqual(bad['session'], 'crypto')
        self.assertEqual({o['symbol'] for o in good_orders}, {'BTC/USD', 'ETH/USD'})
        self.assertEqual(bad_orders, good_orders)
        self.assertEqual(bad_sleeves, good_sleeves)
        row = bad['sleeves']['crypto-trend']
        self.assertEqual((row['explain'], row['explain_error']), (None, "KeyError: 'SPY'"))
        self.assertEqual(row['weights'], good['sleeves']['crypto-trend']['weights'])


    def test_missed_crypto_session_catches_up_and_stale_data_retries(self):
        api = FakeAlpaca()
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        late = datetime(2026, 9, 25, 10, 30, tzinfo=timezone.utc)  # bot was down at 00:10
        stale = lambda symbols, refresh=False: {k: v.loc[:'2026-09-23'] for k, v in crypto_panel(symbols).items()}
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            with patch.object(live.data, 'panel', stale):
                blocked = live.run(execute=True, now=late)
                paused = live.run(execute=True, now=late.replace(minute=35))
            with patch.object(live.data, 'panel', crypto_panel):
                caught_up = live.run(execute=True, now=late.replace(minute=46))
                done = live.run(execute=True, now=late.replace(hour=12))
        self.assertEqual(blocked['sleeves']['crypto-trend']['skipped'], 'stale_data')
        self.assertFalse(blocked['executed'])
        self.assertNotEqual(paused.get('session'), 'crypto')  # waits 15 minutes before retrying
        self.assertTrue(caught_up['executed'])
        self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])
        self.assertNotEqual(done.get('session'), 'crypto')  # once per UTC day
        self.assertFalse(live.crypto_due({'runs': []}, late.replace(hour=0, minute=5)))  # daily bar not closed yet

    def test_a_crypto_retry_never_sends_a_second_copy_of_an_order_still_open(self):
        """#2183 (a): one stale sleeve makes the session retry after CRYPTO_RETRY with new client ids. The first attempt's
        BTC buy, sent a few seconds after the attempt's stamp, is still open and younger than STALE_ORDER, so cancel_stale
        leaves it: the retry must not send a second BTC buy. An unreadable order list sends nothing and retries again."""
        class Venue(FakeAlpaca):
            def __init__(self):
                super().__init__()
                self.clock, self.fail_reads = None, False

            def order(self, body):
                self.open_orders.append({'id': f'o{len(self.orders)}', 'symbol': body['symbol'], 'side': body['side'],
                                         'client_order_id': body['client_order_id'], 'time_in_force': body['time_in_force'],
                                         'status': 'new', 'submitted_at': (self.clock + timedelta(seconds=5)).isoformat()})
                return super().order(body)

            def cancel(self, order_id):
                super().cancel(order_id)
                self.open_orders = [o for o in self.open_orders if o['id'] != order_id]

            def get(self, path):
                if self.fail_reads and path.startswith('/v2/orders?status=open'):
                    raise RuntimeError('HTTP 503')
                return super().get(path)

        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation'),
                experiment('crypto-eth', 'crypto_trend', ['ETH/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        eth_stale = lambda symbols, refresh=False: {k: v.loc[:'2026-09-23'] if 'ETH/USD' in symbols else v
                                                    for k, v in crypto_panel(symbols).items()}
        first_at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        api = Venue()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', eth_stale):
            api.clock = first_at
            first = live.run(execute=True, now=first_at)
            api.clock = retry_at = first_at + live.CRYPTO_RETRY
            retry = live.run(execute=True, now=retry_at)
        self.assertFalse(first['executed'])
        self.assertEqual([o['symbol'] for o in first['orders']], ['BTC/USD'])
        self.assertEqual(api.cancelled, [])  # 14m55s old at the retry: too young to cancel
        self.assertEqual(retry['session'], 'crypto')
        self.assertEqual(retry['orders'], [])
        self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])  # one BTC buy, not two
        self.assertEqual(retry['open_orders']['BTC/USD']['client_order_id'], first['orders'][0]['client_order_id'])
        # the venue's order list cannot be read: the retry sends nothing, says why, and is retried again
        api.fail_reads = True
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel), patch.object(live, 'cancel_stale', return_value=[]):
            api.clock = blind_at = retry_at + live.CRYPTO_RETRY
            blind = live.run(session='crypto', execute=True, now=blind_at)
        self.assertEqual((blind['orders'], blind['executed']), ([], False))
        self.assertEqual(blind['open_orders_error'], 'RuntimeError: HTTP 503')
        self.assertEqual(len(api.orders), 1)

    def test_an_attempt_that_aborted_after_sending_is_never_sent_twice(self):
        """#2263: an attempt that raised after its BTC buy went out saved the fill book but wrote no ``runs`` row, so the
        next minute's attempt was not read as a retry and sent a second BTC buy under a new id while the first was open.
        Now every attempt reads the open orders, and an unreadable list after such an attempt sends nothing. Since #3032
        the abort records the attempt (the equity sessions go on), so the retry comes after CRYPTO_RETRY."""
        class Venue(FakeAlpaca):
            fail_reads = False

            def order(self, body):
                self.open_orders.append({'id': f'o{len(self.orders)}', 'symbol': body['symbol'], 'side': body['side'],
                                         'client_order_id': body['client_order_id'], 'status': 'new',
                                         'submitted_at': first_at.isoformat()})
                return super().order(body)

            def get(self, path):
                if self.fail_reads and path.startswith('/v2/orders?status=open'):
                    raise RuntimeError('HTTP 503')
                return super().get(path)

        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        first_at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable), tempfile.TemporaryDirectory() as tmp:
                api = Venue()
                with patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api), \
                        patch.object(live, 'passing', return_value=exps), patch.object(live.data, 'panel', crypto_panel):
                    with patch.object(live, '_trace', side_effect=RuntimeError('after the send')):
                        aborted = live.run(execute=True, now=first_at)
                    self.assertEqual(aborted['crypto_error'], 'RuntimeError: after the send')
                    self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])
                    journal = json.loads((Path(tmp) / 'state.json').read_text())
                    self.assertEqual(journal['runs'], [])  # no runs row, but the sent order is in the saved fill book
                    self.assertEqual(list(journal['fill_book']['pending']), [api.orders[0]['client_order_id']])
                    api.fail_reads = unreadable  # cancel_stale reads the same list first: past it, the session's read fails
                    with patch.object(live, 'cancel_stale', return_value=[]):
                        self.assertEqual(live.run(execute=True, now=first_at + timedelta(minutes=1))['status'], 'idle')  # not due yet
                        again = live.run(execute=True, now=first_at + live.CRYPTO_RETRY)
                self.assertEqual((again['session'], again['orders']), ('crypto', []))
                if unreadable:
                    self.assertEqual((again['executed'], again['open_orders_error']), (False, 'RuntimeError: HTTP 503'))
                else:
                    self.assertEqual(again['open_orders']['BTC/USD']['client_order_id'], api.orders[0]['client_order_id'])
                self.assertEqual(len(api.orders), 1)  # one BTC buy, not two

    def test_a_first_attempt_that_cannot_read_open_orders_still_sends_and_says_so(self):
        """#2263: the open-order read on a first attempt (no runs row, nothing of this session pending) never stops the
        day's orders; the report names the failed read."""
        class Venue(FakeAlpaca):
            def get(self, path):
                if path.startswith('/v2/orders?status=open'):
                    raise RuntimeError('HTTP 503')
                return super().get(path)

        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        api = Venue()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel), patch.object(live, 'cancel_stale', return_value=[]):
            report = live.run(execute=True, now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
        self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])
        self.assertTrue(report['executed'])
        self.assertEqual(report['open_orders_unread'], 'RuntimeError: HTTP 503')
        self.assertNotIn('open_orders_error', report)

    def test_incubating_sleeve_is_killed_after_its_drawdown_limit(self):
        api = FakeAlpaca(positions={'BTCUSD': 1.0})
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        day1 = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)

        def crashed(symbols, refresh=False):  # the next day's close is 30% lower
            p = crypto_panel(symbols)
            nxt = p['close'].index[-1] + pd.Timedelta(days=1)
            return {k: pd.concat([v, v.iloc[[-1]].set_axis([nxt]) * (0.7 if k != 'volume' else 1)]) for k, v in p.items()}

        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            with patch.object(live.data, 'panel', crypto_panel):
                first = live.run(execute=True, now=day1)
            with patch.object(live.data, 'panel', crashed):
                second = live.run(execute=True, now=day1 + pd.Timedelta(days=1))
        self.assertAlmostEqual(first['sleeves']['crypto-trend']['nav'], 1.0)
        self.assertEqual(second['sleeves']['crypto-trend']['skipped'], 'killed')
        self.assertLess(second['sleeves']['crypto-trend']['drawdown'], -0.25)
        self.assertEqual(api.orders[-1]['side'], 'sell')  # the killed sleeve's holdings are sold
        self.assertIn('crypto-trend', live._journal()['killed'])

    def test_capped_sleeve_is_killed_at_its_cap_kill_latched_and_flattened_like_an_incubation_sleeve(self):
        """#100: a capped sleeve (credit-spread-equity-filter, ADR 0019 OD1) is held to its cap's -25% kill."""
        api = FakeAlpaca(positions={'SPY': 10})
        exp = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
        last = float(synthetic_panel(['SPY'])['close']['SPY'].iloc[-1])
        mark = last / 0.6  # the sleeve, fully in SPY, has lost 40% since its last mark
        live._save({'sleeves': {'credit-spread-equity-filter': {'shares': {'SPY': 10}, 'marks': {'SPY': mark}, 'capital': 10 * mark,
                                                 'nav': 1.0, 'peak': 1.0}}, 'runs': []})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[exp]):
            report = live.run(execute=True, now=self.at(10, 5))
        sleeve = report['sleeves']['credit-spread-equity-filter']
        self.assertEqual(sleeve['skipped'], 'killed')
        self.assertAlmostEqual(sleeve['drawdown'], -0.4)
        self.assertEqual({k: sleeve[k] for k in ('rule', 'kill_drawdown', 'decided', 'by')},
                         {'rule': 'allocation_cap', 'kill_drawdown': -0.25, 'decided': '2026-10-23', 'by': 'user'})
        self.assertIn('ADR 0019 OD1', sleeve['reason'])
        self.assertEqual([{k: o[k] for k in ('symbol', 'side', 'qty')} for o in api.orders],
                         [{'symbol': 'SPY', 'side': 'sell', 'qty': '10'}])  # its holdings are sold
        journal = live._journal()
        self.assertIn('credit-spread-equity-filter', journal['killed'])
        self.assertNotIn('credit-spread-equity-filter', journal['sleeves'])
        # Latched: a recovery does not re-arm it; only a human clears state.json['killed'].
        self.assertTrue(live._killed(journal, exp, 1.2, 1.2, 'later'))
        self.assertEqual(journal['killed']['credit-spread-equity-filter']['at'], report['at'])

    def test_kill_rule_follows_the_cap_not_the_tier(self):
        promoted = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {}, 0.1, 'promoted')
        self.assertEqual(live.kill_rule(promoted)['kill_drawdown'], registry.INCUBATION['kill_drawdown'])
        self.assertIsNone(live.kill_rule(experiment('other-pass', 'sma_trend', ['SPY'], {}, 0.56, 'promoted')))
        self.assertEqual(live.kill_rule(experiment('c', 'sma_trend', ['SPY'], {}, 0.1, 'incubation')),
                         {'kill_drawdown': registry.INCUBATION['kill_drawdown'], 'rule': 'incubation'})
        journal = {'sleeves': {}}
        self.assertFalse(live._killed(journal, experiment('other-pass', 'sma_trend', ['SPY'], {}), 0.6, 1.0, 'now'))
        self.assertFalse(live._killed(journal, promoted, 0.76, 1.0, 'now'))  # -24%: inside the limit
        with patch.object(live, 'ALLOCATION_CAPS', {}):  # the cap lifted: a promoted sleeve has no kill rule
            self.assertIsNone(live.kill_rule(promoted))
            self.assertFalse(live._killed(journal, promoted, 0.6, 1.0, 'now'))
        self.assertTrue(live._killed(journal, promoted, 0.75, 1.0, 'now'))

    def test_etf_trend_sleeve_is_killed_at_minus_20pct_not_before_latched_and_flattened(self):
        """User decision 2026-09-26: etf-sma-trend (PASS, no cap) is killed at a -20% sleeve drawdown."""
        trend = experiment('etf-sma-trend', 'sma_trend', ['SPY'], {'window': 50}, 0.56, 'promoted')
        rule = live.kill_rule(trend)
        self.assertEqual({k: rule[k] for k in ('kill_drawdown', 'rule', 'decided', 'by')},
                         {'kill_drawdown': -0.20, 'rule': 'sleeve_kill', 'decided': '2026-09-26', 'by': 'user'})
        self.assertIn('-8.5%', rule['reason'])
        self.assertNotIn('etf-sma-trend', live.ALLOCATION_CAPS)  # a kill without any cap
        journal = {'sleeves': {'etf-sma-trend': {'shares': {'SPY': 1}}}}
        self.assertFalse(live._killed(journal, trend, 0.801, 1.0, 'now'))  # -19.9%: keeps trading
        self.assertNotIn('etf-sma-trend', journal['killed'])
        self.assertTrue(live._killed(journal, trend, 0.8, 1.0, 'now'))  # exactly -20%: killed
        self.assertEqual(journal['killed']['etf-sma-trend']['rule'], 'sleeve_kill')

        # In a session: the sleeve, fully in SPY, marked 20% down, is skipped and its holding sold.
        api = FakeAlpaca(positions={'SPY': 10})
        last = float(synthetic_panel(['SPY'])['close']['SPY'].iloc[-1])
        mark = last / 0.8
        live._save({'sleeves': {'etf-sma-trend': {'shares': {'SPY': 10}, 'marks': {'SPY': mark}, 'capital': 10 * mark,
                                                  'nav': 1.0, 'peak': 1.0}}, 'runs': []})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[trend]):
            report = live.run(execute=True, now=self.at(10, 5))
        sleeve = report['sleeves']['etf-sma-trend']
        self.assertEqual((sleeve['skipped'], sleeve['kill_drawdown'], sleeve['by']), ('killed', -0.20, 'user'))
        self.assertAlmostEqual(sleeve['drawdown'], -0.20)
        self.assertEqual([{k: o[k] for k in ('symbol', 'side', 'qty')} for o in api.orders],
                         [{'symbol': 'SPY', 'side': 'sell', 'qty': '10'}])
        saved = live._journal()
        # Latched: a full recovery does not re-arm it ...
        self.assertTrue(live._killed(saved, trend, 1.5, 1.5, 'later'))
        self.assertEqual(saved['killed']['etf-sma-trend']['at'], report['at'])
        # ... only a person removing it from state.json['killed'] does.
        del saved['killed']['etf-sma-trend']
        self.assertFalse(live._killed(saved, trend, 1.0, 1.0, 'after the user cleared it'))

    def test_sleeve_nav_marks_previous_holdings(self):
        prev = {'shares': {'SPY': 10}, 'marks': {'SPY': 100.0}, 'capital': 2000.0, 'nav': 1.0, 'peak': 1.0}
        nav, peak = live.track_sleeve(prev, pd.Series({'SPY': 110.0}))
        self.assertAlmostEqual(nav, 1.05)  # $100 gain on $2,000 of capital
        self.assertEqual(live.track_sleeve(None, pd.Series({'SPY': 1.0})), (1.0, 1.0))

    def test_stale_continuous_orders_are_cancelled_but_auction_orders_wait(self):
        now = datetime(2026, 9, 25, 10, 45, tzinfo=timezone.utc)
        api = FakeAlpaca(open_orders=[
            {'id': 'a', 'symbol': 'WIF/USD', 'client_order_id': 'lab-2026-09-25-crypto-1025-WIFUSD', 'time_in_force': 'gtc', 'submitted_at': '2026-09-25T10:25:43.487739388Z'},
            {'id': 'b', 'symbol': 'BTC/USD', 'client_order_id': 'lab-2026-09-25-crypto-1040-BTCUSD', 'time_in_force': 'gtc', 'submitted_at': '2026-09-25T10:40:00Z'},
            {'id': 'c', 'symbol': 'SPY', 'client_order_id': 'lab-2026-09-25-open-SPY', 'time_in_force': 'opg', 'submitted_at': '2026-09-25T09:00:00Z'},
            {'id': 'd', 'symbol': 'ETH/USD', 'client_order_id': 'manual-1', 'time_in_force': 'gtc', 'submitted_at': '2026-09-25T09:00:00Z'}])
        self.assertEqual(live.cancel_stale(api, now), ['WIF/USD'])
        self.assertEqual(api.cancelled, ['a'])
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            self.assertEqual(live.run(execute=False, now=now).get('cancelled'), None)  # dry runs never cancel

    def test_intraday_stop_sells_only_the_sleeves_share_and_blocks_reentry(self):
        api = FakeAlpaca(positions={'BTCUSD': 0.3})
        api.trades = {'BTC/USD': 79000.0}
        journal = {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0}}},
                   'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                          'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)
        fired = live.check_intraday_stops(api, journal, now, execute=True)  # stop = 85,000 - 2 x 2,500 = 80,000
        self.assertEqual((fired[0]['symbol'], fired[0]['stop']), ('BTC/USD', 80000.0))
        self.assertAlmostEqual(float(api.orders[0]['qty']), 0.1)  # $8,500 / $85,000: the sleeve's share, not the 0.3 held
        self.assertTrue(journal['exits']['crypto-trend']['BTC/USD']['blocked'])
        self.assertEqual(live.check_intraday_stops(api, journal, now, execute=True), [])  # already out
        # Next session: the strategy still wants BTC, but a stopped coin waits for a fresh signal.
        prices = crypto_panel(['BTC/USD'])
        w, _ = live.apply_exit_rule(journal, 'crypto-trend', live.exits.rule_for('crypto-trend'), prices, {'BTC/USD': 1.0}, 'x')
        self.assertEqual(w, {})
        w, _ = live.apply_exit_rule(journal, 'crypto-trend', live.exits.rule_for('crypto-trend'), prices, {}, 'x')  # target resets
        w, _ = live.apply_exit_rule(journal, 'crypto-trend', live.exits.rule_for('crypto-trend'), prices, {'BTC/USD': 1.0}, 'x')
        self.assertEqual(w, {'BTC/USD': 1.0})
        self.assertFalse(journal['exits']['crypto-trend']['BTC/USD']['blocked'])  # a fresh entry with new levels

    def test_a_raise_on_a_later_stop_still_saves_the_stops_fired_before_it(self):
        """#2330: the ceiling guard raising on ETH's stop skipped the one save at the end, so BTC's fired stop (sold,
        blocked) came back unblocked on the next minute's reload of state.json and sold BTC a second time."""
        api = FakeAlpaca(positions={'BTCUSD': 0.3, 'ETHUSD': 3.0})
        api.trades = {'BTC/USD': 79000.0, 'ETH/USD': 2700.0}
        rec = lambda price: {'entry_price': price, 'entry_date': '2026-09-25', 'entry_atr': price / 34, 'running_high': price,
                             'atr': price / 34, 'blocked': False}
        live._save({'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0, 'ETH/USD': 3000.0},
                                                             'marks': {'BTC/USD': 85000.0, 'ETH/USD': 3000.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': rec(85000.0), 'ETH/USD': rec(3000.0)}}})
        now, ceiling = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc), live._ceiling_check

        def guard(order, *a, **kw):
            if order['symbol'] == 'ETH/USD':
                raise RuntimeError('guard failed')
            return ceiling(order, *a, **kw)
        with patch.object(live, '_ceiling_check', guard), self.assertRaises(RuntimeError):
            live.check_intraday_stops(api, live._journal(), now, execute=True)
        self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])
        self.assertTrue(live._journal()['exits']['crypto-trend']['BTC/USD']['blocked'])
        fired = live.check_intraday_stops(api, live._journal(), now + timedelta(minutes=1), execute=True)
        self.assertEqual(([f['symbol'] for f in fired], [o['symbol'] for o in api.orders]), (['ETH/USD'], ['BTC/USD', 'ETH/USD']))

    def test_a_raise_before_a_stale_mark_limit_is_sent_leaves_no_phantom_limit_to_sell_again(self):
        """#2337: a stale-mark stop wrote its limit ``exit_order`` before ``_send``. A raise in between (here in
        ``_planner_capture``) left the record unblocked with a limit never sent, and the try/finally save (#2330) kept it
        in state.json. The next minute's fresh-mark market stop sold ETH and blocked the record without replacing that
        limit, and the minute after, ``_follow_stop_limits`` read the unsent limit as not_found (Alpaca's 404) and sold
        the rest a second time."""
        import urllib.error

        class Broker(FakeAlpaca):
            eth_at = '2026-09-25T12:00:00Z'  # 3 h old at ``now``: ETH's stop is a limit on the Coinbase mid

            def _call(self, url, method='GET', body=None):
                assert 'latest/trades' in url, url
                return {'trades': {'BTC/USD': {'p': 79000.0}, 'ETH/USD': {'p': 2700.0, **({'t': self.eth_at} if self.eth_at else {})}}}

            def get(self, path):
                if path.startswith('/v2/orders:by_client_order_id?'):
                    if (filled := market_fill(self.orders, path)):
                        return filled
                    raise urllib.error.HTTPError(path, 404, 'not found', {}, None)  # the broker has no such order
                return super().get(path)
        rec = lambda price: {'entry_price': price, 'entry_date': '2026-09-25', 'entry_atr': price / 34, 'running_high': price,
                             'atr': price / 34, 'blocked': False}
        live._save({'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0, 'ETH/USD': 3000.0},
                                                             'marks': {'BTC/USD': 85000.0, 'ETH/USD': 3000.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': rec(85000.0), 'ETH/USD': rec(3000.0)}}})
        api = Broker(positions={'BTCUSD': 0.3, 'ETHUSD': 3.0})
        now, capture = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc), live._planner_capture
        mid = lambda symbol, at: {'mid': 2700.0, 'at': (at - timedelta(seconds=20)).isoformat(), 'source': 'test'}

        def planner(*a, **kw):
            if kw.get('Q') == 3.0:  # ETH's stop, after its order is built and before it is sent
                raise RuntimeError('planner failed')
            return capture(*a, **kw)
        with patch.object(live, 'coinbase_mid', mid):
            with patch.object(live, '_planner_capture', planner), self.assertRaises(RuntimeError):
                live.check_intraday_stops(api, live._journal(), now, execute=True)
            self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])  # BTC sold and saved; ETH never sent
            self.assertNotIn('exit_order', live._journal()['exits']['crypto-trend']['ETH/USD'])
            api.eth_at = None  # a fresh mark: ETH's stop fires as market
            fired = live.check_intraday_stops(api, live._journal(), now + timedelta(minutes=1), execute=True)
            self.assertEqual([(f['symbol'], f['order']['type']) for f in fired], [('ETH/USD', 'market')])
            for minute in (2, 3, 20):
                self.assertEqual(live.check_intraday_stops(api, live._journal(), now + timedelta(minutes=minute), execute=True), [])
        eth = [o for o in api.orders if o['symbol'] == 'ETH/USD']
        self.assertEqual([(o['type'], o['qty']) for o in eth], [('market', '1')])  # one sell, the sleeve's 3,000 / 3,000

    def test_a_stale_mark_stop_is_a_limit_that_falls_back_to_market_once_unfilled(self):
        # #856: a minute stop on a coin whose last Alpaca trade is older than STALE_QUOTE goes as a marketable limit on the
        # fresh Coinbase mid; still open after STALE_ORDER it is cancelled, and once cancelled the rest goes as market.
        import urllib.error

        class Broker(FakeAlpaca):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.lookups, self.status = [], None  # ``status``: what the order lookup answers (None: HTTP 404)

            def _call(self, url, method='GET', body=None):
                assert 'latest/trades' in url, url
                return {'trades': {'BTC/USD': {'p': 79000.0, 't': '2026-09-25T12:00:00Z'}}}  # 3 h old at ``now``

            def get(self, path):
                if path.startswith('/v2/orders:by_client_order_id?'):
                    self.lookups.append(path)
                    if (filled := market_fill(self.orders, path)):
                        return filled
                    if self.status is None:
                        raise urllib.error.HTTPError(path, 404, 'not found', {}, None)
                    return {'id': 'o1', 'status': self.status, 'filled_qty': '0'}
                return super().get(path)

        def journal():
            return {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                           'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        api = Broker(positions={'BTCUSD': 0.3})
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)
        mid = lambda symbol, at: {'mid': 79200.0, 'at': (at - timedelta(seconds=20)).isoformat(), 'source': 'test'}
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live, 'coinbase_mid', mid):
            j = journal()
            fired = live.check_intraday_stops(api, j, now, execute=True)  # stop = 80,000; the mark is stale
            o = fired[0]['order']
            self.assertEqual((o['type'], o['time_in_force'], o['limit_price'], o['qty']), ('limit', 'gtc', '78012', '0.1'))  # 79,200 x (1 - 150 bp)
            self.assertTrue(o['client_order_id'].startswith('lab-stop-20260925T1500Z-crypto-trend-BTCUSD'))
            self.assertEqual(fired[0]['stale_mark'], 'limit at 78012 (no Alpaca trade for 3 h; Coinbase mid 79200 less 150 bp)')
            st = j['exits']['crypto-trend']['BTC/USD']
            self.assertTrue(st['blocked'])
            self.assertEqual((st['exit_order']['type'], st['exit_order']['client_order_id']), ('limit', o['client_order_id']))
            # 5 minutes on, still open: nothing is sent and nothing cancelled
            api.status = 'new'
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=5), execute=True), [])
            self.assertEqual((len(api.orders), api.cancelled), (1, []))
            # STALE_ORDER on, still open: cancelled, and the next minute (now cancelled) re-sends the rest as market
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=16), execute=True), [])
            self.assertEqual((len(api.orders), api.cancelled), (1, ['o1']))
            api.status = 'canceled'
            resent = live.check_intraday_stops(api, j, now + timedelta(minutes=17), execute=True)
            self.assertEqual(len(resent), 1)
            m = resent[0]['order']
            self.assertEqual((m['type'], m['time_in_force'], m['qty'], 'limit_price' in m), ('market', 'gtc', '0.1', False))
            self.assertTrue(m['client_order_id'].startswith('lab-stop-20260925T1517Z-crypto-trend-BTCUSD'))
            self.assertIn('canceled: market for the rest', resent[0]['fallback'])
            self.assertEqual((api.orders[-1], len(api.orders)), (m, 2))
            self.assertEqual((st['exit_order']['type'], st['exit_order']['after']), ('market', o['client_order_id']))
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=18), execute=True), [])  # followed no further
            self.assertEqual(len(api.orders), 2)
            # a limit the broker never knew (the submission raised): the market fallback goes out the next minute
            api = Broker(positions={'BTCUSD': 0.3})
            j = journal()
            live.check_intraday_stops(api, j, now, execute=True)
            resent = live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True)
            self.assertEqual((resent[0]['order']['type'], len(api.orders)), ('market', 2))
            # a filled limit is done: no fallback, and the record is dropped
            api = Broker(positions={'BTCUSD': 0.3})
            j = journal()
            live.check_intraday_stops(api, j, now, execute=True)
            api.status = 'filled'
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True), [])
            self.assertEqual((len(api.orders), 'exit_order' in j['exits']['crypto-trend']['BTC/USD']), (1, False))
            # with no fresh Coinbase mid the stop is a market order, as before, followed until it fills (#3540)
            api = Broker(positions={'BTCUSD': 0.3})
            j = journal()
            with patch.object(live, 'coinbase_mid', side_effect=live_marketdata().SourceError('coinbase: TimeoutError')):
                fired = live.check_intraday_stops(api, j, now, execute=True)
            self.assertEqual((fired[0]['order']['type'], 'limit_price' in fired[0]['order']), ('market', False))
            self.assertIn('no fresh Coinbase mid', fired[0]['stale_mark'])
            self.assertEqual(j['exits']['crypto-trend']['BTC/USD']['exit_order']['type'], 'market')
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True), [])  # filled: done
            self.assertNotIn('exit_order', j['exits']['crypto-trend']['BTC/USD'])

    def test_a_fresh_mark_market_stop_is_followed_and_only_its_unfilled_rest_is_resent(self):
        """#3540: a stop sent as a market order on a fresh mark was never recorded, so one left open or cancelled waited
        for the next daily session (~24 h). It is followed like the stale-mark limit: open past STALE_ORDER it is
        cancelled; cancelled, only the quantity the broker confirms unfilled goes again as market; filled, it is done."""
        class Broker(FakeAlpaca):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.status, self.filled = 'new', '0'

            def get(self, path):
                if path.startswith('/v2/orders:by_client_order_id?'):
                    return {'id': 'o1', 'status': self.status, 'filled_qty': self.filled}
                return super().get(path)

        j = {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0}}},
             'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                    'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)):
            api = Broker(positions={'BTCUSD': 0.3})
            api.trades = {'BTC/USD': 79000.0}  # a fresh trade through the 80,000 stop
            fired = live.check_intraday_stops(api, j, now, execute=True)
            o, st = fired[0]['order'], j['exits']['crypto-trend']['BTC/USD']
            self.assertEqual((o['type'], o['qty'], 'stale_mark' in fired[0]), ('market', '0.1', False))
            self.assertEqual((st['exit_order']['type'], st['exit_order']['client_order_id']), ('market', o['client_order_id']))
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=5), execute=True), [])  # open: waits
            self.assertEqual((len(api.orders), api.cancelled), (1, []))
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=16), execute=True), [])
            self.assertEqual(api.cancelled, ['o1'])  # open past STALE_ORDER: cancelled
            api.status, api.filled = 'canceled', '0.04'
            resent = live.check_intraday_stops(api, j, now + timedelta(minutes=17), execute=True)
            m = resent[0]['order']
            self.assertEqual((m['type'], float(m['qty']), len(api.orders)), ('market', 0.06, 2))  # the confirmed rest only
            self.assertIn(f"stop {o['client_order_id']} canceled: market for the rest", resent[0]['fallback'])
            api.status, api.filled = 'filled', m['qty']
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=18), execute=True), [])
            self.assertNotIn('exit_order', st)  # done
            self.assertEqual(len(api.orders), 2)

    def test_a_market_stop_whose_send_failed_is_followed_and_resent_never_marked_done(self):
        """#2183 (b): a market stop whose request raised was booked as fired and never sent again. It is now followed by
        its client id: unknown to the broker, the next minute re-sends it as market; known (the request reached the
        broker before it raised), nothing is re-sent, so an ambiguous failure never sells twice."""
        import urllib.error

        class Broker(FakeAlpaca):
            def __init__(self, **kw):
                super().__init__(**kw)
                self.fail, self.status, self.lookups = 1, None, []  # ``status``: the lookup's answer (None: HTTP 404)

            def order(self, body):
                if self.fail:
                    self.fail -= 1
                    raise urllib.error.URLError('timed out')
                return super().order(body)

            def get(self, path):
                if path.startswith('/v2/orders:by_client_order_id?'):
                    self.lookups.append(path)
                    if (filled := market_fill(self.orders, path)):
                        return filled
                    if self.status is None:
                        raise urllib.error.HTTPError(path, 404, 'not found', {}, None)
                    return {'id': 'o1', 'status': self.status, 'filled_qty': '0'}
                return super().get(path)

        def journal():
            return {'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                           'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}}
        now = datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc)
        with patch.object(live, 'STATE_DIR', Path(self.tmp.name)):
            api = Broker(positions={'BTCUSD': 0.3})
            api.trades = {'BTC/USD': 79000.0}
            j = journal()
            fired = live.check_intraday_stops(api, j, now, execute=True)
            st = j['exits']['crypto-trend']['BTC/USD']
            self.assertEqual(api.orders, [])  # the request raised
            self.assertEqual(fired[0]['failed'], 'URLError: <urlopen error timed out>')
            self.assertEqual((st['exit_order']['type'], st['exit_order']['client_order_id']), ('market', fired[0]['order']['client_order_id']))
            resent = live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True)
            self.assertEqual(len(api.lookups), 1)  # looked up by its client id before anything is re-sent
            self.assertEqual(len(api.orders), 1)
            m = resent[0]['order']
            self.assertEqual((m['side'], m['type'], m['qty']), ('sell', 'market', '0.1'))
            self.assertTrue(m['client_order_id'].startswith('lab-stop-20260925T1501Z-crypto-trend-BTCUSD'))
            self.assertNotIn('failed', st['exit_order'])  # at the broker now: followed no further
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=2), execute=True), [])
            self.assertEqual(len(api.orders), 1)
            # the request raised but the broker has the order: it is waited on, never sent twice
            api = Broker(positions={'BTCUSD': 0.3})
            api.trades, api.status = {'BTC/USD': 79000.0}, 'accepted'
            j = journal()
            live.check_intraday_stops(api, j, now, execute=True)
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True), [])
            self.assertEqual(api.orders, [])
            api.status = 'filled'
            self.assertEqual(live.check_intraday_stops(api, j, now + timedelta(minutes=2), execute=True), [])
            self.assertNotIn('exit_order', j['exits']['crypto-trend']['BTC/USD'])
            # a stop the ceiling withholds stays followed every minute (withheld again, never dropped)
            api = Broker(positions={'BTCUSD': 0.3})
            api.trades, api.fail = {'BTC/USD': 79000.0}, 0
            j = journal()
            with patch.dict(os.environ, {live.ORDER_CEILING_VAR: '1000'}), patch('lab.core.activity.log'):
                fired = live.check_intraday_stops(api, j, now, execute=True)
                self.assertTrue(fired[0]['failed'].startswith('withheld: $7,900'))
                resent = live.check_intraday_stops(api, j, now + timedelta(minutes=1), execute=True)
            self.assertTrue(resent[0]['failed'].startswith('withheld: $7,900'))
            self.assertEqual(api.orders, [])

    def test_trailing_stop_is_checked_on_the_session_close(self):
        prices = crypto_panel(['ETH/USD'])
        journal = {'runs': [], 'sleeves': {}}
        rule = live.exits.rule_for('crypto-trend-basket')
        w, stopped = live.apply_exit_rule(journal, 'crypto-trend-basket', rule, prices, {'ETH/USD': 0.5}, 'x')
        self.assertEqual((w, stopped), ({'ETH/USD': 0.5}, []))
        st = journal['exits']['crypto-trend-basket']['ETH/USD']
        st.update(running_high=st['entry_price'] * 2, atr=1.0)  # price is now far below the trailing stop
        w, stopped = live.apply_exit_rule(journal, 'crypto-trend-basket', rule, prices, {'ETH/USD': 0.5}, 'x')
        self.assertEqual((w, stopped), ({}, ['ETH/USD']))
        self.assertIn('ETH/USD', live.stop_levels(journal)['crypto-trend-basket'])

    def test_expired_open_orders_are_reconciled_during_the_day(self):
        # 2026-09-25: Alpaca paper let 3 of 4 opening-auction orders expire; the day must not be lost.
        api = FakeAlpaca(positions={'EFA': 127})
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {
            'etf-sma-trend': {'shares': {'SPY': 17, 'VNQ': 146, 'EFA': 127}}}})
        at = self.at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            first = live.run(execute=True, now=at)
            soon = live.run(execute=True, now=at + timedelta(minutes=2))
            again = live.run(execute=True, now=at + timedelta(minutes=6))
            third = live.run(execute=True, now=at + timedelta(minutes=12))
        self.assertEqual(first['session'], 'reconcile')
        self.assertEqual({(o['symbol'], o['side'], o['qty'], o['time_in_force']) for o in first['orders']},
                         {('SPY', 'buy', '17', 'day'), ('VNQ', 'buy', '146', 'day')})  # EFA already filled
        self.assertEqual(soon['status'], 'idle')  # paced every 5 minutes
        self.assertEqual(len(again['orders']), 2)
        self.assertEqual(third['skipped'], {'SPY': 'gave up after 2 attempts today', 'VNQ': 'gave up after 2 attempts today'})
        self.assertFalse(live.in_reconcile_window(self.at(10, 5), {'open': '09:30', 'close': '16:00'}))  # the open session owns 10:00-10:10

    def test_ai_ideas_are_booked_from_reconcile_fills_and_exits_bypass_the_cap(self):
        from lab.analyst import documents as analyst
        idea = {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'nvda-1', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'horizon_days': 5,
                'conviction': 0.8, 'thesis': 'test', 'sources': []}
        api = FillingAlpaca()
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {}})
        at = self.at(10, 30)
        with tempfile.TemporaryDirectory() as d, patch.object(analyst, 'STATE', Path(d)), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            analyst.save('ideas', analyst.validate('ideas', {'items': [idea]}))
            run = lambda minutes: (setattr(api, 'clock', at + timedelta(minutes=minutes, seconds=1)),
                                   live.run(execute=True, now=at + timedelta(minutes=minutes)))[1]
            first = run(0)  # booked pending; the reconciler sends the order
            self.assertEqual((first['ai_ideas']['pending'], [(o['symbol'], o['side'], o['qty']) for o in first['orders']]),
                             (1, [('NVDA', 'buy', '10')]))
            second = run(5)  # the fill confirms it at the fill price, not the snapshot
            self.assertEqual((second['ai_ideas']['confirmed'], live._journal()['ai_ideas']['ideas']['nvda-1']['entry_price']),
                             (['nvda-1'], 200.4))
            journal = live._journal()
            journal['reconcile_tries']['NVDA'] = live.RECONCILE_ATTEMPTS  # the day's tries are used up
            live._save(journal)
            api.last, api.fill_price = 180.0, 179.9
            third = run(10)  # stopped: the exit order goes out despite the cap
            self.assertEqual((third['ai_ideas']['exiting'], [(o['symbol'], o['side']) for o in third['orders']]), (['NVDA'], [('NVDA', 'sell')]))
            fourth = run(15)
        closed = live._journal()['ai_ideas']['closed'][-1]
        self.assertEqual((fourth['ai_ideas']['closed'][0][:2], closed['exit_price'], closed['exit_basis']), (('NVDA', 'stop'), 179.9, 'fills'))
        self.assertAlmostEqual(closed['pnl'], round((179.9 - 200.4) * 10 - (200.4 + 179.9) * 10 * 10 / 1e4, 2))

    def test_an_ai_stop_through_after_the_bell_exits_before_ten_and_no_entry_moves_earlier(self):
        # #2399: 2026-11-12 NVDA opened ~13% down; its AI stop was through from 09:30 but nothing sold before 10:00.
        from lab.analyst import documents as analyst
        fresh = {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up', 'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'}, 'invalidation': 'closes below the breakout level', 'id': 'amd-1', 'symbol': 'AMD', 'side': 'long', 'stop_pct': 5, 'horizon_days': 5,
                 'conviction': 0.8, 'thesis': 'test', 'sources': []}
        held = {'id': 'nvda-1', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'horizon_days': 5, 'conviction': 0.8,
                'status': 'open', 'shares': 10, 'entry_price': 200.0, 'entered_at': '2026-09-23T14:05:00+00:00',
                'booked_at': '2026-09-23T14:00:00+00:00', 'doc_at': '2026-09-23T13:00:00+00:00'}
        api = FillingAlpaca(positions={'NVDA': 10})
        api.last = 174.0  # 13% under the entry: through the 5% stop
        live._save({'runs': [], 'sleeves': {'ai-ideas': {'shares': {'NVDA': 10}, 'tier': 'ai'},
                                            'etf-sma-trend': {'shares': {'SPY': 17}}},  # SPY waits for the open session
                    'ai_ideas': {'ideas': {'nvda-1': held}, 'closed': []}})
        with tempfile.TemporaryDirectory() as d, patch.object(analyst, 'STATE', Path(d)), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            analyst.save('ideas', analyst.validate('ideas', {'items': [fresh]}))
            api.clock = self.at(9, 29)
            before = live.run(execute=True, now=self.at(9, 29))  # pre-market: nothing
            api.clock = self.at(9, 31)
            first = live.run(execute=True, now=self.at(9, 31))
            api.clock = self.at(9, 33)
            soon = live.run(execute=True, now=self.at(9, 33))
        self.assertEqual((before['status'], soon['status']), ('idle', 'idle'))  # paced every 5 minutes
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in first['orders']], [('NVDA', 'sell', '10')])
        self.assertEqual(first['ai_ideas']['exits_now'], ['NVDA'])
        journal = live._journal()
        self.assertEqual((journal['ai_ideas']['ideas']['nvda-1']['status'], journal['ai_ideas']['ideas']['nvda-1']['exit_reason']),
                         ('exiting', 'stop'))
        self.assertNotIn('amd-1', journal['ai_ideas']['ideas'])  # no entry is booked before the open session
        self.assertEqual(journal['sleeves']['ai-ideas']['shares'], {})
        self.assertNotIn('reconcile_at', journal)  # the 10:11 reconciler's pacing is its own
        self.assertTrue(live.in_bell_stop_window(self.at(9, 59), {'open': '09:30', 'close': '16:00'}))
        self.assertFalse(live.in_bell_stop_window(self.at(10, 0), {'open': '09:30', 'close': '16:00'}))  # the open session's

    def test_a_bell_exit_still_working_at_the_open_session_gets_no_second_sell(self):
        # #3134 risk review: a halt or LULD pause leaves the 09:31 exit working; the open session's own sell of the
        # same 10 shares would, if both filled, flip +10 to -10 past check_shorts and the ADR 0019 limits.
        from lab.analyst import documents as analyst
        held = {'id': 'nvda-1', 'symbol': 'NVDA', 'side': 'long', 'stop_pct': 5, 'horizon_days': 5, 'conviction': 0.8,
                'status': 'open', 'shares': 10, 'entry_price': 200.0, 'entered_at': '2026-09-23T14:05:00+00:00',
                'booked_at': '2026-09-23T14:00:00+00:00', 'doc_at': '2026-09-23T13:00:00+00:00'}
        api = FillingAlpaca(positions={'NVDA': 10})
        api.last = 174.0
        live._save({'runs': [], 'sleeves': {'ai-ideas': {'shares': {'NVDA': 10}, 'tier': 'ai'}},
                    'ai_ideas': {'ideas': {'nvda-1': held}, 'closed': []}})
        with tempfile.TemporaryDirectory() as d, patch.object(analyst, 'STATE', Path(d)), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            api.clock = self.at(9, 31)
            live.run(execute=True, now=self.at(9, 31))
            (exit_order,) = api.orders
            api.positions['NVDA'] = 10  # halted: nothing filled
            api.sent[-1].update(status='accepted', filled_qty='0', filled_avg_price=None, filled_at=None)
            api.open_orders = [{**exit_order, 'id': 'o-1', 'submitted_at': self.at(9, 31).isoformat()}]
            self.assertEqual(live._journal()['bell_orders'], {'day': '2026-09-24', 'symbols': ['NVDA']})
            api.clock = self.at(10, 5)
            report = live.run(execute=True, now=self.at(10, 5))
            self.assertEqual(report['session'], 'open')
            self.assertEqual([(o['symbol'], o['side']) for o in api.orders], [('NVDA', 'sell')])  # exactly one sell
            self.assertIn('bell-pass stop exit is still working', report['skipped']['NVDA'])
            api.open_orders = []  # the exit has gone: the next session's plan is free again
            self.assertEqual(live._bell_working(api, live._journal(), '2026-09-24'), {})
            with patch.object(api, 'get', side_effect=OSError('down')):
                self.assertIn('unreadable', live._bell_working(api, live._journal(), '2026-09-24')['NVDA'])  # fails closed

    def test_a_reconcile_pass_that_only_withheld_a_short_is_kept_for_display(self):
        # #2682: reconcile_history keeps only passes that sent an order, so a lone ADR 0019 withhold left no report.
        from terminal import service
        withheld = {'QQQ': {'limit': 'name_equity', 'reason': 'QQQ short would be 12% of equity (limit 10%)'}}
        opened = {'id': '2026-09-24-open', 'executed': True}
        live._save({'runs': [opened], 'last': opened, 'sleeves': {}})
        at = self.at(10, 30)
        quiet = {'id': '2026-09-24-reconcile-1030', 'at': at.isoformat(), 'session': 'reconcile', 'executed': True,
                 'orders': [], 'skipped': {}, 'short_limit': withheld, 'status': 'in_line'}
        with patch.object(live, 'Alpaca', return_value=FakeAlpaca()), patch.object(live, 'passing', return_value=[]), \
                patch.object(live, 'reconcile', return_value=quiet):
            live.run(execute=True, now=at)
            journal = live._journal()
            self.assertEqual((journal['runs'], journal['last']), ([opened], opened))  # never runs or last
            self.assertNotIn('reconcile_runs', journal)  # nothing went to the broker
            self.assertEqual(service.tokenized_gap_view(journal)['short_limit']['reconcile'],
                             {'run': '2026-09-24-reconcile-1030', 'as_of': at.isoformat(), 'withheld': withheld})
            quiet = {**quiet, 'short_limit': {}, 'id': '2026-09-24-reconcile-1035'}
            with patch.object(live, 'reconcile', return_value=quiet):
                live.run(execute=True, now=at + timedelta(minutes=5))
            self.assertEqual(live._journal()['reconcile_flagged']['id'], '2026-09-24-reconcile-1030')  # a quiet pass keeps it
        self.assertIsNone(live.reconcile_flagged({'orders': [], 'tokenized_gap_stops': {'unprotected': []}}))
        self.assertEqual(live.reconcile_flagged({'orders': [], 'ai_ideas': {}, 'tokenized_gap_stops': {'unprotected': ['QQQ']}}),
                         {'orders': [], 'tokenized_gap_stops': {'unprotected': ['QQQ']}})

    def test_equity_sessions_ignore_crypto_sleeves(self):
        api = FakeAlpaca()
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28}, 0.1, 'incubation')]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, session='open', now=self.at(10, 5))
        self.assertEqual(report['session'], 'open')
        self.assertEqual(report['orders'], [])

    def test_overlapping_symbols_net_across_sleeves(self):
        api = FakeAlpaca(positions={'SPY': 100})
        exps = [experiment('a', 'sma_trend', ['SPY'], {'window': 20}, 0.5),
                experiment('b', 'sma_trend', ['SPY'], {'window': 30}, 0.5)]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=self.at(10, 5))
        want = sum(report['sleeves'][n]['shares'].get('SPY', 0) for n in ('a', 'b'))
        spy = [o for o in api.orders if o['symbol'] == 'SPY']
        net = sum(int(o['qty']) * (1 if o['side'] == 'buy' else -1) for o in spy)
        self.assertEqual(100 + net, want)


class ShortingAlpaca(FakeAlpaca):
    """FakeAlpaca that knows asset borrow status and reports shorts like Alpaca does."""

    def __init__(self, assets=None, **kw):
        super().__init__(**kw)
        self.assets, self.asset_calls = assets or {}, []

    def get(self, path):
        if path.startswith('/v2/assets/'):
            sym = path.rsplit('/', 1)[1]
            self.asset_calls.append(sym)
            return self.assets.get(sym, {'symbol': sym, 'shortable': True, 'easy_to_borrow': True})
        if path == '/v2/positions':
            return [{'symbol': s, 'qty': str(q), 'side': 'short' if q < 0 else 'long', 'market_value': str(q * 100),
                     'asset_class': 'us_equity'} for s, q in self.positions.items()]
        return super().get(path)


def trend_panel(symbols, refresh=False):
    """UP rises all along; DOWN falls all along; DIP rose for years and fell over the last month."""
    idx = pd.bdate_range('2024-01-01', '2026-09-23')
    n = len(idx)
    shapes = {'UP': np.linspace(50, 100, n), 'DOWN': np.linspace(100, 50, n),
              'DIP': np.r_[np.linspace(50, 100, n - 25), np.linspace(99, 90, 25)]}
    close = pd.DataFrame({s: shapes[s] for s in symbols}, idx)
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1e6}


class LiveShorts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)),
                        patch.object(live.data, 'panel', trend_panel)]
        for p in self.patches:
            p.start()
        self.now = datetime(2026, 9, 24, 14, 5, tzinfo=timezone.utc)  # 10:05 New York: open session

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def run_with(self, api, exps):
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            return live.run(execute=True, now=self.now)

    def ls_sleeve(self, name='ls', universe=('UP', 'DOWN'), allocation=0.5):
        return experiment(name, 'sma_trend_ls', list(universe), {'window': 20, 'band': 0.0, 'rebalance': 1}, allocation)

    def test_negative_target_opens_a_short_after_the_borrow_check(self):
        api = ShortingAlpaca()
        report = self.run_with(api, [self.ls_sleeve(allocation=0.15)])  # a 7.5% short: inside ADR 0019's 10% per name
        shares = report['sleeves']['ls']['shares']
        self.assertGreater(shares['UP'], 0)
        self.assertLess(shares['DOWN'], 0)
        self.assertEqual(shares['DOWN'], -math.floor(100000 * 0.15 * 0.5 / 50.0))  # rounded toward zero
        orders = {o['symbol']: o for o in api.orders}
        self.assertEqual((orders['DOWN']['side'], orders['DOWN']['qty']), ('sell', str(-shares['DOWN'])))
        self.assertEqual(orders['UP']['side'], 'buy')
        self.assertTrue(all(o['time_in_force'] == 'day' for o in api.orders))
        self.assertEqual(api.asset_calls, ['DOWN'])  # only the short is checked, once
        self.assertNotIn('note', orders['DOWN'])  # report-only keys never reach Alpaca
        self.assertEqual([o for o in report['orders'] if o['symbol'] == 'DOWN'][0]['position_effect'], 'sell_short')

    def test_a_short_over_10_percent_of_equity_is_withheld_whole_by_the_adr_0019_limits(self):
        api = ShortingAlpaca()
        report = self.run_with(api, [self.ls_sleeve()])  # DOWN short of $25,000: 25% of equity
        self.assertEqual([o['symbol'] for o in api.orders], ['UP'])
        self.assertEqual(report['short_limit']['DOWN']['limit'], 'name_equity')
        self.assertNotIn('DOWN', live._journal()['sleeves']['ls']['shares'])

    def test_hard_to_borrow_short_is_skipped_and_reported(self):
        api = ShortingAlpaca(assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}})
        report = self.run_with(api, [self.ls_sleeve()])
        self.assertEqual([o['symbol'] for o in api.orders], ['UP'])
        self.assertEqual(report['shorts_skipped'], {'DOWN': 'hard to borrow at Alpaca'})
        self.assertNotIn('DOWN', live._journal()['sleeves']['ls']['shares'])
        api = ShortingAlpaca(assets={'DOWN': {'shortable': False, 'easy_to_borrow': False}})
        self.assertEqual(live.check_shorts(api, {'DOWN': -10}, {}), {'DOWN': 'not shortable at Alpaca'})

    def test_refused_enlargement_keeps_the_existing_short(self):
        api = ShortingAlpaca(positions={'DOWN': -30}, assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}})
        report = self.run_with(api, [self.ls_sleeve()])
        self.assertNotIn('DOWN', [o['symbol'] for o in api.orders])  # neither enlarged nor covered
        self.assertEqual(live._journal()['sleeves']['ls']['shares']['DOWN'], -30)
        self.assertIn('holding the existing 30-share short', report['sleeves']['ls']['shorts_skipped']['DOWN'])

    def test_a_withheld_opener_keeps_the_short_net_of_another_sleeves_long_and_sends_no_cover(self):  # #2677
        # The account is short 10 DIP: a long sleeve holds +20, the short sleeve -30, and the short sleeve now wants -60.
        journal = {'sleeves': {'trend': {'shares': {'DIP': 20}}, 'ls': {'shares': {'DIP': -60}}, 'ls2': {'shares': {'DIP': -15}}}}
        report = {'sleeves': {}}
        live._keep_held_short(journal, report, 'DIP', {'DIP': -10}, 'short_limit: name_equity')
        shorts = journal['sleeves']['ls']['shares']['DIP'] + journal['sleeves']['ls2']['shares']['DIP']
        self.assertEqual(shorts + 20, -10)  # nets to what the account holds: no order (it was -10 + 20 = +10, a cover)
        self.assertEqual((journal['sleeves']['ls']['shares']['DIP'], journal['sleeves']['ls2']['shares']['DIP']), (-24, -6))
        self.assertEqual(journal['sleeves']['trend']['shares']['DIP'], 20)
        self.assertIn('holding the existing 10-share short', report['sleeves']['ls']['shorts_skipped']['DIP'])
        journal = {'sleeves': {'ls': {'shares': {'DIP': -60}}}}
        live._keep_held_short(journal, {'sleeves': {}}, 'DIP', {'DIP': -30}, 'x')
        self.assertEqual(journal['sleeves']['ls']['shares']['DIP'], -30)  # no long: as before

    def test_a_refused_opener_with_no_short_held_sends_nothing_and_sells_no_other_sleeves_long(self):  # #3147 review
        # The account is +10 from sleeve B's long; A's short opener is refused by check_shorts. A keeps no shares and
        # no order goes out (a goal of keep - longs = -10 used to book A at -10 and sell B's 10).
        journal = {'sleeves': {'B': {'shares': {'DOWN': 10}}, 'A': {'shares': {'DOWN': -40}}}}
        live._keep_held_short(journal, {'sleeves': {}}, 'DOWN', {'DOWN': 10}, 'hard to borrow at Alpaca')
        self.assertNotIn('DOWN', journal['sleeves']['A']['shares'])
        self.assertEqual(live.net_shares(journal), {'DOWN': 10})  # in line with the account: nothing to send
        long_only = experiment('B', 'sma_trend', ['DOWN'], {'window': 20}, 0.05)  # 5,000 x 0.1 / 50 = 10 DOWN
        api = ShortingAlpaca(positions={'DOWN': 10}, assets={'DOWN': {'shortable': True, 'easy_to_borrow': False}})
        with patch.object(live, 'sleeve_targets', side_effect=lambda exp, prices: {'DOWN': 0.1} if exp.name == 'B' else {'DOWN': -0.2}):
            report = self.run_with(api, [long_only, self.ls_sleeve('A', ('DOWN',), 0.2)])
        self.assertEqual(report['sleeves']['B']['shares'], {'DOWN': 10})
        self.assertEqual([o for o in api.orders if o['symbol'] == 'DOWN'], [])  # develop sends nothing; the bug sold B's 10
        self.assertNotIn('DOWN', live._journal()['sleeves']['A']['shares'])
        self.assertEqual(report['shorts_skipped'], {'DOWN': 'hard to borrow at Alpaca'})

    def test_a_stale_fallback_mark_is_no_price_for_the_short_limits(self):  # #2677
        journal = {'sleeves': {'ls': {'shares': {'DOWN': -50}, 'marks': {'DOWN': 50.0}, 'updated': '2026-09-17T14:05:00+00:00'}}}
        with patch.object(live, '_adv20', return_value={'DOWN': 1e6}):
            out = live.short_limit_withholds(journal, {'DOWN': -50}, {}, [], 100_000, '2026-09-24')
            self.assertEqual(out['DOWN']['limit'], 'price_unknown')  # 7 days old: withheld, never judged on it
            journal['sleeves']['ls']['updated'] = '2026-09-21T14:05:00+00:00'  # the Monday before a Thursday: 3 days
            self.assertEqual(live.short_limit_withholds(journal, {'DOWN': -50}, {}, [], 100_000, '2026-09-24'), {})

    def test_the_adv_is_loaded_once_per_day_and_name(self):  # #2677
        calls, cache = [], {}
        panel = lambda symbols, refresh=False: calls.append(list(symbols)) or trend_panel(symbols)
        with patch.object(live.data, 'panel', panel):
            first = live._adv20(['DOWN'], '2026-09-24', cache)
            self.assertEqual(live._adv20(['DOWN', 'UP'], '2026-09-24', cache), {'DOWN': first['DOWN'], 'UP': 1e6})
            live._adv20(['DOWN', 'UP'], '2026-09-24', cache)
            live._adv20(['DOWN'], '2026-09-25', cache)
        self.assertEqual(calls, [['DOWN'], ['UP'], ['DOWN']])
        self.assertEqual(cache, {'day': '2026-09-25', 'adv': {'DOWN': first['DOWN']}})  # a new day drops the old figures
        with patch.object(live.data, 'panel', side_effect=OSError('down')):
            self.assertEqual(live._adv20(['DIP'], '2026-09-25', cache), {})  # a failed load caches nothing
        self.assertNotIn('DIP', cache['adv'])
        journal = {'sleeves': {'ls': {'shares': {'DOWN': -50}, 'marks': {'DOWN': 50.0}, 'updated': '2026-09-24T14:05:00+00:00'}}}
        with patch.object(live.data, 'panel', panel):
            for _ in range(3):  # three reconcile passes with the same withheld opener
                live.short_limit_withholds(journal, {'DOWN': -5000}, {}, [], 100_000, '2026-09-24')
        self.assertEqual(calls[3:], [['DOWN']])

    def test_flip_from_long_goes_flat_first_and_covering_needs_no_check(self):
        api = ShortingAlpaca(positions={'DOWN': 40})
        report = self.run_with(api, [self.ls_sleeve()])
        down = [o for o in report['orders'] if o['symbol'] == 'DOWN'][0]
        self.assertEqual((down['side'], down['qty']), ('sell', '40'))  # to flat, not through zero
        self.assertIn('next session', down['note'])
        # Already short more than the target: buy to cover the difference, no asset lookup.
        api = ShortingAlpaca(positions={'DOWN': -900})
        self.assertEqual(live.check_shorts(api, {'DOWN': -500}, {'DOWN': -900}), {})
        self.assertEqual(api.asset_calls, [])
        self.assertEqual(live.check_shorts(api, {'DOWN': -950}, {'DOWN': -900}), {})
        self.assertEqual(api.asset_calls, ['DOWN'])  # enlarging a short is checked

    def test_mixed_sign_sleeves_net_to_one_account_order(self):
        long_only = experiment('trend', 'sma_trend', ['DIP'], {'window': 400}, 0.5)
        both_ways = self.ls_sleeve('ls', ('DIP',), 0.3)
        api = ShortingAlpaca(positions={'DIP': 100})
        report = self.run_with(api, [long_only, both_ways])
        a, b = report['sleeves']['trend']['shares']['DIP'], report['sleeves']['ls']['shares']['DIP']
        self.assertGreater(a, 0)
        self.assertLess(b, 0)
        (order,) = [o for o in api.orders if o['symbol'] == 'DIP']
        net = int(order['qty']) * (1 if order['side'] == 'buy' else -1)
        self.assertEqual(100 + net, a + b)
        self.assertEqual(api.asset_calls, [])  # the account stays long: no short is opened

    def test_short_positions_show_side_short(self):
        row = live.position_row({'symbol': 'DOWN', 'qty': '-25', 'side': 'short', 'market_value': '-1250',
                                 'asset_class': 'us_equity'}, {'DOWN': ['ls']})
        self.assertEqual((row['side'], row['qty'], row['owners']), ('short', -25.0, ['ls']))
        row = live.position_row({'symbol': 'UP', 'qty': '10', 'asset_class': 'us_equity'}, {})
        self.assertEqual(row['side'], 'long')

    def test_perp_experiments_are_never_traded_on_alpaca(self):
        states = {n: {'verdict': 'PASS', 'selected': {}, 'holdout': LOOKED} for n in ('perp', 'etf')}

        def load(name):
            exp = experiment(name, 'crypto_trend_ls', ['BTC/USD'] if name == 'perp' else ['SPY'], {})
            exp.instrument = 'perp' if name == 'perp' else 'spot'
            return exp
        with patch.object(registry, 'list_experiments', return_value=list(states)), \
                patch.object(registry, 'load_state', side_effect=states.get), \
                patch.object(registry.Experiment, 'load', side_effect=load):
            self.assertEqual([e.name for e in live.passing()], ['etf'])

    def test_new_cross_asset_experiments_reach_the_trader_if_they_pass(self):
        """The registry path, unchanged: a PASS or INCUBATE verdict on one of the Sept 25 cross-asset
        experiments makes it a sleeve with its selected config, and a session trades only its universe
        (never the signal-only series such as USL/UNL or ^VIX). Their FAIL tomls say live = false (#2880), so the
        test switches live on, as a PR moving one to PASS would."""
        names = ['commodity-trend-carry-ls', 'vix-term-regime-ls', 'country-momentum-ls', 'multi-asset-trend-ls']
        for name, verdict in zip(names, ['PASS', 'INCUBATE', 'PASS', 'PASS']):
            exp = registry.Experiment.load(name)
            exp.live = True
            selected = exp.configs()[-1]
            state = {'verdict': verdict, 'selected': selected, 'holdout': {'stress': {'sharpe': 0.6}}}
            with self.subTest(name), patch.object(registry, 'list_experiments', return_value=[name]), \
                    patch.object(registry, 'load_state', return_value=state), \
                    patch.object(registry.Experiment, 'load', return_value=exp), \
                    patch.object(live.data, 'panel', synthetic_panel), patch.object(live, 'STATE_DIR', Path(tempfile.mkdtemp())):
                (sleeve,) = live.passing()
                self.assertEqual(sleeve.tier, 'incubation' if verdict == 'INCUBATE' else 'promoted')
                self.assertEqual({k: sleeve.fixed[k] for k in selected}, selected)
                api = ShortingAlpaca()
                with patch.object(live, 'Alpaca', return_value=api):
                    report = live.run(execute=True, now=self.now)
                self.assertIn('weights', report['sleeves'][name])
                traded = {o['symbol'] for o in api.orders}
                self.assertTrue(traded, name)
                self.assertLessEqual(traded, set(exp.universe))

    def test_sleeve_nav_marks_a_short(self):
        prev = {'shares': {'DOWN': -10}, 'marks': {'DOWN': 100.0}, 'capital': 1000.0, 'nav': 1.0, 'peak': 1.0}
        nav, _ = live.track_sleeve(prev, pd.Series({'DOWN': 90.0}))
        self.assertAlmostEqual(nav, 1.1)  # short 10 shares, price fell $10: +$100 on $1,000


class PlanFields(unittest.TestCase):
    """Backlog #3: each planned order names its owning sleeves and says why; the AI sleeve's alpha and veto rate
    sit at stable keys of the book the desk serves."""

    def journal(self):
        return {'sleeves': {'etf-sma-trend': {'shares': {'SPY': 12}, 'weights': {'SPY': 0.3}},
                            'etf-tsmom-ls': {'shares': {'SPY': 2, 'TLT': 0}, 'weights': {'SPY': 0.05}},
                            'ai-ideas': {'shares': {'NVDA': 10}, 'tier': 'ai'}},
                'ai_ideas': {'ideas': {'nvda-1': {'symbol': 'NVDA', 'side': 'long', 'status': 'open', 'stop_pct': 5,
                                                  'thesis': 'AI capex upgrade cycle; standout +4% on guidance ' * 3}}}}

    def plans(self):
        return {'etf-sma-trend': {'weights': {'SPY': 0.3}, 'explain': {'SPY': {'close': 700, 'sma_window': 150, 'distance_pct': 0.062}}},
                'etf-tsmom-ls': {'weights': {'SPY': 0.05}, 'explain': {'SPY': {'momentum': 0.2, 'lookback': 126},
                                                                       'TLT': {'momentum': -0.059, 'lookback': 126}}}}

    def test_orders_name_their_sleeves_and_reasons(self):
        orders = [{'symbol': s, 'side': side} for s, side in (('SPY', 'buy'), ('TLT', 'sell'), ('NVDA', 'buy'), ('XYZ', 'sell'))]
        live.annotate_orders(orders, self.journal(), self.plans(), 'shares')
        spy, tlt, nvda, xyz = orders
        self.assertEqual([(s['name'], s['target'], s['unit']) for s in spy['sleeves']],
                         [('etf-sma-trend', 12, 'shares'), ('etf-tsmom-ls', 2, 'shares')])
        self.assertEqual(spy['why'], 'etf-sma-trend: +6.2% above 150d SMA; etf-tsmom-ls: 126d momentum +20%')
        self.assertEqual((tlt['sleeves'], tlt['why']), ([], 'etf-tsmom-ls: out (126d momentum -6%)'))
        self.assertEqual(nvda['sleeves'][0]['name'], 'ai-ideas')
        self.assertTrue(nvda['why'].startswith('ai-ideas: long idea, stop 5%: AI capex'))
        self.assertEqual((len(nvda['why']), nvda['why'][-1]), (live.WHY_MAX, '…'))  # long theses are cut to 100 characters
        self.assertEqual(xyz['sleeves'], [])
        self.assertTrue(xyz['why'].startswith('no sleeve wants it'))

    def test_stopped_and_unplanned_sleeves_say_so(self):
        journal = {'sleeves': {'basket': {'notional': {'ETH/USD': 500.0}, 'weights': {'ETH/USD': 0.05}},
                               'close-sleeve': {'shares': {'QQQ': 3}}},
                   'exits': {'basket': {'SOL/USD': {'blocked': True}}}}
        plans = {'basket': {'stopped': [], 'explain': {'ETH/USD': {'distance_pct': 0.1, 'sma_window': 50}, 'SOL/USD': {'distance_pct': -0.2}}}}
        orders = [{'symbol': 'SOL/USD', 'side': 'sell'}, {'symbol': 'ETH/USD', 'side': 'buy'}]
        live.annotate_orders(orders, journal, plans, 'usd')
        self.assertEqual(orders[0]['why'], 'basket: stopped out, waits for a fresh signal')
        self.assertEqual(orders[1]['sleeves'], [{'name': 'basket', 'target': 500.0, 'unit': 'usd', 'weight': 0.05}])
        qqq = [{'symbol': 'QQQ', 'side': 'buy'}]
        live.annotate_orders(qqq, journal, plans, 'shares')
        self.assertEqual(qqq[0]['why'], 'close-sleeve: keeps its last target')  # not re-planned at this session

    BAR = {'entry': 'fill-minute bar', 'exit': 'fill-minute bar'}

    def test_ai_book_view_carries_alpha_veto_rate_and_limits(self):
        closed = ([{'status': 'closed', 'alpha_pct': a, 'bench_basis': self.BAR} for a in (1.0, 2.0, 3.0)]
                  + [{'status': 'not filled'}, {'status': 'closed'}])
        doc = {'items': [{}, {}, {}], 'vetoed': [{}]}
        view = live.ai_book_view({'ideas': {}, 'closed': closed}, doc)
        self.assertEqual({k: view['alpha'][k] for k in ('n', 'mean_pct', 't', 'basis')}, {'n': 3, 'mean_pct': 2.0, 't': 3.46, 'basis': 'fill-minute bar'})
        self.assertEqual((view['veto_rate'], view['veto_n']), (0.25, 4))
        self.assertEqual(view['limits'], {'allocation': live.AI_ALLOCATION, 'max_idea_share': live.AI_MAX_IDEA_SHARE,
                                          'kill_drawdown': live.AI_KILL_DRAWDOWN})
        self.assertEqual(view['closed'], closed)  # the book itself is unchanged
        self.assertEqual(view['exit_reviews_ignored'], {'n': 0, 'recent': []})  # a stable key before any review was ignored
        self.assertEqual(live.ai_book_view({'ideas': {}, 'closed': []}, {})['alpha'],
                         {'n': 0, 'mean_pct': None, 't': None, 'basis': 'fill-minute bar', 'n_all': 0, 'by_basis': {},
                          'fallback_share': None, 'fallback_review': False})
        self.assertIsNone(live.ai_book_view({}, {})['veto_rate'])
        self.assertIsNone(live.ai_book_view(None, {}))

    def test_ai_alpha_is_reported_per_benchmark_basis_and_never_pooled(self):
        # Issue #3: SPY at the fill minute and SPY's latest trade (a feed gap, or a record from before bench_at)
        # are different benchmarks, so the headline alpha and its t use fill-minute ideas only.
        rows = ([(a, self.BAR) for a in (1.0, 2.0, 3.0)]
                + [(10.0, {'entry': 'fill-minute bar', 'exit': 'latest trade'}), (-8.0, {'entry': 'latest trade'}),
                   (4.0, None),  # before bench_basis existed: SPY's latest trade
                   (0.5, {'entry': 'auction: open bar', 'exit': 'fill-minute bar'}),
                   (0.7, {'entry': 'auction: open bar', 'exit': 'latest trade'})])  # the least comparable leg decides
        closed = [{'status': 'closed', 'alpha_pct': a, **({'bench_basis': b} if b else {})} for a, b in rows]
        alpha = live.ai_book_view({'ideas': {}, 'closed': closed}, {})['alpha']
        self.assertEqual({k: alpha[k] for k in ('n', 'mean_pct', 't')}, {'n': 3, 'mean_pct': 2.0, 't': 3.46})  # was n 8, pooled
        self.assertEqual(alpha['by_basis'], {'fill-minute bar': {'n': 3, 'mean_pct': 2.0, 't': 3.46},
                                             'auction: open bar': {'n': 1, 'mean_pct': 0.5, 't': None},
                                             'latest trade': {'n': 4, 'mean_pct': 1.675, 't': 0.45}})
        self.assertEqual((alpha['n_all'], alpha['fallback_share'], alpha['fallback_review']), (8, 0.5, False))  # under 20 ideas
        self.assertEqual([live.alpha_basis(c) for c in closed[3:]],
                         ['latest trade', 'latest trade', 'latest trade', 'auction: open bar', 'latest trade'])

    def test_fallback_review_trips_after_twenty_ideas_with_over_a_fifth_on_the_latest_trade(self):
        fallback = {'entry': 'latest trade', 'exit': 'fill-minute bar'}
        for n_fallback, due in ((4, False), (5, True)):  # 4/20 = 20% is not over the bar; 5/20 is
            closed = [{'status': 'closed', 'alpha_pct': 0.1, 'bench_basis': fallback if k < n_fallback else self.BAR} for k in range(20)]
            alpha = live.ai_book_view({'ideas': {}, 'closed': closed}, {})['alpha']
            self.assertEqual((alpha['fallback_share'], alpha['fallback_review']), (n_fallback / 20, due))
        self.assertFalse(live.ai_book_view({'ideas': {}, 'closed': closed[:19]}, {})['alpha']['fallback_review'])  # 19 ideas: too early


class CryptoSessionHealth(unittest.TestCase):
    """Backlog #6c: the last executed crypto session and whether today's is missed after 01:10 UTC."""

    def test_missed_after_ten_past_one(self):
        journal = {'sleeves': {}, 'runs': [{'id': '2026-09-23-crypto', 'session': 'crypto', 'executed': True},
                                           {'id': '2026-09-24-crypto', 'session': 'crypto', 'executed': True},
                                           {'id': '2026-09-25-crypto', 'session': 'crypto', 'executed': False},
                                           {'id': '2026-09-25-open', 'session': 'open', 'executed': True}]}
        record = live.crypto_session_record(journal)
        self.assertEqual(record, {'last': '2026-09-24', 'expected': True, 'venue_mismatch': None, 'last_failure': None})
        early = live.crypto_session_health(record, datetime(2026, 9, 25, 1, 5, tzinfo=timezone.utc))
        late = live.crypto_session_health(record, datetime(2026, 9, 25, 1, 10, tzinfo=timezone.utc))
        self.assertEqual((early['missed'], late['missed'], late['last'], late['today']), (False, True, '2026-09-24', '2026-09-25'))
        done = live.crypto_session_health({'last': '2026-09-25', 'expected': True}, datetime(2026, 9, 25, 9, tzinfo=timezone.utc))
        self.assertEqual((done['missed'], done['executed_today']), (False, True))

    def test_no_crypto_sleeves_means_nothing_to_miss(self):
        record = live.crypto_session_record({'sleeves': {'etf': {'shares': {'SPY': 1}}}, 'runs': [{'id': '2026-09-25-open', 'session': 'open'}]})
        self.assertEqual(record, {'last': None, 'expected': False, 'venue_mismatch': None, 'last_failure': None})
        self.assertFalse(live.crypto_session_health(record, datetime(2026, 9, 25, 12, tzinfo=timezone.utc))['missed'])
        fresh = live.crypto_session_record({'sleeves': {'c': {'kind': 'crypto', 'notional': {}}}, 'runs': []})
        self.assertTrue(live.crypto_session_health(fresh, datetime(2026, 9, 25, 12, tzinfo=timezone.utc))['missed'])

    def test_a_venue_mismatch_reaches_the_crypto_venue_alert_and_a_clean_run_clears_it(self):
        """#2179: the newest crypto run's ``venue_mismatch`` (``_plan_crypto``) is served in ``/healthz``
        ``crypto_session``, which ops/jobs/alerts.py ``eval_crypto_venue`` reads; before, the key was never served, so the
        alert stayed unknown. Only the two venue ids are served on that public route, never the detail text."""
        from ops.jobs import alerts
        now = datetime(2026, 11, 12, 2, 0, tzinfo=timezone.utc)
        mismatch = {'journal': 'alpaca', 'env': 'bybit', 'detail': 'run python -m lab.trading.switch_crypto_venue epoch --to bybit'}
        runs = [{'id': '2026-11-11-crypto', 'session': 'crypto', 'executed': True},
                {'id': '2026-11-12-crypto', 'session': 'crypto', 'executed': True, 'venue_mismatch': mismatch},
                {'id': '2026-11-12-open', 'session': 'open', 'executed': True}]

        def judged(runs):
            health = live.crypto_session_health(live.crypto_session_record({'sleeves': {}, 'runs': runs}), now)
            return health, alerts.eval_crypto_venue({'status': 200, 'body': {'crypto_session': health}, 'error': None})
        health, verdict = judged(runs)
        self.assertEqual(health['venue_mismatch'], {'journal': 'alpaca', 'env': 'bybit'})
        self.assertEqual((verdict.status, list(verdict.items)), ('firing', ['mismatch:alpaca:bybit']))
        self.assertIn('lab.trading.switch_crypto_venue epoch --to bybit', verdict.items['mismatch:alpaca:bybit']['text'])
        health, verdict = judged(runs + [{'id': '2026-11-13-crypto', 'session': 'crypto', 'executed': True}])
        self.assertEqual((health['venue_mismatch'], verdict.status), (None, 'clear'))


class BenchmarkAtFill(unittest.TestCase):
    """QA (backend/plan-fields): lab.trading.live.bench_at edge paths the fill-minute test does not reach."""

    class Api:
        def __init__(self, reply):
            self.reply, self.urls = reply, []

        def _call(self, url):
            self.urls.append(url)
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply

    def test_bar_lookup_falls_back_and_says_so(self):
        at = '2026-09-25T14:00:05.123456789Z'  # Alpaca fill stamps carry nanoseconds
        bar = {'t': '2026-09-25T14:00:00Z', 'o': 1, 'c': 501.0}
        self.assertEqual(live.bench_at(self.Api({'bars': [bar]}), at, 498.0), (501.0, 'fill-minute bar'))  # no vwap: the close
        self.assertEqual(live.bench_at(self.Api({'bars': [{**bar, 'vw': 500.5}]}), at, 498.0), (500.5, 'fill-minute bar'))
        other = {'t': '2026-09-25T14:01:00Z', 'vw': 502.0}
        self.assertEqual(live.bench_at(self.Api({'bars': [other]}), at, 498.0), (498.0, 'latest trade'))  # never a neighbouring minute
        self.assertEqual(live.bench_at(self.Api({'bars': None}), at, 498.0), (498.0, 'latest trade'))
        self.assertEqual(live.bench_at(self.Api(None), at, 498.0), (498.0, 'latest trade'))
        self.assertEqual(live.bench_at(self.Api(OSError('feed down')), at, 498.0), (498.0, 'latest trade'))  # an API error never raises
        self.assertEqual(live.bench_at(self.Api({'bars': [{**bar, 'vw': 0, 'c': 0}]}), at, 498.0), (498.0, 'latest trade'))
        self.assertEqual(live.bench_at(self.Api(OSError('x')), at, None), (None, None))  # nothing at all: no basis claimed

    def test_the_query_asks_for_that_minute_of_spy_on_iex(self):
        from urllib.parse import parse_qs, urlparse
        api = self.Api({'bars': []})
        live.bench_at(api, '2026-09-25T10:00:59-04:00', 1.0)  # a New York stamp is the same UTC minute
        q = parse_qs(urlparse(api.urls[0]).query)
        self.assertIn('/v2/stocks/SPY/bars', api.urls[0])
        self.assertEqual((q['start'], q['end'], q['timeframe'], q['feed']),
                         (['2026-09-25T14:00:00Z'], ['2026-09-25T14:00:59Z'], ['1Min'], ['iex']))
        none = self.Api({'bars': []})
        self.assertEqual(live.bench_at(none, '', 7.0), (7.0, 'latest trade'))
        self.assertEqual(none.urls, [])  # without a fill time there is no minute to ask for


class CryptoSessionRecordEdges(unittest.TestCase):
    """QA (backend/plan-fields): the health record reads only executed crypto runs, by their UTC date."""

    def test_unexecuted_and_idless_runs_do_not_count(self):
        journal = {'sleeves': {}, 'runs': [{'id': '2026-09-24-crypto', 'session': 'crypto', 'executed': False},
                                           {'session': 'crypto', 'executed': True},
                                           {'id': '2026-09-22-crypto', 'session': 'crypto', 'executed': True}]}
        self.assertEqual(live.crypto_session_record(journal), {'last': '2026-09-22', 'expected': True, 'venue_mismatch': None, 'last_failure': None})
        self.assertEqual(live.crypto_session_record({}), {'last': None, 'expected': False, 'venue_mismatch': None, 'last_failure': None})

    def test_health_is_judged_on_the_utc_day(self):
        record = {'last': '2026-09-25', 'expected': True}
        # 21:30 in New York on the 25th is 01:30 UTC on the 26th: the 25th's session does not cover the 26th.
        ny = datetime(2026, 9, 25, 21, 30, tzinfo=timezone(timedelta(hours=-4)))
        h = live.crypto_session_health(record, ny)
        self.assertEqual((h['today'], h['missed'], h['executed_today']), ('2026-09-26', True, False))
        self.assertEqual(live.crypto_session_health(None, ny)['missed'], False)


class FailedAlpacaReads(unittest.TestCase):
    """#129: a failed Alpaca read (timeout, 5xx) is served as {status: failed, error, failed_at, last_good_at}, not null."""
    ENV = {'ALPACA_STRATEGY_KEY': 'PKTESTFIXTURE', 'ALPACA_STRATEGY_SECRET': 'fixture-secret'}  # test values, never sent

    def status(self, fail, previous=None):
        import urllib.request
        with patch.dict('os.environ', self.ENV), patch.object(live, '_journal', return_value={'sleeves': {}, 'runs': []}), \
                patch.object(live, 'passing', return_value=[]), patch.object(urllib.request, 'urlopen', side_effect=fail):
            return live.status(previous)

    def test_a_read_timeout_is_served_as_a_failed_account_not_null(self):
        out = self.status(TimeoutError('The read operation timed out'))
        a = out['account']
        self.assertEqual((a['status'], a['error'], a['last_good_at']), ('failed', 'TimeoutError: The read operation timed out', None))
        self.assertTrue(datetime.fromisoformat(a['failed_at']))
        self.assertEqual(out['error'], 'TimeoutError')  # the old field stays
        self.assertNotIn('equity', a)  # no figures on a failed read

    def test_a_5xx_is_served_as_a_failed_account_with_the_last_good_read(self):
        import urllib.error
        e503 = urllib.error.HTTPError(live.PAPER + '/v2/account/portfolio/history', 503, 'Service Unavailable', {}, None)
        good = {'account': {'status': 'current', 'asOf': '2026-09-26T12:53:00+00:00', 'equity': 100000.0}}
        a = self.status(e503, good)['account']
        self.assertEqual((a['status'], a['error'], a['last_good_at']),
                         ('failed', 'HTTPError: HTTP Error 503: Service Unavailable', '2026-09-26T12:53:00+00:00'))
        # a second failure in a row keeps the last good read's time, not the first failure's
        again = self.status(TimeoutError('timed out'), {'account': a})['account']
        self.assertEqual(again['last_good_at'], '2026-09-26T12:53:00+00:00')

    def test_transient_errors_are_timeouts_dropped_connections_5xx_and_429(self):
        import http.client
        import socket
        import urllib.error
        status = lambda code: urllib.error.HTTPError('u', code, 'x', {}, None)
        for e in (TimeoutError('timed out'), socket.timeout('timed out'), urllib.error.URLError(TimeoutError('timed out')),
                  status(500), status(503), status(429), ConnectionResetError('reset'),
                  http.client.RemoteDisconnected('Remote end closed connection without response')):
            self.assertTrue(live.transient_error(e), e)
        # a rejected request and a bug are not retried as a hiccup: they keep their traceback
        for e in (status(400), status(403), status(422), KeyError('equity'), ValueError('bad json')):
            self.assertFalse(live.transient_error(e), e)


if __name__ == '__main__':
    unittest.main()


def cadence_panel(rows=114, seed=None):
    """AAA trends up and drops 15% five bars before the last row and stays there (after the last 21-row rebalance at row 105 of 114);
    CCC trends down and jumps 20% at the same bar and stays; BBB trends up throughout."""
    idx = pd.bdate_range('2026-03-02', periods=rows)
    i = np.arange(rows)
    noise = 1 + (np.random.default_rng(seed).normal(0, 0.002, (rows, 3)) if seed is not None else 0)
    held = np.minimum(i, 107)  # both then stay flat at their new level
    close = pd.DataFrame({'AAA': 100 * 1.005 ** held * np.where(i >= 108, 0.85, 1.0),
                          'BBB': 100 * 1.004 ** i,
                          'CCC': 100 * 0.995 ** held * np.where(i >= 108, 1.2, 1.0)}, idx) * noise
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1e6}


CADENCE_COINS = ['BTC/USD', 'ETH/USD', 'SOL/USD']


def crypto_cadence_panel(end='2026-09-18', seed=1):
    """``crypto_panel``'s continuous calendar-day index (weekends are rows) for real ``data.CRYPTO`` coins, cut at ``end``
    (a Friday) with seeded noise. The last 14-row rebalance is 2026-09-09 and the last 7-row one 2026-09-16 (row 0 is
    2025-01-01); the next of both is Wednesday 2026-09-23, five calendar days on (five business days would be Friday
    2026-09-25). BTC trends up throughout; ETH drops 15% on 2026-09-17 and stays there (after both rebalance rows);
    SOL dips 20% from 2026-09-04 through 2026-09-16 (over both rebalance rows) and recovers on 2026-09-17."""
    close = crypto_panel(CADENCE_COINS)['close'].loc[:end]
    close = close * (1 + np.random.default_rng(seed).normal(0, 0.002, close.shape))
    close.loc['2026-09-17':, 'ETH/USD'] *= 0.85
    close.loc['2026-09-04':'2026-09-16', 'SOL/USD'] *= 0.8
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


def crypto_trend_sleeve(**over):
    """The live crypto-trend sleeve's shape (INCUBATE, a 10% allocation) on the cadence coins; ``over`` replaces config.
    Its lookback of 28 stands in for the live 112 so the shocks in ``crypto_cadence_panel`` stay small;
    ``LiveCryptoTrendCadence`` runs the live config itself."""
    return experiment('crypto-trend', 'crypto_trend', CADENCE_COINS,
                      {'lookback': 28, 'rebalance': 14, 'target_vol': 0.4, **over}, 0.1, 'incubation')


def live_crypto_trend():
    """The live crypto-trend sleeve's own experiment and selected config, merged as ``live.passing()`` merges them (its
    lab/experiments spec plus ``selected`` from lab/results/crypto-trend.json: lookback 112, rebalance 14, target_vol
    0.4 when this was written). It is read, not copied, so the test follows a re-selected config."""
    exp = registry.Experiment.load('crypto-trend')
    exp.fixed = {**exp.fixed, **registry.load_state('crypto-trend')['selected']}
    exp.grid = {}
    return exp


MOMENTUM_END = pd.Timestamp('2026-09-18')  # a Friday; row 625 of a panel whose row 0 is 2025-01-01


def momentum_cadence_panel(exp, move, cut=None, seed=1, drift=0.002):
    """A continuous calendar-day panel (row 0 is 2025-01-01; weekends are rows) for ``exp``'s coins, laid out from its
    own ``lookback`` and ``rebalance``. Every coin trends up ``drift`` a day with seeded noise until MOMENTUM_END plus one
    rebalance period. The last coin moves around the last rebalance row on or before MOMENTUM_END, far enough that its
    ``lookback``-day momentum is about -10% while moved. 'drop': it falls on the row after that rebalance row and stays
    down. 'dip': it is down on the rebalance row and the two rows before it, then recovers. The panel is cut at ``cut``
    (default MOMENTUM_END)."""
    k, lookback = int(exp.fixed['rebalance']), int(exp.fixed['lookback'])
    idx = pd.date_range('2025-01-01', MOMENTUM_END + pd.Timedelta(days=k), freq='D')
    end_row = idx.get_loc(MOMENTUM_END)
    rebal = idx[end_row - end_row % k]
    trend = 100 * np.exp(drift * np.arange(len(idx)))
    close = pd.DataFrame({s: trend for s in exp.universe}, idx)
    close = close * (1 + np.random.default_rng(seed).normal(0, 0.002, close.shape))
    down, coin = 0.9 / math.exp(drift * lookback), exp.universe[-1]
    if move == 'drop':
        close.loc[rebal + pd.Timedelta(days=1):, coin] *= down
    else:
        close.loc[rebal - pd.Timedelta(days=2):rebal, coin] *= down
    close = close.loc[:cut or MOMENTUM_END]
    return {'open': close, 'high': close, 'low': close, 'close': close, 'volume': close * 0 + 1}


class RebalanceCadence(unittest.TestCase):
    """#210: sma_trend changes targets only on every `rebalance`-th row; the plan says when a crossed band acts."""

    CONFIG = {'window': 20, 'band': 0.02, 'rebalance': 21}

    def exp(self, **over):
        return experiment('etf-sma-trend', 'sma_trend', ['AAA', 'BBB', 'CCC'], {**self.CONFIG, **over})

    def test_held_until_the_rebalance_row(self):
        panel = cadence_panel()
        self.assertEqual(set(live.sleeve_targets(self.exp(), panel)), {'AAA', 'BBB'})  # AAA crossed out, still held
        for rows, held in ((126, True), (127, False)):  # row 125 is the last hold, row 126 is the rebalance row
            self.assertEqual('AAA' in live.sleeve_targets(self.exp(), cadence_panel(rows)), held, rows)
        self.assertEqual(set(live.sleeve_targets(self.exp(), cadence_panel(127))), {'BBB', 'CCC'})

    def test_daily_rule_exits_at_once(self):
        exp, panel = self.exp(rebalance=1), cadence_panel()
        self.assertEqual(set(live.sleeve_targets(exp, panel)), {'BBB', 'CCC'})
        ex = live.explain(exp, panel)
        self.assertEqual((ex['AAA']['signal'], ex['CCC']['signal']), ('out', 'in'))
        self.assertNotIn('pending', ex['AAA'])  # a daily rule has nothing waiting

    def test_explain_reports_the_pending_exit_and_entry(self):
        panel = cadence_panel()
        ex = live.explain(self.exp(), panel)
        aaa, bbb, ccc = ex['AAA'], ex['BBB'], ex['CCC']
        self.assertLess(aaa['close'], aaa['exit_below'])
        self.assertEqual({k: aaa[k] for k in ('signal', 'pending', 'rebalance', 'bars_to_rebalance')},
                         {'signal': 'out', 'pending': 'exit', 'rebalance': 21, 'bars_to_rebalance': 13})
        self.assertEqual(aaa['next_rebalance'], str((panel['close'].index[-1] + pd.offsets.BDay(13)).date()))
        self.assertEqual((ccc['signal'], ccc['pending']), ('in', 'entry'))
        self.assertEqual((bbb['signal'], bbb['pending']), ('in', None))
        after = live.explain(self.exp(), cadence_panel(127))['AAA']  # the rebalance row acted: nothing pending
        self.assertEqual((after['signal'], after['pending'], after['bars_to_rebalance']), ('out', None, 21))

    def test_why_names_the_pending_rebalance(self):
        exp, panel = self.exp(), cadence_panel()
        ex, weights = live.explain(exp, panel), live.sleeve_targets(exp, panel)
        plans = {exp.name: {'weights': weights, 'explain': ex}}
        journal = {'sleeves': {exp.name: {'shares': {'AAA': 10, 'BBB': 10}, 'weights': weights}}}
        orders = [{'symbol': 'AAA', 'side': 'sell'}, {'symbol': 'CCC', 'side': 'buy'}]
        live.annotate_orders(orders, journal, plans, 'shares')
        when = ex['AAA']['next_rebalance']
        self.assertEqual(orders[0]['why'], f"etf-sma-trend: {ex['AAA']['distance_pct']:+.1%} below 20d SMA, below exit band, "
                                           f"exits at monthly rebalance ~{when}")
        self.assertEqual(orders[1]['why'], f"etf-sma-trend: {ex['CCC']['distance_pct']:+.1%} above 20d SMA, above entry band, "
                                           f"enters at monthly rebalance ~{when}")
        self.assertTrue(all(len(o['why']) <= live.WHY_MAX for o in orders))

    def test_why_of_a_top_up_names_the_held_weight(self):
        """#3065: a name held below its exit band until the rebalance row keeps its weight, and the sleeve keeps that
        weight of its capital, so a fall in its close buys back up to it (EFA 55 -> 57 on 2026-11-20). The why says the
        order restores the weight, from the targets before and after the plan, then the signal it is held against;
        before the fix it gave the signal alone beside a buy. A changed weight or no saved target keeps the signal text."""
        exp, panel = self.exp(), cadence_panel()
        ex, weights = live.explain(exp, panel), live.sleeve_targets(exp, panel)
        plans = {exp.name: {'weights': weights, 'explain': ex}}
        journal = {'sleeves': {exp.name: {'shares': {'AAA': 57, 'BBB': 10}, 'weights': weights}}}
        before = {exp.name: {'shares': {'AAA': 55, 'BBB': 10}, 'weights': dict(weights)}}
        orders = [{'symbol': 'AAA', 'side': 'buy', 'qty': '2'}]
        live.annotate_orders(orders, journal, plans, 'shares', before=before)
        when = ex['AAA']['next_rebalance']
        self.assertAlmostEqual(weights['AAA'], 1 / 3)
        self.assertEqual(orders[0]['why'], f'etf-sma-trend: back to 1/3 weight (55 → 57), below exit band, '
                                           f'exits at monthly rebalance ~{when}')
        self.assertLessEqual(len(orders[0]['why']), live.WHY_MAX)
        signal = f"etf-sma-trend: {ex['AAA']['distance_pct']:+.1%} below 20d SMA, below exit band, exits at monthly rebalance ~{when}"
        for prior in (None, {exp.name: {'shares': {'AAA': 55}, 'weights': {'AAA': 1 / 2}}}):  # no record; a new weight
            orders = [{'symbol': 'AAA', 'side': 'buy', 'qty': '2'}]
            live.annotate_orders(orders, journal, plans, 'shares', before=prior)
            self.assertEqual(orders[0]['why'], signal, prior)
        self.assertEqual(live._weight_text(1 / 6), '1/6')
        self.assertEqual(live._weight_text(-0.125), '-1/8')
        self.assertEqual(live._weight_text(0.35), '35.0%')

    def assert_crypto_cadence(self, exp, rebalance):
        """#243: a crypto sleeve on real coins takes the calendar-day branch, and ``next_rebalance`` is the first row of the
        continuous daily panel on which the held targets actually change (a business-day estimate would say Friday)."""
        panel = crypto_cadence_panel()
        self.assertTrue(live.is_crypto(exp))
        self.assertEqual(set(live.sleeve_targets(exp, panel)), {'BTC/USD', 'ETH/USD'})  # ETH crossed out, still held
        ex = live.explain(exp, panel)
        fields = ('signal', 'pending', 'rebalance', 'bars_to_rebalance', 'next_rebalance')
        self.assertEqual({s: tuple(ex[s][k] for k in fields) for s in CADENCE_COINS},
                         {'BTC/USD': ('in', None, rebalance, 5, '2026-09-23'),
                          'ETH/USD': ('out', 'exit', rebalance, 5, '2026-09-23'),
                          'SOL/USD': ('in', 'entry', rebalance, 5, '2026-09-23')})
        self.assertEqual(str((pd.Timestamp('2026-09-18') + pd.offsets.BDay(5)).date()), '2026-09-25')  # the wrong branch's date
        # The held targets change on the predicted day and not before: the weekend rows count as bars.
        self.assertEqual(set(live.sleeve_targets(exp, crypto_cadence_panel('2026-09-22'))), {'BTC/USD', 'ETH/USD'})
        self.assertEqual(set(live.sleeve_targets(exp, crypto_cadence_panel('2026-09-23'))), {'BTC/USD', 'SOL/USD'})
        return panel, ex

    def test_crypto_basket_explains_its_cadence(self):
        self.assert_crypto_cadence(experiment('crypto-trend-basket', 'crypto_trend_basket', CADENCE_COINS,
                                              {'window': 20, 'band': 0.0, 'rebalance': 7, 'vol_window': 10, 'min_history': 20}), 7)

    def test_crypto_trend_explains_its_cadence(self):
        panel, ex = self.assert_crypto_cadence(crypto_trend_sleeve(), 14)
        self.assertLess(ex['ETH/USD']['momentum'], 0)  # the momentum rule is out, but the target waits for 2026-09-23
        self.assertGreater(ex['SOL/USD']['momentum'], 0)
        daily = live.explain(crypto_trend_sleeve(rebalance=1), panel)
        self.assertEqual((daily['ETH/USD']['signal'], daily['SOL/USD']['signal']), ('out', 'in'))
        self.assertNotIn('pending', daily['ETH/USD'])  # a daily rule has nothing waiting

    def test_crypto_trend_why_names_the_pending_rebalance(self):
        exp, panel = crypto_trend_sleeve(), crypto_cadence_panel()
        ex, weights = live.explain(exp, panel), live.sleeve_targets(exp, panel)
        plans = {exp.name: {'weights': weights, 'explain': ex}}
        journal = {'sleeves': {exp.name: {'notional': {s: 1000 * w for s, w in weights.items()}, 'weights': weights}}}
        orders = [{'symbol': 'ETH/USD', 'side': 'buy'}, {'symbol': 'SOL/USD', 'side': 'sell'}]
        live.annotate_orders(orders, journal, plans, 'usd')
        self.assertEqual(orders[0]['why'], f"crypto-trend: 28d momentum {ex['ETH/USD']['momentum']:+.0%}, turned negative, "
                                           "exits at 14-bar rebalance ~2026-09-23")
        self.assertEqual(orders[1]['why'], f"crypto-trend: 28d momentum {ex['SOL/USD']['momentum']:+.0%}, turned positive, "
                                           "enters at 14-bar rebalance ~2026-09-23")
        self.assertTrue(all(len(o['why']) <= live.WHY_MAX for o in orders))

    def test_crypto_trend_reports_a_coin_it_cannot_size(self):
        """#243 review: ``signal`` is the momentum band state, but ``pending`` compares targets that also pass through
        inverse-vol and vol scaling. A coin whose 30-day vol is NaN (a missing bar) or zero (a stale, flat price, so its
        inverse vol is infinite and the whole book's shares are NaN, then 0) gets no weight although its momentum is
        in. explain says so (``unsized``) instead of 'in' with an unexplained exit or no weight, and the targets are
        what the strategy computes, explain or not."""
        exp = crypto_trend_sleeve()

        def missing(day):
            def edit(close):
                close.loc[day, 'BTC/USD'] = np.nan  # BTC's 30-day vol is NaN on every row up to 30 days later
            return edit

        def flat(close):  # up 5% on 2026-08-19, then flat: momentum stays in, the 30-day vol is zero on 2026-09-18
            close.loc['2026-08-19':, 'BTC/USD'] = 1.05 * close.loc['2026-08-18', 'BTC/USD']

        cases = {  # coin -> (signal, pending, unsized) on 2026-09-18; the last rebalance row is 2026-09-09
            'missing bar after the rebalance row': (missing('2026-09-14'), {  # held on 09-09, unsized now
                'BTC/USD': ('in', 'exit', 'vol unavailable'), 'ETH/USD': ('out', 'exit', None), 'SOL/USD': ('in', 'entry', None)}),
            'missing bar before the rebalance row': (missing('2026-09-05'), {  # unsized on 09-09 already: never held
                'BTC/USD': ('in', None, 'vol unavailable'), 'ETH/USD': ('out', 'exit', None), 'SOL/USD': ('in', 'entry', None)}),
            'stale flat price': (flat, {  # BTC's infinite inverse vol zeroes every coin's share
                'BTC/USD': ('in', 'exit', 'vol unavailable'), 'ETH/USD': ('out', 'exit', None),
                'SOL/USD': ('in', None, 'vol unavailable')}),
        }
        for case, (edit, want) in cases.items():
            with self.subTest(case):
                panel = crypto_cadence_panel()
                edit(panel['close'])
                before = live.strategy_targets(exp, panel)
                ex = live.explain(exp, panel)
                pd.testing.assert_frame_equal(live.strategy_targets(exp, panel), before)  # explain changes no target
                self.assertEqual({s: (ex[s]['signal'], ex[s]['pending'], ex[s].get('unsized')) for s in CADENCE_COINS}, want)
                weights = live.sleeve_targets(exp, panel)
                self.assertEqual('BTC/USD' in weights, want['BTC/USD'][1] == 'exit')  # the held target is untouched
                plans = {exp.name: {'weights': weights, 'explain': ex}}
                journal = {'sleeves': {exp.name: {'notional': {s: 1000 * w for s, w in weights.items()}, 'weights': weights}}}
                orders = [{'symbol': 'BTC/USD', 'side': 'sell' if 'BTC/USD' in weights else 'buy'}]
                live.annotate_orders(orders, journal, plans, 'usd')
                mom = f"crypto-trend: 28d momentum {ex['BTC/USD']['momentum']:+.0%}, unsized (vol unavailable)"
                self.assertEqual(orders[0]['why'], mom + (', exits at 14-bar rebalance ~2026-09-23' if 'BTC/USD' in weights else ''))
                self.assertLessEqual(len(orders[0]['why']), live.WHY_MAX)
                (traced,) = [i for i in live.decision_trace._symbol_inputs(ex, 'BTC/USD', '2026-09-18', 'test', 'usd')
                             if i['name'] == 'BTC/USD unsized']  # the decision trace records it as text
                self.assertEqual((traced['value'], traced['unit']), ('vol unavailable', 'text'))


class LiveCryptoTrendCadence(unittest.TestCase):
    """#243 review: the live crypto-trend sleeve's own config (``live_crypto_trend``: lookback 112, rebalance 14,
    target_vol 0.4 when this was written) on a calendar-day panel long enough for it, not the 28-day stand-in."""

    def test_live_config_explains_a_pending_exit_and_entry(self):
        exp = live_crypto_trend()
        k, lookback = int(exp.fixed['rebalance']), int(exp.fixed['lookback'])
        self.assertTrue(live.is_crypto(exp))
        self.assertGreater(k, 1)  # a sleeve that holds between rebalance rows, the case #243 is about
        phase = (MOMENTUM_END - pd.Timestamp('2025-01-01')).days % k  # rows since the last rebalance row
        self.assertGreater(phase, 0, 'MOMENTUM_END falls on a rebalance row for this rebalance: move it')
        when = MOMENTUM_END + pd.Timedelta(days=k - phase)  # calendar days: weekends are rows
        other, coin = exp.universe[0], exp.universe[-1]
        for move, (signal, pending) in (('drop', ('out', 'exit')), ('dip', ('in', 'entry'))):
            with self.subTest(move):
                panel = momentum_cadence_panel(exp, move)
                self.assertGreater(len(panel['close']), lookback + 60)  # momentum, 30-day vol and realized vol all defined
                before = live.strategy_targets(exp, panel)
                ex = live.explain(exp, panel)
                pd.testing.assert_frame_equal(live.strategy_targets(exp, panel), before)  # explain changes no target
                fields = ('signal', 'pending', 'rebalance', 'bars_to_rebalance', 'next_rebalance', 'lookback')
                self.assertEqual({s: tuple(ex[s].get(f) for f in fields) for s in exp.universe},
                                 {other: ('in', None, k, k - phase, str(when.date()), lookback),
                                  coin: (signal, pending, k, k - phase, str(when.date()), lookback)})
                self.assertNotIn('unsized', ex[coin])
                self.assertEqual(ex[coin]['momentum'] < 0, signal == 'out')
                # The held targets stay as they are until the predicted row and change on it, not before.
                held = coin in live.sleeve_targets(exp, panel)
                self.assertEqual(held, pending == 'exit')
                self.assertEqual(coin in live.sleeve_targets(exp, momentum_cadence_panel(exp, move, when - pd.Timedelta(days=1))), held)
                self.assertEqual(coin in live.sleeve_targets(exp, momentum_cadence_panel(exp, move, when)), not held)
                self.assertIn(other, live.sleeve_targets(exp, momentum_cadence_panel(exp, move, when)))


class CryptoTrendCadenceIsDisplayOnly(unittest.TestCase):
    """#243: explain's crypto_trend cadence fields are display only. The same crypto session, planned on the same panel with
    explain as it is now and with explain (or only its cadence part) stubbed out, sends the same orders at the same targets."""
    AT = datetime(2026, 9, 19, 0, 15, tzinfo=timezone.utc)  # Saturday: the session plans from Friday's completed bar

    def session(self, stub=None):
        panel = crypto_cadence_panel()
        last = panel['close'].iloc[-1]
        at = (self.AT - timedelta(seconds=30)).isoformat().replace('+00:00', 'Z')
        trades = {s: {'p': float(last[s]), 't': at} for s in CADENCE_COINS}
        api = CryptoBuyGuard.alpaca(trades, positions={'SOLUSD': 1.0})
        mids = CryptoBuyGuard.coinbase({s: (float(last[s]), at) for s in CADENCE_COINS})
        exps = [crypto_trend_sleeve()]
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            for p in (patch.object(live, 'STATE_DIR', Path(tmp)), patch.object(live, 'Alpaca', return_value=api),
                      patch.object(live.data, 'panel', lambda symbols, refresh=False: crypto_cadence_panel()),
                      patch.object(live, 'passing', return_value=exps), patch.object(live, 'coinbase_mid', mids),
                      *([patch.object(live, *stub)] if stub else [])):
                stack.enter_context(p)
            report = live.run(execute=True, session='crypto', now=self.AT)
            journal = json.loads((Path(tmp) / 'state.json').read_text())
        return report, api.orders, journal

    def test_targets_and_orders_are_the_same_with_and_without_the_cadence_fields(self):
        report, orders, journal = self.session()
        sleeve = report['sleeves']['crypto-trend']
        self.assertEqual((sleeve['explain']['ETH/USD']['pending'], sleeve['explain']['SOL/USD']['pending']), ('exit', 'entry'))
        self.assertEqual(set(sleeve['weights']), {'BTC/USD', 'ETH/USD'})  # held targets: ETH still in, SOL not yet
        self.assertEqual({o['symbol']: o['side'] for o in orders}, {'BTC/USD': 'buy', 'ETH/USD': 'buy', 'SOL/USD': 'sell'})
        for stub in (('explain', lambda exp, prices: {}), ('_cadence', lambda *a, **kw: {})):
            other, other_orders, other_journal = self.session(stub)
            self.assertEqual(other_orders, orders, stub[0])
            theirs = other['sleeves']['crypto-trend']
            self.assertNotIn('explain_error', theirs, stub[0])  # the stub ran; explain itself did not fail
            self.assertEqual({k: theirs[k] for k in ('weights', 'notional', 'capital')},
                             {k: sleeve[k] for k in ('weights', 'notional', 'capital')}, stub[0])
            self.assertNotIn('pending', (theirs['explain'] or {}).get('ETH/USD', {}), stub[0])  # the stub really removed them
            self.assertEqual(other_journal['sleeves'], journal['sleeves'], stub[0])

    def test_explain_leaves_the_panel_and_the_targets_unchanged(self):
        exp, panel = crypto_trend_sleeve(), crypto_cadence_panel()
        before, frames = live.strategy_targets(exp, panel), {k: v.copy() for k, v in panel.items()}
        fixed = dict(exp.fixed)
        live.explain(exp, panel)
        pd.testing.assert_frame_equal(live.strategy_targets(exp, panel), before)
        for k, v in frames.items():
            pd.testing.assert_frame_equal(panel[k], v)
        self.assertEqual(exp.fixed, fixed)


class CryptoBuyGuard(unittest.TestCase):
    """#261: a crypto buy goes out only on an Alpaca last trade at most STALE_QUOTE old that agrees with a fresh Coinbase
    mid within PRICE_MISMATCH_BP; otherwise it is held and reported with the reason and both prices. Sells never wait.
    Every time is pinned: the session clock is ``AT`` and each price carries its own stamp."""
    AT = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [patch.object(live, 'STATE_DIR', Path(self.tmp.name)), patch.object(live.data, 'panel', crypto_panel)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    @staticmethod
    def alpaca(trades, positions=None):
        class Priced(FakeAlpaca):
            def _call(self, url, method='GET', body=None):
                assert 'latest/trades' in url, url
                if isinstance(trades, Exception):
                    raise trades
                return {'trades': trades}
        return Priced(positions=positions or {})

    @staticmethod
    def coinbase(mids):
        """A ``coinbase_mid`` stand-in: ``{symbol: (mid, at)}``; a coin it does not name raises like a failed read."""
        def mid(symbol, now):
            if symbol not in mids:
                raise live_marketdata().SourceError('api.exchange.coinbase.com: TimeoutError')
            return {'mid': mids[symbol][0], 'at': mids[symbol][1], 'source': 'test'}
        return mid

    def session(self, api, mids, universe=('BTC/USD',), now=None):
        exps = [experiment('crypto-trend', 'crypto_trend', list(universe), {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live, 'coinbase_mid', self.coinbase(mids)):
            report = live.run(execute=True, now=now or self.AT)
        path = Path(self.tmp.name) / live.decision_trace.FILE
        trace = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return report, {o['symbol']: o for o in api.orders}, trace

    def test_a_coin_with_a_stale_alpaca_price_gets_no_buy_but_can_still_be_sold(self):
        # Issue (desk analyst, 2026-09-25): YFIUSD marked at 2327.554 with change_today 0.0 all day. The session sized its
        # gap on that stale market_value and would send a market buy into a book with no trades.
        at = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)

        class StaleYfi(FakeAlpaca):
            def _call(self, url, method='GET', body=None):
                assert 'latest/trades' in url, url
                return {'trades': {'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58.123456789Z'},
                                   'YFI/USD': {'p': 2327.554, 't': '2026-09-24T07:02:11Z'},   # 17 h without a trade
                                   'XTZ/USD': {'p': 0.5, 't': '2026-09-23T00:00:00Z'}}}     # held, wanted by no sleeve

        api = StaleYfi(positions={'YFIUSD': 1.0, 'XTZUSD': 3.0})
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD', 'YFI/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        mids = self.coinbase({'BTC/USD': (222.1, '2026-09-25T00:14:30Z'), 'YFI/USD': (2400.0, '2026-09-25T00:14:30Z')})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel), patch.object(live, 'coinbase_mid', mids):
            report = live.run(execute=True, now=at)
        orders = {o['symbol']: o for o in api.orders}
        self.assertGreater(report['sleeves']['crypto-trend']['weights']['YFI/USD'], 0)  # the sleeve still wants YFI (no signal change)
        self.assertNotIn('YFI/USD', orders)  # ... but no buy on a stale price
        self.assertEqual(orders['BTC/USD']['side'], 'buy')  # a live coin trades as before
        self.assertEqual((orders['XTZ/USD']['side'], orders['XTZ/USD']['qty']), ('sell', '3'))  # a stale coin can still be exited
        yfi = report['stale_quotes']['YFI/USD']
        self.assertEqual((yfi['last_trade_at'], yfi['reason']), ('2026-09-24T07:02:11Z', 'no Alpaca trade for 17 h'))
        self.assertIn('not sent', yfi['blocked'])
        self.assertNotIn('blocked', report['stale_quotes']['XTZ/USD'])
        self.assertNotIn('BTC/USD', report['stale_quotes'])
        self.assertEqual((report['held_buys']['YFI/USD']['reason'], report['held_buys']['YFI/USD']['alpaca_price']), ('stale_price', 2327.554))
        self.assertEqual(set(report['held_buys']), {'YFI/USD'})

    def test_stale_quotes_reads_the_last_alpaca_trade_and_fails_closed_for_buys(self):
        now = datetime(2026, 9, 25, 20, 40, tzinfo=timezone.utc)

        class Api:
            def _call(self, url):
                return {'trades': {'BTC/USD': {'p': 1.0, 't': '2026-09-25T20:39:00Z'}, 'YFI/USD': {'p': 2327.554, 't': '2026-09-25T08:00:00Z'}}}
        self.assertEqual(live.stale_quotes(Api(), ['BTC/USD', 'YFI/USD', 'GONE/USD'], now),
                         {'YFI/USD': {'last_trade_at': '2026-09-25T08:00:00Z', 'reason': 'no Alpaca trade for 13 h'},
                          'GONE/USD': {'last_trade_at': None, 'reason': 'no Alpaca trade'}})
        self.assertEqual(live.stale_quotes(Api(), [], now), {})
        # the terminal's position rows carry the flag; a failed read flags nothing (display only)
        rows = [{'symbol': 'YFIUSD', 'asset_class': 'crypto'}, {'symbol': 'BTCUSD', 'asset_class': 'crypto'}, {'symbol': 'SPY', 'asset_class': 'us_equity'}]
        live.flag_stale_quotes(Api(), rows, now)
        self.assertEqual([r.get('stale_quote', {}).get('reason') for r in rows], ['no Alpaca trade for 13 h', None, None])

        class Down:
            def _call(self, url):
                raise TimeoutError('data API down')
        live.flag_stale_quotes(Down(), rows[1:], now)
        self.assertNotIn('stale_quote', rows[1])
        # in the session, an unreadable trades feed holds every buy back (sells still go out)
        api = FakeAlpaca(positions={'ETHUSD': 2.0})
        api._call = Down()._call
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel), \
                patch.object(live, 'coinbase_mid', self.coinbase({'BTC/USD': (222.0, '2026-09-25T00:14:30Z')})):
            report = live.run(execute=True, now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
        self.assertEqual([(o['symbol'], o['side']) for o in api.orders], [('ETH/USD', 'sell')])
        self.assertEqual(report['stale_quotes']['BTC/USD']['reason'], 'latest trades unavailable (TimeoutError)')
        self.assertEqual((report['held_buys']['BTC/USD']['reason'], report['held_buys']['BTC/USD']['detail']),
                         ('stale_price', 'latest trades unavailable (TimeoutError)'))

    def test_preview_judges_stale_quotes_at_the_time_it_runs_not_at_the_next_session(self):
        # QA (eabc27f): after today's crypto session ran, the preview plans tomorrow's 00:10 UTC session. A coin that traded
        # a minute ago is live now; measured from tomorrow 00:10 it looked 17 h stale and the preview dropped every buy.
        now = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)  # the next crypto session is 2026-09-25 00:10 UTC
        (Path(self.tmp.name) / 'state.json').write_text(json.dumps(
            {'sleeves': {}, 'runs': [{'id': '2026-09-24-crypto', 'executed': True}]}))

        class Live(FakeAlpaca):
            def _call(self, url, method='GET', body=None):
                assert 'latest/trades' in url, url
                return {'trades': {'BTC/USD': {'p': 222.0, 't': '2026-09-24T06:59:00Z'}}}

        api = Live()
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.8),
                experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        panel = lambda symbols, refresh=False: (crypto_panel if all('/' in s for s in symbols) else synthetic_panel)(symbols)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel), \
                patch.object(live, 'coinbase_mid', self.coinbase({'BTC/USD': (222.3, '2026-09-24T06:59:30Z')})):
            view = live.preview(now=now)
        self.assertTrue(view['crypto']['session_at'].startswith('2026-09-25T00:10'))
        self.assertEqual([(o['symbol'], o['side']) for o in view['crypto']['orders']], [('BTC/USD', 'buy')])
        self.assertEqual(api.orders, [])

    def test_preview_serves_a_skipped_seed_sale_and_the_desks_next_line_says_so(self):
        # Display only: the planner skips the sale (test_seeded_coins); the preview must carry the note to the Next line
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'terminal'))
        import service
        now = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)
        (Path(self.tmp.name) / 'state.json').write_text(json.dumps(
            {'sleeves': {}, 'runs': [{'id': '2026-09-24-crypto', 'executed': True}]}))

        class Live(FakeAlpaca):
            def _call(self, url, method='GET', body=None):
                return {'trades': {'BTC/USD': {'p': 222.0, 't': '2026-09-24T06:59:00Z'}}}

        api = Live(positions={'ETHUSD': 2.0})  # the venue's seed: no sleeve targets it, the journal never held it
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        panel = lambda symbols, refresh=False: crypto_panel(symbols)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', return_value=api), \
                patch.object(live.data, 'panel', panel), \
                patch.object(live, 'coinbase_mid', self.coinbase({'BTC/USD': (222.3, '2026-09-24T06:59:30Z')})):
            view = live.preview(now=now)
        self.assertEqual(list(view['crypto']['seed_sales_skipped']), ['ETH/USD'])
        self.assertNotIn('ETH/USD', [o['symbol'] for o in view['crypto']['orders']])
        whats = [x['what'] for x in service.compose_now(plan=view, now=now)['next']]
        self.assertTrue(any('1 sale skipped, demo seed (ETH)' in w for w in whats), whats)

    def test_a_fresh_alpaca_price_that_matches_coinbase_sends_the_buy(self):
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58.123456789Z'}})
        report, orders, _ = self.session(api, {'BTC/USD': (222.4, '2026-09-25T00:14:30.000Z')})  # -18 bp, 30 s old
        self.assertEqual(orders['BTC/USD']['side'], 'buy')
        self.assertAlmostEqual(float(orders['BTC/USD']['notional']),
                               100000 * 0.1 * report['sleeves']['crypto-trend']['weights']['BTC/USD'], places=0)  # sizing unchanged
        self.assertNotIn('held_buys', report)
        # 29 minutes without a trade and 149 bp from Coinbase are still inside the bounds
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-24T23:46:00Z'}})
        self.tearDown(), self.setUp()
        report, orders, _ = self.session(api, {'BTC/USD': (222.0 / (1 + 149e-4), '2026-09-25T00:13:01Z')})
        self.assertEqual(orders['BTC/USD']['side'], 'buy')
        self.assertNotIn('held_buys', report)

    def test_a_stale_alpaca_price_holds_the_buy_and_reports_both_prices(self):
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-24T23:44:00Z'}})  # 31 min without an Alpaca trade
        report, orders, trace = self.session(api, {'BTC/USD': (222.1, '2026-09-25T00:14:40.000Z')})
        self.assertNotIn('BTC/USD', orders)
        self.assertGreater(report['sleeves']['crypto-trend']['weights']['BTC/USD'], 0)  # the target is unchanged
        held = report['held_buys']['BTC/USD']
        self.assertEqual({k: held[k] for k in ('reason', 'alpaca_price', 'alpaca_at', 'coinbase_mid', 'coinbase_at', 'limit_bp')},
                         {'reason': 'stale_price', 'alpaca_price': 222.0, 'alpaca_at': '2026-09-24T23:44:00Z',
                          'coinbase_mid': 222.1, 'coinbase_at': '2026-09-25T00:14:40.000Z', 'limit_bp': 150.0})
        self.assertEqual(held['detail'], 'no Alpaca trade for 31 min (limit 30 min)')
        self.assertGreater(held['buy_usd'], 0)
        self.assertEqual([(r['name'], r['status']) for r in held['checks']['ladder']][-2:],  # the receipt names the guard
                         [('stale_quote', 'withheld'), ('price_mismatch', 'n/a')])
        self.assertEqual((held['checks']['passed'], held['checks']['of'], held['checks']['ladder'][-2]['detail']),
                         (4, 6, 'no Alpaca trade for 31 min (limit 30 min)'))
        self.assertEqual(report['stale_quotes']['BTC/USD']['reason'], 'no Alpaca trade for 31 min')
        # the decision trace: the sleeve's BTC record is skipped, with the guard's reason and both prices at their times
        rec = next(r for r in trace if r['sleeve'] == 'crypto-trend' and r['decision']['symbol'] == 'BTC/USD')
        self.assertEqual((rec['status'], rec['orders']), ('skipped', []))
        guard = next(c for c in rec['constraints'] if c['rule'] == 'crypto_buy_guard')
        self.assertEqual((guard['value'], guard['limit']), ('stale_price', 150.0))
        self.assertIn('held: no Alpaca trade for 31 min', guard['effect'])
        prices = {i['name']: (i['value'], i['as_of']) for i in rec['inputs']}
        self.assertEqual(prices['BTC/USD Alpaca last trade'], (222.0, '2026-09-24T23:44:00Z'))
        self.assertEqual(prices['BTC/USD Coinbase mid'], (222.1, '2026-09-25T00:14:40.000Z'))

    def test_an_alpaca_price_away_from_the_coinbase_mid_holds_the_buy(self):
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'}})
        report, orders, trace = self.session(api, {'BTC/USD': (226.0, '2026-09-25T00:14:50.000Z')})  # 1.8% below Coinbase
        self.assertNotIn('BTC/USD', orders)
        held = report['held_buys']['BTC/USD']
        self.assertEqual((held['reason'], held['diff_bp'], held['alpaca_price'], held['coinbase_mid']),
                         ('price_mismatch', -177.0, 222.0, 226.0))
        self.assertEqual(held['detail'], 'Alpaca 222 vs Coinbase mid 226: -177 bp (limit 150)')
        rec = next(r for r in trace if r['decision']['symbol'] == 'BTC/USD')
        self.assertEqual(rec['status'], 'skipped')
        self.assertEqual({i['name']: i['value'] for i in rec['inputs']}['BTC/USD Alpaca vs Coinbase'], -177.0)
        self.assertNotIn('BTC/USD', report.get('stale_quotes', {}))  # the Alpaca price itself is fresh

    def test_a_missing_or_stale_coinbase_mid_holds_the_buy(self):
        fresh = {'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'}}
        report, orders, trace = self.session(self.alpaca(fresh), {})  # the Coinbase read fails
        self.assertEqual(orders, {})
        held = report['held_buys']['BTC/USD']
        self.assertEqual((held['reason'], held['detail']), ('reference_unavailable', 'Coinbase mid unavailable (SourceError)'))
        self.assertEqual((held['alpaca_price'], held['alpaca_at'], held['coinbase_mid'], held['coinbase_at']),
                         (222.0, '2026-09-25T00:14:58Z', None, None))
        self.assertEqual(next(r for r in trace if r['decision']['symbol'] == 'BTC/USD')['status'], 'skipped')
        self.tearDown(), self.setUp()
        report, orders, _ = self.session(self.alpaca(fresh), {'BTC/USD': (222.0, '2026-09-25T00:12:59.000Z')})  # 121 s old
        self.assertEqual(orders, {})
        held = report['held_buys']['BTC/USD']
        self.assertEqual((held['reason'], held['detail'], held['coinbase_at']),
                         ('reference_unavailable', 'Coinbase mid 121 s old (limit 120 s)', '2026-09-25T00:12:59.000Z'))
        self.assertEqual(live.REFERENCE_MAX_AGE.total_seconds(), live_marketdata().cross.STALE_S)  # the desk's own bound

    def test_a_sell_goes_out_on_a_stale_price_with_no_coinbase_mid(self):
        # ETH is held and wanted by no sleeve; its Alpaca price is 12 h old and Coinbase cannot be read: it is still sold.
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'},
                           'ETH/USD': {'p': 100.0, 't': '2026-09-24T12:00:00Z'}}, positions={'ETHUSD': 2.0})
        report, orders, trace = self.session(api, {})
        self.assertEqual((orders['ETH/USD']['side'], orders['ETH/USD']['qty']), ('sell', '2'))
        self.assertNotIn('ETH/USD', report['held_buys'])
        self.assertEqual(set(report['held_buys']), {'BTC/USD'})  # only the buy waits
        self.assertEqual(report['stale_quotes']['ETH/USD']['reason'], 'no Alpaca trade for 12 h')
        self.assertNotIn('blocked', report['stale_quotes']['ETH/USD'])
        eth = next(r for r in trace if r['decision']['symbol'] == 'ETH/USD')
        self.assertEqual(eth['status'], 'sent')

    # ---- #856: a sell on a stale Alpaca mark is a marketable limit on the fresh Coinbase mid, else market as before

    def test_a_stale_mark_sell_with_a_fresh_coinbase_mid_is_a_marketable_limit(self):
        # Product critic 2026-10-13 (rank 8): XTZ's mark was 90 minutes old and 5.1% from its stop; its exit went as a
        # bare market order. With a fresh Coinbase mid the sell goes as a limit SELL_BAND_BP below that mid.
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'},
                           'XTZ/USD': {'p': 0.52, 't': '2026-09-24T22:45:00Z'}}, positions={'XTZUSD': 3.0})  # 90 min old
        report, orders, trace = self.session(api, {'BTC/USD': (222.1, '2026-09-25T00:14:30Z'), 'XTZ/USD': (0.5, '2026-09-25T00:14:40Z')})
        xtz = orders['XTZ/USD']
        self.assertEqual({k: xtz[k] for k in ('symbol', 'side', 'type', 'time_in_force', 'qty', 'limit_price')},
                         {'symbol': 'XTZ/USD', 'side': 'sell', 'type': 'limit', 'time_in_force': 'gtc', 'qty': '3', 'limit_price': '0.4925'})
        self.assertEqual(live.SELL_BAND_BP, 150.0)  # 0.5 x (1 - 150 / 1e4)
        self.assertTrue(xtz['client_order_id'].startswith('lab-2026-09-25-crypto-0015-XTZUSD'))
        self.assertEqual(xtz['result'], 'accepted')
        self.assertEqual(report['stale_quotes']['XTZ/USD']['sell'],
                         'limit at 0.4925 (no Alpaca trade for 90 min; Coinbase mid 0.5 less 150 bp)')
        self.assertEqual({k: report['stale_sells']['XTZ/USD'][k] for k in ('type', 'limit_price', 'coinbase_mid', 'coinbase_at', 'band_bp')},
                         {'type': 'limit', 'limit_price': '0.4925', 'coinbase_mid': 0.5, 'coinbase_at': '2026-09-25T00:14:40Z', 'band_bp': 150.0})
        self.assertEqual(orders['BTC/USD']['type'], 'market')  # the fresh-mark buy is as before
        self.assertEqual(next(r for r in trace if r['decision']['symbol'] == 'XTZ/USD')['status'], 'sent')
        self.assertEqual(live._limit_text(1.5e-05 * (1 - 0.015)), '0.000014775')  # a sub-cent coin: plain notation
        self.assertEqual(live._limit_text(4.5e-06 * (1 - 0.0005)), '0.000004497')  # at most 9 decimals, cut down
        self.assertEqual([live._limit_text(x) for x in (64000.0, 0.4925, 2357.5)], ['64000', '0.4925', '2357.5'])

    def test_a_stale_mark_sell_with_no_fresh_reference_is_a_market_order_that_says_why(self):
        stale_eth = {'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'}, 'ETH/USD': {'p': 100.0, 't': '2026-09-24T12:00:00Z'}}
        report, orders, _ = self.session(self.alpaca(stale_eth, positions={'ETHUSD': 2.0}), {})  # the Coinbase read fails
        self.assertEqual({k: orders['ETH/USD'][k] for k in ('side', 'type', 'time_in_force', 'qty')},
                         {'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '2'})
        self.assertNotIn('limit_price', orders['ETH/USD'])
        self.assertEqual(report['stale_quotes']['ETH/USD']['sell'],
                         'market (no Alpaca trade for 12 h; no fresh Coinbase mid: Coinbase mid unavailable (SourceError))')
        self.tearDown(), self.setUp()
        report, orders, _ = self.session(self.alpaca(stale_eth, positions={'ETHUSD': 2.0}),
                                         {'BTC/USD': (222.1, '2026-09-25T00:14:30Z'), 'ETH/USD': (101.0, '2026-09-25T00:12:59Z')})  # 121 s old
        self.assertEqual(orders['ETH/USD']['type'], 'market')
        self.assertEqual(report['stale_quotes']['ETH/USD']['sell'],
                         'market (no Alpaca trade for 12 h; no fresh Coinbase mid: Coinbase mid 121 s old (limit 120 s))')
        self.assertEqual(report['stale_sells']['ETH/USD']['type'], 'market')

    def test_a_fresh_mark_sell_is_unchanged(self):
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'},
                           'ETH/USD': {'p': 100.0, 't': '2026-09-25T00:14:00Z'}}, positions={'ETHUSD': 2.0})  # 1 min old
        report, orders, _ = self.session(api, {'BTC/USD': (222.1, '2026-09-25T00:14:30Z'), 'ETH/USD': (100.0, '2026-09-25T00:14:40Z')})
        self.assertEqual({k: orders['ETH/USD'][k] for k in ('side', 'type', 'time_in_force', 'qty')},
                         {'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '2'})
        self.assertNotIn('limit_price', orders['ETH/USD'])
        self.assertNotIn('ETH/USD', report.get('stale_quotes', {}))
        self.assertNotIn('stale_sells', report)

    def test_the_preview_marks_a_stale_quote_buy_held_unless_fresh(self):
        now = datetime(2026, 9, 24, 7, 0, tzinfo=timezone.utc)
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-24T06:29:00Z'}})  # 31 min without an Alpaca trade
        exps = [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.8),
                experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        panel = lambda symbols, refresh=False: (crypto_panel if all('/' in s for s in symbols) else synthetic_panel)(symbols)
        mids = self.coinbase({'BTC/USD': (222.1, '2026-09-24T06:59:40Z')})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel), patch.object(live, 'coinbase_mid', mids):
            view = live.preview(now=now)
        crypto = view['crypto']
        self.assertEqual(crypto['orders'], [])  # not a planned order ...
        self.assertEqual(crypto['held_buys']['BTC/USD']['status'], 'held unless fresh')  # ... but served, with the reason
        self.assertEqual(crypto['held_buys']['BTC/USD']['reason'], 'stale_price')
        self.assertEqual(crypto['stale_quotes']['BTC/USD']['reason'], 'no Alpaca trade for 31 min')
        self.assertTrue(crypto['stale_quotes']['BTC/USD']['blocked'].endswith('held unless fresh'))
        self.assertEqual(api.orders, [])
        # the session itself says the buy was not sent
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps[1:]), \
                patch.object(live, 'coinbase_mid', mids):
            report = live.run(execute=True, now=now)
        self.assertEqual(report['held_buys']['BTC/USD']['status'], 'not sent')
        self.assertEqual(report['stale_quotes']['BTC/USD']['blocked'][-8:], 'not sent')

    def test_a_held_buy_on_a_coin_no_sleeve_plans_gets_an_account_record(self):
        # A buy no sleeve record of this session explains (a target left by an earlier session) is still traced.
        (Path(self.tmp.name) / 'state.json').write_text(json.dumps(
            {'sleeves': {'old-sleeve': {'kind': 'crypto', 'notional': {'SOL/USD': 500.0}}}, 'runs': []}))
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'}, 'SOL/USD': {'p': 150.0, 't': '2026-09-24T20:00:00Z'}})
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation'),
                experiment('old-sleeve', 'crypto_trend', ['SOL/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        stale_sol = lambda symbols, refresh=False: {k: (v.loc[:'2026-09-22'] if symbols == ['SOL/USD'] else v)
                                                   for k, v in crypto_panel(symbols).items()}
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', stale_sol), \
                patch.object(live, 'coinbase_mid', self.coinbase({'BTC/USD': (222.0, '2026-09-25T00:14:00Z')})):
            report = live.run(execute=True, now=self.AT)
        self.assertEqual(report['sleeves']['old-sleeve']['skipped'], 'stale_data')
        self.assertEqual([o['symbol'] for o in api.orders], ['BTC/USD'])
        self.assertEqual(report['held_buys']['SOL/USD']['reason'], 'stale_price')
        trace = [json.loads(x) for x in (Path(self.tmp.name) / live.decision_trace.FILE).read_text().splitlines()]
        sol = next(r for r in trace if r['decision']['symbol'] == 'SOL/USD')
        self.assertEqual((sol['sleeve'], sol['status'], sol['decision']['reason_code']), ('account', 'skipped', 'account_net'))
        self.assertIn('crypto_buy_guard', [c['rule'] for c in sol['constraints']])

    def test_coinbase_mid_uses_the_recorded_board_point_when_fresh_else_reads_the_book(self):
        md, board = live_marketdata(), live_marketdata().board
        now = datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc)
        ms = lambda d: int(d.timestamp() * 1000)
        db = Path(self.tmp.name) / 'cross_history.sqlite'
        snap = {'at': md.iso(ms(now) - 30_000), 'rows': [{'venue': 'coinbase', 'kind': 'spot', 'mid_usd': 222.5, 'stale': False}]}
        board.record({'BTC': snap}, db=db, now=ms(now))
        book = md.Ticker('coinbase', 'LINK/USD', 9.99, 10.01, ts=ms(now) - 2_000, fetched=ms(now))
        with patch.object(board, 'DB', db), patch.object(md, 'quote', return_value=book) as read:
            self.assertEqual(live.coinbase_mid('BTC/USD', now),
                             {'mid': 222.5, 'at': '2026-09-25T00:14:30.000Z', 'source': 'recorded Coinbase mid (lab.marketdata.board)'})
            read.assert_not_called()
            self.assertEqual(live.coinbase_mid('LINK/USD', now),  # not recorded: the Coinbase book, at its own time
                             {'mid': 10.0, 'at': '2026-09-25T00:14:58.000Z', 'source': 'Coinbase book (lab.marketdata)'})
            later = now + timedelta(minutes=5)  # the recorded point is now too old: the book is read instead
            self.assertEqual(live.coinbase_mid('BTC/USD', later)['source'], 'Coinbase book (lab.marketdata)')
            read.assert_called_with('coinbase', 'BTC/USD')

    def test_the_guard_fails_closed_on_missing_alpaca_data(self):
        mids = self.coinbase({'A/USD': (1.0, '2026-09-25T00:14:00Z'), 'B/USD': (1.0, '2026-09-25T00:14:00Z'),
                              'C/USD': (1.0, '2026-09-25T00:14:00Z')})
        trades = {'B/USD': {}, 'C/USD': {'p': 1.0, 't': 'not a time'}}
        held = live.crypto_buy_holds({'A/USD': 50.0, 'B/USD': 50.0, 'C/USD': 50.0}, self.AT, trades, reference=mids)
        self.assertEqual({s: (h['reason'], h['detail']) for s, h in held.items()},
                         {'A/USD': ('stale_price', 'no Alpaca trade'), 'B/USD': ('stale_price', 'Alpaca trade has no price or time'),
                          'C/USD': ('stale_price', 'Alpaca trade has no price or time')})
        held = live.crypto_buy_holds({'A/USD': 50.0}, self.AT, {}, 'latest trades unavailable (TimeoutError)', reference=mids)
        self.assertEqual(held['A/USD']['detail'], 'latest trades unavailable (TimeoutError)')
        self.assertEqual(live.crypto_buy_holds({}, self.AT, {}), {})
        calls = []

        def down(symbol, now):  # one failed Coinbase read is not repeated for every coin
            calls.append(symbol)
            raise TimeoutError('coinbase')
        fresh = {s: {'p': 1.0, 't': '2026-09-25T00:14:59Z'} for s in ('A/USD', 'B/USD')}
        held = live.crypto_buy_holds({'A/USD': 50.0, 'B/USD': 50.0}, self.AT, fresh, reference=down)
        self.assertEqual((calls, {h['reason'] for h in held.values()}), (['A/USD'], {'reference_unavailable'}))

    def test_the_guard_holds_non_finite_prices_and_future_stamps(self):
        ok = '2026-09-25T00:14:00Z'
        mids = self.coinbase({'A/USD': (1.0, ok), 'B/USD': (float('nan'), ok), 'C/USD': (1.0, ok), 'D/USD': (1.0, '2026-09-25T00:20:00Z'),
                              'E/USD': (1.0, '2026-09-25T00:15:30Z')})
        trades = {'A/USD': {'p': 'NaN', 't': '2026-09-25T00:14:59Z'}, 'B/USD': {'p': 1.0, 't': '2026-09-25T00:14:59Z'},
                  'C/USD': {'p': 1.0, 't': '2026-09-25T00:25:00Z'}, 'D/USD': {'p': 1.0, 't': '2026-09-25T00:14:59Z'},
                  'E/USD': {'p': 1.0, 't': '2026-09-25T00:14:59Z'}}
        held = live.crypto_buy_holds({s: 50.0 for s in trades}, self.AT, trades, reference=mids)
        self.assertEqual({s: h['reason'] for s, h in held.items()},
                         {'A/USD': 'stale_price', 'B/USD': 'reference_unavailable', 'C/USD': 'stale_price',
                          'D/USD': 'reference_unavailable'})  # E: 30 s ahead is clock skew, within FUTURE_SKEW

    def test_a_failing_guard_holds_every_buy_and_still_sells(self):
        api = self.alpaca({'BTC/USD': {'p': 222.0, 't': '2026-09-25T00:14:58Z'}}, positions={'ETHUSD': 2.0})
        with patch.object(live, 'crypto_buy_holds', side_effect=RuntimeError('bug')):
            report, orders, _ = self.session(api, {'BTC/USD': (222.0, '2026-09-25T00:14:00Z')})
        self.assertEqual({s: o['side'] for s, o in orders.items()}, {'ETH/USD': 'sell'})
        self.assertEqual(report['held_buys']['BTC/USD']['detail'], 'price check failed (RuntimeError)')



# ------------------------------------------------------------------ post-restore entry fence (#373)

# What develop (0453bdf, before the fence existed) sends in four no-restore scenarios (``RestoreFence.scenarios``): with no
# fence marker the trader must send exactly these bodies, in this order.
DEVELOP_ORDERS = {
    'equity_open': [
        {'symbol': 'GLD', 'side': 'buy', 'qty': '178', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-GLD'},
        {'symbol': 'QQQ', 'side': 'sell', 'qty': '275', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-QQQ'},
        {'symbol': 'SPY', 'side': 'buy', 'qty': '219', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-SPY'},
        {'symbol': 'XYZ', 'side': 'sell', 'qty': '5', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-2026-09-24-open-XYZ'},
    ],
    'equity_close': [
        {'symbol': 'QQQ', 'side': 'buy', 'qty': '552', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-QQQ'},
        {'symbol': 'SPY', 'side': 'buy', 'qty': '552', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-SPY'},
        {'symbol': 'XYZ', 'side': 'sell', 'qty': '5', 'type': 'market', 'time_in_force': 'cls', 'client_order_id': 'lab-2026-09-24-close-XYZ'},
    ],
    'crypto': [
        {'symbol': 'BTC/USD', 'side': 'buy', 'notional': '10000.00', 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': 'lab-2026-09-25-crypto-0015-BTCUSD', 'result': 'accepted'},
        {'symbol': 'ETH/USD', 'side': 'sell', 'qty': '2', 'type': 'market', 'time_in_force': 'gtc', 'client_order_id': 'lab-2026-09-25-crypto-0015-ETHUSD', 'result': 'accepted'},
    ],
    'reconcile': [
        {'symbol': 'SPY', 'side': 'sell', 'qty': '3', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-SPY', 'result': 'accepted'},
        {'symbol': 'VNQ', 'side': 'buy', 'qty': '146', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1030-VNQ', 'result': 'accepted'},
        {'symbol': 'SPY', 'side': 'sell', 'qty': '3', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1036-SPY', 'result': 'accepted'},
        {'symbol': 'VNQ', 'side': 'buy', 'qty': '146', 'type': 'market', 'time_in_force': 'day', 'client_order_id': 'lab-rec-2026-09-24-1036-VNQ', 'result': 'accepted'},
    ],
}
RECONCILE_JOURNAL = {'runs': [{'id': '2026-09-24-open', 'executed': True}],
                     'sleeves': {'etf-sma-trend': {'shares': {'SPY': 17, 'VNQ': 146, 'EFA': 127}}}}


def fence_marker(status='restored', fenced_at='2026-09-24T12:00:00+00:00') -> dict:
    return {'schema': 'restore-fence/v1', 'status': status, 'fenced_at': fenced_at,
            'restored_at': '2026-09-24T12:00:05+00:00' if status == 'restored' else None,
            'backup': {'key': 'volume/2026-09-23.tar.gz', 'created_at': '2026-09-23T06:30:00+00:00', 'commit': 'abc1234',
                       'files': 9, 'archive_sha256': 'f' * 64}}


def pos(symbol, qty, price, crypto=False):
    return {'symbol': symbol, 'qty': str(qty), 'current_price': str(price), 'market_value': str(qty * price),
            'side': 'short' if qty < 0 else 'long', 'asset_class': 'crypto' if crypto else 'us_equity'}


class Broker:
    """A read-only paper account for the reconciliation: positions, open orders and the order list (every status; the
    same rows for any ``after``, as the reconciliation filters on ``submitted_at`` itself)."""

    def __init__(self, positions=(), open_orders=(), orders=(), fail=None, configured=True, on_read=None):
        self.positions, self.open_orders, self.all_orders = list(positions), list(open_orders), list(orders)
        self.fail, self.configured, self.on_read, self.calls = fail, configured, on_read, []

    def get(self, path):
        self.calls.append(path)
        if self.on_read:
            self.on_read(path)
        if self.fail and path.startswith(self.fail):
            raise TimeoutError('The read operation timed out')
        if path == '/v2/positions':
            return self.positions
        if path.startswith('/v2/orders?status=open'):
            return self.open_orders
        if path.startswith('/v2/orders?') and 'status=all' in path:
            return self.all_orders
        raise AssertionError(path)

    def order(self, body):
        raise AssertionError('the reconciliation never orders')

    def cancel(self, order_id):
        raise AssertionError('the reconciliation never cancels')


class RestoreFence(unittest.TestCase):
    """#373: after a restore the trader keeps reducing risk (exits, stops, kills, flattening, cancels) but opens and adds
    nothing until the reconciliation matches the broker to the restored journal, or the owner clears the fence."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.patches = [patch.object(live, 'STATE_DIR', self.dir), patch.object(live.data, 'panel', synthetic_panel),
                        patch.object(live, 'crypto_buy_holds', return_value={})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def at(self, hh, mm):  # 2026-09-24 in New York (UTC-4)
        return datetime(2026, 9, 24, hh + 4, mm, tzinfo=timezone.utc)

    def fence(self, doc=None, where=None):
        path = (where or self.dir) / 'restore-fence.json'
        path.write_text(json.dumps(doc or fence_marker()))
        return path

    def journal(self, holdings: dict, pending: dict | None = None, books: dict | None = None, runs: list | None = None,
                settled: list | None = None):
        doc = {'runs': runs or [], 'sleeves': {}, 'fill_book': {'sleeves': books or {'trend': {'kind': 'shares', 'qty': holdings}},
                                                                'pending': pending or {}, 'settled': settled or [], 'outbox': []}}
        (self.dir / 'state.json').write_text(json.dumps(doc))

    def log(self):
        path = self.dir / 'restore-fence.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def scenarios(self):
        """name -> (api, sleeves, now, panel, journal, runs): the no-restore scenarios of ``DEVELOP_ORDERS``."""
        return {'equity_open': (FakeAlpaca(positions={'XYZ': 5, 'SPY': 3, 'QQQ': 400}),
                                [experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5),
                                 experiment('tsmom', 'tsmom_ls', ['QQQ', 'TLT'], {'lookback': 28}, 0.3)],
                                self.at(10, 5), synthetic_panel, None, 1),
                'equity_close': (FakeAlpaca(positions={'XYZ': 5, 'BTCUSD': 0.5}),
                                 [experiment('ibs', 'ibs_reversion', ['SPY', 'QQQ'], {'entry': 0.2, 'exit': 0.8})],
                                 self.at(15, 40), synthetic_panel, None, 1),
                'crypto': (FakeAlpaca(positions={'ETHUSD': 2.0, 'SPY': 10}),
                           [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')],
                           datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc), crypto_panel, None, 1),
                'reconcile': (FakeAlpaca(positions={'EFA': 127, 'SPY': 20}), [], self.at(10, 30), synthetic_panel,
                              RECONCILE_JOURNAL, 2)}

    def play(self, name, fenced=False):
        """One scenario in a fresh state dir; returns (api, reports, state dir listing)."""
        api, exps, now, panel, journal, runs = self.scenarios()[name]
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', panel):
            if journal:
                live._save(json.loads(json.dumps(journal)))
            if fenced:
                self.fence(where=Path(tmp))
            reports = [live.run(execute=True, now=now + timedelta(minutes=6 * i)) for i in range(runs)]
            files = sorted(p.name for p in Path(tmp).iterdir())
        return api, reports, files

    # -- the trader

    def test_without_a_fence_the_orders_are_byte_identical_to_develop(self):
        for name, want in DEVELOP_ORDERS.items():
            with self.subTest(name):
                api, reports, files = self.play(name)
                # the receipt (``checks``) joins the row after the request returned, like ``result`` (the fake keeps
                # the row's reference): the body as serialised for the broker is what develop sent
                sent = [{k: v for k, v in o.items() if k != 'checks'} for o in api.orders]
                self.assertEqual(json.loads(json.dumps(sent)), want)
                self.assertFalse(any('restore_fence' in r for r in reports))
                self.assertNotIn('restore-fence.jsonl', files)
        self.assertIsNone(live.restore_fence())

    def test_a_restored_volume_fences_entries_and_still_sends_reductions(self):
        from lab.core import backup
        vol, bucket, to = self.dir / 'volume', self.dir / 'bucket', self.dir / 'restored'
        (vol / 'lab-live').mkdir(parents=True)
        (vol / 'lab-live' / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        tgt = backup.DirTarget(bucket)
        backup.run(tgt, vol, datetime(2026, 9, 23, 6, 30, tzinfo=timezone.utc))
        backup.restore(to, tgt=tgt)
        state = to / 'lab-live'
        api, exps, now, *_ = self.scenarios()['equity_open']
        with patch.object(live, 'STATE_DIR', state), patch.object(live, 'Alpaca', return_value=api), \
                patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        _, (unfenced,), _ = self.play('equity_open')
        fenced = report['restore_fence']
        # The restored journal's sleeves hold nothing, so the account's SPY 3 and QQQ 400 are unowned: they exit as
        # develop exits a position no sleeve owns (XYZ), while trend's buy of SPY waits. tsmom's QQQ 125 is an open on
        # the restored journal, so it waits too: the fence sells the 400 in place of the plan's 275 (#446; before, the
        # plan's sale went out and tsmom's open kept 125 of the unowned shares).
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders],
                         [('QQQ', 'sell', '400'), ('SPY', 'sell', '3'), ('XYZ', 'sell', '5')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want'], o['result'], o['adds'], o.get('exit_leg'))
                          for o in fenced['withheld']],
                         [('GLD', 'buy', '178', 0, 178, 'withheld: restore fence', {'trend': 178.0}, None),
                          ('QQQ', 'sell', '275', 400, 125, 'withheld: restore fence', {'tsmom': 125.0},
                           {'side': 'sell', 'qty': '400', 'sleeves': {}, 'unowned': 400.0}),
                          ('SPY', 'buy', '219', 3, 222, 'withheld: restore fence', {'trend': 222.0},
                           {'side': 'sell', 'qty': '3', 'sleeves': {}, 'unowned': 3.0})])
        exits = {'QQQ': '400', 'SPY': '3'}
        self.assertEqual(api.orders, [{**o, 'qty': exits[o['symbol']], 'side': 'sell'} if o['symbol'] in exits else o
                                      for o in DEVELOP_ORDERS['equity_open'] if o['side'] == 'sell' or o['symbol'] == 'SPY'])
        self.assertEqual((fenced['status'], fenced['error'], fenced['backup']['key']), ('restored', None, 'volume/2026-09-23.tar.gz'))
        self.assertIn('restored from volume/2026-09-23.tar.gz', fenced['reason'])
        self.assertEqual(report['sleeves'], unfenced['sleeves'])  # targets and sizing are planned as without the fence
        saved = json.loads((state / 'state.json').read_text())
        self.assertEqual(saved['last']['restore_fence']['withheld'], fenced['withheld'])  # the record of why
        self.assertTrue(saved['last']['executed'])

    def test_a_fenced_crypto_session_sells_and_withholds_every_buy_before_the_buy_guard(self):
        guard = MagicMock(return_value={})
        api, exps, now, panel, _, _ = self.scenarios()['crypto']
        self.fence()
        with patch.object(live, 'crypto_buy_holds', guard), patch.object(live, 'Alpaca', return_value=api), \
                patch.object(live, 'passing', return_value=exps), patch.object(live.data, 'panel', panel):
            report = live.run(execute=True, now=now)
            again = live.run(execute=True, now=now + timedelta(minutes=5))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('ETH/USD', 'sell', '2')])
        self.assertEqual([(o['symbol'], o['side'], o['notional']) for o in report['restore_fence']['withheld']],
                         [('BTC/USD', 'buy', '10000.00')])
        self.assertEqual(guard.call_args[0][0], {})  # no fenced buy reaches the Coinbase check
        self.assertNotIn('held_buys', report)
        self.assertTrue(report['executed'])
        self.assertNotEqual(again.get('session'), 'crypto')  # the day's session ran; its buys wait for the next one
        self.assertIn('restore_fence', again)  # every run says it is fenced

    # -- the daily-loss circuit breaker (reductions only past the limit, through the fence's withheld path)

    def test_a_daily_loss_past_the_limit_holds_adds_and_still_sends_reductions(self):
        api, exps, now, *_ = self.scenarios()['equity_open']
        api.account = {'equity': '100000', 'last_equity': '103100'}  # down 3.01% on the prior close; sizing unchanged
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders],
                         [('QQQ', 'sell', '400'), ('SPY', 'sell', '3'), ('XYZ', 'sell', '5')])  # as the restore fence sends
        block = report['restore_fence']
        self.assertEqual((block['kind'], block['status'], block['error'], block['backup'], block['rule']),
                         ('daily_loss', 'daily_loss', None, {}, live.DAILY_LOSS_RULE))
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['result']) for o in block['withheld']],
                         [('GLD', 'buy', '178', 'withheld: daily loss limit'), ('QQQ', 'sell', '275', 'withheld: daily loss limit'),
                          ('SPY', 'buy', '219', 'withheld: daily loss limit')])
        loss = report['daily_loss']
        self.assertEqual((loss['tripped'], loss['equity'], loss['last_equity'], loss['change'], loss['change_pct'], loss['limit']),
                         (True, 100000.0, 103100.0, -3100.0, round(-3100 / 103100, 6), live.DAILY_LOSS_LIMIT))
        self.assertEqual(block['reason'], loss['reason'])
        self.assertTrue(loss['reason'].startswith('daily loss limit: equity 100,000.00 is 3.01% below the prior close 103,100.00 (limit 3.00%)'))
        _, (unfenced,), _ = self.play('equity_open')
        self.assertEqual(report['sleeves'], unfenced['sleeves'])  # targets and sizing are planned as without it
        self.assertIsNone(live.restore_fence())  # no marker: nothing latched, nothing to clear
        self.assertNotIn('restore-fence.jsonl', [p.name for p in self.dir.iterdir()])
        saved = json.loads((self.dir / 'state.json').read_text())
        self.assertEqual(saved['last']['daily_loss'], loss)
        self.assertEqual(saved[live.FENCE_HOLDS]['fence'], live._fence_id(live._daily_loss_fence(loss, '2026-09-24')))

    def test_a_loss_inside_the_limit_or_without_a_prior_close_changes_nothing(self):
        for account in ({'equity': '100000', 'last_equity': '102000'}, {'equity': '100000', 'last_equity': '103092'},
                        {'equity': '100000'}, {'equity': '100000', 'last_equity': '0'}):
            with self.subTest(account), tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
                api, exps, now, *_ = self.scenarios()['equity_open']
                api.account = account
                with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
                    report = live.run(execute=True, now=now)
                self.assertEqual(json.loads(json.dumps(api.orders)), DEVELOP_ORDERS['equity_open'])
                self.assertNotIn('restore_fence', report)
                loss = report['daily_loss']
                self.assertFalse(loss['tripped'])
                if account.get('last_equity', '0') != '0':
                    self.assertEqual(loss['change'], 100000 - float(account['last_equity']))
                    self.assertIn('on the prior close', loss['reason'])
                else:
                    self.assertEqual((loss['change'], loss['change_pct']), (None, None))
                    self.assertEqual(loss['reason'], 'no prior close to measure against: last_equity not read')

    def test_a_tripped_crypto_session_sells_and_withholds_every_buy(self):
        guard = MagicMock(return_value={})
        api, exps, now, panel, _, _ = self.scenarios()['crypto']
        api.account = {'equity': '100000', 'last_equity': '104000'}
        with patch.object(live, 'crypto_buy_holds', guard), patch.object(live, 'Alpaca', return_value=api), \
                patch.object(live, 'passing', return_value=exps), patch.object(live.data, 'panel', panel):
            report = live.run(execute=True, now=now)
            again = live.run(execute=True, now=now + timedelta(minutes=5))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('ETH/USD', 'sell', '2')])
        self.assertEqual([(o['symbol'], o['side'], o['notional'], o['result']) for o in report['restore_fence']['withheld']],
                         [('BTC/USD', 'buy', '10000.00', 'withheld: daily loss limit')])
        self.assertEqual(report['restore_fence']['kind'], 'daily_loss')
        self.assertEqual(guard.call_args[0][0], {})  # no withheld buy reaches the Coinbase check
        self.assertTrue(report['daily_loss']['tripped'])
        self.assertNotIn('restore_fence', again)  # nothing latched: only the session that tripped carries the block

    def test_a_tripped_reconcile_pass_retries_no_add_and_the_next_one_inside_the_limit_does(self):
        live._save(json.loads(json.dumps(RECONCILE_JOURNAL)))
        api = FakeAlpaca(positions={'EFA': 127, 'SPY': 20})
        api.account = {'equity': '100000', 'last_equity': '103100'}
        at = self.at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            first = live.run(execute=True, now=at)
            api.positions['SPY'] = 17  # the reduction filled
            second = live.run(execute=True, now=at + timedelta(minutes=6))
            self.assertEqual(live._journal()['reconcile_tries'].get('VNQ'), None)  # no attempt spent while held
            api.account = {'equity': '100000', 'last_equity': '101000'}  # the loss is back inside the limit
            third = live.run(execute=True, now=at + timedelta(minutes=12))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in first['orders']], [('SPY', 'sell', '3')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['result']) for o in first['restore_fence']['withheld']],
                         [('VNQ', 'buy', '146', 'withheld: daily loss limit')])
        self.assertEqual((second['status'], second['orders'], second['daily_loss']['tripped']), ('fenced', [], True))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in third['orders']], [('VNQ', 'buy', '146')])
        self.assertNotIn('restore_fence', third)
        self.assertFalse(third['daily_loss']['tripped'])
        self.assertEqual(live._journal()['reconcile_tries']['VNQ']['n'], 1)

    def test_a_failed_account_read_trips_the_breaker_reductions_go_out_adds_wait(self):
        """#2183 (c), fail closed: an account the pass cannot read trips the daily-loss breaker (before, it read as
        ``tripped: False`` and the VNQ add went out): the SPY reduction goes out, the VNQ add is withheld."""
        live._save(json.loads(json.dumps(RECONCILE_JOURNAL)))
        api = FakeAlpaca(positions={'EFA': 127, 'SPY': 20})
        get = api.get
        api.get = lambda path: (_ for _ in ()).throw(RuntimeError('HTTP 503')) if path == '/v2/account' else get(path)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            report = live.run(execute=True, now=self.at(10, 30))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['orders']], [('SPY', 'sell', '3')])
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in report['restore_fence']['withheld']], [('VNQ', 'buy', '146')])
        self.assertEqual(report['ai_ideas']['error'][:8], 'KeyError')  # as before: the AI refresh fails, the pass does not
        self.assertEqual((report['daily_loss']['tripped'], report['daily_loss']['reason']),
                         (True, 'account not read (RuntimeError: HTTP 503): adds held, reductions go out'))
        self.assertTrue(live.daily_loss({'last_equity': '100000'})['tripped'])  # read, but no equity in it
        self.assertFalse(live.daily_loss({'equity': '100000'})['tripped'])  # a new account: no prior close yet

    def test_the_restore_fence_takes_precedence_and_the_limit_reads_the_variable(self):
        api, exps, now, *_ = self.scenarios()['equity_open']
        api.account = {'equity': '100000', 'last_equity': '103100'}
        self.fence()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        self.assertEqual((report['restore_fence']['kind'], report['restore_fence']['status']), ('restore', 'restored'))
        self.assertEqual([o['result'] for o in report['restore_fence']['withheld']], ['withheld: restore fence'] * 3)
        self.assertTrue(report['daily_loss']['tripped'])  # read and reported, the restore fence already holds the adds
        with patch.dict(os.environ, {'DAILY_LOSS_LIMIT_PCT': '5'}):
            self.assertEqual(live.daily_loss_limit(), 0.05)
            self.assertFalse(live.daily_loss({'equity': '96000', 'last_equity': '100000'})['tripped'])
            self.assertTrue(live.daily_loss({'equity': '95000', 'last_equity': '100000'})['tripped'])
        for bad in ('0', '-2', 'x', ''):
            with patch.dict(os.environ, {'DAILY_LOSS_LIMIT_PCT': bad}):
                self.assertEqual(live.daily_loss_limit(), live.DAILY_LOSS_LIMIT)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('DAILY_LOSS_LIMIT_PCT', None)
            self.assertEqual(live.daily_loss_limit(), live.DAILY_LOSS_LIMIT)

    def test_the_fenced_reconciler_sends_reductions_and_spends_no_attempt_on_a_withheld_entry(self):
        live._save(json.loads(json.dumps(RECONCILE_JOURNAL)))
        self.fence()
        api = FakeAlpaca(positions={'EFA': 127, 'SPY': 20})
        at = self.at(10, 30)
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            first = live.run(execute=True, now=at)
            api.positions['SPY'] = 17  # the reduction filled
            second = live.run(execute=True, now=at + timedelta(minutes=6))
            self.assertEqual(live._journal()['reconcile_tries'].get('VNQ'), None)  # no attempt spent while fenced
            live.clear_restore_fence('owner', 'reconciled by hand in a test', now=at)
            third = live.run(execute=True, now=at + timedelta(minutes=12))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in first['orders']], [('SPY', 'sell', '3')])
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in first['restore_fence']['withheld']], [('VNQ', 'buy', '146')])
        self.assertEqual((second['status'], second['orders']), ('fenced', []))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in third['orders']], [('VNQ', 'buy', '146')])
        self.assertNotIn('restore_fence', third)
        self.assertEqual(live._journal()['reconcile_tries']['VNQ']['n'], 1)

    def test_stops_and_cancels_still_run_while_fenced(self):
        self.fence()
        api = FakeAlpaca(positions={'BTCUSD': 0.3}, open_orders=[
            {'id': 'a', 'symbol': 'WIF/USD', 'client_order_id': 'lab-2026-09-25-crypto-0010-WIFUSD', 'time_in_force': 'gtc',
             'submitted_at': '2026-09-25T00:10:00Z'}])
        api.trades = {'BTC/USD': 79000.0}
        live._save({'runs': [], 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 8500.0}, 'marks': {'BTC/USD': 85000.0}}},
                    'exits': {'crypto-trend': {'BTC/USD': {'entry_price': 85000.0, 'entry_date': '2026-09-25', 'entry_atr': 2500.0,
                                                           'running_high': 86000.0, 'atr': 2500.0, 'blocked': False}}}})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            report = live.run(execute=True, now=datetime(2026, 9, 25, 15, 0, tzinfo=timezone.utc))
        self.assertEqual((report['stops'][0]['symbol'], report['stops'][0]['stop']), ('BTC/USD', 80000.0))
        self.assertEqual([(o['symbol'], o['side']) for o in api.orders], [('BTC/USD', 'sell')])
        self.assertAlmostEqual(float(api.orders[0]['qty']), 0.1)
        self.assertEqual((report['cancelled'], api.cancelled), (['WIF/USD'], ['a']))
        self.assertEqual(report['restore_fence']['withheld'], [])

    def test_a_kill_still_latches_and_flattens_while_fenced(self):
        self.fence()
        api = FakeAlpaca(positions={'SPY': 10})
        exp = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
        mark = float(synthetic_panel(['SPY'])['close']['SPY'].iloc[-1]) / 0.6  # 40% down: beyond its -25% kill
        live._save({'sleeves': {'credit-spread-equity-filter': {'shares': {'SPY': 10}, 'marks': {'SPY': mark}, 'capital': 10 * mark,
                                                 'nav': 1.0, 'peak': 1.0}}, 'runs': []})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[exp]):
            report = live.run(execute=True, now=self.at(10, 5))
        self.assertEqual(report['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
        self.assertEqual([{k: o[k] for k in ('symbol', 'side', 'qty')} for o in api.orders], [{'symbol': 'SPY', 'side': 'sell', 'qty': '10'}])
        self.assertIn('credit-spread-equity-filter', live._journal()['killed'])
        self.assertEqual(report['restore_fence']['withheld'], [])

    def killed_sleeve(self, symbol='SPY', qty=10) -> dict:
        """A journal sleeve holding ``qty`` of ``symbol`` and 40% down since its mark, whichever side it holds: this
        session kills credit-spread-equity-filter (beyond its -25% kill)."""
        last = float(synthetic_panel([symbol])['close'][symbol].iloc[-1])
        mark = last / 0.6 if qty > 0 else last / 1.4  # a long lost 40% as the price fell, a short as it rose
        return {'shares': {symbol: qty}, 'marks': {symbol: mark}, 'capital': abs(qty) * mark, 'nav': 1.0, 'peak': 1.0}

    def test_a_kill_netted_into_another_sleeves_buy_still_flattens_while_fenced(self):
        # credit-spread-equity-filter is killed holding SPY 10 while trend wants SPY 222. The plan nets them into one buy of 212:
        # unfenced it goes out and trend takes the 10 over. Fenced, the buy waits and the kill's 10 are sold on their own.
        killed = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
        trend = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)
        runs = {}
        for fenced in (False, True):
            with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
                api = FakeAlpaca(positions={'SPY': 10})
                live._save({'sleeves': {'credit-spread-equity-filter': self.killed_sleeve()}, 'runs': []})
                if fenced:
                    self.fence(where=Path(tmp))
                with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[killed, trend]):
                    report = live.run(execute=True, now=self.at(10, 5))
                runs[fenced] = ([(o['symbol'], o['side'], o['qty']) for o in api.orders], report, live._journal())
        for fenced, (_, report, journal) in runs.items():
            self.assertEqual(report['sleeves']['credit-spread-equity-filter']['skipped'], 'killed', fenced)
            self.assertIn('credit-spread-equity-filter', journal['killed'])  # latched either way
        self.assertEqual(runs[False][0], [('GLD', 'buy', '178'), ('SPY', 'buy', '212')])
        orders, report, journal = runs[True]
        self.assertEqual(orders, [('SPY', 'sell', '10')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want'], o.get('exit_leg'))
                          for o in report['restore_fence']['withheld']],
                         [('GLD', 'buy', '178', 0, 178, None),
                          ('SPY', 'buy', '212', 10, 222, {'side': 'sell', 'qty': '10', 'sleeves': {'credit-spread-equity-filter': 10.0},
                                                          'unowned': 0.0})])
        pending = journal['fill_book']['pending']['lab-2026-09-24-open-SPY']
        self.assertEqual((pending['side'], pending['split']), ('sell', {'credit-spread-equity-filter': 1.0}))  # booked to the killed sleeve

    def test_fenced_exits_are_sized_from_the_account_and_the_journal_never_from_the_fill_book(self):
        # credit-spread-equity-filter is killed this session holding SPY 10 (the journal), and the account holds SPY 10. Develop, with no
        # other sleeve in SPY, sells the 10. Fenced, with trend's buy of SPY withheld, the same order goes out whatever the
        # fill book says: it only splits the fill, and a book that fails to split books the order to no sleeve.
        killed = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
        trend = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)

        def book(qty: dict):
            return {'pending': {}, 'outbox': [], 'sleeves': {name: {
                'kind': 'shares', 'qty': {'SPY': q}, 'valued': True, 'nav': 1.0, 'peak': 1.0, 'capital': 5000.0,
                'marks': {'SPY': 100.0}, 'inception': '2026-09-01T14:05:00+00:00', 'trades': []} for name, q in qty.items()}}

        def session(exps, fenced, fill_book=None, split=None):
            with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
                api = FakeAlpaca(positions={'SPY': 10})
                journal = {'sleeves': {'credit-spread-equity-filter': self.killed_sleeve()}, 'runs': []}
                if fill_book is not None:
                    journal['fill_book'] = fill_book
                live._save(journal)
                if fenced:
                    self.fence(where=Path(tmp))
                with (split or contextlib.nullcontext()), patch.object(live, 'Alpaca', return_value=api), \
                        patch.object(live, 'passing', return_value=exps):
                    report = live.run(execute=True, now=self.at(10, 5))
                splits = Path(tmp) / live.fill_nav.SPLITS
                records = [json.loads(x) for x in splits.read_text().splitlines()] if splits.exists() else []
                return api.orders, report, live._journal(), records

        develop, report, _, _ = session([killed], fenced=False)
        self.assertEqual(report['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in develop], [('SPY', 'sell', '10')])
        cases = {'seeded as usual': (None, None),
                 'holding less than the journal': (book({'credit-spread-equity-filter': 4.0}), None),
                 'giving the shares to trend': (book({'trend': 10.0}), None),
                 'holding more than the account': (book({'credit-spread-equity-filter': 25.0}), None),
                 'unreadable': (book({'credit-spread-equity-filter': 'ten'}), None),
                 'raising': (None, patch.object(live, '_fence_exit_split', side_effect=RuntimeError('fill book unreadable')))}
        for label, (fill_book, split) in cases.items():
            with self.subTest(label):
                orders, report, journal, records = session([killed, trend], fenced=True, fill_book=fill_book, split=split)
                self.assertEqual(orders, develop)  # the body develop sends for this exit, byte for byte
                spy, = [o for o in report['restore_fence']['withheld'] if o['symbol'] == 'SPY']
                self.assertEqual(spy['exit_leg'], {'side': 'sell', 'qty': '10', 'sleeves': {'credit-spread-equity-filter': 10.0}, 'unowned': 0.0})
                record, = [r for r in records if r['cid'] == 'lab-2026-09-24-open-SPY']
                self.assertEqual((record['inputs']['method'], record['inputs']['size'], record['inputs']['prior'],
                                  record['inputs']['target']), ('fence_exit', 10.0, {'credit-spread-equity-filter': 10.0}, {'trend': 222.0}))
        with self.subTest('a failed split books the order to no sleeve'):
            _, _, journal, records = session([killed, trend], fenced=True, split=cases['raising'][1])
            self.assertNotIn('lab-2026-09-24-open-SPY', journal['fill_book']['pending'])
            record, = [r for r in records if r['cid'] == 'lab-2026-09-24-open-SPY']
            self.assertEqual((record['split'], record['inputs']['split_error']), ({}, 'RuntimeError: fill book unreadable'))

    def latched_kill(self, book: dict, kind='shares') -> dict:
        """A journal where credit-spread-equity-filter (or crypto-x) was killed at an earlier session and its fill book still holds
        ``book``: the flatten had not filled when the backup was taken."""
        name = 'credit-spread-equity-filter' if kind == 'shares' else 'crypto-x'
        mark = {s: 100.0 for s in book}
        return {'runs': [], 'sleeves': {}, 'killed': {name: {'at': '2026-09-22T14:05:00+00:00', 'nav': 0.7, 'peak': 1.0,
                                                             'drawdown': -0.3}},
                'fill_book': {'pending': {}, 'outbox': [], 'sleeves': {name: {
                    'kind': kind, 'qty': dict(book), 'valued': True, 'nav': 0.7, 'peak': 1.0, 'capital': 5000.0,
                    'marks': mark, 'inception': '2026-09-01T14:05:00+00:00', 'trades': []}}}}

    def test_a_latched_kill_flattens_while_fenced_when_another_sleeve_buys_the_symbol(self):
        # credit-spread-equity-filter was killed at an earlier session. The account still holds its SPY 10, and no live sleeve's journal
        # holdings claim them (trend held no SPY), so they are sold, as develop sells a position no sleeve owns; trend's
        # buy waits. The sale does not fill: the reconciler sends it again, because trend's withheld 222 is not counted
        # as held (the hold record). Once it fills, nothing more goes out.
        killed = experiment('credit-spread-equity-filter', 'sma_trend', ['SPY'], {'window': 50}, 0.1, 'promoted')
        trend = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)
        self.fence()
        live._save(self.latched_kill({'SPY': 10.0}))
        api = FakeAlpaca(positions={'SPY': 10})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[killed, trend]):
            session = live.run(execute=True, now=self.at(10, 5))
            self.assertEqual(session['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
            self.assertEqual(session['sleeves']['trend']['shares']['SPY'], 222)
            self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '10')])
            self.assertEqual([(o['symbol'], o['qty'], o.get('exit_leg')) for o in session['restore_fence']['withheld']],
                             [('GLD', '178', None), ('SPY', '212', {'side': 'sell', 'qty': '10', 'sleeves': {}, 'unowned': 10.0})])
            journal = live._journal()
            self.assertEqual(journal['fill_book']['pending']['lab-2026-09-24-open-SPY']['split'], {'credit-spread-equity-filter': 1.0})
            self.assertEqual(journal[live.FENCE_HOLDS]['shares'], {'GLD': {'trend': 0.0}, 'SPY': {'trend': 0.0}})
            record, = [json.loads(line) for line in (self.dir / 'fill_splits.jsonl').read_text().splitlines()]
            self.assertEqual((record['cid'], record['path'], record['split'], record['inputs']['method'],
                              record['inputs']['unowned'], record['inputs']['book_legs']),
                             ('lab-2026-09-24-open-SPY', 'equity_session', {'credit-spread-equity-filter': 1.0}, 'fence_exit', 10.0,
                              {'credit-spread-equity-filter': 10.0}))
            rec = live.run(execute=True, now=self.at(10, 30))  # the sale did not fill: the account still holds SPY 10
            api.positions['SPY'] = 0  # now it fills
            again = live.run(execute=True, now=self.at(10, 36))
        self.assertEqual(rec['session'], 'reconcile')
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['client_order_id']) for o in api.orders],
                         [('SPY', 'sell', '10', 'lab-2026-09-24-open-SPY'), ('SPY', 'sell', '10', 'lab-rec-2026-09-24-1030-SPY')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want'], o.get('exit_leg'))
                          for o in rec['restore_fence']['withheld']],
                         [('GLD', 'buy', '178', 0, 178, None),
                          ('SPY', 'buy', '212', 10, 222, {'side': 'sell', 'qty': '10', 'sleeves': {}, 'unowned': 10.0})])
        journal = live._journal()
        self.assertEqual(journal['fill_book']['pending']['lab-rec-2026-09-24-1030-SPY']['split'], {'credit-spread-equity-filter': 1.0})
        self.assertEqual({k: journal['reconcile_tries']['SPY'][k] for k in ('want', 'n')}, {'want': 0.0, 'n': 1})
        self.assertNotIn('GLD', journal['reconcile_tries'])  # the withheld entry spent no attempt
        self.assertEqual((again['status'], again['orders'], len(api.orders)), ('fenced', [], 2))
        # A journal whose trend already holds 222 (an unfenced session netted the kill into trend's buy before the
        # backup) gives those 10 shares to trend, as develop does: nothing is sold, though the fill book says the killed
        # sleeve holds them.
        (self.dir / 'state.json').unlink()
        live._save({**self.latched_kill({'SPY': 10.0}), 'runs': [{'id': '2026-09-24-open', 'executed': True}],
                    'sleeves': {'trend': {'shares': {'SPY': 222, 'GLD': 178}}}})
        api = FakeAlpaca(positions={'SPY': 10})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            rec = live.run(execute=True, now=self.at(10, 30))
        self.assertEqual((api.orders, rec['status']), ([], 'fenced'))
        self.assertEqual([(o['symbol'], o['qty'], o.get('exit_leg')) for o in rec['restore_fence']['withheld']],
                         [('GLD', '178', None), ('SPY', '212', None)])

    def test_an_exit_that_filled_is_not_sold_again_when_the_ledger_cannot_settle_it(self):
        # The review's C3. The account holds SPY 40; the journal gives trend 15 (it now wants 222); credit-spread-equity-filter was
        # killed at an earlier session and its fill book holds 25. The session sells the 25 no live sleeve holds. The
        # broker fills it at once, but its order list cannot be read, so the fill book never settles the sale. Four
        # reconciles send nothing more: trend's 15 stay.
        class Fills(FakeAlpaca):  # fills at once; the order list (status=all) is unreadable (FakeAlpaca raises)
            def order(self, body):
                super().order(body)
                q = float(body['qty'])
                self.positions[body['symbol']] += q if body['side'] == 'buy' else -q
                return {'status': 'accepted'}

        trend = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)
        journal = self.latched_kill({'SPY': 25.0})
        journal['sleeves'] = {'trend': {'shares': {'SPY': 15}}}
        journal['fill_book']['sleeves']['trend'] = {**journal['fill_book']['sleeves']['credit-spread-equity-filter'], 'qty': {'SPY': 15.0}}
        live._save(journal)
        self.fence()
        api = Fills(positions={'SPY': 40})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[trend]):
            session = live.run(execute=True, now=self.at(10, 5))
            recs = [live.run(execute=True, now=self.at(10, 30 + 6 * i)) for i in range(4)]
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '25')])
        self.assertEqual(api.positions['SPY'], 15)
        spy, = [o for o in session['restore_fence']['withheld'] if o['symbol'] == 'SPY']
        self.assertEqual((spy['side'], spy['qty'], spy['exit_leg']),
                         ('buy', '182', {'side': 'sell', 'qty': '25', 'sleeves': {}, 'unowned': 25.0}))
        self.assertEqual([(r['session'], r['status'], r['orders']) for r in recs], [('reconcile', 'fenced', [])] * 4)
        journal = live._journal()
        self.assertIn('lab-2026-09-24-open-SPY', journal['fill_book']['pending'])  # never settled
        self.assertEqual(journal['fill_book']['sleeves']['credit-spread-equity-filter']['qty']['SPY'], 25.0)  # the book still says 25

    def test_a_fenced_short_is_exited_with_a_buy_never_a_sell(self):
        # The review's C2. The account is short TLT 30: tsmom's 20 and credit-spread-equity-filter's 10. tsmom now wants TLT -85 (an
        # enlarging sale) and QQQ 125; credit-spread-equity-filter is killed (this session, or at an earlier one). Fenced, only the killed
        # sleeve's 10 go out, as a buy to cover, and the enlarging sale waits. The cover does not fill: the reconciler
        # covers again. Alone, a killed short is covered with a buy too.
        tsmom = experiment('tsmom', 'tsmom_ls', ['QQQ', 'TLT'], {'lookback': 28}, 0.3)
        killed = experiment('credit-spread-equity-filter', 'sma_trend', ['TLT'], {'window': 50}, 0.1, 'promoted')
        for when, leg in (('this session', {'sleeves': {'credit-spread-equity-filter': 10.0}, 'unowned': 0.0}),
                          ('at an earlier session', {'sleeves': {}, 'unowned': 10.0})):
            with self.subTest(when), tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
                journal = {'runs': [], 'sleeves': {'tsmom': {'shares': {'TLT': -20}}}}
                if when == 'this session':
                    journal['sleeves']['credit-spread-equity-filter'] = self.killed_sleeve('TLT', -10)
                else:
                    journal['killed'] = {'credit-spread-equity-filter': {'at': '2026-09-22T14:05:00+00:00', 'nav': 0.7, 'peak': 1.0,
                                                          'drawdown': -0.3}}
                live._save(journal)
                self.fence(where=Path(tmp))
                api = ShortingAlpaca(positions={'TLT': -30})
                with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[tsmom, killed]):
                    session = live.run(execute=True, now=self.at(10, 5))
                    rec = live.run(execute=True, now=self.at(10, 30))  # the cover did not fill
                self.assertEqual(session['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
                self.assertEqual(session['sleeves']['tsmom']['shares'], {'QQQ': 125, 'TLT': -85})
                self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('TLT', 'buy', '10')] * 2)
                self.assertEqual(session['orders'][0]['position_effect'], 'buy_to_cover')
                self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want'], o.get('exit_leg'))
                                  for o in session['restore_fence']['withheld']],
                                 [('QQQ', 'buy', '125', 0, 125, None), ('TLT', 'sell', '55', -30, -85, {'side': 'buy', 'qty': '10', **leg})])
                self.assertEqual([(o['symbol'], o['side'], o['exit_leg']['side']) for o in rec['restore_fence']['withheld']
                                  if o.get('exit_leg')], [('TLT', 'sell', 'buy')])
                self.assertEqual(live._journal()['reconcile_tries']['TLT']['want'], -20.0)
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
            live._save({'runs': [], 'sleeves': {'credit-spread-equity-filter': self.killed_sleeve('TLT', -10)}})
            self.fence(where=Path(tmp))
            api = ShortingAlpaca(positions={'TLT': -10})
            with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[killed]):
                report = live.run(execute=True, now=self.at(10, 5))
            self.assertEqual(report['sleeves']['credit-spread-equity-filter']['skipped'], 'killed')
            self.assertEqual(([(o['symbol'], o['side'], o['qty']) for o in api.orders], report['restore_fence']['withheld']),
                             ([('TLT', 'buy', '10')], []))

    def test_a_withheld_entry_is_not_counted_as_held_even_when_the_account_is_in_line(self):
        # The hold record (restore_fence_holds) keeps a withheld increase from counting as held. It belongs to one fence
        # and is dropped once an order for the symbol goes out as planned, or the symbol is neither held nor targeted.
        # #446: an account in line with the targets no longer drops it while a sleeve still holds less than its target.
        # Here an order sent before the backup filled, so the account holds trend's 222 SPY, but the record says the
        # fence withheld trend's increase: no journal holding claims the 222, and they are sold, as the fence sells
        # unclaimed shares whenever a sleeve adds (before, it sold them only when the fill was partial).
        trend = experiment('trend', 'sma_trend', ['SPY', 'GLD'], {'window': 50, 'band': 0.02}, 0.5)
        self.fence()
        fid = live._fence_id(live.restore_fence())
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {'trend': {'shares': {'SPY': 222, 'GLD': 178}}},
                    live.FENCE_HOLDS: {'fence': fid, 'shares': {'SPY': {'trend': 0.0}, 'GLD': {'trend': 0.0}, 'XLE': {'trend': 15.0}}}})
        api = FakeAlpaca(positions={'SPY': 222})  # an order sent before the backup filled: the account is in line on SPY
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[trend]):
            first = live.run(execute=True, now=self.at(10, 30))
            self.assertEqual(live._journal()[live.FENCE_HOLDS], {'fence': fid, 'shares': {'GLD': {'trend': 0.0}, 'SPY': {'trend': 0.0}}})
            api.positions['SPY'] = 200  # the sale has not filled, and 22 shares leave the account (a manual sale)
            second = live.run(execute=True, now=self.at(10, 36))
            journal = live._journal()  # a record another fence left is not this fence's
            journal[live.FENCE_HOLDS] = {'fence': 'another restore', 'shares': {'SPY': {'trend': 0.0}}}
            live._save(journal)
            third = live.run(execute=True, now=self.at(10, 42))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('SPY', 'sell', '222'), ('SPY', 'sell', '200')])
        self.assertEqual([(o['symbol'], o.get('side'), o['qty'], o.get('exit_leg')) for o in first['restore_fence']['withheld']],
                         [('GLD', 'buy', '178', None), ('SPY', None, '0', {'side': 'sell', 'qty': '222', 'sleeves': {}, 'unowned': 222.0})])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o.get('exit_leg')) for o in second['restore_fence']['withheld']],
                         [('GLD', 'buy', '178', None), ('SPY', 'buy', '22', {'side': 'sell', 'qty': '200', 'sleeves': {}, 'unowned': 200.0})])
        # Without this fence's record, trend holds the 200 as develop assumes: none of it is sold as unowned.
        self.assertEqual((third['status'], [(o['symbol'], o['side'], o['qty'], o.get('exit_leg')) for o in third['restore_fence']['withheld']]),
                         ('fenced', [('GLD', 'buy', '178', None), ('SPY', 'buy', '22', None)]))
        self.assertEqual(live._journal()[live.FENCE_HOLDS]['fence'], fid)

    def test_a_latched_crypto_kill_is_sold_while_fenced_when_another_sleeve_buys_the_coin(self):
        exps = [experiment('crypto-x', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.05, 'incubation'),
                experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        runs = {}
        for coins in (0.2, 0.05):  # $20 of BTC (the fake marks at 100), all of it the killed sleeve's; then $5 of dust
            with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp)):
                self.fence(where=Path(tmp))
                live._save(self.latched_kill({'BTC/USD': coins}, kind='crypto'))
                api = FakeAlpaca(positions={'BTCUSD': coins})
                with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                        patch.object(live.data, 'panel', crypto_panel):
                    report = live.run(execute=True, now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
                runs[coins] = (api.orders, report, live._journal())
        orders, report, journal = runs[0.2]
        self.assertEqual(report['sleeves']['crypto-x']['skipped'], 'killed')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in orders], [('BTC/USD', 'sell', '0.2')])  # under the $50 floor
        self.assertEqual([(o['symbol'], o['side'], o['notional'], o['held'], o['want'], o.get('exit_leg'))
                          for o in report['restore_fence']['withheld']],
                         [('BTC/USD', 'buy', '9980.00', 20.0, 10000.0, {'side': 'sell', 'qty': '0.2', 'sleeves': {}, 'unowned': 0.2})])
        self.assertEqual(journal['fill_book']['pending'][orders[0]['client_order_id']]['split'], {'crypto-x': 1.0})
        orders, report, _ = runs[0.05]  # below MIN_CRYPTO_ORDER: no order, the buy withheld without an exit leg
        self.assertEqual((orders, [o.get('exit_leg') for o in report['restore_fence']['withheld']]), ([], [None]))

    def test_the_fenced_exit_is_what_develop_sends_when_no_sleeve_opens_or_adds(self):
        prior = {'killed': 6, 'small': 10, 'flip': 3, 'trend': 5, 'short': -4}
        target = {'small': 4, 'flip': -5, 'trend': 30, 'new': 7}  # killed: no target
        # The journal's sleeves hold the account's 20: the killed sleeve all 6, a smaller target the difference, a flip
        # its long part. An add (trend), an open (new) and a holding on the other side (short) keep what they held.
        size, cuts, unowned, keep = live._fence_exit(20, prior, target)
        self.assertEqual((size, cuts, unowned), (15, {'flip': 3, 'killed': 6, 'small': 6}, 0.0))
        self.assertEqual(keep, {'flip': 0.0, 'killed': 0, 'new': 0, 'short': -4, 'small': 4, 'trend': 5})
        self.assertEqual(live._fence_exit(26, prior, target)[:3], (21, cuts, 6))  # 6 no sleeve holds go too
        self.assertEqual(live._fence_exit(8, prior, target)[0], 3)  # develop nets the shortfall: 8 -> 5
        self.assertEqual(live._fence_exit(0, prior, target)[:3], (0, {}, 0.0))  # nothing held: nothing to sell
        # A short account: the killed sleeve's short (this session, or unowned after an earlier kill) is covered.
        self.assertEqual(live._fence_exit(-30, {'tsmom': -20, 'killed': -10}, {'tsmom': -85})[:3], (10, {'killed': 10}, 0.0))
        self.assertEqual(live._fence_exit(-30, {'tsmom': -20}, {'tsmom': -85})[:3], (10, {}, 10))
        # A long sleeve inside a short account keeps its long (covering the short around it would not sell it), and the
        # short no sleeve claims (the account's -30 against the journal's net -15) is covered.
        self.assertEqual(live._fence_exit(-30, {'tsmom': -20, 'long': 5}, {'tsmom': -85})[:3], (15, {}, 15))
        # Crypto: a mismatch within the tolerance is fees and fill slippage, not a holding.
        self.assertEqual(live._fence_exit(1.005, {'a': 1.0}, {'a': 2.0}, tolerance=0.01)[:3], (0.0, {}, 0.0))
        self.assertEqual(live._fence_exit(1.5, {'a': 1.0}, {'a': 2.0}, tolerance=0.015)[:3], (0.5, {}, 0.5))
        # The split (attribution only): the fill book's over-holders, over at most the whole order.
        journal = {'sleeves': {'trend': {'shares': {'SPY': 30}}, 'small': {'shares': {'SPY': 4}}},
                   'fill_book': {'sleeves': {'killed': {'kind': 'shares', 'qty': {'SPY': 6.0}},
                                             'small': {'kind': 'shares', 'qty': {'SPY': 10.0}},
                                             'trend': {'kind': 'shares', 'qty': {'SPY': 5.0}},
                                             'short': {'kind': 'shares', 'qty': {'SPY': -4.0}},
                                             'coin': {'kind': 'crypto', 'qty': {'SPY': 9.0}}}}}
        self.assertEqual(live._fence_exit_split(journal, 'shares', 'SPY', 20, 12), ({'killed': 0.5, 'small': 0.5},
                                                                                   {'killed': 6.0, 'small': 6.0}))
        self.assertEqual(live._fence_exit_split(journal, 'shares', 'SPY', 20, 24)[0], {'killed': 0.25, 'small': 0.25})
        self.assertEqual(live._fence_exit_split(journal, 'shares', 'QQQ', 20, 5), ({}, {}))

    def test_a_short_is_covered_toward_its_target_but_never_opened_or_enlarged_while_fenced(self):
        for held, want, sent in ((-10, -4, True), (-10, 0, True), (-10, -12, False), (0, -5, False), (10, -5, True), (10, 4, True),
                                 (10, 12, False), (0, 3, False)):
            flipped = 0 if held * want < 0 else want  # the planner goes flat before a flip
            self.assertEqual(live._reduces(held, flipped), sent, (held, want))

    def test_a_flip_goes_flat_while_fenced_in_the_session_and_in_the_reconciler(self):
        # TLT held long 50 with a target of -85 (shortable): the flip's first leg, selling the 50, is an exit and goes out;
        # the short it leads to waits for the next session anyway. QQQ, not held, is an entry and waits.
        exps = [experiment('tsmom', 'tsmom_ls', ['QQQ', 'TLT'], {'lookback': 28}, 0.3)]
        self.fence()
        api = ShortingAlpaca(positions={'TLT': 50})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            session = live.run(execute=True, now=self.at(10, 5))
        self.assertEqual(session['sleeves']['tsmom']['shares'], {'QQQ': 125, 'TLT': -85})
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('TLT', 'sell', '50')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want']) for o in session['restore_fence']['withheld']],
                         [('QQQ', 'buy', '125', 0, 125)])
        # The reconciler, on the same targets from the journal.
        (self.dir / 'state.json').unlink()
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {'tsmom': {'shares': {'TLT': -85, 'QQQ': 125}}}})
        api = ShortingAlpaca(positions={'TLT': 50})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            rec = live.run(execute=True, now=self.at(10, 30))
        self.assertEqual(rec['session'], 'reconcile')
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('TLT', 'sell', '50')])
        self.assertEqual([(o['symbol'], o['side'], o['qty'], o['held'], o['want']) for o in rec['restore_fence']['withheld']],
                         [('QQQ', 'buy', '125', 0, 125)])

    def test_a_crypto_buy_that_adds_to_a_held_coin_is_withheld(self):
        # The journal gives crypto-trend $5,000 of BTC at its mark (the model's coins); the account holds 0.8% more coins
        # than that. The excess is within the fee and slippage tolerance, so it is not sold as unowned.
        last = float(crypto_panel(['BTC/USD'])['close']['BTC/USD'].iloc[-1])
        coins = round(5000 / last * 1.008, 6)
        api = FakeAlpaca(positions={'ETHUSD': 2.0, 'BTCUSD': coins, 'SPY': 10})  # the fake marks the account at 100
        exps = [experiment('crypto-trend', 'crypto_trend', ['BTC/USD'], {'lookback': 28, 'rebalance': 1}, 0.1, 'incubation')]
        live._save({'runs': [], 'sleeves': {'crypto-trend': {'kind': 'crypto', 'notional': {'BTC/USD': 5000.0},
                                                             'marks': {'BTC/USD': last}}}})
        self.fence()
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps), \
                patch.object(live.data, 'panel', crypto_panel):
            report = live.run(execute=True, now=datetime(2026, 9, 25, 0, 15, tzinfo=timezone.utc))
        self.assertEqual([(o['symbol'], o['side'], o['qty']) for o in api.orders], [('ETH/USD', 'sell', '2')])
        self.assertEqual([(o['symbol'], o['side'], o['notional'], o['held'], o['want'], o.get('exit_leg'))
                          for o in report['restore_fence']['withheld']],
                         [('BTC/USD', 'buy', f'{10000 - coins * 100:.2f}', coins * 100, 10000.0, None)])

    def test_no_ai_idea_is_booked_while_fenced_and_a_still_fresh_post_is_booked_after(self):
        from lab.analyst import documents as analyst
        idea = {'venue': 'alpaca', 'bear_case': 'Guidance was already priced in and the stock is extended after the run-up',
                'risk_check': {'verdict': 'approve', 'reason': 'stop wider than 1 ATR; no event in horizon'},
                'invalidation': 'closes below the breakout level', 'id': 'nvda-1', 'symbol': 'NVDA', 'side': 'long',
                'stop_pct': 5, 'horizon_days': 5, 'conviction': 0.8, 'thesis': 'test', 'sources': []}
        api = FillingAlpaca()
        live._save({'runs': [{'id': '2026-09-24-open', 'executed': True}], 'sleeves': {}})
        self.fence()
        at = self.at(10, 30)
        with tempfile.TemporaryDirectory() as d, patch.object(analyst, 'STATE', Path(d)), \
                patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=[]):
            analyst.save('ideas', analyst.validate('ideas', {'items': [idea]}))
            api.clock = at
            fenced = live.run(execute=True, now=at)
            live.clear_restore_fence('owner', 'reconciled by hand in a test', now=at)
            api.clock = at + timedelta(minutes=5)
            after = live.run(execute=True, now=at + timedelta(minutes=5))
        self.assertEqual((fenced['ai_ideas']['fenced'], fenced['ai_ideas']['pending'], fenced['orders']), (['nvda-1'], 0, []))
        self.assertEqual(after['ai_ideas']['opened'], ['nvda-1'])
        self.assertEqual([(o['symbol'], o['side']) for o in api.orders], [('NVDA', 'buy')])

    def test_the_preview_and_the_status_show_the_fence(self):
        api, exps, *_ = self.scenarios()['equity_open']
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            self.assertNotIn('restore_fence', live.status())
            self.fence()
            view = live.preview(now=self.at(3, 0))
            status = live.status()
        self.assertEqual({o['side'] for o in view['orders']}, {'sell'})
        self.assertEqual({(o['symbol'], o['side']) for o in view['restore_fence']['withheld']},
                         {('GLD', 'buy'), ('QQQ', 'sell'), ('SPY', 'buy')})  # QQQ: the plan's sale, replaced by the exit (#446)
        self.assertEqual((status['restore_fence']['fenced'], status['restore_fence']['status']), (True, 'restored'))
        self.assertEqual(api.orders, [])

    def test_an_unreadable_marker_fences_like_a_valid_one(self):
        real = json.dumps(fence_marker())
        cases = {'bad JSON': lambda p: p.write_text('{not json'), 'empty': lambda p: p.write_bytes(b''),
                 'another schema': lambda p: p.write_text(json.dumps({**fence_marker(), 'schema': 'restore-fence/v0'})),
                 'a list': lambda p: p.write_text('[]'),
                 'too large': lambda p: p.write_bytes(real.encode() + b' ' * live.RESTORE_FENCE_MAX),
                 'a directory': lambda p: p.mkdir(),
                 'a link to a valid marker': lambda p: (p.with_name('real.json').write_text(real), p.symlink_to(p.with_name('real.json'))),
                 'a dangling link': lambda p: p.symlink_to(p.with_name('nowhere.json'))}
        if hasattr(os, 'mkfifo'):
            cases['a fifo'] = lambda p: os.mkfifo(p)  # opened without blocking, never read
        for label, plant in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                plant(Path(tmp) / 'restore-fence.json')
                fence = live.restore_fence(Path(tmp))
                self.assertTrue(fence['fenced'])
                self.assertTrue(fence['error'])
                self.assertIn('restore fence marker', fence['reason'])
        self.assertIsNone(live.restore_fence(self.dir / 'missing'))  # no state dir at all: nothing to fence
        (self.dir / 'restore-fence.json').write_text('{not json')
        api, exps, now, *_ = self.scenarios()['equity_open']
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        self.assertEqual({o['side'] for o in api.orders}, {'sell'})
        self.assertEqual({o['symbol'] for o in report['restore_fence']['withheld']}, {'GLD', 'QQQ', 'SPY'})
        self.assertEqual(report['restore_fence']['error'], 'is not JSON (JSONDecodeError)')

    # -- the reconciliation

    def test_a_matching_broker_clears_the_fence_read_only_and_entries_resume(self):
        self.fence()
        self.journal({'SPY': 3, 'BTC/USD': 0.1})
        before = (self.dir / 'state.json').read_bytes()
        broker = Broker([pos('SPY', 3, 500.0), pos('BTCUSD', 0.09975, 60000.0, crypto=True)])  # 25 bp fee taken in coins
        out = live.reconcile_restore(broker, now=self.at(9, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))
        self.assertEqual({r['symbol']: r['ok'] for r in out['positions']}, {'SPY': True, 'BTC/USD': True})
        self.assertFalse((self.dir / 'restore-fence.json').exists())
        self.assertEqual([r['status'] for r in self.log()], ['cleared'])
        self.assertEqual((self.dir / 'state.json').read_bytes(), before)  # the journal is read, never written
        self.assertEqual(broker.calls[:2], ['/v2/positions', f'/v2/orders?status=open&limit={live.RESTORE_OPEN_ORDERS}&nested=false'])
        history = parse_qs(urlparse(broker.calls[2]).query)  # the order history since the backup, oldest first
        self.assertEqual(history, {'status': ['all'], 'after': ['2026-09-23T06:15:00+00:00'], 'direction': ['asc'],
                                   'limit': [str(live.RESTORE_ORDER_PAGE)], 'nested': ['false']})
        self.assertEqual(len(broker.calls), 3)
        self.assertEqual(out['orders_since_backup']['read'], 0)
        api, exps, now, *_ = self.scenarios()['equity_open']
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        self.assertNotIn('restore_fence', report)
        self.assertEqual({o['symbol'] for o in api.orders if o['side'] == 'buy'}, {'GLD', 'SPY'})

    def test_any_mismatch_keeps_the_fence_and_says_why(self):
        lab_open = {'client_order_id': 'lab-2026-09-24-open-GLD', 'symbol': 'GLD'}
        cases = {
            'a position the journal does not hold': ({'SPY': 10}, Broker([pos('SPY', 12, 500.0)]), 'SPY: the broker holds 12, the restored journal 10'),
            'a position the broker no longer holds': ({'SPY': 10, 'GLD': 4}, Broker([pos('SPY', 10, 500.0)]), 'GLD: the broker holds 0'),
            'a short where the journal is long': ({'SPY': 10}, Broker([pos('SPY', -10, 500.0)]), 'SPY: the broker holds -10'),
            'a symbol only the broker holds': ({'SPY': 10}, Broker([pos('SPY', 10, 500.0), pos('NVDA', 40, 180.0)]),
                                               'NVDA: the broker holds 40, the restored journal 0'),
            'a coin beyond the fee tolerance': ({'BTC/USD': 0.1}, Broker([pos('BTCUSD', 0.098, 60000.0, crypto=True)]), 'BTC/USD'),
            'an open order the journal never sent': ({'SPY': 10}, Broker([pos('SPY', 10, 500.0)], [lab_open]),
                                                     'open at the broker but not in the restored journal: lab-2026-09-24-open-GLD (GLD)'),
            'a manual open order': ({'SPY': 10}, Broker([pos('SPY', 10, 500.0)], [{'client_order_id': 'manual-1', 'symbol': 'QQQ'}]),
                                    'manual-1 (QQQ)'),
        }
        for label, (holdings, broker, why) in cases.items():
            with self.subTest(label):
                self.fence()
                self.journal(holdings)
                out = live.reconcile_restore(broker, now=self.at(9, 0))
                self.assertEqual(out['status'], 'fenced')
                self.assertTrue(any(why in p for p in out['problems']), out['problems'])
                self.assertTrue((self.dir / 'restore-fence.json').exists())
                self.assertEqual(self.log()[-1]['problems'], out['problems'])
        self.assertEqual({r['status'] for r in self.log()}, {'fenced'})

    def test_a_round_trip_after_the_backup_keeps_the_fence_and_names_its_orders(self):
        # The bot ran after the backup (2026-09-23 06:30): it bought NVDA and sold it again, so the positions are where the
        # restored journal left them, but its run (and any kill it latched) is not in the journal. The fence stays.
        def order(cid, symbol, side, qty, price, at, status='filled'):
            return {'client_order_id': cid, 'symbol': symbol, 'side': side, 'qty': str(qty), 'notional': None, 'status': status,
                    'filled_qty': str(qty) if status == 'filled' else '0', 'filled_avg_price': str(price), 'submitted_at': at}
        history = [
            order('lab-2026-09-23-crypto-0010-BTCUSD', 'BTC/USD', 'buy', 0.1, 60000, '2026-09-23T00:10:05Z'),  # before: not asked for
            order('lab-2026-09-23-open-XLE', 'XLE', 'buy', 5, 90, '2026-09-23T06:25:00Z'),      # in the margin, in runs[].orders
            order('lab-stop-202609230700-trend-SPY', 'SPY', 'sell', 2, 500, '2026-09-23T07:00:00Z'),  # settled in the journal
            order('lab-2026-09-23-open-NVDA', 'NVDA', 'buy', 50, 180, '2026-09-23T14:00:00Z'),
            order('lab-rec-2026-09-23-1100-NVDA', 'NVDA', 'sell', 50, 150, '2026-09-23T15:00:00Z'),
            order('probe-equity-1790000000', 'SPY', 'buy', 1, 500, '2026-09-23T15:30:00Z'),
            order('4f1c2a9e-7b1d-4c0e-9a55-2d6f3c8b1e07', 'QQQ', 'sell', 3, 450, '2026-09-23T16:00:00Z', 'canceled'),
        ]
        self.fence()
        self.journal({'SPY': 10}, runs=[{'id': '2026-09-23-open', 'orders': [{'client_order_id': 'lab-2026-09-23-open-XLE'}]}],
                     settled=[{'order': 'lab-stop-202609230700-trend-SPY', 'symbol': 'SPY', 'status': 'filled'}])
        broker = Broker([pos('SPY', 10, 500.0)], orders=history)
        out = live.reconcile_restore(broker, now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertEqual(out['problems'], [
            'a bot order since the backup that the restored journal does not know: lab-2026-09-23-open-NVDA (buy 50 NVDA, '
            'filled, filled 50, submitted 2026-09-23T14:00:00Z)',
            'a bot order since the backup that the restored journal does not know: lab-rec-2026-09-23-1100-NVDA (sell 50 NVDA, '
            'filled, filled 50, submitted 2026-09-23T15:00:00Z)'])
        seen = out['orders_since_backup']
        self.assertEqual((seen['since'], seen['read'], seen['bot_known'], seen['bot_unknown_count']),
                         ('2026-09-23T06:15:00+00:00', 7, 2, 2))
        self.assertEqual([o['client_order_id'] for o in seen['not_bot']],  # listed for the owner, not judged
                         ['probe-equity-1790000000', '4f1c2a9e-7b1d-4c0e-9a55-2d6f3c8b1e07'])
        self.assertEqual({r['symbol']: r['ok'] for r in out['positions']}, {'SPY': True})  # the positions alone would clear
        self.assertTrue((self.dir / 'restore-fence.json').exists())
        self.assertEqual(self.log()[-1]['orders_since_backup'], seen)
        # Without the bot's own round trip, the same history (the probe and the manual order included) clears.
        broker = Broker([pos('SPY', 10, 500.0)], orders=[o for o in history if 'NVDA' not in o['client_order_id']])
        self.assertEqual(live.reconcile_restore(broker, now=self.at(11, 0))['status'], 'cleared')

    def test_crypto_on_a_demo_venue_is_read_there_and_its_unbooked_balance_is_a_note(self):
        # The 2026-10-30 GCP restore: CRYPTO_VENUE=bybit, so the crypto the journal holds is on Bybit and Alpaca has none.
        # Reading Alpaca alone listed every coin as a problem. The 00:10 CRV sell filled on Bybit while the journal still
        # waited on it; Bybit also holds the demo account's own ETH and BTC, which the journal never booked: a note, not
        # a problem, and never in the books.
        crv = 'lab-2026-09-24-crypto-0010-CRVUSD'
        pending = {crv: {'symbol': 'CRV/USD', 'side': 'sell', 'kind': 'crypto', 'submitted_at': '2026-09-24T00:10:05+00:00',
                         'split': {'crypto': 1.0}, 'order_id': 'v1', 'ref_price': None, 'submit_error': None}}
        self.fence()
        self.journal({}, pending, books={'trend': {'kind': 'shares', 'qty': {'SPY': 3}},
                                         'crypto': {'kind': 'crypto', 'qty': {'ETH/USD': 0.5, 'BAT/USD': 200.0, 'CRV/USD': 100.0}}})
        before = (self.dir / 'state.json').read_bytes()
        alpaca = Broker([pos('SPY', 3, 500.0)])
        bybit = Broker([dict(pos('ETHUSD', 1.39, 4000.0, crypto=True), venue='bybit'),
                        dict(pos('BATUSD', 200.0, 0.2, crypto=True), venue='bybit'),
                        dict(pos('BTCUSD', 0.87, 60000.0, crypto=True), venue='bybit')],
                       orders=[{'client_order_id': crv, 'id': 'v1', 'symbol': 'CRV/USD', 'side': 'sell', 'qty': '100',
                                'status': 'filled', 'filled_qty': '100', 'filled_avg_price': '0.5',
                                'submitted_at': '2026-09-24T00:10:05Z', 'venue': 'bybit'}])
        bybit.get = (lambda read: lambda path: [] if path.startswith('/v2/account/activities') else read(path))(bybit.get)
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(alpaca, now=self.at(11, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))
        self.assertEqual({r['symbol']: r['ok'] for r in out['positions']},
                         {'SPY': True, 'ETH/USD': True, 'BAT/USD': True, 'BTC/USD': True})
        self.assertEqual([(u['symbol'], u['venue'], round(u['qty'], 6), round(u['usd'], 2)) for u in out['unbooked_venue_balance']],
                         [('BTC/USD', 'bybit', 0.87, 52200.0), ('ETH/USD', 'bybit', 0.89, 3560.0)])
        self.assertEqual(self.log()[-1]['unbooked_venue_balance'], out['unbooked_venue_balance'])
        self.assertEqual((self.dir / 'state.json').read_bytes(), before)  # never folded into the books
        # A venue shortfall (a coin the journal holds that Bybit lacks) is still a problem.
        self.fence()
        bybit.positions = bybit.positions[1:]
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(alpaca, now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertEqual(out['problems'], ['ETH/USD: the broker holds 0, the restored journal 0.5'])
        # Crypto still on Alpaca as well as on the venue counts toward the broker and is never excused as unbooked.
        self.fence()
        alpaca.positions.append(pos('BATUSD', 200.0, 0.2, crypto=True))
        bybit.positions.insert(0, dict(pos('ETHUSD', 0.5, 4000.0, crypto=True), venue='bybit'))
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(alpaca, now=self.at(11, 0))
        self.assertEqual(out['problems'], ['BAT/USD: the broker holds 400, the restored journal 200'])

    def test_the_venue_order_history_is_read_at_the_venue_with_hashed_ids_mapped(self):
        # A restore rolls back the venue's local order book with the journal, so the history since the backup comes from
        # the venue itself. A journal id too long for Bybit was sent as its hash and reads back as the journal's id.
        from types import SimpleNamespace
        from lab.venues import make_client_id
        stop = 'lab-stop-202609240010-crypto-RENDERUSD'  # 38 characters: Bybit takes at most 36
        hashed = make_client_id(stop, None, 36)
        self.assertNotEqual(hashed, stop)
        pending = {stop: {'symbol': 'RENDER/USD', 'side': 'sell', 'kind': 'crypto', 'submitted_at': '2026-09-24T00:10:05+00:00',
                          'split': {'crypto': 1.0}, 'order_id': 'v2', 'ref_price': None, 'submit_error': None}}
        def row(cid, symbol, qty):
            return {'client_order_id': cid, 'id': cid[-4:], 'symbol': symbol, 'side': 'sell', 'qty': str(qty), 'notional': None,
                    'status': 'filled', 'filled_qty': str(qty), 'filled_avg_price': '5', 'submitted_at': '2026-09-24T00:10:05Z'}
        at_venue = [row(hashed, 'RENDER/USD', 40)]
        bybit = Broker([dict(pos('BATUSD', 200.0, 0.2, crypto=True), venue='bybit')])  # its local order book: rolled back, empty
        bybit.venue = SimpleNamespace(orders_since=lambda since: list(at_venue))
        bybit.venue_client_id = lambda cid: make_client_id(cid, None, 36)
        bybit._order_row = lambda o: o
        bybit.get = (lambda read: lambda path: [] if path.startswith('/v2/account/activities') else read(path))(bybit.get)
        self.fence()
        self.journal({}, pending, books={'crypto': {'kind': 'crypto', 'qty': {'BAT/USD': 200.0, 'RENDER/USD': 40.0}}})
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))
        # A bot sell on Bybit after the backup that the restored journal never sent: named, though no local record has it.
        at_venue.append(row('lab-2026-09-24-crypto-0010-XTZUSD', 'XTZ/USD', 30))
        self.fence()
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertTrue(any('lab-2026-09-24-crypto-0010-XTZUSD' in p for p in out['problems']), out['problems'])
        # An unreadable or full venue history compares nothing: the fence stays.
        bybit.venue.orders_since = lambda since: (_ for _ in ()).throw(ValueError('50 bybit orders fill the page'))
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertTrue(any(p.startswith('broker read failed') for p in out['problems']), out['problems'])
        # An OKX-style hashed bot id (letters and digits: no dash) after the backup is still the bot's, and unknown.
        bybit.venue.orders_since = lambda since: list(at_venue)
        at_venue[1:] = [row('lab' + 'a' * 29, 'XTZ/USD', 30)]
        self.fence()
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertTrue(any('lab-' + 'a' * 29 in p for p in out['problems']), out['problems'])
        # A backup older than the venue lists orders for: nothing is compared, the fence stays.
        at_venue[1:] = []
        self.fence()
        old = self.at(11, 0) + live.RESTORE_ORDER_MARGIN - timedelta(days=7)
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            self.assertEqual(live.reconcile_restore(Broker(), now=self.at(11, 0))['status'], 'cleared')  # a recent backup
            self.fence({**fence_marker(), 'backup': {**fence_marker()['backup'], 'created_at': old.isoformat()}})
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertTrue(any('older than 6 days' in p for p in out['problems']), out['problems'])

    def _pre_2263_bybit(self, stop, filled_ids=()):
        """The real venue broker over a Bybit-rule venue whose order book is as the broker wrote it before #2263: the
        hash of a 43-character stop id and no ``seed``, so its order rows report the hash (#2425). ``filled_ids``:
        more desk ids the venue holds a filled sell for, under the venue's form of each."""
        from lab.venues import Order, make_client_id
        from lab.venues.broker_shape import VenueBroker
        from lab.venues.ccxt_venue import CLIENT_ID
        from tests.test_venue_broker import FakeSpotVenue
        venue = FakeSpotVenue()
        venue.held = {}
        venue.client_id = lambda seed=None: make_client_id(seed, *CLIENT_ID['bybit'])
        at = '2026-09-24T00:10:05+00:00'
        rows = []
        for i, cid in enumerate((stop, *filled_ids)):
            hashed = venue.client_id(cid)
            rows.append({'client_order_id': hashed, 'symbol': 'ETH/USDT', 'at': at, 'order_id': f'o{i}'})
            venue.orders[hashed] = Order(id=f'o{i}', client_id=hashed, symbol='ETH/USDT', side='sell', status='filled',
                                         qty=1.0, filled_qty=1.0, avg_price=3_000.0, type='market', ts=at)
        (self.dir / 'venue_orders.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows))
        venue.orders_since = lambda since: list(venue.orders.values())
        pending = {stop: {'symbol': 'ETH/USD', 'side': 'sell', 'kind': 'crypto', 'submitted_at': at, 'split': {'crypto': 1.0},
                          'order_id': 'o0', 'ref_price': None, 'submit_error': None}}
        self.fence()
        self.journal({}, pending, books={'crypto': {'kind': 'crypto', 'qty': {'ETH/USD': 1.0}}})
        return VenueBroker(venue, self.dir)

    def test_a_pre_2263_hashed_bybit_stop_reads_as_the_journals_own(self):
        # #2425: the 2026-11-08 ETH stop's id is 43 characters, over Bybit's 36, so the venue holds its hash and the
        # pre-#2263 order book kept no seed. After a restore the venue's row reports the hash; the restore check reads it
        # as the journal's stop (the venue broker's own mapping), settles it on the copy and clears.
        stop = 'lab-stop-20260924T0010Z-crypto-trend-ETHUSD'
        bybit = self._pre_2263_bybit(stop)
        self.assertNotEqual(bybit.venue_client_id(stop), stop)
        self.assertEqual(bybit.get('/v2/orders?status=all&after=2026-09-23T00:00:00Z')[0]['client_order_id'],
                         bybit.venue_client_id(stop))  # the row itself reports the hash
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))
        seen = out['orders_since_backup']
        self.assertEqual((seen['bot_known'], seen['bot_unknown_count']), (1, 0))

    def test_a_hashed_bybit_order_the_journal_never_sent_is_still_flagged(self):
        # The mapping only names the desk ids the restored journal knows: a hashed bot order it never sent (a run after
        # the backup) stays an unknown bot order and the fence stays up.
        stop, later = 'lab-stop-20260924T0010Z-crypto-trend-ETHUSD', 'lab-stop-20260924T0400Z-crypto-trend-ETHUSD'
        bybit = self._pre_2263_bybit(stop, filled_ids=(later,))
        with patch.object(live, 'CRYPTO_VENUE', 'bybit'), patch.object(live, 'crypto_api', lambda api, venue=None, state_dir=None: bybit):
            out = live.reconcile_restore(Broker(), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        hashed = bybit.venue_client_id(later)
        self.assertEqual([p for p in out['problems'] if 'does not know' in p],
                         [f'a bot order since the backup that the restored journal does not know: {hashed} (sell 1.0 ETH/USD, '
                          'filled, filled 1.0, submitted 2026-09-24T00:10:05+00:00)'])
        seen = out['orders_since_backup']
        self.assertEqual((seen['bot_known'], seen['bot_unknown_count']), (1, 1))

    def test_the_orders_the_journal_waits_on_settle_on_a_copy_from_the_order_list(self):
        pending = {'lab-2026-09-24-open-SPY': {'symbol': 'SPY', 'side': 'buy', 'kind': 'shares', 'submitted_at': '2026-09-24T14:05:00+00:00',
                                               'split': {'trend': 1.0}, 'order_id': 'o1', 'ref_price': None, 'submit_error': None}}
        filled = [{'client_order_id': 'lab-2026-09-24-open-SPY', 'id': 'o1', 'symbol': 'SPY', 'status': 'filled',
                   'filled_qty': '5', 'filled_avg_price': '500'}]
        self.fence()
        self.journal({'SPY': 10}, pending)
        before = (self.dir / 'state.json').read_bytes()
        out = live.reconcile_restore(Broker([pos('SPY', 15, 500.0)], orders=filled), now=self.at(11, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))
        self.assertEqual((self.dir / 'state.json').read_bytes(), before)  # settled on the copy only
        # The same journal when the order list does not have the order: it stays unknown, and the fence stays.
        self.fence()
        out = live.reconcile_restore(Broker([pos('SPY', 15, 500.0)]), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertTrue(any('waits on lab-2026-09-24-open-SPY' in p for p in out['problems']), out['problems'])
        self.assertTrue(any(p.startswith('SPY: the broker holds 15, the restored journal 10') for p in out['problems']))
        # ... and while it is still working at the broker, a known open order is fine but its fill is not booked yet.
        out = live.reconcile_restore(Broker([pos('SPY', 10, 500.0)], [{'client_order_id': 'lab-2026-09-24-open-SPY', 'symbol': 'SPY'}],
                                            orders=[{**filled[0], 'status': 'new', 'filled_qty': '0'}]), now=self.at(11, 0))
        self.assertEqual((out['status'], out['problems']), ('cleared', []))

    def test_holdings_seeded_from_the_account_after_the_restore_are_not_evidence(self):
        books = {'new': {'kind': 'shares', 'qty': {'SPY': 10}, 'seeded': True, 'inception': '2026-09-24T14:05:00+00:00'},
                 'old': {'kind': 'shares', 'qty': {'GLD': 4}, 'seeded': True, 'inception': '2026-09-01T14:05:00+00:00'}}
        self.fence()
        self.journal({}, books=books)
        out = live.reconcile_restore(Broker([pos('SPY', 10, 500.0), pos('GLD', 4, 200.0)]), now=self.at(11, 0))
        self.assertEqual(out['status'], 'fenced')
        self.assertEqual(len(out['problems']), 1)
        self.assertIn("sleeve new's holdings were seeded from the account", out['problems'][0])

    def test_the_reconciliation_fails_closed(self):
        now = self.at(9, 0)
        rewrite = lambda path: (self.dir / 'state.json').write_text(json.dumps({'runs': [{'id': 'x'}], 'sleeves': {}}))
        replace = lambda path: self.fence(fence_marker(fenced_at='2026-09-24T12:30:00+00:00'))
        cases = {
            'an unfinished restore': (fence_marker('restoring'), Broker([pos('SPY', 3, 500.0)]), 'did not finish'),
            'an unreadable marker': ('{not json', Broker([pos('SPY', 3, 500.0)]), 'only the owner can clear it'),
            'a failed broker read': (None, Broker([pos('SPY', 3, 500.0)], fail='/v2/orders'),
                                     'broker read failed (TimeoutError: The read operation timed out): nothing is compared'),
            'a full page of open orders': (None, Broker([pos('SPY', 3, 500.0)], [{'client_order_id': f'lab-{i}', 'symbol': 'SPY'}
                                                                               for i in range(live.RESTORE_OPEN_ORDERS)]), 'fill the page'),
            'a failed order-history read': (None, Broker([pos('SPY', 3, 500.0)], fail='/v2/orders?status=all'),
                                            'broker read failed (TimeoutError: The read operation timed out)'),
            'a full page of order history': (None, Broker([pos('SPY', 3, 500.0)], orders=[
                {'client_order_id': f'probe-equity-{i}', 'symbol': 'SPY'} for i in range(live.RESTORE_ORDER_PAGE)]),
                'orders since the backup fill the page'),
            'no backup time in the fence': ({**fence_marker(), 'backup': {**fence_marker()['backup'], 'created_at': None}},
                                            Broker([pos('SPY', 3, 500.0)]), 'does not say when the backup was taken'),
            'an unreadable backup time': ({**fence_marker(), 'backup': {**fence_marker()['backup'], 'created_at': 'last night'}},
                                          Broker([pos('SPY', 3, 500.0)]), "backup.created_at 'last night'"),
            'no broker keys': (None, Broker(configured=False), 'strategy keys are not set'),
            'a journal written while it runs': (None, Broker([pos('SPY', 3, 500.0)], on_read=rewrite), 'state.json changed'),
            'a new restore while it runs': (None, Broker([pos('SPY', 3, 500.0)], on_read=replace), 'the fence marker changed'),
        }
        for label, (marker, broker, why) in cases.items():
            with self.subTest(label):
                if isinstance(marker, str):
                    (self.dir / 'restore-fence.json').write_text(marker)
                else:
                    self.fence(marker)
                self.journal({'SPY': 3})
                out = live.reconcile_restore(broker, now=now)
                self.assertEqual(out['status'], 'fenced')
                self.assertTrue(any(why in p for p in out['problems']), out['problems'])
                self.assertTrue((self.dir / 'restore-fence.json').exists())
        with self.subTest('no journal'):
            self.fence()
            (self.dir / 'state.json').unlink()
            out = live.reconcile_restore(Broker([pos('SPY', 3, 500.0)]), now=now)
            self.assertEqual(out['problems'], ['no state.json: there is no restored journal to reconcile'])
        with self.subTest('no record, no clear'):
            self.journal({'SPY': 3})
            (self.dir / 'restore-fence.jsonl').unlink()
            (self.dir / 'restore-fence.jsonl').mkdir()
            with self.assertRaises(OSError):
                live.reconcile_restore(Broker([pos('SPY', 3, 500.0)]), now=now)
            self.assertTrue((self.dir / 'restore-fence.json').exists())
        (self.dir / 'restore-fence.jsonl').rmdir()
        (self.dir / 'restore-fence.json').unlink()
        self.assertEqual(live.reconcile_restore(Broker(), now=now)['status'], 'not_fenced')
        self.assertFalse((self.dir / 'restore-fence.jsonl').exists())

    def test_the_owner_clears_any_fence_with_a_recorded_reason(self):
        self.fence()
        with self.assertRaises(ValueError):
            live.clear_restore_fence('owner', '  ')
        self.assertTrue((self.dir / 'restore-fence.json').exists())
        (self.dir / 'restore-fence.json').write_text('{not json')
        out = live.clear_restore_fence('owner', 'compared the kill list with the alerts by hand', now=self.at(9, 0))
        self.assertEqual((out['status'], out['owner']), ('owner_cleared', 'owner'))
        self.assertFalse((self.dir / 'restore-fence.json').exists())
        target = self.dir / 'elsewhere.json'
        target.write_text(json.dumps(fence_marker()))
        (self.dir / 'restore-fence.json').symlink_to(target)
        live.clear_restore_fence('owner', 'a link at the marker', now=self.at(9, 0))
        self.assertTrue(target.exists())  # the link goes, never what it points to
        (self.dir / 'restore-fence.json').mkdir()
        with self.assertRaisesRegex(ValueError, 'is a directory'):
            live.clear_restore_fence('owner', 'a directory', now=self.at(9, 0))
        self.assertEqual([(r['status'], r['reason'], r['fence']['error']) for r in self.log()],
                         [('owner_cleared', 'compared the kill list with the alerts by hand', 'is not JSON (JSONDecodeError)'),
                          ('owner_cleared', 'a link at the marker', 'cannot be opened (OSError)')])
        self.assertEqual(live.clear_restore_fence('owner', 'nothing there', state_dir=self.dir / 'missing')['status'], 'not_fenced')

    def test_an_owner_clear_that_cannot_be_recorded_leaves_the_fence(self):
        self.fence()
        (self.dir / 'restore-fence.jsonl').mkdir()  # the record cannot be appended
        with self.assertRaises(OSError):
            live.clear_restore_fence('owner', 'checked by hand', now=self.at(9, 0))
        self.assertEqual(live.restore_fence()['status'], 'restored')  # still fenced: nothing is cleared unrecorded

    def test_the_fence_cli(self):
        from lab import __main__ as cli
        d = str(self.dir)
        with patch.object(live, 'Alpaca', return_value=Broker(configured=False)):
            # No journal in the directory: a wrong --dir is an error, never "no fence" (and nothing is changed).
            self.fence()
            for action in (['status'], ['reconcile'], ['clear', '--owner', 'owner', '--reason', 'x']):
                with self.subTest(action), patch('sys.stdout', new_callable=io.StringIO) as out, \
                        patch('sys.stderr', new_callable=io.StringIO) as err:
                    self.assertEqual(cli.main(['fence', *action, '--dir', d]), 3)
                    self.assertIn(f'no state.json in {d}: wrong --dir?', err.getvalue())
                    self.assertEqual(json.loads(out.getvalue())['status'], 'no_journal')
            self.assertTrue((self.dir / 'restore-fence.json').exists())
            self.assertEqual(self.log(), [])
            self.journal({})
            with patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
                self.assertEqual(cli.main(['fence', 'reconcile', '--dir', str(self.dir / 'missing')]), 3)
            with patch('sys.stdout', new_callable=io.StringIO) as out:
                self.assertEqual(cli.main(['fence', 'status', '--dir', d]), 0)
                self.assertEqual(cli.main(['fence', 'reconcile', '--dir', d]), 1)
            self.assertIn('strategy keys are not set', out.getvalue())
            with patch('sys.stderr', new_callable=io.StringIO) as err:
                self.assertEqual(cli.main(['fence', 'clear', '--dir', d]), 2)
            self.assertIn('needs the owner and a reason', err.getvalue())
            with patch('sys.stdout', new_callable=io.StringIO):
                self.assertEqual(cli.main(['fence', 'clear', '--dir', d, '--owner', 'owner', '--reason', 'checked by hand']), 0)
        self.assertFalse((self.dir / 'restore-fence.json').exists())
        self.assertEqual([r['status'] for r in self.log()], ['fenced', 'owner_cleared'])
        with patch('sys.stdout', new_callable=io.StringIO) as out:
            self.assertEqual(cli.main(['fence', 'status', '--dir', d]), 0)
        self.assertEqual(json.loads(out.getvalue())['fenced'], False)

    def test_the_fence_cli_finds_the_volume_the_way_the_service_does(self):
        # In a shell on the service only the service process has LAB_LIVE_DIR (terminal/scheduler.py sets it from
        # DESK_DATA_DIR, default /app/outputs/trading-desk/data): the CLI must find the volume's lab-live the same way,
        # never lab.trading.live's development default.
        from lab import __main__ as cli
        from lab.core import backup
        vol = self.dir / 'volume'
        (vol / 'lab-live').mkdir(parents=True)
        self.fence(where=vol / 'lab-live')
        (vol / 'lab-live' / 'state.json').write_text(json.dumps({'runs': [], 'sleeves': {}}))
        other = self.dir / 'elsewhere'
        other.mkdir()

        def status(env: dict, data=vol):
            keep = {k: v for k, v in os.environ.items() if k not in ('LAB_LIVE_DIR', 'DESK_DATA_DIR')}
            with patch.dict(os.environ, {**keep, **env}, clear=True), patch.object(backup, 'DATA', data), \
                    patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', new_callable=io.StringIO):
                code = cli.main(['fence', 'status'])
            return code, json.loads(out.getvalue())

        self.assertEqual(cli.fence_dir('x/y'), Path('x/y'))
        code, out = status({})  # neither variable: lab.core.backup.DATA (the volume's mount) / lab-live
        self.assertEqual((code, out['fenced'], out['path']), (0, True, str(vol / 'lab-live' / 'restore-fence.json')))
        code, out = status({'DESK_DATA_DIR': str(vol)}, data=other)
        self.assertEqual((code, out['fenced']), (0, True))
        code, out = status({'LAB_LIVE_DIR': str(vol / 'lab-live'), 'DESK_DATA_DIR': str(other)}, data=other)
        self.assertEqual((code, out['fenced']), (0, True))
        code, out = status({'DESK_DATA_DIR': str(other)})  # the wrong volume: an error, not "not fenced"
        self.assertEqual((code, out['status'], out['dir']), (3, 'no_journal', str(other / 'lab-live')))


class OrderReceipt(unittest.TestCase):
    """The receipt on every order row (``checks``, ``order_checks``): one line per control in CHECKS_LADDER order with
    ``passed`` / ``withheld`` / ``unchecked`` / ``n/a``, on sent, withheld, planned-not-sent and held orders alike.
    Borrows the RestoreFence scenarios and state dir; the fence tests themselves run only in their own class."""
    setUp, tearDown, at, fence, scenarios, play = (RestoreFence.setUp, RestoreFence.tearDown, RestoreFence.at,
                                                   RestoreFence.fence, RestoreFence.scenarios, RestoreFence.play)

    @staticmethod
    def ladder(checks):
        return [(r['name'], r['status']) for r in checks['ladder']]

    def test_a_sent_order_without_a_fence_passes_every_rung_it_reaches(self):
        api, (report,), _ = self.play('equity_open')
        self.assertTrue(report['orders'])
        for o in report['orders']:
            c = o['checks']
            self.assertEqual([r['name'] for r in c['ladder']], list(live.CHECKS_LADDER))
            self.assertEqual(self.ladder(c), [('switch', 'passed'), ('sleeve_kill', 'passed'), ('restore_fence', 'passed'),
                                              ('daily_loss', 'unchecked'), ('ceiling', 'n/a'), ('allocation_cap', 'passed'),
                                              ('stale_quote', 'n/a'), ('price_mismatch', 'n/a')])
            self.assertEqual((c['passed'], c['of']), (4, 5))  # the fake account has no prior close: not evidence, not a pass
            self.assertEqual(c['ladder'][4]['detail'], 'MAX_ORDER_NOTIONAL_USD=off')  # the suite runs with the ceiling off
            self.assertEqual(c['ladder'][3]['detail'], 'no prior close to measure against: last_equity not read')
        self.assertTrue(all('checks' not in o for o in DEVELOP_ORDERS['equity_open']))  # the broker never sees it
        import os
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '1000000'}):  # on, above every order the scenario builds
            api, (report,), _ = self.play('equity_open')
        rungs = {o['symbol']: o['checks']['ladder'][4] for o in report['orders']}
        self.assertEqual(rungs['GLD'], {'name': 'ceiling', 'status': 'passed',
                                        'detail': 'under the $1,000,000 per-order ceiling (MAX_ORDER_NOTIONAL_USD)'})
        self.assertEqual(rungs['XYZ'], {'name': 'ceiling', 'status': 'unchecked',  # an unowned position's exit has no decision price
                                        'detail': 'unpriced order: the $1,000,000 ceiling could not be applied'})
        self.assertEqual({(o['checks']['passed'], o['checks']['of']) for o in report['orders']}, {(5, 6), (4, 6)})
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '25000'}), patch('lab.core.activity.log'):  # the scenario's largest order is over it
            api, (report,), _ = self.play('equity_open')
        held = [o for o in report['orders'] if o['checks']['ladder'][4]['status'] == 'withheld']
        self.assertTrue(held)
        self.assertTrue(all(o['result'].startswith('withheld: $') and o['checks']['ladder'][5]['detail'] == 'not reached' for o in held))

    def test_a_read_prior_close_inside_the_limit_passes_the_daily_loss_rung(self):
        api, exps, now, *_ = self.scenarios()['equity_open']
        api.account = {'equity': '100000', 'last_equity': '101000'}  # down 0.99%
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        c = report['orders'][0]['checks']
        self.assertEqual((c['passed'], c['of']), (5, 5))
        self.assertEqual(c['ladder'][3], {'name': 'daily_loss', 'status': 'passed', 'detail': '-0.99% on the prior close (limit -3.00%)'})

    def test_a_withheld_order_names_the_rung_that_held_it_and_the_rest_is_not_reached(self):
        api, exps, now, *_ = self.scenarios()['equity_open']
        api.account = {'equity': '100000', 'last_equity': '103100'}  # tripped
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        withheld = {o['symbol']: o['checks'] for o in report['restore_fence']['withheld']}
        self.assertEqual(self.ladder(withheld['GLD']), [('switch', 'passed'), ('sleeve_kill', 'passed'), ('restore_fence', 'passed'),
                                                        ('daily_loss', 'withheld'), ('ceiling', 'n/a'), ('allocation_cap', 'n/a'),
                                                        ('stale_quote', 'n/a'), ('price_mismatch', 'n/a')])
        self.assertEqual((withheld['GLD']['passed'], withheld['GLD']['of']), (3, 4))
        self.assertTrue(withheld['GLD']['ladder'][3]['detail'].startswith('daily loss limit: equity 100,000.00 is 3.01% below'))
        self.assertEqual([r['detail'] for r in withheld['GLD']['ladder'][4:]], ['not reached'] * 4)
        # the reductions that still went out passed the breaker's rung as reductions
        sent = {o['symbol']: o['checks'] for o in report['orders'] if o.get('result') == 'accepted'}
        self.assertEqual(sent['QQQ']['ladder'][3]['detail'], 'a reduction with the breaker tripped (-3.01% on the prior close)')
        self.assertEqual((sent['QQQ']['passed'], sent['QQQ']['of']), (5, 5))

    def test_the_restore_fence_is_its_own_rung(self):
        _, exps, now, *_ = self.scenarios()['equity_open']
        self.fence(where=self.dir)
        api = FakeAlpaca(positions={'XYZ': 5, 'SPY': 3, 'QQQ': 400})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=True, now=now)
        withheld = {o['symbol']: o['checks'] for o in report['restore_fence']['withheld']}
        self.assertEqual(self.ladder(withheld['GLD'])[:4], [('switch', 'passed'), ('sleeve_kill', 'passed'),
                                                            ('restore_fence', 'withheld'), ('daily_loss', 'n/a')])
        self.assertEqual(withheld['GLD']['ladder'][2]['detail'], 'opens or adds while the restore fence stands')
        for o in report['orders']:
            self.assertEqual(o['checks']['ladder'][2], {'name': 'restore_fence', 'status': 'passed',
                                                         'detail': 'a reduction under the restore fence'})

    def test_a_planned_order_with_the_switch_off_is_withheld_by_the_switch(self):
        api, exps, now, *_ = self.scenarios()['equity_open']
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            report = live.run(execute=False, now=now)
        self.assertEqual(api.orders, [])
        for o in report['orders']:
            self.assertEqual(o['checks']['ladder'][0], {'name': 'switch', 'status': 'withheld',
                                                         'detail': 'LAB_LIVE_EXECUTE off: planned, not sent'})
            self.assertEqual((o['checks']['passed'], o['checks']['of']), (0, 1))  # nothing after the switch was applied
            self.assertEqual({r['detail'] for r in o['checks']['ladder'][1:]}, {'not reached'})
        with patch.object(live, 'Alpaca', return_value=api), patch.object(live, 'passing', return_value=exps):
            preview = live.preview(now=now)
        self.assertTrue(preview['orders'])
        for o in preview['orders']:  # a preview is not a withheld order: the switch is read when the session runs
            self.assertEqual(o['checks']['ladder'][0], {'name': 'switch', 'status': 'unchecked',
                                                         'detail': 'a preview: LAB_LIVE_EXECUTE is read when the session runs'})
            self.assertEqual((o['checks']['passed'], o['checks']['of']), (3, 5))

    def test_the_reconciler_and_the_crypto_session_carry_the_receipt_too(self):
        api, reports, _ = self.play('reconcile')
        rows = [o for r in reports for o in r['orders']]
        self.assertTrue(rows)
        self.assertTrue(all((o['checks']['passed'], o['checks']['of']) == (4, 5) for o in rows))
        api, (report,), _ = self.play('crypto')
        by = {o['symbol']: o['checks'] for o in report['orders']}
        self.assertEqual(self.ladder(by['BTC/USD'])[-2:], [('stale_quote', 'passed'), ('price_mismatch', 'passed')])
        self.assertEqual((by['BTC/USD']['passed'], by['BTC/USD']['of']), (6, 7))  # a crypto buy: both guard rungs count
        self.assertEqual(self.ladder(by['ETH/USD'])[-2:], [('stale_quote', 'n/a'), ('price_mismatch', 'n/a')])  # a sell
        self.assertEqual((by['ETH/USD']['passed'], by['ETH/USD']['of']), (4, 5))

    def test_the_ceiling_rung_reads_the_per_order_ceiling(self):
        import os
        ctx, at = live._checks_ctx(True, None, None, {}), '2026-09-25T00:15:00+00:00'
        over = {'symbol': 'BTC/USD', 'side': 'buy', 'type': 'market', 'time_in_force': 'gtc', 'notional': '30000.00',
                'client_order_id': 'lab-x-BTCUSD'}
        api = FakeAlpaca()
        with patch('lab.core.activity.log'), patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '25000'}):
            live._send(api, live._journal(), over, 'crypto', at, {'crypto-trend': 1.0}, ctx=ctx)
        self.assertEqual(api.orders, [])  # withheld by the ceiling, never sent
        self.assertEqual(self.ladder(over['checks'])[3:], [('daily_loss', 'unchecked'), ('ceiling', 'withheld'), ('allocation_cap', 'n/a'),
                                                           ('stale_quote', 'n/a'), ('price_mismatch', 'n/a')])
        self.assertEqual((over['checks']['passed'], over['checks']['of'], over['checks']['ladder'][4]['detail']),
                         (3, 5, over['result']))
        unpriced = {'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '0.1', 'client_order_id': 'lab-y-BTCUSD'}
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '25000'}):
            live._send(FakeAlpaca(), live._journal(), unpriced, 'crypto', at, {'crypto-trend': 1.0}, ctx=ctx)
        self.assertEqual(unpriced['checks']['ladder'][4], {'name': 'ceiling', 'status': 'unchecked',
                                                           'detail': 'unpriced order: the $25,000 ceiling could not be applied'})
        failed = {'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '0.1', 'client_order_id': 'lab-w-BTCUSD'}
        api = FakeAlpaca()
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': '25000'}), \
                patch.object(live, 'order_notional', side_effect=RuntimeError('boom')), self.assertLogs('lab.trading.live', 'ERROR'):
            live._send(api, live._journal(), failed, 'crypto', at, {'crypto-trend': 1.0}, price=81_000.0, ctx=ctx)
        self.assertEqual(len(api.orders), 1)  # fail-open: the order still goes out
        self.assertEqual(failed['checks']['ladder'][4], {'name': 'ceiling', 'status': 'unchecked',
                                                         'detail': 'the check itself failed: the $25,000 ceiling could not be applied'})
        off = {'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '0.1', 'client_order_id': 'lab-z-BTCUSD'}
        with patch.dict(os.environ, {'MAX_ORDER_NOTIONAL_USD': 'off'}):
            live._send(FakeAlpaca(), live._journal(), off, 'crypto', at, {'crypto-trend': 1.0}, price=81_000.0, ctx=ctx)
        self.assertEqual(off['checks']['ladder'][4], {'name': 'ceiling', 'status': 'n/a', 'detail': 'MAX_ORDER_NOTIONAL_USD=off'})
        held = live.order_checks({'symbol': 'BTC/USD', 'side': 'buy', 'notional': '10.00'}, 'crypto', True, held={'reason': 'stale_price'})
        self.assertEqual(held['ladder'][4], {'name': 'ceiling', 'status': 'n/a', 'detail': 'applied when the order is sent'})

    def test_the_rungs_a_stop_runs_under_are_not_applicable_and_a_broken_receipt_never_raises(self):
        c = live.order_checks({'symbol': 'BTC/USD', 'side': 'sell', 'qty': '1', 'result': 'accepted'}, 'crypto', True, path='stop')
        self.assertEqual(self.ladder(c)[2:6], [('restore_fence', 'n/a'), ('daily_loss', 'n/a'), ('ceiling', 'n/a'),
                                               ('allocation_cap', 'n/a')])  # a stop is not sized by the plan; the ceiling is off here
        self.assertEqual((c['passed'], c['of']), (2, 2))
        killed = live.order_checks({'symbol': 'SPY', 'side': 'buy', 'qty': '1'}, 'shares', True, sleeves=['trend'],
                                   killed={'trend': {'at': 'x'}}, loss={'change_pct': 0.0, 'limit': 0.03, 'tripped': False})
        self.assertEqual(killed['ladder'][1], {'name': 'sleeve_kill', 'status': 'withheld',
                                               'detail': 'a killed sleeve adds in this order: trend'})
        exit_ = live.order_checks({'symbol': 'SPY', 'side': 'sell', 'qty': '1'}, 'shares', True, sleeves=['trend'],
                                  killed={'trend': {'at': 'x'}})
        self.assertEqual(exit_['ladder'][1]['status'], 'passed')
        with patch.object(live, '_order_checks', side_effect=RuntimeError('boom')), self.assertLogs(live.log, 'ERROR'):
            broken = live.order_checks({'symbol': 'SPY'}, 'shares', True)
        self.assertEqual(broken, {'passed': 0, 'of': 1, 'ladder': [{'name': 'receipt', 'status': 'unchecked',
                                                                    'detail': 'the receipt itself failed (logged)'}]})


class OrderCeilingTests(unittest.TestCase):
    """The per-order notional ceiling (product review 2026-10-23 rank 1): the last check in ``_send``. An order over
    MAX_ORDER_NOTIONAL_USD is withheld (never posted, never in the fill book); one under it goes out exactly as before."""

    def setUp(self):
        self.api = FakeAlpaca()
        self.journal = {}
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        os.environ.pop(live.ORDER_CEILING_VAR, None)
        self.logged = patch('lab.core.activity.log')  # the error row goes to the activity log; a test never writes the shared one
        self.log = self.logged.start()

    def tearDown(self):
        self.logged.stop()
        self.env.stop()

    def send(self, order, **kw):
        live._send(self.api, self.journal, order, kw.pop('kind', 'crypto'), '2026-10-23T00:10:00+00:00', kw.pop('frac', {'crypto-trend': 1.0}), **kw)
        return order

    def test_the_default_ceiling_is_above_the_largest_order_the_book_builds(self):
        self.assertEqual((live.order_ceiling(), live.ORDER_CEILING_DEFAULT), (25_000.0, 25_000.0))

    def test_a_notional_buy_over_the_ceiling_is_withheld_and_never_reaches_the_broker_or_the_fill_book(self):
        logged = self.log
        o = self.send({'symbol': 'BTC/USD', 'side': 'buy', 'type': 'market', 'time_in_force': 'gtc', 'notional': '30000.00',
                       'client_order_id': 'lab-x-BTCUSD'})
        self.assertEqual(self.api.orders, [])
        self.assertTrue(o['result'].startswith('withheld: $30,000 (notional) is over the $25,000 per-order ceiling'))
        self.assertFalse(live._submitted(o))
        self.assertEqual(o['ceiling'], {'checked': True, 'basis': 'notional', 'limit': 25_000.0, 'estimated_usd': 30000.0, 'withheld': True})
        self.assertEqual(self.journal.get('fill_book', {}).get('pending', {}), {})
        self.assertEqual(logged.call_args[0][0], 'error')
        self.assertIn('Order withheld by the per-order ceiling: buy BTC/USD ≈ $30,000', logged.call_args[0][1])

    def test_an_order_under_the_ceiling_goes_out_unchanged_with_no_trace_on_its_row(self):
        o = self.send({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '0.1', 'client_order_id': 'lab-y-BTCUSD'}, price=81_000.0)
        self.assertEqual([{k: v for k, v in b.items() if k != 'result'} for b in self.api.orders],
                         [{'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '0.1', 'client_order_id': 'lab-y-BTCUSD'}])
        self.assertEqual((o['result'], self.log.call_count), ('accepted', 0))
        self.assertNotIn('ceiling', o)
        self.assertIn('lab-y-BTCUSD', self.journal['fill_book']['pending'])

    def test_a_share_order_is_priced_at_the_planners_decision_price(self):
        capture = {'path': 'equity_session', 'decision': {'price': 764.0, 'source': 'journal_mark'}}
        o = self.send({'symbol': 'SPY', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'qty': '40', 'client_order_id': 'lab-z-SPY'},
                      kind='shares', frac={'etf-sma-trend': 1.0}, capture=capture)
        self.assertEqual(self.api.orders, [])  # 40 x 764 = $30,560
        self.assertEqual((o['ceiling']['basis'], o['ceiling']['estimated_usd']), ('qty x decision price', 30560.0))
        o = self.send({'symbol': 'SPY', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'qty': '12', 'client_order_id': 'lab-w-SPY'},
                      kind='shares', frac={'etf-sma-trend': 1.0}, capture=dict(capture))
        self.assertEqual(len(self.api.orders), 1)  # 12 x 764 = $9,168
        self.assertNotIn('ceiling', o)

    def test_an_unpriced_add_or_a_failed_check_withholds_the_add_and_sends_the_reduction(self):
        """#2183 (c), fail closed: before, an add the ceiling could not price, or one whose check raised, went out."""
        with patch('lab.core.activity.log'):
            o = self.send({'symbol': 'SPY', 'side': 'buy', 'type': 'market', 'time_in_force': 'day', 'qty': '5', 'client_order_id': 'lab-v-SPY'},
                          kind='shares', frac={'etf-sma-trend': 1.0})
        self.assertEqual(self.api.orders, [])
        self.assertEqual(o['ceiling'], {'checked': False, 'basis': 'unpriced', 'limit': 25_000.0, 'withheld': True})
        self.assertTrue(o['result'].startswith('withheld: an unpriced add'))
        with patch.object(live, 'order_notional', side_effect=RuntimeError('boom')):
            o = self.send({'symbol': 'ETH/USD', 'side': 'buy', 'notional': '100', 'client_order_id': 'lab-c'})
            self.assertEqual((self.api.orders, o['ceiling']['basis'], o['ceiling']['withheld']), ([], 'check failed', True))
            o = self.send({'symbol': 'ETH/USD', 'side': 'sell', 'qty': '1', 'client_order_id': 'lab-d'})
        self.assertEqual(len(self.api.orders), 1)  # the reduction goes out, unchecked
        self.assertEqual(o['ceiling'], {'checked': False, 'basis': 'check failed', 'limit': 25_000.0})

    def test_an_unpriced_order_goes_out_and_says_the_ceiling_was_not_checked(self):
        posted = []
        real = self.api.order
        self.api.order = lambda body: (posted.append(dict(body)), real(body))[1]  # snapshot the body as posted
        o = self.send({'symbol': 'SPY', 'side': 'sell', 'type': 'market', 'time_in_force': 'day', 'qty': '5', 'client_order_id': 'lab-u-SPY'},
                      kind='shares', frac={'etf-sma-trend': 1.0})
        self.assertEqual(len(self.api.orders), 1)
        self.assertNotIn('ceiling', posted[0])  # the body the broker received: no non-API field on it
        self.assertEqual(o['ceiling'], {'checked': False, 'basis': 'unpriced', 'limit': 25_000.0})

    def test_the_variable_sets_the_ceiling_and_off_removes_it_visibly(self):
        with patch.dict(os.environ, {live.ORDER_CEILING_VAR: '1000'}):
            self.assertEqual(live.order_ceiling(), 1000.0)
            o = self.send({'symbol': 'ETH/USD', 'side': 'buy', 'notional': '1500', 'client_order_id': 'lab-a'})
            self.assertEqual((self.api.orders, o['ceiling']['withheld']), ([], True))
        with patch.dict(os.environ, {live.ORDER_CEILING_VAR: 'off'}):
            self.assertIsNone(live.order_ceiling())
            o = self.send({'symbol': 'ETH/USD', 'side': 'buy', 'notional': '1500', 'client_order_id': 'lab-b'})
            self.assertEqual((len(self.api.orders), 'ceiling' in o), (1, False))  # off: rows exactly as before
        with patch.dict(os.environ, {live.ORDER_CEILING_VAR: 'lots'}):
            self.assertEqual(live.order_ceiling(), live.ORDER_CEILING_DEFAULT)  # not a number: the default, never no ceiling

    def test_the_stop_path_is_covered_too(self):
        """Minute stops pass ``price``; a stop whose size is absurd is withheld like any other order."""
        o = self.send({'symbol': 'BTC/USD', 'side': 'sell', 'type': 'market', 'time_in_force': 'gtc', 'qty': '1.0', 'client_order_id': 'lab-stop-BTCUSD'},
                      price=81_000.0)
        self.assertEqual((self.api.orders, o['ceiling']['estimated_usd']), ([], 81000.0))

    def test_a_sell_that_opens_or_grows_a_short_is_not_a_reduction(self):
        self.assertFalse(live._reduces_position({'side': 'sell', 'position_effect': 'sell_short'}))
        self.assertFalse(live._reduces_position({'side': 'buy'}))
        self.assertTrue(live._reduces_position({'side': 'sell'}))
        self.assertTrue(live._reduces_position({'side': 'buy', 'position_effect': 'buy_to_cover'}))

    def test_a_reconcile_sell_that_grows_a_short_is_withheld_when_unpriced_or_the_check_fails(self):
        """Before, the reconcile order carried no ``position_effect``, so a sell that grows a short (held -100, target
        -600) passed as a reduction: unpriced, or with the check raising, it went out unchecked."""
        from lab.analyst import documents as analyst
        for broken in ({'return_value': (None, 'unpriced')}, {'side_effect': RuntimeError('boom')}):
            api = ShortingAlpaca(positions={'SPY': -100})
            journal = {'sleeves': {'ls': {'shares': {'SPY': -600}}}}
            with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp) / 'state'), \
                    patch.object(analyst, 'STATE', Path(tmp) / 'analyst'), \
                    patch.object(live, 'short_limit_withholds', return_value={}), \
                    patch.object(live, 'order_notional', **broken), self.assertLogs(live.log, 'ERROR'):
                report = live.reconcile(api, journal, datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc), '2026-09-24', execute=True)
                self.assertEqual(api.orders, [])  # the 500-share short sale never reaches the broker
            (order,) = report['orders']
            self.assertEqual((order['side'], order['qty'], order['position_effect']), ('sell', '500', 'sell_short'))
            self.assertTrue(order['result'].startswith('withheld:'))
            self.assertTrue(order['ceiling']['withheld'])

    def _reconcile(self, held, target, **notional):
        """Reconcile one name (held, sleeve target) with ``order_notional`` patched; the bodies as posted and the rows."""
        from lab.analyst import documents as analyst
        api = ShortingAlpaca(positions={'SPY': held})
        journal = {'sleeves': {'ls': {'shares': {'SPY': target}}}}
        posted = []
        real = api.order
        api.order = lambda body: (posted.append(dict(body)), real(body))[1]  # snapshot the body as posted
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp) / 'state'), \
                patch.object(analyst, 'STATE', Path(tmp) / 'analyst'), \
                patch.object(live, 'short_limit_withholds', return_value={}), \
                patch.object(live, 'order_notional', **notional):
            report = live.reconcile(api, journal, datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc), '2026-09-24', execute=True)
        return posted, report['orders']

    def test_a_reconcile_cover_goes_out_when_unpriced_or_the_check_fails(self):
        """#3475: before, the reconcile buy that covers a short carried no ``position_effect``, so the ceiling took it
        for an add and withheld it unpriced or on a failed check, while the session sent the same cover."""
        for broken in ({'return_value': (None, 'unpriced')}, {'side_effect': RuntimeError('boom')}):
            for target, qty in ((-100, '500'), (0, '600'), (300, '600')):  # a long target is flat first: never across zero
                with self.subTest(broken=broken, target=target), patch('lab.core.activity.log'), patch.object(live.log, 'exception'):
                    posted, (order,) = self._reconcile(-600, target, **broken)
                    self.assertEqual([(b['side'], b['qty']) for b in posted], [('buy', qty)])
                    self.assertNotIn('position_effect', posted[0])
                    self.assertEqual(order['position_effect'], 'buy_to_cover')
                    self.assertFalse(order['ceiling']['checked'])
                    self.assertNotIn('withheld', order['ceiling'])

    def test_a_reconcile_buy_that_opens_or_grows_a_long_is_still_withheld_unpriced(self):
        for held in (0, 100):
            with self.subTest(held=held), patch('lab.core.activity.log'), self.assertLogs(live.log, 'ERROR'):
                posted, (order,) = self._reconcile(held, 600, return_value=(None, 'unpriced'))
                self.assertEqual(posted, [])
                self.assertNotIn('position_effect', order)
                self.assertTrue(order['result'].startswith('withheld: an unpriced add'))

    def test_a_priced_tagged_reconcile_order_is_posted_without_its_tag(self):
        """The #3480 review: ``position_effect`` is a report key; the body the broker receives never carries it."""
        for held, target, side, effect in ((-100, -600, 'sell', 'sell_short'), (-600, -100, 'buy', 'buy_to_cover')):
            with self.subTest(effect=effect):
                posted, (order,) = self._reconcile(held, target, return_value=(1000.0, 'qty x decision price'))
                self.assertEqual([(b['side'], b['qty']) for b in posted], [(side, '500')])
                self.assertNotIn('position_effect', posted[0])
                self.assertEqual(order['position_effect'], effect)
                self.assertNotIn('ceiling', order)

    def test_a_reconcile_long_exit_still_goes_out_unpriced_and_its_body_has_no_report_keys(self):
        from lab.analyst import documents as analyst
        api = ShortingAlpaca(positions={'SPY': 600})
        journal = {'sleeves': {'ls': {'shares': {'SPY': 100}}}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(live, 'STATE_DIR', Path(tmp) / 'state'), \
                patch.object(analyst, 'STATE', Path(tmp) / 'analyst'), \
                patch.object(live, 'order_notional', return_value=(None, 'unpriced')):
            report = live.reconcile(api, journal, datetime(2026, 9, 24, 14, 30, tzinfo=timezone.utc), '2026-09-24', execute=True)
        (body,) = api.orders
        self.assertEqual((body['side'], body['qty']), ('sell', '500'))
        self.assertNotIn('position_effect', body)
        self.assertNotIn('position_effect', report['orders'][0])
