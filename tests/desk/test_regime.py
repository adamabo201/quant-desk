"""Market read (lab.desk.regime): parsing with fixture payloads, scoring, leanings, the bot plan and the JSON contract.
The network is never touched: fetches are patched or the inputs are passed in."""
import json
import math
import os
import sys
import threading
import unittest
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fractions import Fraction

from lab.desk import regime

NOW = datetime(2026, 9, 25, 16, 30, tzinfo=timezone.utc)  # Friday 12:30 ET
CSV = 'DATE,OPEN,HIGH,LOW,CLOSE\n09/23/2026,14.16,15.45,14.12,15.18\n09/24/2026,15.83,16.57,15.34,15.67\nbad,row\n'
QUOTE = {'timestamp': '2026-09-25 16:25:31', 'data': {'symbol': '^VIX', 'current_price': 15.01, 'prev_day_close': 15.67,
                                                      'last_trade_time': '2026-09-25T12:10:16'}}
FNG = {'name': 'Fear and Greed Index', 'data': [{'value': '71', 'value_classification': 'Greed', 'timestamp': '1790294400'}] +
       [{'value': str(60 - i), 'value_classification': 'Greed', 'timestamp': str(1790294400 - 86400 * (i + 1))} for i in range(8)]}
CNN = {'fear_and_greed': {'score': 38.0857, 'rating': 'fear', 'timestamp': '2026-09-25T16:20:59+00:00', 'previous_close': 36.11,
                          'previous_1_week': 30.43}}


# A real sample: U.S. Treasury Daily Par Yield Curve Rates for 2026-09, fetched 2026-09-27 (one GET, saved verbatim).
TSY = (Path(__file__).parents[1] / 'fixtures' / 'treasury' / 'daily_treasury_yield_curve_202609.csv').read_text()
TSY_HEADER = TSY.splitlines()[0]


def days(n, end=date(2026, 9, 24)):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def bars(closes, crypto=False):
    ds = days(len(closes)) if not crypto else [(date(2026, 9, 24) - timedelta(days=len(closes) - 1 - i)).isoformat() for i in range(len(closes))]
    return [{'d': d, 'o': c, 'h': c * 1.01, 'l': c * 0.99, 'c': c} for d, c in zip(ds, closes)]


def trend(start, daily, n=380, wiggle=0.004):
    return [start * math.exp(daily * i + wiggle * math.sin(i)) for i in range(n)]


def market(up=True):
    """Synthetic bars: a calm uptrend (risk-on) or its mirror image."""
    s = 1 if up else -1
    b = {sym: bars(trend(100, s * 0.001)) for sym in ('SPY', 'QQQ', 'IEF')}
    b.update({'HYG': bars(trend(80, s * 0.0015)), 'RSP': bars(trend(150, s * 0.0015)), 'IWM': bars(trend(200, s * 0.0015)),
              'TLT': bars(trend(90, -s * 0.001)), 'UUP': bars(trend(28, -s * 0.0008)), 'GLD': bars(trend(180, -s * 0.0005)),
              'USO': bars(trend(70, 0.002)), 'BTC/USD': bars(trend(60000, s * 0.002, 560), crypto=True),
              'ETH/USD': bars(trend(3000, s * 0.002, 560), crypto=True)})
    return b


def vix_hist(level=15.0, n=300, v3=18.0):
    ds = days(n)
    return {'VIX': [(d, level + 3 * math.sin(i / 9)) for i, d in enumerate(ds)], 'VIX9D': [(d, level - 1) for d in ds],
            'VIX3M': [(d, v3) for d in ds]}


class Parsing(unittest.TestCase):
    def test_cboe_csv_and_quote(self):
        self.assertEqual(regime.parse_cboe_csv(CSV), [('2026-09-23', 15.18), ('2026-09-24', 15.67)])
        q = regime.parse_cboe_quote(QUOTE)
        self.assertEqual((q['price'], q['prev_close'], q['at']), (15.01, 15.67, '2026-09-25T16:10:16+00:00'))  # ET -> UTC
        self.assertIsNone(regime.parse_cboe_quote({'data': {'current_price': None}}))

    def test_fear_and_greed(self):
        c = regime.parse_crypto_fng(FNG)
        self.assertEqual((c['value'], c['label'], c['previous'], c['week_ago'], c['source']), (71, 'Greed', 60, 54, 'alternative.me'))
        s = regime.parse_cnn_fng(CNN)
        self.assertEqual((s['value'], s['label'], s['unofficial'], s['previous'], s['week_ago']), (38, 'Fear', True, 36, 30))
        self.assertIsNone(regime.parse_cnn_fng({'error': 'blocked'}))
        self.assertIsNone(regime.parse_crypto_fng({'data': []}))

    def test_fear_and_greed_history_is_bounded_oldest_first_and_keeps_the_existing_fields(self):
        # alternative.me: newest first, one row a day (limit=30 upstream; 40 here to prove the bound), one malformed row
        day0 = 1790294400  # 2026-09-25 00:00 UTC
        rows = [{'value': str(50 + i % 7), 'value_classification': 'Neutral', 'timestamp': str(day0 - 86400 * i)} for i in range(40)]
        rows.insert(3, {'value': 'n/a', 'timestamp': 'x'})
        c = regime.parse_crypto_fng({'data': rows})
        self.assertEqual(len(c['history']), regime.FNG_HISTORY)
        self.assertEqual(c['history'][-1], {'date': '2026-09-25', 'value': 50})
        self.assertEqual(c['history'][0], {'date': '2026-08-27', 'value': 50 + 29 % 7})
        self.assertEqual(c['history'], sorted(c['history'], key=lambda p: p['date']))
        self.assertEqual((c['value'], c['previous'], c['week_ago']), (50, 51, int(rows[7]['value'])))  # unchanged meaning
        # CNN: x in epoch milliseconds, oldest first, the last point of a day wins; floats rounded; junk skipped
        pts = [{'x': (day0 - 86400 * (45 - i)) * 1000.0, 'y': 40.4 + i, 'rating': 'fear'} for i in range(46)]
        pts += [{'x': (day0 + 3600) * 1000.0, 'y': 38.0857}, {'x': None, 'y': 5}, {'x': 1.0, 'y': float('nan')}, 'bad']
        s = regime.parse_cnn_fng({**CNN, 'fear_and_greed_historical': {'score': 38.0857, 'data': pts}})
        self.assertEqual(len(s['history']), 30)
        self.assertEqual(s['history'][-1], {'date': '2026-09-25', 'value': 38})
        self.assertEqual(s['history'][0]['date'], '2026-08-27')
        self.assertEqual((s['value'], s['label'], s['previous'], s['week_ago'], s['unofficial']), (38, 'Fear', 36, 30, True))
        # no history upstream: an empty list, never a failure of the gauge itself
        self.assertEqual(regime.parse_cnn_fng(CNN)['history'], [])
        self.assertEqual(regime.parse_cnn_fng({**CNN, 'fear_and_greed_historical': {'data': 'x'}})['history'], [])
        self.assertEqual(regime.parse_crypto_fng(FNG)['history'][-1], {'date': '2026-09-25', 'value': 71})

    def test_fetchers_parse_mocked_payloads_and_fail_soft(self):
        def fake(url, headers=None, timeout=None):
            if 'History.csv' in url:
                return CSV.encode()
            if 'delayed_quotes' in url:
                return json.dumps(QUOTE).encode()
            if 'alternative.me' in url:
                return json.dumps(FNG).encode()
            raise OSError('403 Forbidden')  # CNN refuses
        regime._CACHE.clear()
        with patch.object(regime, '_fetch', side_effect=fake):
            self.assertEqual(regime.vix_history()['VIX3M'][-1], ('2026-09-24', 15.67))
            self.assertEqual(regime.vix_quotes()['VIX']['price'], 15.01)
            fg = regime.fear_greed()
        self.assertIsNone(fg['stocks'])
        self.assertEqual(fg['crypto']['value'], 71)
        self.assertIn('403', regime.source_status()['fng_stocks']['error'])

    def test_cache_keeps_the_last_good_value_on_failure(self):
        regime._CACHE.clear()
        self.assertEqual(regime.cached('k', 0, lambda: 1), 1)
        self.assertEqual(regime.cached('k', 0, lambda: 1 / 0), 1)  # expired and failing: the last value
        self.assertIsNone(regime.cached('other', 60, lambda: 1 / 0))
        self.assertFalse(regime.source_status()['other']['ok'])

    def test_gather_is_bounded_and_one_failure_does_not_stop_the_rest(self):
        # #2326: no wall-clock bound a busy runner can break. The slow fetches block on an Event released only after
        # gather returns; had gather joined them, they would time out first and `finished` would be filled.
        release, finished = threading.Event(), []

        def blocked(name, value):
            def fetch(*_):
                release.wait(10)
                finished.append(name)
                return value
            return fetch
        try:
            with patch.object(regime, 'vix_history', side_effect=RuntimeError('down')), \
                    patch.object(regime, 'vix_quotes', side_effect=blocked('vix_quotes', {'VIX': {}})), \
                    patch.object(regime, 'fear_greed', return_value={'crypto': {'value': 50}}), \
                    patch.object(regime, 'daily_bars', return_value={'SPY': []}), patch.object(regime, 'live_prices', return_value={}), \
                    patch.object(regime, 'treasury_curve', side_effect=blocked('rates', {'records': []})):
                out = regime.gather(NOW, deadline=2.0)
                self.assertEqual(finished, [])  # returned while both slow fetches were still blocked: no join
        finally:
            release.set()
        self.assertEqual((out['vix_history'], out['vix_quotes'], out['fear_greed']), (None, None, {'crypto': {'value': 50}}))
        self.assertIsNone(out['rates'])  # a late Treasury fetch counts as missing, within the same deadline


class Scoring(unittest.TestCase):
    def test_score_is_the_clipped_equal_weighted_mean(self):
        comps = [{'z': 2.5, 'scored': True}, {'z': 1.0, 'scored': True}, {'z': -1.0, 'scored': True}, {'z': 9.0, 'scored': False}]
        self.assertEqual(regime.score(comps), (33, 'risk-on'))  # 50 * mean(2, 1, -1); unscored oil ignored
        self.assertEqual(regime.score([{'z': -2, 'scored': True}] * 3), (-100, 'risk-off'))
        self.assertEqual(regime.score([{'z': 0.1, 'scored': True}] * 3), (5, 'neutral'))
        self.assertEqual(regime.score([{'z': 2, 'scored': True}]), (None, 'neutral'))  # too few components to say
        self.assertEqual([regime.read_of(z) for z in (0.6, -0.6, 0.2, None)], ['risk-on', 'risk-off', 'neutral', 'neutral'])

    def test_score_hysteresis_buffer_prevents_noise_flipping(self):
        # Issue #1784: on 2026-11-03/04 scores hovered [-26, -21, -24, -23].
        # Without hysteresis (prev_label=None or 'neutral'), -21, -24, -23 flip to neutral.
        # With hysteresis (prev_label='risk-off'), release threshold is -20, so -26, -21, -24, -23 stay risk-off.
        c_26 = [{'z': -0.52, 'scored': True}] * 3  # 50 * -0.52 = -26
        c_21 = [{'z': -0.42, 'scored': True}] * 3  # 50 * -0.42 = -21
        c_24 = [{'z': -0.48, 'scored': True}] * 3  # 50 * -0.48 = -24
        c_23 = [{'z': -0.46, 'scored': True}] * 3  # 50 * -0.46 = -23
        c_19 = [{'z': -0.38, 'scored': True}] * 3  # 50 * -0.38 = -19

        # Without prev_label: hard +/-25
        self.assertEqual(regime.score(c_26), (-26, 'risk-off'))
        self.assertEqual(regime.score(c_21), (-21, 'neutral'))

        # With prev_label='risk-off': stays risk-off for <= -20, releases to neutral only at > -20
        self.assertEqual(regime.score(c_26, prev_label='risk-off'), (-26, 'risk-off'))
        self.assertEqual(regime.score(c_21, prev_label='risk-off'), (-21, 'risk-off'))
        self.assertEqual(regime.score(c_24, prev_label='risk-off'), (-24, 'risk-off'))
        self.assertEqual(regime.score(c_23, prev_label='risk-off'), (-23, 'risk-off'))
        self.assertEqual(regime.score(c_19, prev_label='risk-off'), (-19, 'neutral'))  # crossed release boundary!

        # Mirror positive side: with prev_label='risk-on': stays risk-on for >= 20, releases at < 20
        c_pos26 = [{'z': 0.52, 'scored': True}] * 3
        c_pos21 = [{'z': 0.42, 'scored': True}] * 3
        c_pos19 = [{'z': 0.38, 'scored': True}] * 3
        self.assertEqual(regime.score(c_pos26, prev_label='risk-on'), (26, 'risk-on'))
        self.assertEqual(regime.score(c_pos21, prev_label='risk-on'), (21, 'risk-on'))
        self.assertEqual(regime.score(c_pos19, prev_label='risk-on'), (19, 'neutral'))  # crossed release boundary!

    def test_components_are_signed_so_positive_is_risk_on(self):
        # read on the bars' own day (#122: the score counts current components only, so a read must say when it runs)
        on = {c['key']: c for c in regime.components(market(up=True), {}, None, NOW)}
        off = {c['key']: c for c in regime.components(market(up=False), {}, None, NOW)}
        for key in ('credit', 'breadth', 'small_caps', 'rates', 'dollar', 'gold', 'crypto'):
            self.assertEqual((on[key]['read'], off[key]['read']), ('risk-on', 'risk-off'), key)
        self.assertEqual((on['oil']['scored'], on['oil']['read']), (False, 'neutral'))  # shown, never scored
        self.assertIn('HYG outperformed IEF', on['credit']['why'])
        self.assertEqual(on['dollar']['unit'], '% 20d')
        self.assertGreater(regime.score(list(on.values()))[0], 25)
        self.assertLess(regime.score(list(off.values()))[0], -25)

    def test_live_point_is_appended_only_when_newer_than_the_last_bar(self):
        b = {'SPY': bars([100.0, 101.0])}
        self.assertEqual(regime.closes(b, {'SPY': {'price': 102.0, 'at': '2026-09-25T15:00:00Z'}}, 'SPY', NOW - timedelta(minutes=80)),
                         [100.0, 101.0, 102.0])  # Friday 11:00 ET, read at 11:10 ET
        # a Friday 20:30 ET after-hours trade is still Friday in New York, even though it is Saturday in UTC
        b = {'SPY': [{'d': '2026-09-25', 'c': 100.0}]}
        self.assertEqual(regime.trade_day('2026-09-26T00:30:00Z', 'SPY'), '2026-09-25')  # New York's date for stocks
        self.assertEqual(regime.trade_day('2026-09-26T00:30:00Z', 'BTC/USD'), '2026-09-26')  # the UTC day for crypto
        self.assertEqual(regime.closes(b, {'SPY': {'price': 99.0, 'at': '2026-09-26T00:30:00Z'}}, 'SPY', et(2026, 9, 25, 20, 31)), [100.0])

    def test_vix_gauge_intraday_close_and_backwardation(self):
        g = regime.vix_gauge(vix_hist(), {'VIX': {'price': 16.0, 'prev_close': 15.5, 'at': '2026-09-25T16:10:00+00:00'},
                                          'VIX3M': {'price': 18.5, 'at': '2026-09-25T16:10:00+00:00'}}, NOW)
        self.assertEqual((g['level'], g['change'], g['curve'], g['intraday'], g['term']['vix3m']), (16.0, 0.5, 'contango', True, 18.5))
        self.assertTrue(0 <= g['pct_1y'] <= 1)
        closed = regime.vix_gauge(vix_hist(level=25, v3=20), {}, NOW)
        self.assertEqual((closed['curve'], closed['intraday'], closed['as_of']), ('backwardation', False, '2026-09-24 close'))
        term = next(c for c in regime.components({}, {}, closed) if c['key'] == 'vix_term')
        self.assertEqual(term['read'], 'risk-off')  # backwardation is stress whatever the past year looked like
        self.assertIsNone(regime.vix_gauge({}, {}, NOW))


RULES = {'etf': {'sma': ('etf-sma-trend', 150, 0.02), 'momentum': ('etf-tsmom-ls', 126, 0)},
         'crypto': {'sma': ('crypto-trend-basket', 50, 0.0), 'momentum': ('crypto-trend', 112, 0)},
         'universe': {'SPY': ['etf-sma-trend', 'etf-tsmom-ls'], 'BTC/USD': ['crypto-trend']}}


class Leanings(unittest.TestCase):
    def test_agreeing_trend_rules_lean_with_confidence(self):
        b = market(up=True)
        x = regime.leaning('SPY', 'SPY', 'S&P 500', b, {}, RULES, {'position': 'flat', 'action': 'none'})
        self.assertEqual((x['direction'], x['confidence']), ('up', 'high'))
        self.assertIn('both trend rules point up', x['why'])
        self.assertIn('etf-sma-trend', x['why'])
        down = regime.leaning('TLT', 'TLT', 'Treasuries', b, {}, RULES, {})
        self.assertEqual(down['direction'], 'down')
        self.assertIn('Not traded', down['why'])

    def test_disagreeing_rules_are_flat_and_intraday_moves_against_the_trend_are_flagged_not_scored(self):
        xs = trend(100, 0.001)[:-30] + [trend(100, 0.001)[-31] * (1 - 0.004 * i) for i in range(30)]  # a fresh drop below the average
        b = {'SPY': bars(xs)}
        x = regime.leaning('SPY', 'SPY', 'S&P 500', b, {}, RULES, {})
        self.assertIn(x['direction'], ('flat', 'up', 'down'))
        up = market(up=True)
        last = up['SPY'][-1]['c']
        calm = regime.leaning('SPY', 'SPY', 'S&P 500', up, {'SPY': {'price': last * 1.001, 'prev_close': last, 'at': '2026-09-25T16:00:00Z'}}, RULES, {}, NOW)
        against = regime.leaning('SPY', 'SPY', 'S&P 500', up, {'SPY': {'price': last * 0.97, 'prev_close': last, 'at': '2026-09-25T16:00:00Z'}}, RULES, {}, NOW)
        self.assertEqual((calm['direction'], against['direction']), ('up', 'up'))
        # #7: a 3% intraday drop against an uptrend is flagged beside the signal; the signal's confidence is the completed closes'
        self.assertEqual(against['confidence'], calm['confidence'])
        self.assertEqual((against['today_against'], calm['today_against']), (True, False))
        self.assertIn('Intraday, not part of the signal: -3.0% since the previous close', against['why'])
        self.assertIn('against the trend', against['why'])
        self.assertNotIn('against the trend', calm['why'])
        self.assertEqual(regime.leaning('USO', 'USO', 'Oil', {}, {}, RULES, {})['why'], 'no price history')

    def test_bot_side_reads_positions_and_planned_orders(self):
        positions = regime.positions_by_symbol({'positions': [{'symbol': 'SPY', 'qty': '17', 'side': 'long'},
                                                             {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '0.1', 'market_value': '6000'}]})
        orders = regime.planned_orders({'status': 'preview', 'session_at': '2026-09-28T09:30:00-04:00',
                                        'orders': [{'symbol': 'SPY', 'side': 'sell', 'qty': '3'}],
                                        'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'orders': [{'symbol': 'BTC/USD', 'side': 'buy', 'notional': '120'}]}})
        spy = regime.bot_side('SPY', positions, orders, NOW)
        self.assertEqual(spy, {'position': 'long 17 sh', 'action': 'sell 3 at the open, Mon Sep 28 09:30 ET'})
        btc = regime.bot_side('BTC/USD', positions, orders, NOW)
        # critic round 4, rank 14 (#735's #725 item): the crypto session in UTC, as the plan's rows say it (20:10 ET before)
        self.assertEqual(btc, {'position': 'long $6,000', 'action': 'buy $120 at the crypto session, 00:10 UTC'})
        self.assertEqual(regime.bot_side('GLD', positions, orders, NOW), {'position': 'flat', 'action': 'none'})

    def test_a_crypto_block_without_a_plan_plans_no_coin_and_says_unavailable(self):
        # #3049: the twin of desk-model.js ``usableSession``. A block with ``error`` (waiting for the Bybit baseline) is
        # skipped, and a coin's action reads 'crypto plan unavailable' rather than 'hold' (a session with 0 orders)
        positions = regime.positions_by_symbol({'positions': [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '0.1',
                                                               'market_value': '6000'}]})
        plan = {'status': 'preview', 'session_at': '2026-09-28T09:30:00-04:00', 'orders': [],
                'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'status': 'waiting_baseline', 'error': 'waiting',
                           'orders': [{'symbol': 'BTC/USD', 'side': 'sell', 'qty': '0.1'}]}}
        self.assertEqual(regime.planned_orders(plan), {})
        self.assertEqual(regime.crypto_unavailable(plan), 'waiting')
        down = regime.crypto_unavailable(plan) is not None
        self.assertEqual(regime.bot_side('BTC/USD', positions, regime.planned_orders(plan), NOW, down),
                         {'position': 'long $6,000', 'action': 'crypto plan unavailable'})
        self.assertEqual(regime.bot_side('SPY', positions, {}, NOW, down), {'position': 'flat', 'action': 'none'})
        for block, usable in (({'orders': []}, True), ({'orders': [], 'error': 'x'}, False), ({'orders': [], 'status': 'not_configured'}, False),
                              ({'sleeves': {}}, False), (None, False)):
            self.assertEqual(regime.usable_session(block), usable, block)
        self.assertIsNone(regime.crypto_unavailable({'status': 'preview', 'orders': []}))  # no crypto block


def et(y, m, d, h, mi=0, s=0):
    """A New York wall-clock time."""
    return datetime(y, m, d, h, mi, s, tzinfo=regime.NY)


class CompletedCloses(unittest.TestCase):
    """#7: the leaning the market read and the brief quote as the bot's signal uses completed daily sessions only (the
    NYSE calendar for ETFs, the UTC day for crypto); the unfinished session's move is shown apart, labelled intraday.
    SPY rises calmly through Thursday 2026-09-24; a trade 15% under Thursday's close, counted as a close, turns both of
    its trend rules down."""

    def setUp(self):
        self.b = market(up=True)
        self.last = self.b['SPY'][-1]['c']
        self.crash = self.last * 0.85

    def lean(self, stamp, now, b=None):
        """SPY's latest trade at ``stamp``, from a snapshot fetched at ``now`` (#392 review round 3: the fetch time is
        what shows a snapshot was taken after the close)."""
        live = {'SPY': {'price': self.crash, 'prev_close': self.last, 'at': stamp, 'fetched_at': alpaca_ts(now)}} if stamp else {}
        return regime.leaning('SPY', 'SPY', 'S&P 500', b or self.b, live, RULES, {}, now)

    def test_mid_session_the_latest_trade_is_not_in_the_signal(self):
        x = self.lean('2026-09-25T16:25:00Z', NOW)  # Friday 12:25 ET, read at 12:30 ET
        base = self.lean(None, NOW)
        self.assertEqual((x['direction'], x['confidence'], x['signals']), (base['direction'], base['confidence'], base['signals']))
        self.assertEqual((x['direction'], x['signal_session']), ('up', '2026-09-24'))
        self.assertEqual([d['id'] for d in x['metric']['inputs']], ['SPY:bar'])
        self.assertNotIn('live_source', x['metric'])
        self.assertEqual(x['metric']['calc_version'], 'leaning-2')
        self.assertEqual((x['today_pct'], x['today_basis'], x['today_against']), (-15.0, 'intraday', True))
        self.assertEqual(x['today_metric']['status'], 'ok')
        # the regime components' intraday series still carries the trade (a separate, labelled live read)
        self.assertEqual(regime.closes(self.b, {'SPY': {'price': self.crash, 'at': '2026-09-25T16:25:00Z'}}, 'SPY', NOW)[-1], self.crash)
        # one second before the close the session is still unfinished
        self.assertEqual(self.lean('2026-09-25T19:59:00Z', et(2026, 9, 25, 15, 59, 59))['direction'], 'up')

    def test_after_the_close_the_completed_session_is_in_the_signal(self):
        x = self.lean('2026-09-25T19:59:30Z', et(2026, 9, 25, 16, 30))  # 15:59:30 ET trade; Friday has no bar yet
        self.assertEqual((x['direction'], x['signal_session'], x['today_basis']), ('down', '2026-09-25', 'session'))
        self.assertEqual({d['id']: d['status'] for d in x['metric']['inputs']}, {'SPY:bar': 'ok', 'SPY:trade': 'ok'})
        self.assertEqual(x['metric']['live_source'], 'alpaca-iex')
        self.assertIn('Last session -15.0%', x['why'])
        self.assertNotIn('Intraday', x['why'])
        # a mid-session trade read after the close (a stale snapshot) is not the session's close, nor intraday: that
        # session has closed (#392 review round 2)
        stale = self.lean('2026-09-25T16:25:00Z', et(2026, 9, 25, 16, 30))
        self.assertEqual((stale['direction'], stale['signal_session'], stale['today_basis']), ('up', '2026-09-24', 'stale'))
        self.assertIn('the latest price is a 2026-09-25 price from before its closing half hour, not its close', stale['why'])
        # a listed early close: the day after Thanksgiving closes at 13:00 ET (lab.calendars.nyse)
        b = {'SPY': session_bars([r['c'] for r in self.b['SPY']], end='2026-11-25')}
        self.last = b['SPY'][-1]['c']
        self.crash = self.last * 0.85
        early = self.lean('2026-11-27T17:59:00Z', et(2026, 11, 27, 13, 30), b)  # 12:59 ET trade, read at 13:30 ET
        self.assertEqual((early['direction'], early['signal_session']), ('down', '2026-11-27'))
        self.assertEqual(self.lean('2026-11-27T17:59:00Z', et(2026, 11, 27, 12, 59, 30), b)['signal_session'], '2026-11-25')

    def test_weekends_and_holidays_add_no_phantom_session(self):
        sat = et(2026, 9, 26, 12)
        fri_close = self.lean('2026-09-25T19:59:30Z', sat)  # Friday's close, read on Saturday before its bar arrived
        self.assertEqual((fri_close['signal_session'], [d['id'] for d in fri_close['metric']['inputs']]), ('2026-09-25', ['SPY:bar', 'SPY:trade']))
        with_bar = {**self.b, 'SPY': self.b['SPY'] + [{'d': '2026-09-25', 'o': self.crash, 'h': self.crash, 'l': self.crash, 'c': self.crash}]}
        x = self.lean('2026-09-25T19:59:30Z', sat, with_bar)  # and once it has: counted once, never twice
        self.assertEqual((x['signal_session'], [d['id'] for d in x['metric']['inputs']], x['direction']),
                         ('2026-09-25', ['SPY:bar'], fri_close['direction']))
        # a trade stamped on a weekend day or a holiday is no session of its own
        labor_day = {'SPY': cut(self.b['SPY'], '2026-09-04')}  # Monday 2026-09-07 was a holiday
        self.last = labor_day['SPY'][-1]['c']
        self.crash = self.last * 0.85
        for stamp, now, b in (('2026-09-26T15:00:00Z', et(2026, 9, 27, 12), None),  # Saturday 11:00 ET, read on Sunday
                              ('2026-09-07T20:00:00Z', et(2026, 9, 7, 17), labor_day)):  # Labor Day 16:00 ET, read at 17:00 ET
            y = self.lean(stamp, now, b)
            rows = (b or self.b)['SPY']
            self.assertEqual((y['direction'], y['signal_session'], [d['id'] for d in y['metric']['inputs']]), ('up', rows[-1]['d'], ['SPY:bar']),
                             stamp)
            # printed outside regular hours: never 'intraday' on a weekend or a holiday, never a session's close
            self.assertEqual(y['today_basis'], 'extended', stamp)
            self.assertIn('Outside regular hours, not part of the signal: -15.0% since the previous close', y['why'])

    def test_an_after_hours_print_is_never_the_sessions_close(self):
        # #392 review: IEX serves post-market prints as the latest trade until midnight ET (2026-09-25: QQQ 16:34:47 ET,
        # GLD 16:32, IWM 16:17, TLT 16:03, SPY 16:00:07), while the snapshot's dailyBar keeps the regular-session close.
        # The review's probe series: 126-day momentum at -0.1% on Thursday's close, so one more close decides its sign.
        b, eve = {'SPY': v_bars()}, et(2026, 9, 25, 17)  # Friday 17:00 ET; the bars run through Thursday
        prev = b['SPY'][-1]['c']
        fetched = '2026-09-25T21:00:00Z'  # each snapshot here was fetched at 17:00 ET, after the close
        lean = lambda live, bb=None, now=eve: regime.leaning('SPY', 'SPY', 'S&P 500', bb or b, live, RULES, {}, now)
        base = lean({})
        self.assertEqual((base['direction'], base['signals']['momentum_pct']), ('flat', -0.1))
        after = '2026-09-25T20:34:47Z'  # 16:34:47 ET
        # counted as Friday's close, a print at 100.5 turns the lean up (a 15:59:30 print shows the test can tell) ...
        self.assertEqual(lean({'SPY': {'price': 100.5, 'prev_close': prev, 'at': '2026-09-25T19:59:30Z', 'fetched_at': fetched}})['direction'], 'up')
        # ... printed at 16:34 ET it is not the close: the signal is Thursday's, exactly as without the trade
        x = lean({'SPY': {'price': 100.5, 'prev_close': prev, 'at': after}})
        self.assertEqual((x['direction'], x['confidence'], x['signals'], x['signal_session']),
                         (base['direction'], base['confidence'], base['signals'], '2026-09-24'))
        self.assertEqual([d['id'] for d in x['metric']['inputs']], ['SPY:bar'])
        self.assertEqual((x['today_pct'], x['today_basis']), (0.6006, 'extended'))  # 4 decimals (critic round 1, rank 26)
        # round 2: a print after the close (+ CLOSE_PRINT_GRACE_S) is not the closing context datum_status accepts
        self.assertEqual(x['today_metric']['status'], 'stale')
        self.assertIn('Outside regular hours, not part of the signal: +0.6% since the previous close', x['why'])
        self.assertNotIn('Last session', x['why'])
        # round 3: a move whose today_metric is stale is never the brief's latest move, whatever its basis
        self.assertNotIn('extended', regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0])
        # with the snapshot's regular-session bar (close 100.1) beside the 16:34 print at 99.8: the signal is the regular close
        fri = {'t': '2026-09-25T04:00:00Z', 'c': 100.1}
        y = lean({'SPY': {'price': 99.8, 'prev_close': prev, 'at': after, 'daily_bar': fri}})
        at_close = lean({'SPY': {'price': 100.1, 'prev_close': prev, 'at': '2026-09-25T19:59:30Z', 'daily_bar': fri, 'fetched_at': fetched}})
        close_trade = lean({'SPY': {'price': 100.1, 'prev_close': prev, 'at': '2026-09-25T19:59:30Z', 'fetched_at': fetched}})
        for other in (at_close, close_trade):
            self.assertEqual((y['direction'], y['confidence'], y['signals'], y['signal_session']),
                             (other['direction'], other['confidence'], other['signals'], other['signal_session']))
        self.assertEqual((y['direction'], y['confidence'], y['signal_session']), ('up', 'medium', '2026-09-25'))
        self.assertEqual({d['id']: d['status'] for d in y['metric']['inputs']}, {'SPY:bar': 'ok', 'SPY:daily_bar': 'ok'})
        self.assertEqual(y['metric']['live_source'], 'alpaca-iex')
        # today's move is the regular session's (100.1 / 99.9), not the post-market print's (99.8 / 99.9)
        self.assertEqual((y['today_pct'], y['today_basis']), (0.2002, 'session'))  # 4 decimals (critic round 1, rank 26)
        self.assertEqual(([d['id'] for d in y['today_metric']['inputs']], y['today_metric']['status'], y['today_metric']['source']),
                         (['SPY:daily_bar'], 'ok', 'alpaca-iex'))
        self.assertIn('Last session +0.2%', y['why'])
        self.assertNotIn('-0.1%', y['why'].split('momentum')[-1])
        # on Saturday, once Friday's bar arrived: counted once, and today's move is still the regular session's
        sat, with_bar = et(2026, 9, 26, 12), {'SPY': b['SPY'] + [{'d': '2026-09-25', 'o': 100.1, 'h': 100.1, 'l': 100.1, 'c': 100.1}]}
        z = lean({'SPY': {'price': 99.8, 'prev_close': prev, 'at': after, 'daily_bar': fri}}, with_bar, sat)
        self.assertEqual((z['direction'], z['signal_session'], [d['id'] for d in z['metric']['inputs']], z['today_pct'], z['today_basis']),
                         ('up', '2026-09-25', ['SPY:bar'], 0.2002, 'session'))  # 4 decimals (critic round 1, rank 26)
        # without the bar, Saturday serves the print as extended hours: neither 'session' nor 'intraday'
        w = lean({'SPY': {'price': 99.8, 'prev_close': prev, 'at': after}}, with_bar, sat)
        self.assertEqual((w['direction'], w['today_pct'], w['today_basis']), ('up', -0.1001, 'extended'))  # 4 decimals

    def test_a_completed_session_the_bars_hold_is_served_at_its_consolidated_close(self):
        # #2835 finding 1 (production, Saturday 2026-11-14): the tile served SPY's 13 Nov close at 754.27 from the IEX
        # snapshot's dailyBar while the SIP daily bars, which the chart reads, held it at 754.37. Here Friday's SIP close
        # is 100.3 over Thursday's 99.9; the IEX snapshot says 100.1 over 99.85.
        b = {'SPY': v_bars()}
        prev = b['SPY'][-1]['c']
        sip = {'SPY': b['SPY'] + [{'d': '2026-09-25', 'o': 100.0, 'h': 100.4, 'l': 99.8, 'c': 100.3}]}
        iex = {'SPY': {'price': 99.8, 'prev_close': prev - 0.05, 'at': '2026-09-25T20:34:47Z',
                       'daily_bar': {'t': '2026-09-25T04:00:00Z', 'c': 100.1}, 'fetched_at': '2026-09-26T16:00:00Z'}}
        sat = et(2026, 9, 26, 12)
        lean = lambda bb, feed=None, now=sat: regime.leaning('SPY', 'SPY', 'S&P 500', bb, iex, RULES, {}, now, feed)
        x = lean(sip)
        self.assertEqual((x['today_price'], x['today_pct'], x['today_basis'], x['today_session']),
                         (100.3, round((100.3 / prev - 1) * 100, 4), 'session', '2026-09-25'))
        self.assertEqual(([d['id'] for d in x['today_metric']['inputs']], x['today_metric']['source'], x['today_metric']['status']),
                         (['SPY:bar'], 'alpaca-sip', 'ok'))
        self.assertIn('consolidated tape', x['today_metric']['calc'])
        self.assertIn("Last session +0.4% on the daily bars' closes (alpaca-sip)", x['why'])
        # when SIP was refused and the bars came from IEX, the metric and the sentence name that feed
        y = lean(sip, 'alpaca-iex')
        self.assertEqual((y['today_price'], y['today_metric']['source']), (100.3, 'alpaca-iex'))
        self.assertIn("(alpaca-iex)", y['why'])
        # before the session's bar arrives (Friday 17:00 ET, bars through Thursday) the IEX snapshot stands in, named so
        z = lean(b, now=et(2026, 9, 25, 17))
        self.assertEqual((z['today_price'], z['today_basis'], z['today_metric']['source']), (100.1, 'session', 'alpaca-iex'))
        self.assertIn("on IEX's regular-session closes", z['why'])

    def test_the_closing_window_ends_at_the_close(self):
        eve = et(2026, 9, 25, 20, 30)
        ct = lambda stamp, now=eve, fetched=None: regime.closing_trade(
            {'price': 1.0, 'at': stamp, 'fetched_at': fetched or alpaca_ts(now)}, 'SPY', now)  # fetched when read
        self.assertTrue(ct('2026-09-25T19:59:30Z'))  # 15:59:30 ET
        self.assertTrue(ct('2026-09-25T20:00:01Z'))  # within CLOSE_PRINT_GRACE_S of 16:00 ET
        # round 3: the same print from a snapshot fetched before the close (then served again after failed refreshes)
        self.assertFalse(ct('2026-09-25T19:59:30Z', fetched='2026-09-25T19:59:31Z'))
        self.assertFalse(regime.closing_trade({'price': 1.0, 'at': '2026-09-25T19:59:30Z'}, 'SPY', eve))  # no fetch time
        for stamp in ('2026-09-25T20:00:07Z', '2026-09-25T20:03:00Z', '2026-09-25T20:34:47Z', '2026-09-25T23:59:00Z'):
            self.assertFalse(ct(stamp), stamp)  # post-market prints: 16:00:07, 16:03, 16:34:47 and 19:59 ET
        self.assertFalse(ct('2026-11-27T18:30:00Z', et(2026, 11, 27, 14)))  # 13:30 ET, after the day after Thanksgiving's 13:00 close
        self.assertTrue(ct('2026-11-27T17:59:00Z', et(2026, 11, 27, 14)))
        rp = lambda stamp, symbol='SPY': regime.regular_print({'price': 1.0, 'at': stamp}, symbol)
        self.assertEqual([rp(s) for s in ('2026-09-25T13:29:00Z', '2026-09-25T13:30:00Z', '2026-09-25T20:00:00Z', '2026-09-25T20:34:47Z',
                                          '2026-09-26T15:00:00Z', '2026-09-07T15:00:00Z')],
                         [False, True, True, False, False, False])  # 09:29 and 09:30 ET, 16:00, 16:34 ET, a Saturday, Labor Day
        self.assertTrue(rp('2026-09-26T15:00:00Z', 'BTC/USD'))  # crypto trades 24/7

    def test_a_stale_snapshot_is_never_the_last_session(self):
        # #392 review: a snapshot that was not refreshed still serves an older session's close. The review's probe: bars
        # through Tuesday 2026-09-22, read Wednesday 12:00 ET, the latest trade Monday's 15:59:30 ET print
        wed, mon_close = et(2026, 9, 23, 12), '2026-09-21T19:59:30Z'
        b = {'SPY': cut(self.b['SPY'], '2026-09-22')}
        self.last = b['SPY'][-1]['c']
        self.crash = self.last * 0.97
        x, base = self.lean(mon_close, wed, b), self.lean(None, wed, b)
        self.assertEqual((x['direction'], x['confidence'], x['signals'], x['signal_session']),
                         (base['direction'], base['confidence'], base['signals'], '2026-09-22'))
        self.assertEqual((x['today_pct'], x['today_basis'], x['today_metric']['status']), (-3.0, 'stale', 'stale'))
        self.assertNotIn('Last session', x['why'])
        self.assertIn('Stale, not part of the signal: the latest price is from 2026-09-21, before the last session '
                      '(2026-09-22); -3.0% since its previous close', x['why'])
        fact = regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0]
        self.assertEqual([k for k in ('intraday', 'extended', 'stale', 'session') if k in fact], [])  # never quoted as today's
        # the same print is the last session's close only while Monday is the last closed session (the NYSE calendar)
        ct = lambda now: regime.closing_trade({'price': 1.0, 'at': mon_close, 'fetched_at': '2026-09-21T20:00:10Z'}, 'SPY', now)
        self.assertEqual([ct(now) for now in (et(2026, 9, 21, 16, 30), et(2026, 9, 22, 9), et(2026, 9, 22, 16, 30), wed)],
                         [True, True, False, False])
        mon_bar, seen = {'t': '2026-09-21T04:00:00Z', 'c': 1.0}, '2026-09-21T20:00:27Z'  # a quote at 16:00:27 ET
        self.assertEqual(regime.session_bar({'daily_bar': mon_bar, 'seen_at': seen}, 'SPY', et(2026, 9, 22, 9)),
                         {'d': '2026-09-21', **mon_bar, 'seen_at': '2026-09-21T20:00:27+00:00'})
        self.assertIsNone(regime.session_bar({'daily_bar': mon_bar, 'seen_at': seen}, 'SPY', wed))
        self.assertIsNone(regime.session_bar({'daily_bar': mon_bar}, 'SPY', et(2026, 9, 22, 9)))  # nothing shows it is final
        # with bars through Friday 2026-09-18, an older session's close (a trade, or the snapshot's bar beside a post-market
        # print) is not added to the signal: it would jump over Tuesday, the last session
        fri = {'SPY': cut(self.b['SPY'], '2026-09-18')}
        self.last = fri['SPY'][-1]['c']
        self.crash = self.last * 0.85
        on_monday = self.lean(mon_close, et(2026, 9, 21, 16, 30), fri)  # read on Monday evening it is Monday's close
        self.assertEqual((on_monday['direction'], on_monday['signal_session'], on_monday['today_basis']), ('down', '2026-09-21', 'session'))
        base = self.lean(None, wed, fri)
        for tip in ({'price': self.crash, 'prev_close': self.last, 'at': mon_close},
                    {'price': self.crash, 'prev_close': self.last, 'at': '2026-09-21T20:30:00Z',
                     'daily_bar': {'t': '2026-09-21T04:00:00Z', 'c': self.crash}}):
            y = regime.leaning('SPY', 'SPY', 'S&P 500', fri, {'SPY': tip}, RULES, {}, wed)
            self.assertEqual((y['direction'], y['signals'], y['signal_session'], [d['id'] for d in y['metric']['inputs']]),
                             (base['direction'], base['signals'], '2026-09-18', ['SPY:bar']), tip)
            self.assertEqual((y['direction'], y['today_basis']), ('up', 'stale'), tip)
        # crypto: a trade in 2026-09-24's last half hour UTC is that day's close on 2026-09-25 UTC, stale a day later
        live = {'BTC/USD': {'price': 1.0, 'prev_close': 1.0, 'at': '2026-09-24T23:50:00Z', 'fetched_at': '2026-09-25T00:04:59Z'}}
        basis = lambda now: regime.leaning('BTC', 'BTC/USD', 'Bitcoin', self.b, live, RULES, {}, now)['today_basis']
        self.assertEqual([basis(datetime(2026, 9, d, 0, 5, tzinfo=timezone.utc)) for d in (25, 26)], ['session', 'stale'])

    def test_the_snapshot_carries_its_regular_session_bar(self):
        # shaped like the review's read-only IEX snapshot of QQQ on 2026-09-25: latest trade 16:34:47 ET at 745.04, latest
        # quote about 16:57 ET, dailyBar close 744.44 (IEX's last regular-hours trade; the official SIP close was 744.50);
        # the previous close and the minute bar here are illustrative
        v = {'latestTrade': {'t': '2026-09-25T20:34:47.518222336Z', 'p': 745.04, 's': 5},
             'latestQuote': {'t': '2026-09-25T20:57:03.101Z', 'bp': 744.9, 'ap': 745.2},
             'minuteBar': {'t': '2026-09-25T20:34:00Z', 'c': 745.04},
             'dailyBar': {'t': '2026-09-25T04:00:00Z', 'o': 740.0, 'h': 746.0, 'l': 739.0, 'c': 744.44, 'v': 1},
             'prevDailyBar': {'t': '2026-09-24T04:00:00Z', 'c': 741.0}}
        snap = regime._snap(v)
        self.assertEqual(snap, {'price': 745.04, 'at': '2026-09-25T20:34:47.518222336Z', 'prev_close': 741.0,
                                'daily_bar': {'t': '2026-09-25T04:00:00Z', 'c': 744.44}, 'seen_at': '2026-09-25T20:57:03.101Z'})
        self.assertEqual(regime._snap({'latestTrade': {'t': 'x', 'p': 1}}), {'price': 1.0, 'at': 'x', 'prev_close': None, 'seen_at': None})
        qqq = {'QQQ': session_bars([700.0] * 5)}  # through Thursday 2026-09-24
        self.assertEqual(regime.completed_tip(qqq, {'QQQ': snap}, 'QQQ', et(2026, 9, 25, 17)),
                         {'price': 744.44, 'at': '2026-09-25T04:00:00Z', 'session': '2026-09-25', 'basis': 'daily_bar'})
        # before the close the snapshot's bar is the unfinished session: no close yet
        self.assertIsNone(regime.completed_tip(qqq, {'QQQ': snap}, 'QQQ', et(2026, 9, 25, 15, 59)))
        # crypto's snapshot bar is today's unfinished day: never read as a close
        self.assertIsNone(regime.session_bar({'daily_bar': {'t': '2026-09-24T00:00:00Z', 'c': 1.0}}, 'BTC/USD', et(2026, 9, 25, 17)))

    def test_crypto_sessions_end_at_midnight_utc(self):
        last = self.b['BTC/USD'][-1]['c']  # UTC daily bars through 2026-09-24
        tip = {'price': last * 0.7, 'prev_close': last, 'at': '2026-09-25T23:50:00Z'}
        lean = lambda now: regime.leaning('BTC', 'BTC/USD', 'Bitcoin', self.b, {'BTC/USD': {**tip, 'fetched_at': alpaca_ts(now)}}, RULES, {}, now)
        before = lean(datetime(2026, 9, 25, 23, 55, tzinfo=timezone.utc))
        self.assertEqual((before['direction'], before['signal_session'], before['today_basis']), ('up', '2026-09-24', 'intraday'))
        after = lean(datetime(2026, 9, 26, 0, 5, tzinfo=timezone.utc))
        self.assertEqual((after['direction'], after['signal_session'], after['today_basis']), ('down', '2026-09-25', 'session'))
        self.assertEqual({d['id']: d['calendar'] for d in after['metric']['inputs']}, {'BTC/USD:bar': 'utc', 'BTC/USD:trade': 'utc'})

    def test_the_read_labels_the_signal_completed_and_the_move_intraday(self):
        x = self.lean('2026-09-25T16:25:00Z', NOW)
        self.assertTrue(x['why'].startswith('On completed daily closes through 2026-09-24: '), x['why'])
        self.assertIn('Intraday, not part of the signal: -15.0% since the previous close', x['why'])
        _, summary = regime.summarize({}, {}, [x], [], [], [], {})
        self.assertIn("On completed daily closes, the bot's trend rules lean up on SPY.", summary)
        f = regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0]
        self.assertEqual((f['direction'], f['signal_session']), ('up', '2026-09-24'))
        self.assertEqual(f['intraday'], {'today_pct': -15.0, 'against_lean': True, 'note': 'unfinished session; not part of the signal'})
        done = regime.brief_facts({'today': {'leanings': [self.lean('2026-09-25T19:59:30Z', et(2026, 9, 25, 16, 30))]}})['leanings'][0]
        self.assertNotIn('intraday', done)  # a completed session's move is part of the signal, not an intraday value



def alpaca_ts(t):
    """An aware time as Alpaca writes it (UTC, ``Z``)."""
    return t.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


class StaleSnapshots(unittest.TestCase):
    """#392 review round 2: ``regime.cached`` keeps serving the last good IEX snapshot after a failed refresh, and every
    snapshot carries a dailyBar. A snapshot last refreshed mid-session carries that session's partial bar: read after the
    close it is neither the completed session's close nor today's move, and never reads ok. The review's probe series:
    126-day momentum at -0.1% on Thursday 2026-09-24's close, so one more close decides the lean."""

    def setUp(self):
        self.b = {'SPY': v_bars()}
        self.prev = self.b['SPY'][-1]['c']
        self.base = self.lean({}, et(2026, 9, 25, 16, 30))

    def lean(self, live, now, b=None):
        return regime.leaning('SPY', 'SPY', 'S&P 500', b or self.b, live, RULES, {}, now)

    def snap(self, day, prev, close, trade_at, quote_at=None, trade=None, fetched=None):
        """The production shape (``regime._snap`` of latestTrade, latestQuote, dailyBar and prevDailyBar; ``fetched``: the
        fetch time ``live_prices`` stamps, absent when not given)."""
        v = {'latestTrade': {'t': alpaca_ts(trade_at), 'p': trade or close}, 'dailyBar': {'t': f'{day}T04:00:00Z', 'c': close},
             'prevDailyBar': {'t': '2026-09-24T04:00:00Z', 'c': prev}}
        if quote_at:
            v['latestQuote'] = {'t': alpaca_ts(quote_at), 'bp': close, 'ap': close}
        return regime._snap(v, alpaca_ts(fetched) if fetched else None)

    def test_a_mid_session_snapshot_read_after_the_close_is_not_the_close(self):
        self.assertEqual((self.base['direction'], self.base['signal_session']), ('flat', '2026-09-24'))
        snap = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 12, 25))  # last refreshed Friday 12:25 ET
        self.assertEqual(snap['seen_at'], '2026-09-25T16:25:00Z')
        for now in (et(2026, 9, 25, 16, 30), et(2026, 9, 25, 20), et(2026, 9, 26, 12)):  # Friday evening, Saturday
            x = self.lean({'SPY': snap}, now)
            self.assertEqual((x['direction'], x['confidence'], x['signals'], x['signal_session']),
                             (self.base['direction'], self.base['confidence'], self.base['signals'], '2026-09-24'), now)
            self.assertEqual([d['id'] for d in x['metric']['inputs']], ['SPY:bar'], now)
            self.assertEqual((x['today_basis'], x['today_metric']['status']), ('stale', 'stale'), now)
            self.assertNotIn('Last session', x['why'])
            self.assertIn("Stale, not part of the signal: the latest price is a 2026-09-25 price from a snapshot taken before "
                          "that session's close, not its close; +0.6% since its previous close", x['why'])
            self.assertEqual([k for k in ('intraday', 'extended') if k in regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0]], [])
        # read during the session it is today's unfinished move
        live = self.lean({'SPY': snap}, et(2026, 9, 25, 12, 30))
        self.assertEqual((live['today_basis'], live['today_metric']['status'], live['signal_session']), ('intraday', 'ok', '2026-09-24'))
        # the next session: a Tuesday 12:00 snapshot still served on Wednesday 12:00, bars through Tuesday
        b = {'SPY': session_bars([r['c'] for r in self.b['SPY']], end='2026-09-22')}
        tue = self.snap('2026-09-22', b['SPY'][-2]['c'], 100.5, et(2026, 9, 22, 12))
        y = self.lean({'SPY': tue}, et(2026, 9, 23, 12), b)
        self.assertEqual((y['today_basis'], y['today_metric']['status'], y['signal_session']), ('stale', 'stale', '2026-09-22'))
        self.assertNotIn('Last session', y['why'])

    def test_a_post_close_snapshot_is_the_close(self):
        # shaped like the review's IEX snapshot of SPY on 2026-09-25: latest trade 16:00:07 ET (a post-market print),
        # latest quote 16:00:27 ET; the dailyBar close is IEX's last regular-hours trade
        snap = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 16, 0, 7), et(2026, 9, 25, 16, 0, 27), trade=100.2)
        for now in (et(2026, 9, 25, 16, 30), et(2026, 9, 25, 20)):
            x = self.lean({'SPY': snap}, now)
            self.assertEqual((x['direction'], x['signal_session'], x['today_basis'], x['today_pct']), ('up', '2026-09-25', 'session', 0.6006))
            self.assertEqual((x['metric']['status'], x['today_metric']['status']), ('ok', 'ok'))
            bar = next(d for d in x['metric']['inputs'] if d['id'] == 'SPY:daily_bar')
            self.assertEqual((bar['observed_session'], bar['observed_at'], bar['observed_at_basis'], bar['status']),
                             ('2026-09-25', '2026-09-25T20:00:27+00:00', 'snapshot', 'ok'))
            self.assertEqual(x['today_metric']['observed_at'], '2026-09-25T20:00:27+00:00')
            self.assertIn("On completed daily closes through 2026-09-25 (2026-09-25's close is IEX's last regular-hours trade, "
                          "a proxy until its official daily bar arrives): ", x['why'])
            self.assertIn("Last session +0.6% on IEX's regular-session closes", x['why'])
        # USO's latest quote on 2026-09-25 was 16:00:00.0045 ET: at the close, so the bar is final
        uso = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 15, 59, 50), None)
        uso = {**uso, 'seen_at': '2026-09-25T20:00:00.004500000Z'}
        self.assertEqual(regime.session_bar(uso, 'SPY', et(2026, 9, 25, 16, 30))['seen_at'], '2026-09-25T20:00:00.004500+00:00')
        # round 3: the same bar with nothing after 15:59:30 is final only when the fetch time says so. Fetched at 16:00:10
        # (before any post-close quote) it is; last refreshed at 15:59:30, or with no fetch time, neither its bar nor its
        # trade is the close (a snapshot last refreshed in the closing half hour does not know the close)
        read = et(2026, 9, 25, 16, 30)
        final = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 15, 59, 30), fetched=et(2026, 9, 25, 16, 0, 10))
        self.assertEqual(regime.session_bar(final, 'SPY', read)['seen_at'], '2026-09-25T20:00:10+00:00')
        y = self.lean({'SPY': final}, read)
        self.assertEqual((y['direction'], y['signal_session'], y['today_basis']), ('up', '2026-09-25', 'session'))
        self.assertEqual([d['id'] for d in y['metric']['inputs']], ['SPY:bar', 'SPY:daily_bar'])
        for early in (self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 15, 59, 30), fetched=et(2026, 9, 25, 15, 59, 30)),
                      self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 15, 59, 30))):
            self.assertIsNone(regime.session_bar(early, 'SPY', read))
            self.assertFalse(regime.closing_trade(early, 'SPY', read))
            z = self.lean({'SPY': early}, read)
            self.assertEqual((z['direction'], z['signal_session'], z['today_basis'], z['today_metric']['status']),
                             ('flat', '2026-09-24', 'stale', 'stale'))
        # a listed early close (the day after Thanksgiving, 13:00 ET): a 13:00:05 ET quote shows the bar is final
        b = {'SPY': session_bars([r['c'] for r in self.b['SPY']], end='2026-11-25')}
        thx = {'daily_bar': {'t': '2026-11-27T05:00:00Z', 'c': 1.0}, 'seen_at': '2026-11-27T18:00:05Z', 'price': 1.0,
               'at': '2026-11-27T17:59:00Z', 'prev_close': 1.0}
        self.assertEqual(regime.session_bar(thx, 'SPY', et(2026, 11, 27, 13, 30))['d'], '2026-11-27')
        self.assertIsNone(regime.session_bar({**thx, 'seen_at': '2026-11-27T17:59:30Z'}, 'SPY', et(2026, 11, 27, 13, 30)))
        self.assertEqual(self.lean({'SPY': thx}, et(2026, 11, 27, 13, 30), b)['signal_session'], '2026-11-27')

    def test_the_snapshot_bar_is_judged_by_its_observation_time(self):
        bar = lambda at: regime.datum('SPY:daily_bar', 'snapshot', 'nyse', '2026-09-25', at=at)
        final, partial = bar('2026-09-25T20:00:27Z'), bar('2026-09-25T16:25:00Z')
        self.assertEqual((final['observed_session'], final['observed_at']), ('2026-09-25', '2026-09-25T20:00:27+00:00'))
        st = lambda d, now: regime.datum_status(d, now)
        self.assertEqual([st(final, now) for now in (et(2026, 9, 25, 16, 30), et(2026, 9, 26, 12), et(2026, 9, 28, 8))], ['ok'] * 3)
        self.assertEqual(st(final, et(2026, 9, 28, 10)), 'stale')  # Monday 10:00 ET: the snapshot is 2.5 days old in the session
        self.assertEqual(st(final, et(2026, 9, 29, 8)), 'stale')  # Tuesday: Monday is the last session
        self.assertEqual([st(partial, et(2026, 9, 25, 16, 30)), st(bar(None), et(2026, 9, 25, 16, 30))], ['stale', 'stale'])

    def test_a_trades_closing_context_ends_at_the_close(self):
        # round 2: outside hours the leaning's trade (a session's close; it carries its snapshot's fetch time) is the
        # closing context only up to CLOSE_PRINT_GRACE_S after the close, and (round 3) only from a snapshot fetched after it
        eve = et(2026, 9, 25, 17)
        trade = lambda t, fetched=eve: regime.datum('SPY:trade', 'trade', at=t, fetched_at=fetched)
        prints = [et(2026, 9, 25, 15, 59, 59), et(2026, 9, 25, 16, 0, 2), et(2026, 9, 25, 16, 0, 3), et(2026, 9, 25, 16, 34, 47)]
        self.assertEqual([regime.datum_status(trade(t), eve) for t in prints], ['ok', 'ok', 'stale', 'stale'])
        self.assertEqual(regime.datum_status(trade(prints[0], et(2026, 9, 25, 15, 59, 59)), eve), 'stale')  # fetched before the close
        self.assertEqual(regime.datum_status(trade(prints[0], et(2026, 9, 25, 15, 59, 59)), et(2026, 9, 25, 15, 59, 59)), 'ok')  # intraday
        served = regime.metric('m', 'value', ['SPY'], 'pct', '1d', 'c', 'leaning_today', [trade(prints[0])], eve, 1, 1, 'alpaca-iex')
        self.assertEqual(set(served['inputs'][0]), {'id', 'observed_session', 'observed_at', 'observed_at_basis', 'calendar', 'status'})
        # round 3: a regime component's live trade is its latest price, not a session's close: a post-market print read in
        # the evening keeps develop's closing-context rule (no upper end), as the #392 review's evening regime requires
        component = lambda t: regime.datum('SPY:trade', 'trade', at=t)
        self.assertEqual([regime.datum_status(component(t), eve) for t in prints], ['ok'] * 4)
        self.assertEqual(regime.datum_status(component(et(2026, 9, 25, 15, 29)), eve), 'stale')
        # a quote keeps the window's open end: the VIX index is quoted until 16:15 ET
        self.assertEqual(regime.datum_status(regime.datum('VIX:quote', 'quote', at=et(2026, 9, 25, 16, 14)), eve), 'ok')

    def test_a_closed_sessions_mid_session_price_is_never_intraday(self):
        tip = {'price': 100.5, 'prev_close': self.prev, 'at': alpaca_ts(et(2026, 9, 25, 12, 25))}  # no dailyBar
        for now in (et(2026, 9, 25, 17), et(2026, 9, 26, 12), et(2026, 9, 28, 10)):  # Friday evening, Saturday, Monday 10:00
            x = self.lean({'SPY': tip}, now)
            self.assertEqual(x['today_basis'], 'stale', now)
            self.assertNotIn('intraday', regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0])
        self.assertEqual(self.lean({'SPY': tip}, et(2026, 9, 25, 15, 59, 59))['today_basis'], 'intraday')
        # crypto: only a trade of today's UTC day is intraday; a finished day's trade outside its last half hour is stale
        btc = market()
        live = lambda at, now: {'BTC/USD': {'price': 1.0, 'prev_close': 1.0, 'at': at, 'fetched_at': alpaca_ts(now)}}  # fetched when read
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
        basis = lambda at, now: regime.leaning('BTC', 'BTC/USD', 'Bitcoin', btc, live(at, now), RULES, {}, now)['today_basis']
        self.assertEqual([basis('2026-09-25T23:29:59Z', utc(2026, 9, 26)), basis('2026-09-25T23:30:00Z', utc(2026, 9, 26)),
                          basis('2026-09-26T00:00:00Z', utc(2026, 9, 26)), basis('2026-09-26T00:00:00Z', utc(2026, 9, 27, 0, 5))],
                         ['stale', 'session', 'intraday', 'stale'])

    def test_a_missing_session_is_marked_not_skipped(self):
        # the bars stop at Wednesday 2026-09-23 (Thursday's bar is missing); Friday's post-close snapshot is not appended
        b = {'SPY': cut(self.b['SPY'], '2026-09-23')}
        snap = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 16, 0, 7), et(2026, 9, 25, 16, 0, 27))
        now = et(2026, 9, 25, 16, 30)
        self.assertIsNone(regime.completed_tip(b, {'SPY': snap}, 'SPY', now))
        self.assertEqual(regime.missing_session(b['SPY'], '2026-09-25', 'SPY'), '2026-09-24')
        x = self.lean({'SPY': snap}, now, b)
        self.assertEqual((x['signal_session'], [d['id'] for d in x['metric']['inputs']], x['metric']['status']),
                         ('2026-09-23', ['SPY:bar'], 'stale'))
        self.assertIn("2026-09-25's close is left out: the daily bars stop at 2026-09-23, and 2026-09-24 is missing.", x['why'])
        self.assertEqual(x['today_basis'], 'session')  # Friday's own move, from the snapshot's closes
        # crypto: the UTC day before the trade's must be the last bar's
        btc = {'BTC/USD': cut(market()['BTC/USD'], '2026-09-23')}
        live = {'BTC/USD': {'price': 1.0, 'prev_close': 1.0, 'at': '2026-09-25T23:50:00Z', 'fetched_at': '2026-09-26T00:04:59Z'}}
        self.assertIsNone(regime.completed_tip(btc, live, 'BTC/USD', datetime(2026, 9, 26, 0, 5, tzinfo=timezone.utc)))
        self.assertTrue(regime.closing_trade(live['BTC/USD'], 'BTC/USD', datetime(2026, 9, 26, 0, 5, tzinfo=timezone.utc)))  # the gap alone

    def test_the_headline_never_presents_a_stale_move_as_todays(self):
        stale = self.lean({'SPY': self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 12, 25))}, et(2026, 9, 25, 17))
        post = self.lean({'SPY': {'price': 100.5, 'prev_close': self.prev, 'at': alpaca_ts(et(2026, 9, 25, 16, 34, 47))}}, et(2026, 9, 25, 17))
        pre = self.lean({'SPY': {'price': 100.5, 'prev_close': self.prev, 'at': alpaca_ts(et(2026, 9, 25, 9, 15))}}, et(2026, 9, 25, 9, 35))
        intraday = self.lean({'SPY': {'price': 100.5, 'prev_close': self.prev, 'at': alpaca_ts(et(2026, 9, 25, 12, 25))}}, et(2026, 9, 25, 12, 30))
        head = lambda x: regime.summarize({}, {}, [x], [], [], [], {})[0]
        # #409 item 2: a pre-market print read early in the session is not a regular-hours price of the open session, so
        # its move reads stale (it read ok before): an 'extended' move never pairs with ok
        self.assertEqual([(x['today_basis'], x['today_metric']['status']) for x in (stale, post, pre, intraday)],
                         [('stale', 'stale'), ('extended', 'stale'), ('extended', 'stale'), ('intraday', 'ok')])
        self.assertNotIn('S&P 500', head(stale))
        self.assertNotIn('S&P 500', head(post))  # a post-market print is past the close's context: its metric reads stale
        self.assertNotIn('S&P 500', head(pre))
        self.assertIn('S&P 500 +0.6%', head(intraday))
        self.assertNotIn('outside regular hours', head(intraday))
        btc = {'asset': 'BTC', 'direction': 'up', 'today_pct': -2.0, 'today_metric': {'status': 'ok'}}
        self.assertNotIn('bitcoin', head({**btc, 'today_basis': 'stale'}))
        self.assertIn('bitcoin -2.0%', head({**btc, 'today_basis': 'intraday'}))
        self.assertNotIn('bitcoin', head({**btc, 'today_basis': 'intraday', 'today_metric': None}))  # no provenance, not shown

    def test_a_move_whose_metric_is_stale_is_never_todays_whatever_its_basis(self):
        # round 3: regime.cached serves the last good snapshot after failed refreshes. One stuck at Thursday's close
        # (fetched Thursday 16:00:30 ET) read during Friday's session is Thursday's completed session ('session'), but its
        # today_metric reads stale: the headline and the brief never show it as the latest move
        rows = self.b['SPY']
        head = lambda x: regime.summarize({}, {}, [x], [], [], [], {})[0]
        fact = lambda x: regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0]
        thu = self.snap('2026-09-24', rows[-2]['c'], rows[-1]['c'], et(2026, 9, 24, 16, 0, 7), et(2026, 9, 24, 16, 0, 27),
                        fetched=et(2026, 9, 24, 16, 0, 30))
        fresh = self.lean({'SPY': thu}, et(2026, 9, 24, 20))  # Thursday evening: the same snapshot is the latest close
        self.assertEqual((fresh['today_basis'], fresh['today_metric']['status']), ('session', 'ok'))
        self.assertIn(f"S&P 500 {fresh['today_pct']:+.1f}%", head(fresh))
        for now in (et(2026, 9, 25, 9, 30), et(2026, 9, 25, 11), et(2026, 9, 25, 15, 59, 59)):
            x = self.lean({'SPY': thu}, now)
            self.assertEqual((x['today_basis'], x['today_metric']['status'], x['today_metric']['observed_session']),
                             ('session', 'stale', '2026-09-24'), now)
            self.assertIsNotNone(x['today_pct'])
            self.assertNotIn('S&P 500', head(x), now)
            self.assertEqual([k for k in ('intraday', 'extended', 'session', 'stale') if k in fact(x)], [], now)
        # Friday's final snapshot (fetched after the close) still served during Monday's session
        fri = self.snap('2026-09-25', self.prev, 100.5, et(2026, 9, 25, 16, 0, 7), et(2026, 9, 25, 16, 0, 27), trade=100.2,
                        fetched=et(2026, 9, 25, 16, 0, 30))
        self.assertIn('S&P 500 +0.6%', head(self.lean({'SPY': fri}, et(2026, 9, 25, 20))))
        mon = self.lean({'SPY': fri}, et(2026, 9, 28, 10))
        self.assertEqual((mon['today_basis'], mon['today_metric']['status']), ('session', 'stale'))
        self.assertNotIn('S&P 500', head(mon))
        # an intraday trade the cache has served for an hour: the open session's, but stale
        tip = {'price': 100.5, 'prev_close': self.prev, 'at': alpaca_ts(et(2026, 9, 25, 10)), 'fetched_at': alpaca_ts(et(2026, 9, 25, 10, 0, 1))}
        ok, old = self.lean({'SPY': tip}, et(2026, 9, 25, 10, 20)), self.lean({'SPY': tip}, et(2026, 9, 25, 11))
        self.assertEqual([(x['today_basis'], x['today_metric']['status']) for x in (ok, old)], [('intraday', 'ok'), ('intraday', 'stale')])
        self.assertIn('S&P 500 +0.6%', head(ok))
        self.assertIn('intraday', fact(ok))
        self.assertNotIn('S&P 500', head(old))
        self.assertNotIn('intraday', fact(old))
        # crypto: a UTC day's closing trade from a snapshot fetched at 00:04:59 is that day's move; read at 00:31 it is stale
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
        btc = lambda now: regime.leaning('BTC', 'BTC/USD', 'Bitcoin', market(), {'BTC/USD': {
            'price': 1.0, 'prev_close': 1.0, 'at': '2026-09-25T23:50:00Z', 'fetched_at': '2026-09-26T00:04:59Z'}}, RULES, {}, now)
        early, late = btc(utc(2026, 9, 26, 0, 5)), btc(utc(2026, 9, 26, 0, 31))
        self.assertEqual([(x['today_basis'], x['today_metric']['status']) for x in (early, late)], [('session', 'ok'), ('session', 'stale')])
        self.assertIn('bitcoin +0.0%', head(early))
        self.assertNotIn('bitcoin', head(late))


class ClosingWindowSnapshots(unittest.TestCase):
    """#392 review round 3: ``regime.cached`` keeps serving the last good snapshot after a failed refresh. One last
    refreshed in the closing half hour (15:31-15:59 ET) does not know the close either, and its own stamps (``seen_at``)
    cannot tell it from one fetched at 16:00:10 before any post-close quote. ``live_prices`` stamps each snapshot with its
    fetch time (``fetched_at``); a snapshot fetched before a session's end is never that session's close, bar or trade.
    The review's probe series: 126-day momentum at -0.1% on Thursday 2026-09-24's close, so one more close decides."""

    def setUp(self):
        self.b = {'SPY': v_bars()}
        self.prev = self.b['SPY'][-1]['c']

    def lean(self, live, now, b=None):
        return regime.leaning('SPY', 'SPY', 'S&P 500', b or self.b, live, RULES, {}, now)

    def raw(self, stamp, day='2026-09-25', prev=None):
        """An IEX snapshot whose own stamps end at ``stamp``, trading at 100.5 (99.9 the previous close)."""
        return {'latestTrade': {'t': alpaca_ts(stamp), 'p': 100.5}, 'latestQuote': {'t': alpaca_ts(stamp), 'bp': 100.5, 'ap': 100.5},
                'dailyBar': {'t': f'{day}T04:00:00Z', 'c': 100.5}, 'prevDailyBar': {'c': prev or self.prev}}

    def tip(self, stamp, fetched, **kw):
        return {**regime._snap(self.raw(stamp, **kw)), 'fetched_at': alpaca_ts(fetched)}

    def test_a_snapshot_refreshed_in_the_closing_half_hour_is_not_the_close(self):
        base = self.lean({}, et(2026, 9, 25, 20))
        self.assertEqual((base['direction'], base['signal_session']), ('flat', '2026-09-24'))
        for hms in ((15, 31), (15, 45), (15, 59, 30)):
            tip = self.tip(et(2026, 9, 25, *hms), et(2026, 9, 25, *hms) + timedelta(seconds=1))  # every refresh after it failed
            for now in (et(2026, 9, 25, 16, 30), et(2026, 9, 25, 20), et(2026, 9, 26, 12)):
                x = self.lean({'SPY': tip}, now)
                self.assertEqual((x['direction'], x['signals'], x['signal_session']), (base['direction'], base['signals'], '2026-09-24'),
                                 (hms, now))
                self.assertIsNone(regime.completed_tip(self.b, {'SPY': tip}, 'SPY', now))
                self.assertEqual([d['id'] for d in x['metric']['inputs']], ['SPY:bar'], (hms, now))
                # #122 item 2: 20 minutes after Friday's close the daily bars are due to hold Friday (bars_through), so bars
                # through Thursday read stale from then on, Friday evening as on Saturday; this snapshot cannot supply Friday
                self.assertEqual(x['metric']['status'], 'stale', (hms, now))
                self.assertEqual((x['today_basis'], x['today_metric']['status']), ('stale', 'stale'), (hms, now))
                self.assertIn("Stale, not part of the signal: the latest price is a 2026-09-25 price from a snapshot taken before "
                              "that session's close, not its close; +0.6% since its previous close", x['why'])
                self.assertNotIn('Last session', x['why'])
                self.assertNotIn('S&P 500', regime.summarize({}, {}, [x], [], [], [], {})[0])
                fact = regime.brief_facts({'today': {'leanings': [x]}})['leanings'][0]
                self.assertEqual((fact['direction'], fact['signal_session']), ('flat', '2026-09-24'))
                self.assertEqual([k for k in ('intraday', 'extended', 'session', 'stale') if k in fact], [])
        # a listed half day (the day after Thanksgiving closes at 13:00 ET): snapshots of 12:40 and 12:59 read at 13:30
        b = {'SPY': session_bars([r['c'] for r in self.b['SPY']], end='2026-11-25')}
        half = et(2026, 11, 27, 13, 30)
        for hm in ((12, 40), (12, 59)):
            tip = self.tip(et(2026, 11, 27, *hm), et(2026, 11, 27, *hm, 1), day='2026-11-27', prev=b['SPY'][-1]['c'])
            x = self.lean({'SPY': tip}, half, b)
            self.assertEqual((x['direction'], x['signal_session'], x['today_basis'], x['today_metric']['status']),
                             ('flat', '2026-11-25', 'stale', 'stale'), hm)
        # crypto: a trade in a UTC day's last half hour from a snapshot fetched before midnight UTC is not that day's close
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
        btc = lambda fetched: regime.leaning('BTC', 'BTC/USD', 'Bitcoin', market(), {'BTC/USD': {
            'price': 1.0, 'prev_close': 1.0, 'at': '2026-09-25T23:50:00Z', 'fetched_at': fetched}}, RULES, {}, utc(2026, 9, 26, 0, 5))
        self.assertEqual([(x['signal_session'], x['today_basis'], x['today_metric']['status'])
                          for x in (btc('2026-09-25T23:50:01Z'), btc('2026-09-26T00:04:59Z'))],
                         [('2026-09-24', 'stale', 'stale'), ('2026-09-25', 'session', 'ok')])

    def test_a_snapshot_fetched_after_the_close_still_is_the_close(self):
        # fetched at 16:00:10, before any post-close quote: its newest own stamp is 15:59:30, and its bar is final
        tip = self.tip(et(2026, 9, 25, 15, 59, 30), et(2026, 9, 25, 16, 0, 10))
        for now in (et(2026, 9, 25, 16, 30), et(2026, 9, 25, 20)):
            x = self.lean({'SPY': tip}, now)
            self.assertEqual((x['direction'], x['signal_session'], x['today_basis'], x['today_pct']), ('up', '2026-09-25', 'session', 0.6006))
            self.assertEqual((x['metric']['status'], x['today_metric']['status']), ('ok', 'ok'))
            bar = next(d for d in x['metric']['inputs'] if d['id'] == 'SPY:daily_bar')
            self.assertEqual((bar['observed_at'], bar['status']), ('2026-09-25T20:00:10+00:00', 'ok'))  # the fetch time
        # without its dailyBar the trade in the closing window stands in, from a snapshot fetched after the close ...
        no_bar = {k: v for k, v in tip.items() if k != 'daily_bar'}
        now = et(2026, 9, 25, 16, 30)
        self.assertTrue(regime.closing_trade(no_bar, 'SPY', now))
        y = self.lean({'SPY': no_bar}, now)
        self.assertEqual((y['direction'], y['signal_session'], y['today_basis']), ('up', '2026-09-25', 'session'))
        self.assertEqual({d['id']: d['status'] for d in y['metric']['inputs']}, {'SPY:bar': 'ok', 'SPY:trade': 'ok'})
        self.assertEqual(y['today_metric']['status'], 'ok')
        self.assertIn("(2026-09-25's close is a trade from its last half hour, a proxy until its official daily bar arrives)", y['why'])
        self.assertIn('Last session +0.6% to a trade from its last half hour', y['why'])
        # ... never from one fetched a second before the close, nor one with no fetch time whose stamps predate the close
        for early in ({**no_bar, 'fetched_at': alpaca_ts(et(2026, 9, 25, 15, 59, 59))}, {k: v for k, v in no_bar.items() if k != 'fetched_at'}):
            self.assertFalse(regime.closing_trade(early, 'SPY', now))
            z = self.lean({'SPY': early}, now)
            self.assertEqual((z['direction'], z['signal_session'], z['today_basis'], z['today_metric']['status']),
                             ('flat', '2026-09-24', 'stale', 'stale'))

    def test_live_prices_stamps_each_snapshot_with_its_fetch_time(self):
        # the stamp rides inside the cached value, so a failed refresh serves the old snapshot with its old fetch time
        def clock(t):
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return t.astimezone(tz) if tz else t
            return Clock

        def read(t, snapshots):
            with patch.object(regime, 'datetime', clock(t)), patch.object(regime, '_alpaca_headers', return_value={'k': 'v'}), \
                    patch.object(regime.intel_mod, '_snapshots', side_effect=snapshots), \
                    patch.object(regime, '_fetch', side_effect=OSError('crypto down')), patch.dict(regime.TTL, {'snapshots': 0}), \
                    patch.dict(regime._STATUS):  # its fetch errors stay out of other tests' sources
                return regime.live_prices()
        raw = {'SPY': self.raw(et(2026, 9, 25, 15, 44, 59))}
        regime._CACHE.clear()
        try:
            first = read(et(2026, 9, 25, 15, 45), lambda headers, symbols: raw)
            self.assertEqual(first['SPY']['fetched_at'], '2026-09-25T19:45:00+00:00')
            kept = read(et(2026, 9, 25, 16, 30), OSError('503'))  # every refresh after 15:45 fails
            self.assertEqual(kept['SPY'], first['SPY'])
            x = self.lean(kept, et(2026, 9, 25, 16, 30))
            self.assertEqual((x['direction'], x['signal_session'], x['today_basis'], x['today_metric']['status']),
                             ('flat', '2026-09-24', 'stale', 'stale'))
            # the same payload fetched at 16:00:10 is the close
            regime._CACHE.clear()
            fresh = read(et(2026, 9, 25, 16, 0, 10), lambda headers, symbols: raw)
            self.assertEqual(fresh['SPY']['fetched_at'], '2026-09-25T20:00:10+00:00')
            y = self.lean(fresh, et(2026, 9, 25, 16, 30))
            self.assertEqual((y['direction'], y['signal_session'], y['today_basis'], y['today_metric']['status']),
                             ('up', '2026-09-25', 'session', 'ok'))
        finally:
            regime._CACHE.clear()


class EveningRegime(unittest.TestCase):
    """#392 review round 3: until the daily bars include a session, the regime components append each leg's latest IEX
    trade, on weekday evenings usually a post-market print. ``CLOSE_PRINT_GRACE_S`` belongs to the leaning's claim that a
    trade is a session's close; the components keep the latest-price rule, so their status matches the leanings'."""

    def read(self, trade_at):
        ny = lambda h, mi=0, s=0: alpaca_ts(et(2026, 9, 25, h, mi, s))
        b = market(up=True)  # bars through Thursday 2026-09-24
        last = {s: rows[-1]['c'] for s, rows in b.items()}
        raw = {s: {'latestTrade': {'p': last[s] * 1.002, 't': trade_at(s, ny)}, 'latestQuote': {'t': ny(16, 0, 27)},
                   'dailyBar': {'t': '2026-09-25T04:00:00Z', 'c': last[s] * 1.001}, 'prevDailyBar': {'c': last[s]}}
               for s in last if '/' not in s}
        inp = {**inputs(), 'bars': b, 'live': {s: regime._snap(v) for s, v in raw.items()}}
        q = {'price': 16.0, 'prev_close': 15.5, 'at': ny(16, 14)}
        inp['vix_quotes'] = {'VIX': q, 'VIX9D': {**q, 'price': 15.0}, 'VIX3M': {**q, 'price': 18.0}}
        now = et(2026, 9, 25, 16, 30)
        # no other test's fetch errors (regime.source_status) reach this read's sources
        with patch.object(regime, 'rules', return_value=RULES), patch.dict(regime._STATUS, clear=True):
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=inp, now=now)
        from lab.desk import session_summary
        return r, session_summary.facts(r, now, 600)['status']

    def test_post_market_prints_leave_the_evening_regime_as_fresh_as_closing_prints(self):
        # the #392 review's IEX snapshot of 2026-09-25: SPY 16:00:07, TLT 16:03, IWM 16:17, GLD 16:32, QQQ 16:34:47 ET
        post = {'SPY': (16, 0, 7), 'TLT': (16, 3), 'IWM': (16, 17), 'GLD': (16, 32), 'QQQ': (16, 34, 47), 'HYG': (16, 5), 'IEF': (16, 5)}
        closing, closing_facts = self.read(lambda s, ny: ny(15, 59, 59))
        after, after_facts = self.read(lambda s, ny: ny(*post.get(s, (15, 59, 59))))
        self.assertEqual((closing['regime']['metric']['status'], closing['regime']['metric']['affected'], closing_facts), ('ok', [], 'ok'))
        self.assertEqual((after['regime']['metric']['status'], after['regime']['metric']['affected'], after_facts), ('ok', [], 'ok'))
        self.assertEqual(after['regime']['score'], closing['regime']['score'])  # same prices, only the print times differ
        # the leanings built from the same snapshots agree: Friday's regular-session close, fresh
        etfs = {x['symbol']: (x['today_basis'], x['today_metric']['status']) for x in after['today']['leanings'] if '/' not in x['symbol']}
        self.assertEqual(set(etfs.values()), {('session', 'ok')})
        self.assertEqual(len(etfs), 7)


PLAN ={'status': 'preview', 'session_at': '2026-09-28T09:30:00-04:00', 'computed_at': '2026-09-25T16:00:00+00:00',
        'orders': [{'symbol': 'SPY', 'side': 'sell', 'qty': '3'}, {'symbol': 'TLT', 'side': 'sell', 'qty': '31', 'position_effect': 'sell_short'},
                   {'symbol': 'NVDA', 'side': 'buy', 'qty': '5'}, {'symbol': 'MSFT', 'side': 'sell', 'qty': '3'}],
        'sleeves': {'etf-sma-trend': {'shares': {'SPY': 12}, 'explain': {'SPY': {'close': 767, 'distance_pct': 0.062}}},
                    'etf-tsmom-ls': {'shares': {'SPY': 2, 'TLT': -31}, 'explain': {'SPY': {'momentum': 0.2}, 'TLT': {'momentum': -0.059}}}},
        'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'orders': [],
                   'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 5000}, 'explain': {'BTC/USD': {'momentum': 0.3}}}}}}
ACCOUNT = {'positions': [{'symbol': 'SPY', 'qty': '17', 'side': 'long', 'current_price': 767}, {'symbol': 'MSFT', 'qty': '3', 'side': 'long'},
                         {'symbol': 'VNQ', 'qty': '100', 'side': 'long'},
                         {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'qty': '0.1', 'market_value': '6000', 'current_price': 60000}],
           'stops': {'crypto-trend': {'BTC/USD': {'stop': 57000, 'blocked': False, 'rule': '2×ATR stop, checked every minute'}}},
           'ai_ideas': {'ideas': {'nv': {'symbol': 'NVDA', 'side': 'long', 'status': 'pending', 'stop_pct': 5, 'horizon_days': 3,
                                         'thesis': 'standout with news'},
                                  'aa': {'symbol': 'AAPL', 'side': 'long', 'status': 'open', 'stop_pct': 4, 'target_pct': 8,
                                         'horizon_days': 5, 'thesis': 'iPhone cycle'}}}}
CARDS = {'ai_forecast': {'status': 'incubating', 'events': 3}, 'cross_venue': {'status': 'failing', 'events': 60},
         'crypto_fair': {'status': 'incubating', 'events': 12}, 'event_consensus': {'status': 'incubating'},
         'weather_fair': {'status': 'incubating'},
         'asset_fair': {'status': 'incubating', 'by_series': {'KXWTI': {'status': 'incubating'}, 'KXGOLDW': {'status': 'failing'}}}}
HEDGE = {'status': 'ok', 'exposure': {'BTC': -0.05}, 'mirror': {'BTC': 0.08, 'ETH': 0}, 'trades': []}


class BotPlan(unittest.TestCase):
    def setUp(self):
        # bot_plan reads the latched early stops from the scanners' database: point it at an empty temp dir so a
        # developer's local data/live/scanners.sqlite can never change these results.
        import tempfile
        from pathlib import Path
        from lab.scanners import engine as scanners
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = patch.object(scanners, 'DB', Path(self.tmp.name) / 'scanners.sqlite')
        db.start()
        self.addCleanup(db.stop)

    def rows(self, **kw):
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '1', 'KALSHI_HEDGE': '1'}):
            return regime.bot_plan(kw.get('plan', PLAN), kw.get('account', ACCOUNT), {'resting_orders': [{}]}, HEDGE, kw.get('cards', CARDS), None, NOW)

    def test_asset_fair_is_not_in_the_plan_while_it_is_shadow_only(self):
        # 2026-09-26, user decision: asset_fair is earn-first. With its scorecard incubating (CARDS) it plans no demo
        # trades; the AI forecasts still do.
        kalshi = {r['symbol'] for r in self.rows() if r['venue'] == 'kalshi_demo' and r['action'] == 'trade signals'}
        self.assertNotIn('Kalshi WTI and weekly gold', kalshi)
        self.assertIn('AI forecasts', kalshi)

    def test_a_stopped_scanner_is_never_in_the_plan_even_when_promising(self):
        # 2026-11-22, owner (simplify step 13): asset_fair, crypto_fair and weather_fair stopped; a promising card of
        # theirs puts no 'trade signals' row in the plan, and the scanners that may trade keep theirs.
        from lab.scanners import engine as scanners
        cards = {**CARDS, 'asset_fair': {'status': 'promising', 'by_series': {'KXWTI': {'status': 'promising'}}},
                 'crypto_fair': {'status': 'promising'}, 'weather_fair': {'status': 'promising'}}
        kalshi = {r['symbol'] for r in self.rows(cards=cards) if r['venue'] == 'kalshi_demo' and r['action'] == 'trade signals'}
        self.assertFalse(scanners.DB.exists())  # reading the latch never creates the database
        self.assertEqual(kalshi & {'Kalshi WTI and weekly gold', 'Kalshi BTC/ETH', 'Kalshi daily highs', 'asset_fair', 'crypto_fair',
                                   'weather_fair'}, set())
        self.assertIn('AI forecasts', kalshi)

    def test_orders_say_why_and_when(self):
        rows = self.rows()
        spy = next(r for r in rows if r['symbol'] == 'SPY')
        self.assertEqual((spy['action'], spy['venue']), ('sell 3', 'alpaca'))
        self.assertIn('etf-sma-trend target 12 sh (+6.2% vs its average)', spy['why'])
        self.assertIn('Mon Sep 28 09:30 ET (market day orders)', spy['when'])
        self.assertEqual(next(r for r in rows if r['symbol'] == 'TLT')['action'], 'short 31')
        self.assertIn('AI idea', next(r for r in rows if r['symbol'] == 'NVDA')['why'])
        self.assertIn('orphan', next(r for r in rows if r['symbol'] == 'MSFT')['why'])
        self.assertEqual(sum(r['symbol'] == 'NVDA' for r in rows), 1)  # the pending idea is its order, listed once
        self.assertEqual(next(r for r in rows if r['action'] == 'hold' and r['symbol'] == 'VNQ')['why'][:9], 'on target')
        crypto = next(r for r in rows if 'crypto session' in r['when'])
        self.assertEqual((crypto['action'], crypto['symbol']), ('hold', 'BTCUSD'))
        # review of #725: the crypto session in its own zone, as the stops and today.next_orders say it (20:10 ET before)
        self.assertEqual(crypto['when'], '00:10 UTC crypto session')

    def test_a_held_crypto_buy_is_a_row_of_its_own_never_a_planned_order(self):
        # #856: the preview's buy guard held YFI (a stale Alpaca mark); the plan must say so instead of dropping it
        held = {'YFI/USD': {'buy_usd': 1234.5, 'reason': 'stale_price', 'status': 'held unless fresh',
                            'detail': 'no Alpaca trade for 17 h (limit 30 min)'}}
        plan = {**PLAN, 'crypto': {**PLAN['crypto'], 'held_buys': held}}
        rows = self.rows(plan=plan)
        row = next(r for r in rows if r['symbol'] == 'YFI/USD')
        self.assertEqual((row['action'], row['venue'], row['when']), ('held unless fresh', 'alpaca', '00:10 UTC crypto session'))
        self.assertEqual(row['why'], 'buy of $1,234 held unless fresh: no Alpaca trade for 17 h (limit 30 min)')
        self.assertEqual(sum(r['symbol'] == 'YFI/USD' for r in rows), 1)
        self.assertNotIn('YFI/USD', {r['symbol'] for r in self.rows()})  # no held buy, no row

    def test_stops_ai_ideas_kalshi_gates_and_hedge(self):
        rows = self.rows()
        stop = next(r for r in rows if r['action'] == 'stop')
        # critic round 2, rank 18: the 5.3% is price / stop − 1, the price above its stop (the stop is 5.0% below it)
        self.assertIn('(last price 5.3% above it)', stop['why'])
        self.assertEqual(stop['when'], 'any time (checked every minute)')
        aapl = next(r for r in rows if r['symbol'] == 'AAPL')
        self.assertEqual(aapl['action'], 'hold long')
        self.assertIn('unproven', aapl['why'])
        kalshi = {r['symbol'] for r in rows if r['venue'] == 'kalshi_demo' and r['action'] == 'trade signals'}
        # failing and earn-first are out: crypto_fair (Kalshi BTC/ETH) and asset_fair (WTI, weekly gold) are earn-first
        # since 2026-09-26 and incubating here
        self.assertEqual(kalshi, {'AI forecasts', 'Kalshi vs Polymarket parity'})
        hedge = next(r for r in rows if r['venue'] == 'okx_demo')  # perps moved to OKX demo (2026-09-25)
        self.assertIn("-0.05 BTC", hedge['why'])
        self.assertIn('not a strategy', hedge['why'])
        self.assertEqual(hedge['symbol'], 'OKX demo perps')
        dry = regime.bot_plan(PLAN, ACCOUNT, {}, {**HEDGE, 'venue': 'okx_demo', 'mode': 'dry-run'}, CARDS, None, NOW)
        self.assertIn('plan only: OKX_PERPS_TRADE is off', next(r for r in dry if r['venue'] == 'okx_demo')['why'])
        rollback = regime.bot_plan(PLAN, ACCOUNT, {}, {**HEDGE, 'venue': 'kalshi_demo_perps'}, CARDS, None, NOW)
        self.assertEqual(next(r for r in rollback if r['action'] == 'hedge')['venue'], 'kalshi_perps')
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '0'}):
            quiet = regime.bot_plan(PLAN, ACCOUNT, {}, HEDGE, CARDS, None, NOW)
        self.assertFalse([r for r in quiet if r['venue'] != 'alpaca'])

    def test_a_failed_hedge_run_makes_the_plans_hedge_row_unknown(self):
        # #31 follow-up: after a failed hedge run the service passes the unknown hedge (service.hedge_plan_input), never
        # the last good run's exposure and mirror; the row says the state is unknown and when the run failed.
        unknown = {'status': 'error', 'venue': 'okx_demo', 'state': 'unknown', 'failed_source': 'hedge', 'error': 'NetworkError: okx 502',
                   'failed_at': '2026-09-25T16:05:00+00:00', 'coins': []}
        with patch.dict(os.environ, {'KALSHI_HEDGE': '1'}):
            row = next(r for r in regime.bot_plan(PLAN, ACCOUNT, {}, unknown, CARDS, None, NOW) if r['action'] == 'hedge')
        self.assertEqual((row['venue'], row['state'], row['failed_at']), ('okx_demo', 'unknown', '2026-09-25T16:05:00+00:00'))
        self.assertEqual(row['why'], 'hedge state unknown: the hedge job failed at 12:05 ET (a risk overlay, not a strategy)')
        self.assertNotIn('state', next(r for r in self.rows() if r['action'] == 'hedge'))  # a good run has no unknown state

    def test_no_plan_is_said_plainly(self):
        rows = regime.bot_plan({'status': 'not_configured'}, {}, None, None, {}, None, NOW)
        self.assertEqual(rows[0]['action'], 'no plan')


class OrderDrift(unittest.TestCase):
    """#840 (product critic 2026-10-13, rank 1): one explanation per planned order. The BTC sell of 0.001021 was explained
    as crypto-trend $5,052.12 → $5,055.46 (+$3.34, a buy-side change) while the broker held $5,168: the drift row
    (what the broker holds against the sleeves' targets) is the missing driver, and the words come from the order's
    side."""
    BTC = {'symbol': 'BTC/USD', 'side': 'sell', 'qty': '0.001021', 'why': 'crypto-trend: 112d momentum +32%; crypto-trend-basket: stopped out',
           'sleeves': [{'name': 'crypto-trend', 'target': 5055.46, 'unit': 'usd'}]}
    ACCOUNT = {'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 5052.12}}},
               'positions': [{'symbol': 'BTCUSD', 'asset_class': 'crypto', 'side': 'long', 'qty': '0.046886', 'market_value': '5168.00',
                              'current_price': 110225.27}]}
    DRIFT = {'sleeve': 'drift', 'held': 5168.0, 'planned': 5052.12, 'delta': -115.88, 'unit': 'usd'}
    TREND = {'sleeve': 'crypto-trend', 'held': 5052.12, 'planned': 5055.46, 'delta': 3.34, 'unit': 'usd'}

    def test_the_drift_row_makes_the_drivers_sum_to_the_order(self):
        drivers = regime.order_drivers(self.BTC, self.ACCOUNT, True)
        self.assertEqual(drivers, [self.DRIFT, self.TREND])  # the larger change first
        self.assertAlmostEqual(sum(d['delta'] for d in drivers), -0.001021 * 110225.27, places=2)  # the sell, to the cent
        self.assertEqual(regime.order_drivers(self.BTC, {'sleeves': self.ACCOUNT['sleeves']}, True), [self.TREND])  # positions unknown
        self.assertEqual(regime.order_drivers(self.BTC, {**self.ACCOUNT, 'positions': []}, True)[0],
                         {'sleeve': 'drift', 'held': 0.0, 'planned': 5052.12, 'delta': 5052.12, 'unit': 'usd'})  # not held: all drift
        self.assertEqual(regime.order_drivers({**self.BTC, 'sleeves': []}, self.ACCOUNT, True)[0]['sleeve'], 'crypto-trend')
        self.assertEqual(regime.order_drivers({**self.BTC, 'symbol': 'LTC/USD', 'sleeves': []}, self.ACCOUNT, True), [])  # no sleeve: nothing
        # shares: VNQ's 111 are etf-sma-trend's 102 and etf-tsmom-ls's 9 (no drift); 114 held is 3 shares of drift, signed
        vnq = {'symbol': 'VNQ', 'side': 'sell', 'qty': '18', 'sleeves': [{'name': 'etf-sma-trend', 'target': 102}, {'name': 'etf-tsmom-ls', 'target': -9}]}
        account = lambda qty: {'sleeves': {'etf-sma-trend': {'shares': {'VNQ': 102}}, 'etf-tsmom-ls': {'shares': {'VNQ': 9}}},
                               'positions': [{'symbol': 'VNQ', 'qty': qty, 'side': 'long'}]}
        self.assertEqual([d['sleeve'] for d in regime.order_drivers(vnq, account('111'))], ['etf-tsmom-ls', 'etf-sma-trend'])
        self.assertEqual(regime.order_drivers(vnq, account('114'))[1], {'sleeve': 'drift', 'held': 114, 'planned': 111, 'delta': -3, 'unit': 'shares'})
        self.assertEqual(sum(d['delta'] for d in regime.order_drivers(vnq, account('114'))), -21)  # 93 planned − 114 held
        short = {**account('3'), 'positions': [{'symbol': 'VNQ', 'qty': '3', 'side': 'short'}]}
        self.assertEqual(regime.order_drivers(vnq, short)[0]['held'], -3)

    def test_the_why_is_worded_from_the_order_side_and_never_adds_on_a_sell(self):
        plan = {**PLAN, 'orders': [], 'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'orders': [self.BTC],
                                                 'sleeves': {'crypto-trend': {'notional': {'BTC/USD': 5055.46}}}}}
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '0'}):
            btc = next(r for r in regime.bot_plan(plan, self.ACCOUNT, {}, HEDGE, CARDS, None, NOW) if r['symbol'] == 'BTC/USD')
        self.assertEqual(btc['why'], 'trims $116 of drift: the broker holds $5,168 against the sleeves’ $5,052; BTC/ETH trend raises '
                                     'its target $5,052 → $5,055: 112d momentum +32%')
        self.assertNotIn('adds', btc['why'])
        self.assertEqual((btc['action'], btc['drivers'], btc['plan_why']), ('sell 0.001021', [self.DRIFT, self.TREND], self.BTC['why']))
        # the drift's sign and the side: a buy below the targets tops up, a sell below them sells less, a buy above buys less
        self.assertEqual(regime.driver_text({**self.DRIFT, 'held': 5000.0, 'delta': 52.12}, side='buy'),
                         'tops up $52 of drift: the broker holds $5,000 against the sleeves’ $5,052')
        self.assertEqual(regime.driver_text({**self.DRIFT, 'held': 5000.0, 'delta': 52.12}, side='sell'),
                         'sells $52 less for drift: the broker holds $5,000 against the sleeves’ $5,052')
        self.assertEqual(regime.driver_text(self.DRIFT, side='buy'), 'buys $116 less for drift: the broker holds $5,168 against the sleeves’ $5,052')
        self.assertEqual(regime.driver_text(self.DRIFT), 'trims $116 of drift: the broker holds $5,168 against the sleeves’ $5,052')
        self.assertEqual(regime.driver_text({**self.DRIFT, 'held': 114, 'planned': 111, 'delta': -3, 'unit': 'shares'}, side='sell'),
                         'trims 3 shares of drift: the broker holds 114 against the sleeves’ 111')
        # a sleeve moving against the order: 'raises its target' on a sell, 'lowers its target' on a buy; with it, as before
        self.assertEqual(regime.driver_text(self.TREND, side='buy'), 'BTC/ETH trend adds $5,052 → $5,055')
        self.assertEqual(regime.driver_text(self.TREND), 'BTC/ETH trend adds $5,052 → $5,055')
        self.assertEqual(regime.driver_text({**self.TREND, 'planned': 5000.0, 'delta': -52.12}, side='buy'),
                         'BTC/ETH trend lowers its target $5,052 → $5,000')
        # the drift row is no sleeve's change: it never makes a US order provisional nor the answer's held clause
        self.assertFalse(regime.rule_decides({'sleeves': [{'name': 'etf-sma-trend'}]}, [{**self.DRIFT, 'unit': 'shares'}]))
        self.assertTrue(regime.rule_decides({'sleeves': []}, [self.DRIFT, {'sleeve': 'etf-sma-trend', 'delta': -3}]))
        self.assertIsNone(regime.trade_clause({**plan, 'status': 'preview'}, self.ACCOUNT, NOW))  # a trim is no decision (review of #725)


INTEL ={'at': '2026-09-25T16:00:00+00:00', 'units': 'fraction',
         'overview': {'groups': [{'name': 'US indices', 'rows': [{'symbol': 'SPY', 'change_pct': -0.012}]}]},
         'standouts': [{'symbol': 'NVDA', 'change_pct': -0.061, 'headline': 'Nvidia falls after export curbs', 'headline_url': 'https://x/nv'}],
         'news': [{'headline': 'Powell says the Fed is in no hurry to cut rates', 'symbols': [], 'source': 'benzinga', 'at': '2026-09-25T15:00:00Z'},
                  {'headline': 'UBS Maintains Buy on Meta, Raises Price Target to $820', 'symbols': ['META'], 'source': 'benzinga', 'at': '2026-09-25T15:01:00Z'},
                  {'headline': 'Acme halted', 'symbols': ['ACME'], 'source': 'benzinga', 'at': '2026-09-25T15:02:00Z'},
                  {'headline': 'SPY sees record outflows as tariff fears return', 'symbols': ['SPY'], 'source': 'Reuters', 'at': '2026-09-25T15:03:00Z'}],
         'calendar': [{'label': 'CPI', 'at': '2026-09-29T12:30:00Z', 'central': 'Above 0.3%'}, {'label': 'GDP', 'at': '2026-12-01T12:30:00Z'},
                      {'label': 'Jobless claims', 'at': '2026-09-24T12:30:00Z'}]}


class News(unittest.TestCase):
    def test_market_moving_news_is_scored_and_noise_dropped(self):
        rows = regime.top_news(INTEL, {'SPY'})
        self.assertEqual(rows[0]['headline'], 'SPY sees record outflows as tariff fears return')  # held + macro + tier-1 source
        self.assertIn('we hold SPY', rows[0]['why'])
        self.assertIn('Powell says the Fed is in no hurry to cut rates', [r['headline'] for r in rows])
        self.assertIn('NVDA -6.1% today', next(r for r in rows if r['symbols'] == ['NVDA'])['why'])  # fraction units read as percent
        self.assertNotIn('UBS Maintains Buy on Meta, Raises Price Target to $820', [r['headline'] for r in rows])  # routine note
        self.assertNotIn('Acme halted', [r['headline'] for r in rows])  # halts of names we neither hold nor watch score 3
        fluff = {'news': [{'headline': '3 Stocks To Watch Before The Fed Meeting', 'symbols': []}]}
        self.assertEqual(regime.top_news(fluff, set()), [])
        # critic round 4: near-duplicates are one story, so the cap is tested on distinct headlines
        speakers = ('Powell warns on inflation', 'Waller sees inflation cooling', 'Bowman flags sticky inflation risk',
                    'Jefferson calls the inflation path uncertain', 'Cook says rent inflation is easing',
                    'Logan wants more inflation data', 'Hammack: inflation still too high', 'Barr eyes tariff pass-through')
        many = {**INTEL, 'news': [{'headline': h, 'symbols': ['SPY']} for h in speakers]}
        self.assertEqual(len(regime.top_news(many, {'SPY'})), 6)
        same = {**INTEL, 'news': [{'headline': f'Fed official {i} on inflation', 'symbols': ['SPY']} for i in range(10)]}
        self.assertEqual([r['cluster_n'] for r in regime.top_news(same, {'SPY'}) if 'inflation' in r['headline']], [10])

    def test_macro_wires_tagged_with_etfs_are_not_about_our_holdings(self):
        wire = {'news': [{'headline': 'U.S. Baker Hughes Oil Rig Count +3 To 455', 'symbols': ['SPY', 'UNG', 'USO'], 'source': 'benzinga'}],
                'overview': INTEL.get('overview')}
        rows = regime.top_news(wire, {'SPY'})
        self.assertTrue(all('we hold' not in r['why'] for r in rows))

    def test_catalysts_are_upcoming_within_a_week(self):
        cats = regime.catalysts(INTEL, NOW)
        self.assertEqual([c['event'] for c in cats], ['CPI'])
        self.assertEqual((cats[0]['importance'], cats[0]['when'], cats[0]['today']), (3, 'Tue Sep 29 08:30 ET', False))
        self.assertIn('Above 0.3%', cats[0]['detail'])



# Critic round 4, rank 17: the 2026-10-08 intel snapshot of 21:27 UTC (critic evidence ``desk.json``: ``intel.standouts``
# with their stories, ``intel.news`` and the overview's crypto and oil rows, verbatim) and the account of 21:32 UTC
# (``tests.desk.test_regime_answers.POSITIONS_2128``). The Iran story is /api/desk ``news`` verbatim. The 30Y auction and the
# Bitcoin −7% stories are the analyst brief's citations (headline, publication time, link): their wire tags were not
# captured, so they carry the tags those links imply ([SPY] for the brief's /quote/SPY link, which an ETF tag on a macro
# wire leaves out anyway; the three coins for the crypto article). The second Iran wire is written here to show clustering.
def _standout(symbol, change, headline, url, at, tags):
    return {'symbol': symbol, 'change_pct': change, 'headline': headline, 'headline_url': url, 'story_status': 'causal headline',
            'story': {'headline': headline, 'url': url, 'at': at, 'source': 'benzinga', 'symbols': tags}}


MICRON = "Micron Analyst Sees Stock Nearly Tripling to $3,000, Warns Short Sellers: 'You Have an Expiry'"
MICRON_URL = 'https://www.benzinga.com/markets/prediction-markets/26/10/62256022/micron-stock-3000-price-target-short-sellers'
PEP_1008 = ('PepsiCo Lowers FY2026 Adj EPS Guidance from $8.55-$8.71 to $8.34-$8.43 vs $8.55 Est; Narrows FY2026 Sales Guidance '
            'from $97.682B-$99.561B to $99.561B vs $98.879B Est')
IRAN = "'Pentagon Draws Up New Iran Strike Plans as Trump Hesitates'- New York Times"
AUCTION = 'U.S. 30-year Treasury auction high yield highest since August 2000'
BITCOIN = 'Bitcoin at $81,000, XRP, Dogecoin plunge 7%: what is going on?'
INTEL_1008 = {
    'at': '2026-10-08T21:27:13+00:00', 'units': 'fraction',
    'overview': {'groups': [{'name': 'Commodities', 'rows': [{'symbol': 'USO', 'change_pct': 0.025881535521973253}]},
                            {'name': 'Crypto', 'rows': [{'symbol': 'BTC/USD', 'change_pct': -0.019132048180561023},
                                                        {'symbol': 'ETH/USD', 'change_pct': -0.03942175416780014}]}]},
    'news': [
        {'id': '62262311', 'at': '2026-10-08T21:08:04Z', 'headline': IRAN, 'source': 'benzinga', 'symbols': ['SPY', 'USO'],
         'url': 'https://www.benzinga.com/news/26/10/62262311/pentagon-draws-new-iran-strike-plans-trump-hesitates-new-york-times'},
        {'id': 'written', 'at': '2026-10-08T21:05:00Z', 'headline': 'Pentagon Draws Up New Iran Strike Plans As Trump Hesitates: NYT',
         'source': 'benzinga', 'symbols': ['USO'], 'url': None},
        {'id': 62261834, 'at': '2026-10-08T20:48:50Z', 'source': 'benzinga', 'symbols': ['AXP'],
         'headline': 'American Express Says OCC Penalty Does Not Impact Full-Year 2026 Guidance; Consent Orders Do Not Impose '
                     'Asset Cap On American Express; Costs From Consent Orders Not Anticipated To Affect 2027 Guidance; AENB '
                     'Agrees To Pay $350M Civil Money Penalty To OCC',
         'url': 'https://www.benzinga.com/news/26/10/62261834/american-express-says-occ-penalty-does-not-impact-full-year-2026-'
                'guidance-consent-orders-do-not-impo'},
        {'id': 'brief-4', 'at': '2026-10-08T17:23:00Z', 'headline': AUCTION, 'source': 'benzinga', 'symbols': ['SPY'], 'url': None},
        {'id': 'brief-6', 'at': '2026-10-08T17:07:00Z', 'headline': BITCOIN, 'source': 'benzinga',
         'symbols': ['BTCUSD', 'XRPUSD', 'DOGEUSD'],
         'url': 'https://www.benzinga.com/crypto/cryptocurrency/26/10/62254627/bitcoin-at-81000-xrp-dogecoin-plunge-7-what-is-going-on'},
        {'at': '2026-10-08T21:19:50Z', 'headline': 'Citigroup Maintains Buy on Arista Networks, Raises Price Target to $248',
         'source': 'benzinga', 'symbols': ['ANET'], 'url': None}],
    'standouts': [
        _standout('ARM', -0.06547517923278168, 'Lattice Semiconductor Partners With Arm Over Securing Control, Management, And '
                  'Platform Adaptability For AI Infrastructure', 'https://www.benzinga.com/news/26/10/62232605/', '2026-10-07T20:01:11+00:00',
                  ['ARM', 'LSCC']),
        _standout('ORCL', -0.05662348516506488, "Oracle Stock Drops Thursday: What's Happening?",
                  'https://www.benzinga.com/trading-ideas/movers/26/10/62258380/', '2026-10-08T18:54:13+00:00', ['ORCL']),
        _standout('INTC', -0.05006191402794968, MICRON, MICRON_URL, '2026-10-08T17:45:21+00:00', ['AMD', 'INTC', 'MU']),
        _standout('SMCI', -0.048286604361370555, 'What Is Going on With Super Micro Stock on Thursday?',
                  'https://www.benzinga.com/trading-ideas/movers/26/10/62254993/', '2026-10-08T17:19:05+00:00', ['DELL', 'NVDA', 'SMCI']),
        _standout('MU', -0.04594182112386003, MICRON, MICRON_URL, '2026-10-08T17:45:21+00:00', ['AMD', 'INTC', 'MU']),
        _standout('AVGO', -0.043628974420272575, '$100 Invested In Broadcom 15 Years Ago Would Be Worth This Much Today',
                  'https://www.benzinga.com/news/26/10/62235453/', '2026-10-07T22:15:21+00:00', ['AVGO']),
        _standout('PEP', 0.039310846881824846, PEP_1008, 'https://www.benzinga.com/news/26/10/62239351/', '2026-10-08T10:03:51+00:00',
                  ['PEP']),
        _standout('AMD', -0.03882149851758376, MICRON, MICRON_URL, '2026-10-08T17:45:21+00:00', ['AMD', 'INTC', 'MU']),
        _standout('ADBE', 0.03560454672425273, 'U.S. Labor Secretary Says Is Suspending Some Of The Largest IT Sourcing Firms In '
                  'The World From Labor Certification Program Including Microsoft, Adobe',
                  'https://www.benzinga.com/government/26/10/62248648/', '2026-10-08T14:30:12+00:00', ['ADBE', 'MSFT', 'SPY'])]}


class NewsByExposure(unittest.TestCase):
    """Rank 17 (round 3 #21, round 2 #20, round 1 #24): top_news[0] was PepsiCo's guidance (not held) while the stories
    that moved the book (oil and DBC, the 30Y auction and our bond shorts, crypto's 7% slide) went unranked, and the
    Micron story was served on INTC's row."""

    def account(self):
        from tests.desk.test_regime_answers import account_2128
        return account_2128()

    def test_the_1008_stories_that_move_the_book_rank_above_pep(self):
        account = self.account()
        held = set(regime.positions_by_symbol(account))
        rows = regime.top_news(INTEL_1008, held, account=account)
        heads = [r['headline'] for r in rows]
        for story in (IRAN, AUCTION, BITCOIN):
            self.assertLess(heads.index(story), heads.index(PEP_1008), story)
        by = {r['headline']: r for r in rows}
        self.assertEqual((by[IRAN]['exposure_usd'], by[IRAN]['exposure_symbols']), (9870, ['DBC']))
        self.assertIn('oil: moves DBC $9.9k', by[IRAN]['why'])
        self.assertEqual((by[AUCTION]['exposure_usd'], by[AUCTION]['exposure_symbols']), (4620, ['IEF', 'LQD', 'TLT']))
        crypto = sorted(s for s, p in regime.positions_by_symbol(account).items() if p['asset_class'] == 'crypto')
        self.assertEqual(by[BITCOIN]['exposure_symbols'], crypto)
        self.assertIn(f'crypto: moves the crypto sleeves ({len(crypto)} coins)', by[BITCOIN]['why'])
        self.assertEqual((by[PEP_1008]['exposure_usd'], by[PEP_1008]['exposure_symbols']), (0, []))
        # the Micron story is MU's, never INTC's (nor AMD's): the standouts whose headline does not name them are dropped
        self.assertEqual(by[MICRON]['symbols'], ['MU'])
        self.assertFalse([r for r in rows if 'INTC' in r['symbols'] or 'AMD' in r['symbols']])
        # near-duplicates are one story; publication time apart from the snapshot's
        self.assertEqual(by[IRAN]['cluster_n'], 2)
        self.assertNotIn('Pentagon Draws Up New Iran Strike Plans As Trump Hesitates: NYT', heads)
        self.assertEqual((by[PEP_1008]['published_at'], by[PEP_1008]['snapshot_at'], by[PEP_1008]['at']),
                         ('2026-10-08T10:03:51+00:00', '2026-10-08T21:27:13+00:00', '2026-10-08T21:27:13+00:00'))
        self.assertEqual((by[IRAN]['published_at'], by[IRAN]['at']), ('2026-10-08T21:08:04+00:00', '2026-10-08T21:08:04Z'))
        self.assertTrue(all(r['cluster_n'] >= 1 for r in rows))
        # without the account the ranking is as before: PepsiCo first, nothing about exposure
        plain = regime.top_news(INTEL_1008, held)
        self.assertEqual(plain[0]['headline'], PEP_1008)
        self.assertTrue(all(r['exposure_usd'] is None for r in plain))

    def test_the_data_summary_names_the_same_top_story(self):
        account = self.account()
        with patch.object(regime, 'rules', return_value=RULES):
            read = regime.build(INTEL_1008, account, None, {}, {}, {}, offline=True, now=datetime(2026, 10, 8, 21, 28, tzinfo=timezone.utc))
        top = read['today']['top_news'][0]
        self.assertIn(top['headline'], (IRAN, AUCTION, BITCOIN))
        self.assertIn(f"Most market-moving: {top['headline'].rstrip('.')} ({top['why']}).", read['today']['summary'])
        self.assertNotIn('Most market-moving: PepsiCo', read['today']['summary'])

    def test_the_micron_story_from_intel_news_is_mus(self):
        # review of the slice: the wire item itself (tags AMD, INTC and MU, 17:45 UTC) in intel.news, which top_news reads
        # before the standouts, was served as ['AMD', 'INTC', 'MU'] with 'big name, INTC -5.0% today'
        intel = {**INTEL_1008, 'news': INTEL_1008['news'] + [
            {'id': 'mu', 'at': '2026-10-08T17:45:21Z', 'headline': MICRON, 'source': 'benzinga', 'symbols': ['AMD', 'INTC', 'MU'],
             'url': MICRON_URL}]}
        account = self.account()
        held = set(regime.positions_by_symbol(account))
        for acct in (account, None):
            rows = regime.top_news(intel, held, account=acct, floor=-99, cap=99)
            micron = [r for r in rows if r['headline'] == MICRON]
            self.assertEqual(len(micron), 1)
            self.assertEqual(micron[0]['symbols'], ['MU'])
            self.assertIn('MU -4.6% today', micron[0]['why'])
            self.assertNotIn('INTC', micron[0]['why'])
            self.assertFalse([r for r in rows if 'INTC' in r['symbols'] or 'AMD' in r['symbols']])
        # scored on MU's move alone
        self.assertEqual(regime._story_names({'headline': MICRON, 'symbols': ['AMD', 'INTC', 'MU']}), ['MU'])

    def test_a_theme_word_needs_its_market(self):
        # review of the slice: auctions, N-year deals and highs, high-yield savings and olive oil moved nothing we hold, yet
        # scored the bond or oil exposure (0 -> 8, 5 -> 13, 1 -> 9, 0 -> 9, 0 -> 8 with the 21:28 account)
        account = self.account()
        for headline in ("Sotheby's Auction Of Rare Watch Fetches $5M", 'Netflix Signs 10-Year Deal With Studio',
                         'Nvidia Stock Hits 20-Year High', 'Olive Oil Prices Surge In Europe', 'High-Yield Savings Accounts Pay 5%',
                         'Palm Oil Futures Rise On Weak Ringgit', 'Dividend Yields Rise For Utilities',
                         'Treasury Secretary Says Talks Continue'):
            exp = regime.news_exposure(headline, [], account)
            self.assertEqual((exp['themes'], exp['symbols']), ([], []), headline)
            n = {'headline': headline, 'symbols': [], 'source': 'benzinga'}
            self.assertEqual(regime.news_score(n, set(), {}, account), regime.news_score(n, set(), {}), headline)
        # the stories that do move them still do
        for headline, theme in ((AUCTION, 'rates'), ('Treasury Yields Climb After Hot CPI', 'rates'), ('10-Year Note Auction Tails', 'rates'),
                                ('Treasuries Rally As Jobs Data Disappoint', 'rates'), ('Yields Jump After Payrolls', 'rates'),
                                ("Japan's 30-Year Bond Yield Hits Record", 'rates'), (IRAN, 'oil'),
                                ('Oil Jumps 3% On Iran Strike Fears', 'oil'), ('Crude Slides As OPEC+ Adds Supply', 'oil'),
                                (BITCOIN, 'crypto')):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], [theme], headline)

    def test_two_companies_templated_notes_are_two_stories(self):
        # review of the slice: the same note on two companies shares two thirds of its words; the Micron upgrade was hidden
        # under Intel's as '+1 similar'
        mu = 'Goldman Sachs Upgrades Micron to Buy, Raises Price Target to $150'
        intc = 'Goldman Sachs Upgrades Intel to Buy, Raises Price Target to $40'
        self.assertGreaterEqual(regime.jaccard(regime._words(mu), regime._words(intc)), regime.CLUSTER_JACCARD)
        intel = {'at': '2026-10-08T21:27:13+00:00', 'news': [
            {'at': '2026-10-08T20:00:00Z', 'headline': mu, 'symbols': ['MU'], 'source': 'benzinga'},
            {'at': '2026-10-08T20:01:00Z', 'headline': intc, 'symbols': ['INTC'], 'source': 'benzinga'},
            {'at': '2026-10-08T20:02:00Z', 'headline': 'Goldman Sachs Upgrades Micron To Buy, Raises PT To $150', 'symbols': ['MU'],
             'source': 'benzinga'}]}
        rows = regime.top_news(intel, set(), account=self.account(), floor=-99)
        self.assertEqual(sorted((r['symbols'][0], r['cluster_n']) for r in rows), [('INTC', 1), ('MU', 2)])
        # macro wires about no company still cluster (the two Iran wires), a company's story never with a macro wire (the
        # wire names no company, so the companies are not known on both sides and the tags decide: #760)
        self.assertTrue(regime.same_story({'a', 'b', 'c'}, set(), {'a', 'b', 'c'}, set()))
        self.assertFalse(regime.same_story({'a', 'b', 'c'}, {'MU'}, {'a', 'b', 'c'}, set(), frozenset({'MU'}), frozenset()))
        self.assertTrue(regime.same_story({'a', 'b', 'c'}, {'MU'}, {'a', 'b', 'c'}, {'MU', 'INTC'}))
        self.assertFalse(regime.same_story({'a', 'b', 'c'}, {'MU'}, {'a', 'b', 'c'}, {'INTC'}))

    def test_one_story_under_different_wire_tags_is_one_story(self):
        # #760 (re-review of #748), probe C1: the same Micron story tagged MU, tagged as a roundup (more than three tickers:
        # no names) and untagged was served twice (['MU'] n=1 and the other two n=2), where it is one story with n=3
        head = 'Micron Beats Estimates, Raises Guidance On AI Memory Demand'
        intel = {'at': '2026-10-08T21:27:13+00:00', 'news': [
            {'at': '2026-10-08T20:00:00Z', 'headline': head, 'symbols': ['MU'], 'source': 'benzinga'},
            {'at': '2026-10-08T20:01:00Z', 'headline': head + ' (Roundup)', 'symbols': ['MU', 'NVDA', 'AMD', 'SMCI'],
             'source': 'benzinga'},
            {'at': '2026-10-08T20:02:00Z', 'headline': 'Micron Beats Estimates And Raises Guidance On AI Memory Demand',
             'symbols': [], 'source': 'benzinga'}]}
        for account in (self.account(), None):
            rows = regime.top_news(intel, set(), account=account, floor=-99, cap=99)
            self.assertEqual([(r['symbols'], r['cluster_n']) for r in rows], [(['MU'], 3)])
        self.assertEqual(regime.headline_companies(head), {'MU'})
        # the companies the headlines name still part two companies' notes, also when one copy is untagged
        mu = 'Goldman Sachs Upgrades Micron to Buy, Raises Price Target to $150'
        intc = 'Goldman Sachs Upgrades Intel to Buy, Raises Price Target to $40'
        notes = {'at': '2026-10-08T21:27:13+00:00', 'news': [
            {'at': '2026-10-08T20:00:00Z', 'headline': mu, 'symbols': ['MU'], 'source': 'benzinga'},
            {'at': '2026-10-08T20:01:00Z', 'headline': intc, 'symbols': [], 'source': 'benzinga'},
            {'at': '2026-10-08T20:02:00Z', 'headline': 'Goldman Sachs Upgrades Micron To Buy, Raises PT To $150', 'symbols': [],
             'source': 'benzinga'}]}
        rows = regime.top_news(notes, set(), account=self.account(), floor=-99)
        self.assertEqual(sorted((r['headline'], r['cluster_n']) for r in rows), [(intc, 1), (mu, 2)])

    def test_bond_moves_count_and_crop_oil_and_stablecoin_homonyms_do_not(self):
        # #760 (re-review of #748): the bond market's own stories moved nothing; crops', stablecoins' and hyphenated or
        # other non-crude oils still did
        account = self.account()
        for headline in ('Bonds Rally After Jobs Miss', 'Corporate Bonds Rally', 'Investment-Grade Bond Spreads Widen',
                         'Rate-Cut Bets Lift Treasuries', 'Treasury Yields Higher After Payrolls', 'Junk Bonds Slide As Spreads Widen',
                         'High-Yield Bonds Rally', '10-Year Yields Lower As Jobs Data Disappoint', 'Stocks Slide, Bonds Rally',
                         'Stocks And Bonds Rally After Fed', 'Stocks Fall As Bonds Rally', 'Bond Yields Higher On Hot CPI'):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], ['rates'], headline)
        for headline in ('Corn Yields Fall On Drought', 'Crop Yields Jump In Brazil', 'Stablecoin Yields Rise',
                         'Wheat Yields Drop In Kansas', 'Olive-Oil Prices Surge', 'Palm-Oil Exports Fall',
                         'Soybean Oil Futures Jump', 'Canola Oil Prices Rise', 'Fish Oil Supplement Sales Climb',
                         'Motor Oil Maker Raises Prices', 'Oil Painting Sells For $10M At Auction'):
            exp = regime.news_exposure(headline, [], account)
            self.assertEqual((exp['themes'], exp['symbols']), ([], []), headline)
        # crude's own stories still do
        for headline in ('Oil Prices Jump On Supply Fears', 'Heating Oil Futures Climb', 'Crude Oil Slides'):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], ['oil'], headline)

    def test_yields_higher_and_bonds_without_bond_context_move_no_bonds(self):
        # #760 review of the sweep: bare 'yields higher/lower' read the verb and a listicle's yields, '(hits|lifts) bonds'
        # anyone's bonds and 'bonds rally' a name's, each as TLT/IEF/LQD exposure ('Strategy Yields Higher Returns' scored
        # 8 on 'rates: moves IEF, LQD, TLT')
        account = self.account()
        for headline in ('5 Dividend Stocks With Yields Higher Than 6%', 'New Strategy Yields Higher Returns For Pension Funds',
                         'The Strategy Yields Higher Returns', 'AI Model Yields Lower Costs For Insurers',
                         'Valvoline AI Rollout Yields Lower Costs, CEO Says', "Moody's Downgrade Hits Bonds Of Chinese Developers",
                         'Utility Stock Hits Bonds List Of Top Income Picks', 'Fund Lifts Bonds Holdings', 'Barry Bonds Hits Hall Of Fame Ballot',
                         'Catastrophe Bonds Rally As Hurricane Season Ends', "El Salvador's Bitcoin Bonds Rally"):
            self.assertNotIn('rates', regime.news_exposure(headline, [], account)['themes'], headline)

    def test_corporate_investment_grade_junk_and_high_yield_bonds_count_on_their_own(self):
        # #760 review of the sweep: each headline here is read by this branch alone (no move after 'bonds', no 'bond
        # yields'), so dropping the branch or one of its words fails here
        account = self.account()
        for headline in ('Corporate Bond Issuance Hits Record', 'Investors Pour Into Investment Grade Bonds',
                         'Investment-Grade Bond Sales Top $50B', 'Junk Bond Defaults Climb', 'High Yield Bond Funds See Outflows',
                         'Investors Flee High-Yield Bonds'):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], ['rates'], headline)
        self.assertEqual(regime.news_exposure('High-Yield Savings Accounts Pay 5%', [], account)['themes'], [])

    def _clusters(self, *news):
        intel = {'at': '2026-10-08T21:27:13+00:00', 'news': [
            {'at': f'2026-10-08T20:0{i}:00Z', 'headline': h, 'symbols': s, 'source': 'benzinga'} for i, (h, s) in enumerate(news)]}
        return sorted((r['headline'], r['cluster_n']) for r in regime.top_news(intel, set(), account=self.account(), floor=-99, cap=99))

    def test_two_small_companies_templated_headlines_stay_two_stories(self):
        # #760 review of the sweep: 'the same named companies' was vacuous outside BIG_NAME_WORDS (both name none, or only
        # the broker's: 'Goldman' is GS on both), so two small companies' templated headlines merged again (#748's defect)
        kr = 'Goldman Sachs Upgrades Kroger to Buy, Raises Price Target to $70'
        vvv = 'Goldman Sachs Upgrades Valvoline to Buy, Raises Price Target to $45'
        acme = 'Acme Robotics Shares Rise After Earnings Beat And Raised Guidance'
        beta = 'Beta Biotech Shares Rise After Earnings Beat And Raised Guidance'
        for a, b in ((kr, vvv), (acme, beta)):
            self.assertGreaterEqual(regime.jaccard(regime._words(a), regime._words(b)), regime.CLUSTER_JACCARD)
        self.assertEqual(regime.headline_companies(kr), regime.headline_companies(vvv))
        for case in (((vvv, ['VVV']), (kr, [])), ((vvv, ['VVV']), (kr, ['KR', 'ACI', 'COST', 'WMT'])),
                     ((vvv, ['VVV']), (kr, ['KR'])), ((acme, ['ACME']), (beta, [])),
                     (('Acme Shares Fall As Treasury Yields Surge After Hot CPI', ['ACME']),
                      ('Stocks Fall As Treasury Yields Surge After Hot CPI', ['SPY', 'QQQ', 'TLT']))):
            self.assertEqual(self._clusters(*case), sorted((h, 1) for h, _ in case), case)
        abc = {'a', 'b', 'c'}
        self.assertFalse(regime.same_story(abc, {'VVV'}, abc, set(), frozenset({'GS'}), frozenset({'GS'})))
        self.assertFalse(regime.same_story(abc, {'ACME'}, abc, set()))
        self.assertFalse(regime.same_story(abc, set(), abc, set(), frozenset({'GS', 'MU'}), frozenset({'GS', 'INTC'})))

    def test_known_companies_cluster_under_any_tags_and_shared_tags_still_cluster(self):
        # the PR's Micron case (MU-tagged, a roundup's and an untagged copy name MU alone) is one story; a copy that also
        # names Nvidia ('Nvidia Supplier Micron …', both tagged MU) and a macro wire one copy of which says 'Strategy'
        # (MSTR's word, both untagged) stay one story, by their shared tags or their having none, as on develop (the
        # sweep's head had split both)
        abc = {'a', 'b', 'c'}
        self.assertTrue(regime.same_story(abc, {'MU'}, abc, set(), frozenset({'MU'}), frozenset({'MU'})))
        self.assertTrue(regime.same_story(abc, {'MU'}, abc, set(), frozenset({'GS', 'MU'}), frozenset({'GS', 'MU'})))
        self.assertTrue(regime.same_story(abc, {'MU'}, abc, {'GS'}, frozenset({'GS', 'MU'}), frozenset({'GS', 'MU'})))
        head ='Micron Beats Estimates, Raises Guidance On AI Memory Demand'
        self.assertEqual(self._clusters((head, ['MU']), (head + ' (Roundup)', ['MU', 'NVDA', 'AMD', 'SMCI']),
                                        ('Micron Beats Estimates And Raises Guidance On AI Memory Demand', [])), [(head, 3)])
        self.assertEqual(self._clusters((head, ['MU']), ('Nvidia Supplier ' + head, ['MU'])), [('Nvidia Supplier ' + head, 2)])
        waller = "Fed's Waller Backs Gradual Rate-Cut {} As Inflation Cools"
        self.assertEqual(regime.headline_companies(waller.format('Strategy')), {'MSTR'})
        self.assertEqual(self._clusters((waller.format('Strategy'), []), (waller.format('Path'), [])),
                         [(waller.format('Path'), 2)])  # the newer copy leads a tie

    def test_a_failed_account_read_serves_unknown_exposure(self):
        # review of the slice: the account job's error view (terminal/scheduler.py ``account``, lab.trading.live.status) is a dict
        # without positions; exposure_usd was 0 ('we hold nothing this moves') on every row
        failed = {'configured': True, 'error': 'ReadTimeout',
                  'account': {'status': 'failed', 'error': 'ReadTimeout: read timed out', 'failed_at': '2026-10-08T21:27:00+00:00',
                              'last_good_at': '2026-10-08T21:22:00+00:00'}}
        partial = {**self.account(), 'error': 'HTTPError',
                   'account': {'status': 'failed', 'error': 'HTTPError: 500', 'failed_at': '2026-10-08T21:27:00+00:00'}}
        for account in (failed, partial, {'configured': False}):
            self.assertIsNone(regime.account_read(account))
            with patch.object(regime, 'rules', return_value=RULES):
                read = regime.build(INTEL_1008, account, None, {}, {}, {}, offline=True,
                                    now=datetime(2026, 10, 8, 21, 28, tzinfo=timezone.utc))
            rows = read['today']['top_news']
            self.assertTrue(rows)
            self.assertTrue(all(r['exposure_usd'] is None and r['exposure_symbols'] == [] for r in rows), rows)
            self.assertFalse([r for r in rows if 'moves DBC' in r['why'] or 'we hold' in r['why']])
        # a current read with positions, even none, says what the book holds
        current = {**self.account(), 'account': {'status': 'current', 'asOf': '2026-10-08T21:27:00+00:00'}}
        self.assertIs(regime.account_read(current), current)
        self.assertEqual(regime.account_read({'positions': []}), {'positions': []})
        self.assertEqual({r['exposure_usd'] for r in regime.top_news(INTEL_1008, set(), account={'positions': []})}, {0})

    def test_the_alert_bar_is_unchanged_without_the_account(self):
        # terminal/scheduler.alert_worthy scores a story alone: no exposure, no theme points
        self.assertEqual(regime.news_score({'headline': BITCOIN, 'symbols': ['BTCUSD'], 'source': None}, set(), {})[0], 0)
        self.assertEqual(regime.news_score({'headline': IRAN, 'symbols': ['SPY', 'USO'], 'source': None}, set(), {})[0], 0)


MARATHON = "If You Invested $1000 In Marathon Petroleum Stock 10 Years Ago, Here's How Much You'd Have Today"
CROWDSTRIKE = 'CrowdStrike Shares Fall After Analyst Flags Slowing Growth'
SUPERTANKER = 'Supertankers Turn From Gulf Oil Transfer Hub As Diesel Exports Reroute'
NOW_1013 = datetime(2026, 10, 13, 6, 59, tzinfo=timezone.utc)  # Tuesday 02:59 ET: the last completed US session is Mon Oct 12


class NewsRanking1013(unittest.TestCase):
    """#853 (critic 2026-10-13, rank 4): top_news #2 was the Marathon Petroleum listicle ('oil: moves DBC $10.0k', on
    'petroleum'), #5 a Friday-evening CrowdStrike story tagged 'CRWD -4.4% today' on Tuesday, exposure_symbols carried
    SHIB at $0, and OIL_WORDS lacked diesel, fuel and refining."""

    def account(self, shib_usd=385.162558):
        from tests.desk.test_regime_answers import account_2128
        account = account_2128()
        for p in account['positions']:
            if p['symbol'] == 'SHIBUSD':
                p['market_value'] = shib_usd
                p['current_price'] = shib_usd / p['qty']
        return account

    def intel(self, news):
        return {'at': NOW_1013.isoformat(), 'units': 'fraction',
                'actives': [{'symbol': 'CRWD', 'change_pct': -0.044}, {'symbol': 'MPC', 'change_pct': -0.025}], 'news': news}

    def test_evergreen_headlines_score_zero_and_never_rank_over_a_story(self):
        account = self.account()
        for headline in (MARATHON, '$100 Invested In Broadcom 15 Years Ago Would Be Worth This Much Today',
                         "Here's How Much $1,000 In Exxon Stock Bought 5 Years Ago Would Be Worth Today",
                         'If You Had Invested $10,000 In Oil Majors A Decade Ago, You Would Have Made This Much'):
            self.assertEqual(regime.news_score({'headline': headline, 'symbols': ['MPC'], 'source': 'benzinga'}, {'MPC'},
                                               {'MPC': -2.5}, account), (0, ['evergreen']), headline)
            self.assertTrue(regime.EVERGREEN.search(headline), headline)
        self.assertTrue(regime.OIL_WORDS.search(MARATHON))  # 'petroleum' is still oil's word: the listicle rule wins
        intel = self.intel([{'headline': MARATHON, 'symbols': ['MPC'], 'source': 'benzinga', 'at': '2026-10-13T05:30:00Z'},
                            {'headline': SUPERTANKER, 'symbols': [], 'source': 'benzinga', 'at': '2026-10-12T17:29:00Z'}])
        rows = regime.top_news(intel, {'DBC'}, account=account)
        self.assertEqual([r['headline'] for r in rows], [SUPERTANKER])
        self.assertIn('oil: moves DBC', rows[0]['why'])
        # below the floor too: the listicle is served only when there is nothing else
        self.assertEqual([r['headline'] for r in regime.top_news(intel, set(), floor=-99)], [SUPERTANKER])
        alone = self.intel([{'headline': MARATHON, 'symbols': ['MPC'], 'source': 'benzinga', 'at': '2026-10-13T05:30:00Z'}])
        self.assertEqual(regime.top_news(alone, set(), account=account), [])
        self.assertEqual([(r['headline'], r['importance']) for r in regime.top_news(alone, set(), floor=-99)], [(MARATHON, 0)])

    def test_a_story_older_than_the_last_session_carries_no_today_move(self):
        story = {'headline': CROWDSTRIKE, 'symbols': ['CRWD'], 'source': None, 'at': '2026-10-09T20:33:00Z'}
        s, why = regime.news_score(story, set(), {'CRWD': -4.4}, now=NOW_1013)
        self.assertNotIn('today', ', '.join(why))
        self.assertFalse(any('CRWD' in w for w in why))
        # the same story read on Friday evening was that session's
        s_fri, why_fri = regime.news_score(story, set(), {'CRWD': -4.4}, now=datetime(2026, 10, 9, 21, 0, tzinfo=timezone.utc))
        self.assertIn('CRWD -4.4% today', why_fri)
        self.assertEqual(s_fri - s, 3)  # +2 for a 4% move, +1 for a big name moving 3%+
        # a Monday story read on Tuesday before the open is the last completed session's, and says so (critic 2026-10-23)
        monday = {**story, 'at': '2026-10-12T15:10:00Z'}
        self.assertIn('CRWD -4.4% on Mon Oct 12', regime.news_score(monday, set(), {'CRWD': -4.4}, now=NOW_1013)[1])
        # top_news dates the story by its own publication, against the snapshot's time
        rows = regime.top_news(self.intel([story]), set(), floor=-99)
        self.assertEqual((rows[0]['headline'], rows[0]['why']), (CROWDSTRIKE, 'big name'))  # no 'CRWD -4.4% today'
        # an unknown publication time is not known to be old
        self.assertIn('CRWD -4.4% on Mon Oct 12', regime.news_score({**story, 'at': None}, set(), {'CRWD': -4.4}, now=NOW_1013)[1])
        # a crypto-only story ages out at 24 hours, not at the US close
        btc = {'headline': 'Bitcoin Slides As Oil Prices Push Higher', 'symbols': ['BTCUSD'], 'source': None}
        self.assertIn('BTCUSD -5.0% over 24h', regime.news_score({**btc, 'at': '2026-10-12T09:00:00Z'}, set(), {'BTCUSD': -5.0}, now=NOW_1013)[1])
        self.assertNotIn('BTCUSD -5.0% over 24h', regime.news_score({**btc, 'at': '2026-10-12T05:00:00Z'}, set(), {'BTCUSD': -5.0}, now=NOW_1013)[1])

    def test_critic_1023_sources_market_wide_exposure_and_the_session_a_move_belongs_to(self):
        account = self.account()
        fed = 'Stocks Slip As Fed Officials Signal Rates Stay Higher For Longer'
        europe = 'European Shares Hit Record As ECB Holds Rates'
        intel = {**self.intel([{'headline': fed, 'symbols': [], 'source': 'benzinga', 'at': '2026-10-13T05:30:00Z'},
                               {'headline': europe, 'symbols': [], 'source': 'reuters', 'at': '2026-10-13T05:40:00Z'}]),
                 'standouts': [{'symbol': 'MU', 'change_pct': 0.06, 'headline': 'Micron Beats Estimates On AI Memory Demand',
                                'headline_url': 'https://x', 'story': {'at': '2026-10-12T21:00:00Z', 'source': 'benzinga'}}]}
        rows = {r['headline']: r for r in regime.top_news(intel, set(), account=account, floor=-99)}
        self.assertEqual(rows['Micron Beats Estimates On AI Memory Demand']['source'], 'benzinga')  # was null
        self.assertEqual(rows[fed]['exposure_symbols'], ['EEM', 'EFA', 'IWM', 'SPY'])  # a Fed story moves the index ETFs
        self.assertAlmostEqual(rows[fed]['exposure_usd'], 9288 + 9756 + 555 + 396, delta=2)
        self.assertEqual(rows[europe]['exposure_symbols'], ['EEM', 'EFA', 'IWM', 'SPY'])  # the ECB is macro too
        # the score is unchanged: exposure from a market-wide story is shown, not scored twice over its macro words
        self.assertEqual(regime.news_score({'headline': fed, 'symbols': [], 'source': 'benzinga'}, set(), {}, account)[0],
                         regime.news_score({'headline': fed, 'symbols': [], 'source': 'benzinga'}, set(), {})[0])
        self.assertEqual(regime.news_exposure('Wall Street Rallies', [], account, broad=True)['symbols'], ['IWM', 'SPY'])
        # the session a move belongs to
        friday_premarket = datetime(2026, 10, 23, 11, 0, tzinfo=timezone.utc)  # 07:00 ET
        self.assertEqual(regime.move_when('CRWD', friday_premarket), 'pre-market')
        self.assertEqual(regime.move_when('CRWD', datetime(2026, 10, 23, 15, 0, tzinfo=timezone.utc)), 'today')
        self.assertEqual(regime.move_when('CRWD', datetime(2026, 10, 23, 23, 0, tzinfo=timezone.utc)), 'today')  # after the close
        self.assertEqual(regime.move_when('CRWD', datetime(2026, 10, 23, 5, 10, tzinfo=timezone.utc)), 'on Thu Oct 22')
        self.assertEqual(regime.move_when('CRWD', datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)), 'on Fri Oct 23')
        self.assertEqual(regime.move_when('BTCUSD', friday_premarket), 'over 24h')

    def test_dust_holdings_are_not_exposure(self):
        account = self.account(shib_usd=0.0)
        exp = regime.news_exposure(BITCOIN, [], account)
        self.assertNotIn('SHIBUSD', exp['symbols'])
        self.assertIn('BTCUSD', exp['symbols'])
        self.assertEqual(exp['coins'], len(exp['symbols']))
        full = regime.news_exposure(BITCOIN, [], self.account())
        self.assertIn('SHIBUSD', full['symbols'])
        self.assertEqual(len(full['symbols']) - len(exp['symbols']), 1)
        self.assertAlmostEqual(full['usd'] - exp['usd'], 385.162558)
        # a holding worth under a dollar, held by name, is dust too
        dust = {'positions': [{'symbol': 'SHIB/USD', 'asset_class': 'crypto', 'market_value': 0.4, 'qty': 1e6, 'current_price': 4e-07}]}
        self.assertEqual(regime.news_exposure(BITCOIN, ['SHIBUSD'], dust), {'themes': [], 'symbols': [], 'coins': 0, 'names': [],
                                                                            'usd': 0.0, 'share': 0.0})
        # top_news exposure_symbols never includes dust holdings
        top = regime.top_news(self.intel([{'headline': 'Bitcoin Rebounds Above $60,000', 'symbols': ['BTCUSD'], 'source': 'benzinga',
                                           'at': '2026-10-13T06:00:00Z'}]), set(), account=account)
        self.assertNotIn('SHIBUSD', top[0]['exposure_symbols'])
        self.assertIn('BTCUSD', top[0]['exposure_symbols'])

    def test_oil_words_cover_diesel_fuel_and_refining(self):
        account = self.account()
        for headline in (SUPERTANKER, 'Diesel Prices Hit Two-Year High In Europe', 'Jet Fuel Prices Jump As Refinery Outage Spreads',
                         'Gulf Refining Margins Widen', 'US Refiners Rally On Crack Spreads', 'Fuel Demand Rises Into Driving Season',
                         'Fuel Shortage Hits Nigeria', 'Fuel Oil Cargoes Pile Up Off Singapore'):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], ['oil'], headline)
            self.assertTrue(regime.OIL_WORDS.search(headline), headline)
        for headline in ('Fuel Cell Maker Plug Power Raises Guidance', 'AI Demand Fuels Chip Rally', 'Earnings Fuel A Rally In Banks',
                         'Olive Oil Prices Surge', 'Oil Painting Sells For $10M At Auction'):
            self.assertEqual(regime.news_exposure(headline, [], account)['themes'], [], headline)
        self.assertEqual(regime.news_score({'headline': MARATHON, 'symbols': ['MPC'], 'source': None}, set(), {}, account)[1], ['evergreen'])


CONTRACT = {
    'top': {'at', 'regime', 'gauges', 'today', 'rates', 'sources'},
    'regime': {'label', 'score', 'components'},
    'component': {'key', 'name', 'value', 'change', 'unit', 'read', 'why'},
    'vix': {'level', 'change', 'pct_1y', 'term', 'curve', 'as_of'},
    'today': {'headline', 'summary', 'source', 'leanings', 'bot_plan', 'catalysts', 'top_news'},
    'leaning': {'asset', 'name', 'direction', 'confidence', 'why', 'bot'},
    'plan': {'venue', 'action', 'symbol', 'why', 'when'},
    'catalyst': {'time', 'event', 'importance'},
    'news': {'headline', 'url', 'source', 'importance', 'why', 'symbols'},
    'source': {'name', 'url', 'as_of'},
}


def inputs():
    q = {'price': 16.0, 'prev_close': 15.5, 'at': '2026-09-25T16:10:00+00:00'}
    return {'vix_history': vix_hist(), 'vix_quotes': {'VIX': q, 'VIX9D': {**q, 'price': 15.0}, 'VIX3M': {**q, 'price': 18.0}},
            'fear_greed': {'stocks': regime.parse_cnn_fng(CNN), 'crypto': regime.parse_crypto_fng(FNG)}, 'bars': market(up=True), 'live': {},
            'rates': {'records': regime.parse_treasury_csv(TSY), 'url': regime.TREASURY_CSV.format(month='202609')}}


class Contract(unittest.TestCase):
    def build(self, **kw):
        with patch.object(regime, 'rules', return_value=RULES):
            return regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=inputs(), now=NOW, **kw)

    def test_shape_matches_the_contract(self):
        r = self.build()
        json.dumps(r)  # serialisable
        self.assertLessEqual(CONTRACT['top'], set(r))
        self.assertLessEqual(CONTRACT['regime'], set(r['regime']))
        self.assertIn(r['regime']['label'], ('risk-on', 'neutral', 'risk-off'))  # 'unknown' only without a score
        self.assertTrue(-100 <= r['regime']['score'] <= 100)
        for c in r['regime']['components']:
            self.assertLessEqual(CONTRACT['component'], set(c))
            self.assertIn(c['read'], ('risk-on', 'risk-off', 'neutral'))
        self.assertLessEqual(CONTRACT['vix'], set(r['gauges']['vix']))
        self.assertEqual(set(r['gauges']['vix']['term']), {'vix9d', 'vix', 'vix3m'})
        self.assertIn(r['gauges']['vix']['curve'], ('contango', 'backwardation'))
        self.assertNotIn('series', r['gauges']['vix'])  # history stays internal
        self.assertEqual(set(r['gauges']['fear_greed']), {'stocks', 'crypto'})
        self.assertTrue(r['gauges']['fear_greed']['stocks']['unofficial'])
        self.assertLessEqual({'value', 'label', 'source'}, set(r['gauges']['fear_greed']['crypto']))
        self.assertEqual(r['gauges']['fear_greed']['crypto']['history'][-1], {'date': '2026-09-25', 'value': 71})  # served in market_read
        self.assertIsInstance(r['gauges']['fear_greed']['stocks']['history'], list)
        self.assertNotIn('history', json.dumps(regime.brief_facts(r)['fear_greed']))  # the brief's facts stay value + label
        t = r['today']
        self.assertLessEqual(CONTRACT['today'], set(t))
        self.assertEqual(t['source'], 'data')
        self.assertEqual([x['asset'] for x in t['leanings']], ['SPY', 'QQQ', 'IWM', 'TLT', 'GLD', 'USO', 'UUP', 'BTC', 'ETH'])
        for x in t['leanings']:
            self.assertLessEqual(CONTRACT['leaning'], set(x))
            self.assertIn(x['direction'], ('up', 'down', 'flat'))
            self.assertIn(x['confidence'], ('low', 'medium', 'high'))
            self.assertEqual(set(x['bot']), {'position', 'action'})
        for key, rows in (('plan', t['bot_plan']), ('catalyst', t['catalysts']), ('news', t['top_news']), ('source', r['sources'])):
            self.assertTrue(rows, key)
            for row in rows:
                self.assertLessEqual(CONTRACT[key], set(row), key)
        self.assertLessEqual(len(t['top_news']), 6)
        n = len(t['summary'].split('. '))
        self.assertTrue(3 <= n <= 6, t['summary'])
        self.assertIn('Risk-on', t['headline'])

    def test_offline_build_degrades_to_nulls(self):
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(offline=True, now=NOW)
        # no score: 'unknown', never the 'neutral' reading of a computed score (#503 QA)
        self.assertEqual((r['regime']['score'], r['regime']['label'], r['gauges']['vix']), (None, 'unknown', None))
        self.assertEqual(r['gauges']['fear_greed'], {'stocks': None, 'crypto': None})
        self.assertEqual({x['direction'] for x in r['today']['leanings']}, {'flat'})
        self.assertTrue(r['today']['headline'])

    def test_the_analysts_prose_replaces_the_summary_not_the_numbers(self):
        data = self.build()
        brief = {'source': 'analyst', 'at': '2026-09-25T15:00:00+00:00', 'headline': 'Fed talk caps the rally', 'summary': 'Three sentences.',
                 'points': []}
        r = self.build(brief=brief)
        self.assertEqual((r['today']['headline'], r['today']['summary'], r['today']['source']), ('Fed talk caps the rally', 'Three sentences.', 'analyst'))
        self.assertEqual(r['today']['data_headline'], data['today']['headline'])
        self.assertEqual((r['regime'], r['today']['leanings']), (data['regime'], data['today']['leanings']))
        claude = self.build(brief={**brief, 'source': 'claude'})  # only the desk analyst's brief replaces the prose
        self.assertEqual(claude['today']['source'], 'data')

    def test_brief_slice(self):  # /api/pulse's slice of the read (pulse_view) went with #538 B3: the read is /api/market_read's
        r = self.build()
        f = regime.brief_facts(r)
        self.assertEqual(f['regime']['label'], r['regime']['label'])
        self.assertEqual(len(f['leanings']), 9)


METRIC_KEYS = {'id', 'field', 'instruments', 'unit', 'horizon', 'calc', 'calc_version', 'observed_at', 'observed_session',
               'observed_at_basis', 'observed_oldest', 'observed_newest', 'computed_at', 'coverage', 'source', 'status', 'inputs'}


def v_bars(n=380):
    """The #392 review's probe: SPY at 100, then a V (100 -> 90 -> 99.9) over its last 126 NYSE sessions through Thursday
    2026-09-24, so its 126-day momentum is -0.1% and one more close decides the sign."""
    cs = [100.0] * (n - 126) + [100 - 10 * (k / 63) if k <= 63 else 90 + 9.9 * ((k - 63) / 62) for k in range(126)]
    return session_bars(cs)


def session_bars(closes, end='2026-09-24'):
    """Daily bars on NYSE sessions only (the repo's holiday calendar), oldest first."""
    ds = [end] + regime.previous_sessions(end, len(closes) - 1)
    return [{'d': d, 'o': c, 'h': c * 1.01, 'l': c * 0.99, 'c': c} for d, c in zip(reversed(ds), closes)]


def sector_market():
    """``market()`` plus sector ETFs on real sessions: XLK rising (above its 200d SMA), XLE falling, XLU with 30 bars."""
    b = market(up=True)
    b.update({'XLK': session_bars(trend(100, 0.002)), 'XLE': session_bars(trend(80, -0.002)),
              'XLU': session_bars(trend(70, 0.0005, 30))})
    return b


def cut(rows, end):
    """Bars through ``end`` only (a source that stopped delivering)."""
    return [r for r in rows if r['d'] <= end]


def at(y, m, d, h=15, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=timezone.utc)


class Provenance(unittest.TestCase):
    """#234: every served number carries its provenance; the sector snapshot; the regime is descriptive only."""

    def build(self, now=NOW, **over):
        with patch.object(regime, 'rules', return_value=RULES):
            return regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs={**inputs(), 'bars': sector_market(), **over}, now=now)

    def test_each_displayed_number_has_its_own_block_field_and_unit(self):
        r = self.build(bar_feed='alpaca-iex')
        comps = {c['key']: c for c in r['regime']['components']}
        for c in comps.values():
            for k, field in (('metric', 'value'), ('change_metric', 'change'), ('z_metric', 'z')):
                self.assertEqual(set(c[k]) & METRIC_KEYS, METRIC_KEYS, (c['key'], k))
                self.assertEqual((c[k]['field'], c[k]['computed_at']), (field, '2026-09-25T16:30:00+00:00'))
        credit = comps['credit']
        v, ch, z = credit['metric'], credit['change_metric'], credit['z_metric']
        self.assertEqual((v['id'], v['unit'], v['horizon'], v['coverage']), ('credit_hyg_ief_chg20', 'pct', '20d', {'have': 21, 'need': 21}))
        self.assertNotIn('sd', v['calc'])  # the value is a percent change, not the z formula
        self.assertEqual((ch['id'], ch['unit'], ch['horizon']), ('credit_hyg_ief_chg1', 'pct', '1d'))
        self.assertEqual((z['id'], z['instruments'], z['unit'], z['calc_version'], z['source'], z['status'], z['coverage']),
                         ('credit_hyg_ief_z20', ['HYG', 'IEF'], 'z', regime.CALC_VERSION['ratio_z'], 'alpaca-iex', 'ok',
                          {'have': 273, 'need': 273}))
        # a date-only daily bar keeps its session precision: no invented close time
        self.assertEqual((z['observed_session'], z['observed_at'], z['observed_at_basis'], z['observed_newest']),
                         ('2026-09-24', None, 'session', '2026-09-24'))
        self.assertEqual([(d['id'], d['status']) for d in z['inputs']], [('HYG:bar', 'ok'), ('IEF:bar', 'ok')])
        self.assertEqual((comps['vix']['metric']['unit'], comps['vix']['z_metric']['unit'], comps['vix_term']['metric']['unit']),
                         ('index', 'z', 'ratio'))
        self.assertEqual((comps['vix']['metric']['source'], comps['vix']['metric']['observed_at'], comps['vix']['metric']['observed_at_basis']),
                         ('cboe-delayed', '2026-09-25T16:10:00+00:00', 'quote'))  # the delayed quote's own time
        crypto = comps['crypto']['z_metric']
        self.assertEqual((crypto['source'], crypto['inputs'][0]['calendar'], crypto['observed_session']), ('alpaca-crypto', 'utc', '2026-09-24'))
        self.assertIn('not scored', comps['oil']['z_metric']['calc'])

    def test_one_stale_leg_makes_a_multi_input_metric_stale(self):
        b = sector_market()
        b['IEF'] = cut(b['IEF'], '2026-09-10')  # IEF stopped two weeks ago; HYG is current
        credit = next(c for c in regime.components(b, {}, None, NOW) if c['key'] == 'credit')
        for k in ('metric', 'change_metric', 'z_metric'):
            m = credit[k]
            self.assertEqual(m['status'], 'stale', k)
            self.assertEqual({d['id']: d['status'] for d in m['inputs']}, {'HYG:bar': 'ok', 'IEF:bar': 'stale'})
            self.assertEqual((m['observed_oldest'], m['observed_newest'], m['observed_session']), ('2026-09-10', '2026-09-24', '2026-09-10'))

    def test_a_fresh_quote_or_trade_never_launders_an_older_bar(self):
        hist = {k: [x for x in v if x[0] <= '2026-09-10'] for k, v in vix_hist().items()}  # CBOE history stopped
        q = {'price': 16.0, 'prev_close': 15.5, 'at': '2026-09-25T16:10:00+00:00'}
        g = regime.vix_gauge(hist, {'VIX': q, 'VIX3M': {**q, 'price': 18.0}}, NOW)
        comps = {c['key']: c for c in regime.components({}, {}, g, NOW)}
        self.assertEqual(comps['vix']['metric']['status'], 'ok')  # the level itself is a 20-minute-old delayed quote
        self.assertEqual(comps['vix']['z_metric']['status'], 'stale')  # its z needs the year of closes, which stopped
        self.assertEqual({d['id']: d['status'] for d in comps['vix']['z_metric']['inputs']}, {'VIX:close': 'stale', 'VIX:quote': 'ok'})
        self.assertEqual((comps['vix_term']['metric']['status'], comps['vix_term']['z_metric']['status']), ('ok', 'stale'))
        b = {k: cut(v, '2026-09-10') for k, v in market().items() if k in ('HYG', 'IEF')}
        live = {'HYG': {'price': 80.0, 'at': '2026-09-25T16:01:00.123456789Z'}, 'IEF': {'price': 95.0, 'at': '2026-09-25T16:05:00Z'}}
        credit = next(c for c in regime.components(b, live, None, NOW) if c['key'] == 'credit')['z_metric']
        self.assertEqual(credit['status'], 'stale')  # today's trades are appended to bars that stopped two weeks ago
        self.assertEqual((credit['observed_newest'], credit['observed_oldest'], credit['live_source']),
                         ('2026-09-25T16:05:00+00:00', '2026-09-10', 'alpaca-iex'))
        self.assertEqual({d['id']: (d['observed_at_basis'], d['status']) for d in credit['inputs']},
                         {'HYG:bar': ('session', 'stale'), 'IEF:bar': ('session', 'stale'), 'HYG:trade': ('trade', 'ok'),
                          'IEF:trade': ('trade', 'ok')})

    def test_a_missing_input_makes_the_metric_missing(self):
        ok, gone = regime.datum('SPY:bar', 'session', session='2026-09-24'), regime.datum('XLK:bar', 'session')
        m = regime.metric('x', 'vs_spy_21d', ['SPY', 'XLK'], 'fraction', '21d', 'calc', 'sector_vs_spy', [ok, gone], NOW, 22, 22, 'alpaca-sip')
        self.assertEqual((m['status'], m['observed_session'], sorted(d['status'] for d in m['inputs'])), ('missing', '2026-09-24', ['missing', 'ok']))
        b = sector_market()
        del b['SPY']
        xlk = next(x for x in regime.sectors(b, NOW) if x['symbol'] == 'XLK')
        self.assertEqual((xlk['metrics']['vs_spy_21d']['status'], xlk['vs_spy_21d'], xlk['metrics']['ret_21d']['status']),
                         ('missing', None, 'ok'))

    def test_daily_data_follows_the_nyse_session_calendar(self):
        fri = regime.datum('SPY:bar', 'session', session='2026-09-25')
        self.assertEqual([regime.datum_status(fri, at(2026, 9, 26)), regime.datum_status(fri, at(2026, 9, 28))], ['ok', 'ok'])
        self.assertEqual(regime.datum_status(fri, at(2026, 9, 29)), 'stale')  # Monday's session is missing
        before_labor_day = regime.datum('SPY:bar', 'session', session='2026-09-04')
        self.assertEqual(regime.datum_status(before_labor_day, at(2026, 9, 8)), 'ok')  # Monday 2026-09-07 was a holiday
        self.assertEqual(regime.datum_status(before_labor_day, at(2026, 9, 9)), 'stale')
        btc = regime.datum('BTC/USD:bar', 'session', 'utc', '2026-09-24')
        self.assertEqual((regime.datum_status(btc, at(2026, 9, 25)), regime.datum_status(btc, at(2026, 9, 26))), ('ok', 'stale'))
        with patch.dict(sys.modules, {'lab.calendars.nyse': None}):  # no calendar importable: weekdays
            self.assertEqual(regime.expected_session(at(2026, 9, 8)), '2026-09-07')

    def test_quotes_and_trades_have_a_bounded_age(self):
        q = lambda t: regime.datum('VIX:quote', 'quote', at=t)
        self.assertEqual(regime.datum_status(q('2026-09-25T16:10:00Z'), NOW), 'ok')  # 20 minutes old in the session
        self.assertEqual(regime.datum_status(q('2026-09-25T15:45:00Z'), NOW), 'stale')  # 45 minutes old in the session
        friday_close = q('2026-09-25T20:14:00Z')
        self.assertEqual(regime.datum_status(friday_close, at(2026, 9, 26)), 'ok')  # weekend: Friday's last quote
        self.assertEqual(regime.datum_status(friday_close, at(2026, 9, 28, 12)), 'ok')  # Monday 08:00 ET, before the open
        self.assertEqual(regime.datum_status(friday_close, at(2026, 9, 28, 14)), 'stale')  # Monday 10:00 ET, market open
        self.assertEqual(regime.datum_status(q('2026-09-24T19:00:00Z'), at(2026, 9, 25, 22)), 'stale')  # not today's session
        # outside NYSE hours a quote counts only as the last session's closing context (#238, Astra 5849749334)
        fri_10 = q('2026-09-25T14:00:00Z')  # Friday 10:00 ET
        self.assertEqual(regime.datum_status(fri_10, at(2026, 9, 25, 19, 59)), 'stale')  # 15:59 ET, in the session
        self.assertEqual(regime.datum_status(fri_10, at(2026, 9, 25, 20)), 'stale')  # 16:00 ET: not near the close
        self.assertEqual(regime.datum_status(fri_10, at(2026, 9, 26, 12)), 'stale')  # Saturday
        self.assertEqual(regime.datum_status(q('2026-09-25T19:55:00Z'), at(2026, 9, 26, 12)), 'ok')  # Friday 15:55 ET
        premarket = q('2026-09-28T12:00:00Z')  # Monday 08:00 ET, read at 08:30 before the open
        self.assertEqual(regime.datum_status(premarket, at(2026, 9, 28, 12, 30)), 'stale')
        # a listed early close (the day after Thanksgiving, 13:00 ET) is judged against its real close (#259)
        self.assertTrue(regime.maybe_early_close(date(2026, 11, 27)))
        self.assertFalse(regime.maybe_early_close(date(2026, 11, 20)))
        self.assertEqual(regime.datum_status(q('2026-11-27T17:45:00Z'), at(2026, 11, 28, 12)), 'ok')  # 12:45 ET
        self.assertEqual(regime.datum_status(q('2026-11-27T17:15:00Z'), at(2026, 11, 28, 12)), 'stale')  # 12:15 ET
        self.assertEqual(regime.datum_status(q('2026-11-20T20:55:00Z'), at(2026, 11, 21, 12)), 'ok')
        btc = regime.datum('BTC/USD:trade', 'trade', 'utc', at='2026-09-26T11:00:00Z')
        self.assertEqual((regime.datum_status(btc, at(2026, 9, 26, 11, 20)), regime.datum_status(btc, at(2026, 9, 26, 12))), ('ok', 'stale'))

    def test_old_bars_keep_their_own_session_and_read_stale(self):
        later = NOW + timedelta(days=10)  # the same (cached, last-known) bars read ten days later
        r = self.build(now=later, vix_quotes={}, fear_greed={})
        comps = {c['key']: c['z_metric'] for c in r['regime']['components']}
        self.assertEqual((comps['credit']['status'], comps['credit']['observed_session']), ('stale', '2026-09-24'))
        self.assertEqual((comps['vix']['observed_session'], comps['vix']['observed_at']), ('2026-09-24', None))
        self.assertEqual(r['regime']['metric']['status'], 'stale')
        self.assertEqual((r['sectors'][0]['status'], r['sectors_meta']['status']), ('stale', 'stale'))
        self.assertEqual(r['today']['leanings'][0]['metric']['status'], 'stale')

    def test_short_history_is_partial(self):
        comps = {c['key']: c['z_metric'] for c in regime.components({'UUP': bars(trend(28, 0.001, 100))}, {}, None, NOW)}
        self.assertEqual((comps['dollar']['status'], comps['dollar']['coverage']), ('partial', {'have': 100, 'need': 273}))

    def test_the_score_keeps_component_status_and_history_coverage(self):
        b = sector_market()
        del b['HYG']  # credit returns nothing: it still counts in need
        m = self.build(bars=b)['regime']['metric']
        self.assertEqual((m['coverage'], m['status'], m['missing_components'], m['affected']),
                         ({'have': 8, 'need': 9}, 'partial', ['credit'], ['credit']))
        self.assertNotIn('credit_hyg_ief_z20', m['components'])
        self.assertNotIn('HYG:bar', {d['id'] for d in m['inputs']})
        full = self.build()['regime']['metric']
        self.assertEqual((full['coverage'], full['status'], full['affected'], full['unit']), ({'have': 9, 'need': 9}, 'ok', [], 'index'))
        self.assertEqual(len({d['id'] for d in full['inputs']}), len(full['inputs']))  # each datum once
        # nine short-history z-scores: nine components returned, but the score is partial and says which
        short = {k: bars(v[-100:]) if '/' not in k else bars(v[-100:], crypto=True)
                 for k, v in {s: [r['c'] for r in rows] for s, rows in market().items()}.items()}
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, now=NOW,
                             inputs={**inputs(), 'vix_history': vix_hist(n=100), 'bars': short})
        m = r['regime']['metric']
        self.assertIsNotNone(r['regime']['score'])
        self.assertEqual((m['coverage'], m['status'], len(m['affected'])), ({'have': 9, 'need': 9}, 'partial', 9))
        self.assertEqual({x['status'] for x in m['component_status']}, {'partial'})
        self.assertLess(m['history_coverage']['have'], m['history_coverage']['need'])

    def test_the_regime_is_descriptive_and_never_an_order_input(self):
        live = {'SPY': {'price': 101.0, 'prev_close': 100.0, 'at': '2026-09-25T16:20:00Z'}}
        r = self.build(live=live)
        self.assertEqual((r['regime']['descriptive'], r['regime']['order_input']), (True, False))
        self.assertTrue(all(x['order_input'] is False for x in r['today']['leanings']))
        spy = r['today']['leanings'][0]
        self.assertEqual((spy['metric']['id'], spy['metric']['field'], spy['metric']['unit'], spy['metric']['horizon'], spy['metric']['status']),
                         ('trend_lean_spy', 'direction', 'category', '150d', 'ok'))
        t = spy['today_metric']
        self.assertEqual((spy['today_pct'], t['field'], t['unit'], t['horizon'], t['source'], t['observed_at_basis'], t['status']),
                         (1.0, 'today_pct', 'pct', '1d', 'alpaca-iex', 'trade', 'ok'))
        self.assertEqual(r['today']['leanings'][1]['today_metric']['status'], 'missing')  # QQQ: no live price, no today

    def test_vix_gauge_has_a_block_per_field_and_per_leg(self):
        g = self.build()['gauges']
        self.assertEqual(g['vix']['metric'], g['metrics']['vix'])
        self.assertEqual({k: (m['field'], m['unit']) for k, m in g['vix']['metrics'].items()},
                         {'level': ('level', 'index'), 'change': ('change', 'index'), 'pct_1y': ('pct_1y', 'fraction'),
                          'term': ('term', 'index'), 'curve': ('curve', 'category')})
        self.assertEqual(g['vix']['metrics']['pct_1y']['coverage'], {'have': 252, 'need': 252})
        self.assertEqual({d['id'] for d in g['vix']['metrics']['term']['inputs']}, {'VIX9D:quote', 'VIX:quote', 'VIX3M:quote'})
        fs = g['fear_greed']['stocks']['metric']
        self.assertEqual((fs['source'], fs['observed_at'], fs['observed_at_basis'], fs['status']),
                         ('cnn-unofficial', '2026-09-25T16:20:59+00:00', 'published', 'ok'))
        self.assertEqual(g['fear_greed']['crypto']['metric']['source'], 'alternative.me')
        self.assertNotIn('inputs', g['vix'])  # provenance lives in the metric blocks
        # a fresh VIX quote with a stale VIX3M leg (no quote, history stopped): the term and curve are stale, the level is not
        hist = vix_hist()
        hist['VIX3M'] = [x for x in hist['VIX3M'] if x[0] <= '2026-09-10']
        q = {'price': 16.0, 'prev_close': 15.5, 'at': '2026-09-25T16:10:00+00:00'}
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(offline=True, now=NOW, inputs={'vix_history': hist, 'vix_quotes': {'VIX': q}})
        m = r['gauges']['vix']['metrics']
        self.assertEqual((m['level']['status'], m['term']['status'], m['curve']['status']), ('ok', 'stale', 'stale'))
        self.assertEqual({d['id']: d['status'] for d in m['curve']['inputs']}, {'VIX:quote': 'ok', 'VIX3M:close': 'stale'})
        with patch.object(regime, 'rules', return_value=RULES):
            off = regime.build(offline=True, now=NOW)
        self.assertEqual(off['gauges']['fear_greed'], {'stocks': None, 'crypto': None})  # existing fields keep their meaning
        self.assertEqual({k: m['status'] for k, m in off['gauges']['metrics'].items()},
                         {'vix': 'missing', 'fear_greed_stocks': 'missing', 'fear_greed_crypto': 'missing'})
        self.assertEqual((off['regime']['metric']['status'], off['regime']['metric']['coverage']), ('missing', {'have': 0, 'need': 9}))
        self.assertEqual({x['metric']['status'] for x in off['today']['leanings']}, {'missing'})
        self.assertEqual((len(off['sectors']), {x['status'] for x in off['sectors']}), (11, {'missing'}))
        self.assertEqual((off['sectors_meta']['coverage'], off['sectors_meta']['status']), ({'have': 0, 'need': 11}, 'missing'))

    def test_sector_snapshot_from_the_etfs_own_bars(self):
        r = self.build()
        rows = {x['symbol']: x for x in r['sectors']}
        self.assertEqual(list(rows), ['XLK', 'XLF', 'XLV', 'XLE', 'XLI', 'XLY', 'XLP', 'XLU', 'XLB', 'XLRE', 'XLC'])
        xlk, xs = rows['XLK'], trend(100, 0.002)
        spy = {x['d']: x['c'] for x in market()['SPY']}
        d0 = regime.previous_sessions('2026-09-24', 21)[-1]
        self.assertEqual((xlk['kind'], xlk['basis'], xlk['adjustment'], xlk['session'], xlk['status'], xlk['trend']),
                         ('etf', 'total', 'all', '2026-09-24', 'ok', 'above'))
        self.assertIn('SPDR', xlk['name'])
        self.assertAlmostEqual(xlk['ret_1d'], xs[-1] / xs[-2] - 1, places=5)
        self.assertAlmostEqual(xlk['ret_5d'], xs[-1] / xs[-6] - 1, places=5)
        self.assertAlmostEqual(xlk['ret_21d'], xs[-1] / xs[-22] - 1, places=5)
        self.assertAlmostEqual(xlk['vs_spy_21d'], (xs[-1] / xs[-22]) - (spy['2026-09-24'] / spy[d0]), places=5)
        units = {}
        for field in ('ret_1d', 'ret_5d', 'ret_21d', 'vs_spy_21d', 'trend'):
            m = xlk['metrics'][field]
            self.assertEqual(set(m) & METRIC_KEYS, METRIC_KEYS, field)
            self.assertEqual((m['id'], m['field'], m['observed_session'], m['observed_at_basis'], m['status'], m['source']),
                             (f'sector_xlk_{field}', field, '2026-09-24', 'session', 'ok', 'alpaca-sip'), field)
            units[field] = (m['unit'], m['horizon'])
        self.assertEqual(units, {'ret_1d': ('fraction', '1d'), 'ret_5d': ('fraction', '5d'), 'ret_21d': ('fraction', '21d'),
                                 'vs_spy_21d': ('fraction', '21d'), 'trend': ('category', '200d')})
        self.assertEqual({d['id'] for d in xlk['metrics']['vs_spy_21d']['inputs']}, {'SPY:bar', 'XLK:bar'})
        self.assertEqual(rows['XLE']['trend'], 'below')
        xlu = rows['XLU']  # 30 bars: returns yes, no 200-day trend
        self.assertEqual((xlu['trend'], xlu['status'], xlu['metrics']['trend']['coverage']), (None, 'partial', {'have': 30, 'need': 200}))
        self.assertIsNotNone(xlu['ret_21d'])
        xlf = rows['XLF']  # no bars: no backfill, no synthetic values
        self.assertEqual((xlf['status'], xlf['session'], xlf['ret_1d'], xlf['vs_spy_21d'], xlf['trend']), ('missing', None, None, None, None))
        meta = r['sectors_meta']  # coverage counts all 11 expected ETFs, missing ones included
        self.assertEqual((meta['coverage'], meta['status'], meta['adjustment'], meta['basis']), ({'have': 3, 'need': 11}, 'partial', 'all', 'total'))
        self.assertEqual(meta['missing'], ['XLF', 'XLV', 'XLI', 'XLY', 'XLP', 'XLB', 'XLRE', 'XLC'])

    def test_a_missing_session_is_a_gap_never_a_longer_window(self):
        b = sector_market()
        b['XLK'] = [x for x in b['XLK'] if x['d'] != '2026-09-21']  # an interior session of the 5- and 21-session windows
        xlk = next(x for x in regime.sectors(b, NOW) if x['symbol'] == 'XLK')
        c = {x['d']: x['c'] for x in b['XLK']}
        self.assertAlmostEqual(xlk['ret_5d'], c['2026-09-24'] / c['2026-09-17'] - 1, places=5)  # the calendar's endpoints
        self.assertEqual((xlk['metrics']['ret_5d']['status'], xlk['metrics']['ret_5d']['gaps'], xlk['metrics']['ret_5d']['coverage']),
                         ('partial', ['XLK:2026-09-21'], {'have': 5, 'need': 6}))
        self.assertEqual((xlk['metrics']['ret_1d']['status'], xlk['status']), ('ok', 'partial'))
        b['XLK'] = [x for x in b['XLK'] if x['d'] != '2026-09-17']  # the 5-session start is gone: no value, not a 6-session one
        xlk = next(x for x in regime.sectors(b, NOW) if x['symbol'] == 'XLK')
        self.assertIsNone(xlk['ret_5d'])
        self.assertEqual(xlk['metrics']['ret_5d']['gaps'], ['XLK:2026-09-17', 'XLK:2026-09-21'])
        d0 = regime.previous_sessions('2026-09-24', 21)[-1]
        b = sector_market()
        b['SPY'] = [x for x in b['SPY'] if x['d'] != d0]  # SPY lacks the 21-session start: the intersection is not stretched
        xlk = next(x for x in regime.sectors(b, NOW) if x['symbol'] == 'XLK')
        self.assertIsNone(xlk['vs_spy_21d'])
        self.assertEqual((xlk['metrics']['vs_spy_21d']['status'], xlk['metrics']['vs_spy_21d']['gaps']), ('partial', [f'SPY:{d0}']))
        self.assertIsNotNone(xlk['ret_21d'])

    def test_sector_etfs_ride_in_the_same_stock_bar_request(self):
        urls = []

        def fake(url, headers=None, timeout=None):
            urls.append(url)
            if 'feed=sip' in url:
                raise OSError('403 subscription does not permit SIP')
            row = {'t': '2026-09-24T04:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1}
            return json.dumps({'bars': {'SPY': [row], 'XLK': [row]}, 'next_page_token': None}).encode()
        regime._CACHE.clear()
        regime._FEED.clear()
        with patch.object(regime, '_fetch', side_effect=fake), patch.object(regime, '_alpaca_headers', return_value={'k': 'v'}):
            out = regime.daily_bars(NOW)
        stock = [u for u in urls if '/v2/stocks/bars' in u]
        self.assertEqual(len(stock), 2)  # SIP refused, IEX answered: one request per feed, sectors included
        symbols = urllib.parse.parse_qs(urllib.parse.urlparse(stock[-1]).query)['symbols'][0].split(',')
        self.assertLessEqual({'SPY', 'HYG', 'XLK', 'XLRE', 'XLC'}, set(symbols))
        self.assertEqual(len(symbols), len(regime.STOCKS) + 11)
        self.assertIn('XLK', out)
        self.assertEqual(regime._FEED['stocks'], 'iex')


if __name__ == '__main__':
    unittest.main()


class Rates(unittest.TestCase):
    """market_read.rates (#230): the official Treasury par yield curve, context only."""
    SAT = datetime(2026, 9, 26, 14, 0, tzinfo=timezone.utc)  # Saturday; the last completed NYSE session is Fri 09-25

    def setUp(self):
        regime._CACHE.clear()
        regime._STATUS.clear()

    def test_parses_the_real_treasury_csv_oldest_first_with_the_served_tenors_only(self):
        rows = regime.parse_treasury_csv(TSY)
        self.assertEqual((len(rows), rows[0]['date'], rows[-1]['date']), (18, '2026-09-01', '2026-09-25'))
        self.assertEqual(rows[-1]['curve'], {'1M': 4.04, '3M': 4.24, '6M': 4.33, '1Y': 4.5, '2Y': 4.81, '5Y': 4.98, '10Y': 5.17, '30Y': 5.49})
        odd = TSY_HEADER + '\nbad,row\n09/28/2026,4.05,,,N/A,,4.30,,,,,,5.20,,\n09/29/2026,,,,,,,,,,,,,,\n'
        self.assertEqual(regime.parse_treasury_csv(odd), [{'date': '2026-09-28', 'curve': {'1M': 4.05, '6M': 4.3, '10Y': 5.2}}])
        self.assertEqual(regime.parse_treasury_csv(TSY_HEADER + '\n'), [])

    def test_curve_previous_change_and_spreads(self):
        r = regime.rates_view({'records': regime.parse_treasury_csv(TSY), 'url': 'u'}, self.SAT)
        self.assertEqual((r['status'], r['as_of'], r['source'], r['source_url'], r['scored']), ('ok', '2026-09-25', 'us-treasury', 'u', False))
        self.assertEqual([c['tenor'] for c in r['curve']], ['1M', '3M', '6M', '1Y', '2Y', '5Y', '10Y', '30Y'])
        self.assertEqual(r['curve'][6], {'tenor': '10Y', 'yield_pct': 5.17})
        self.assertEqual(r['previous']['as_of'], '2026-09-24')
        self.assertEqual(r['previous']['curve'][6], {'tenor': '10Y', 'yield_pct': 5.18})
        self.assertEqual(r['previous']['change_bp'], {'1M': 3.0, '3M': 0.0, '6M': -1.0, '1Y': -1.0, '2Y': -6.0, '5Y': -5.0, '10Y': -1.0, '30Y': 2.0})
        self.assertEqual(r['spreads'], {'2s10s_bp': 36.0, '3m10y_bp': 93.0})
        json.dumps(r)

    def test_a_missing_leg_leaves_its_spread_and_change_null(self):
        text = TSY_HEADER + '\n09/25/2026,4.04,,,,,4.33,,,,,,5.17,,5.49\n09/24/2026,4.01,,,4.24,,,,4.87,,,,5.18,,\n'
        r = regime.rates_view({'records': regime.parse_treasury_csv(text)}, self.SAT)
        self.assertEqual(r['spreads'], {'2s10s_bp': None, '3m10y_bp': None})
        self.assertEqual(r['previous']['change_bp'], {'1M': 3.0, '6M': None, '10Y': -1.0, '30Y': None})

    def test_stale_follows_the_bond_calendar_and_a_grace_never_the_nyse_close(self):
        # #482 / #122 item 3: a business day's curve is overdue from noon ET the next day (TREASURY_GRACE, a heuristic),
        # never at the NYSE close. Friday's record read on Monday during and after the session is the latest published
        data = {'records': regime.parse_treasury_csv(TSY)}  # through Fri 2026-09-25
        mon_open = datetime(2026, 9, 28, 15, 0, tzinfo=timezone.utc)  # Mon 11:00 ET
        mon_after = datetime(2026, 9, 28, 20, 30, tzinfo=timezone.utc)  # Mon 16:30 ET: Monday closed, its curve not out yet
        self.assertEqual(regime.rates_view(data, mon_open)['status'], 'ok')
        after = regime.rates_view(data, mon_after)
        self.assertEqual((after['status'], after['expected_date'], after['as_of'], after['records_behind']), ('ok', '2026-09-25', '2026-09-25', 0))
        self.assertEqual(after['expected_session'], '2026-09-28')  # kept: the last completed NYSE session, not the judge
        tue_noon = datetime(2026, 9, 29, 16, 0, tzinfo=timezone.utc)  # Tue 12:00 ET: Monday's curve is overdue
        late = regime.rates_view(data, tue_noon)
        self.assertEqual((late['status'], late['expected_date'], late['records_behind']), ('stale', '2026-09-28', 1))
        self.assertIn('2026-09-28 curve is overdue', late['status_reason'])
        self.assertEqual(regime.rates_view(data, tue_noon - timedelta(minutes=1))['status'], 'ok')  # 11:59 ET
        through_0904 = {'records': [r for r in data['records'] if r['date'] <= '2026-09-04']}
        labor_day = datetime(2026, 9, 7, 22, 0, tzinfo=timezone.utc)  # Labor Day: a bond-market and NYSE holiday
        self.assertEqual(regime.rates_view(through_0904, labor_day)['status'], 'ok')
        self.assertEqual(regime.rates_view(through_0904, datetime(2026, 9, 8, 21, 0, tzinfo=timezone.utc))['status'], 'ok')  # Tue 17:00 ET
        self.assertEqual(regime.rates_view(through_0904, datetime(2026, 9, 9, 16, 0, tzinfo=timezone.utc))['status'], 'stale')  # Wed noon

    def test_fetch_is_cached_about_an_hour_and_crosses_a_month_start(self):
        calls = []

        def fake(url, headers=None, timeout=None):
            calls.append(url)
            if 'field_tdr_date_value_month=202610' in url:
                return (TSY_HEADER + '\n10/01/2026,4.00,4.10,4.15,4.20,4.30,4.30,4.45,4.80,4.90,4.95,5.00,5.10,5.50,5.40\n').encode()
            if 'field_tdr_date_value_month=202609' in url:
                return TSY.encode()
            raise AssertionError(url)
        oct1 = datetime(2026, 10, 1, 23, 0, tzinfo=timezone.utc)
        with patch.object(regime, '_fetch', side_effect=fake):
            got = regime.treasury_curve(oct1)
            again = regime.treasury_curve(oct1)
        self.assertEqual(len(calls), 2)  # October, then September for the previous record; the second read is cached
        self.assertEqual(got, again)
        self.assertEqual(regime.TTL['treasury'], 3600)
        self.assertTrue(all(u.startswith('https://home.treasury.gov/') and 'type=daily_treasury_yield_curve' in u for u in calls))
        r = regime.rates_view(got, oct1)
        self.assertEqual((r['as_of'], r['previous']['as_of'], r['status']), ('2026-10-01', '2026-09-25', 'ok'))
        self.assertIn('202610', r['source_url'])
        self.assertEqual(r['previous']['change_bp']['10Y'], -7.0)
        calls.clear()
        regime._CACHE.clear()
        with patch.object(regime, '_fetch', side_effect=fake):
            regime.treasury_curve(datetime(2026, 9, 26, 14, 0, tzinfo=timezone.utc))
        self.assertEqual(len(calls), 1)  # mid-month: this month alone has a previous record

    def test_a_failed_fetch_degrades_to_error_and_never_breaks_the_read(self):
        with patch.object(regime, '_fetch', side_effect=OSError('timed out')):
            self.assertIsNone(regime.treasury_curve(self.SAT))
        ins = {**inputs(), 'rates': None}
        with patch.object(regime, 'rules', return_value=RULES):  # read on the fixtures' own day, so the regime is current
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=ins, now=NOW)
        self.assertEqual((r['rates']['status'], r['rates']['curve'], r['rates']['as_of']), ('error', [], None))
        self.assertIn('timed out', r['rates']['error'])
        src = [x for x in r['sources'] if 'Treasury' in x['name']]
        self.assertEqual(len(src), 1)
        self.assertFalse(src[0]['ok'])
        self.assertIn('timed out', src[0]['error'])
        self.assertIsNotNone(r['regime']['score'])  # the rest of the read is intact

    def test_offline_read_says_missing_and_the_source_is_listed(self):
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(offline=True, now=self.SAT)
        self.assertEqual((r['rates']['status'], r['rates']['previous'], r['rates']['error']), ('missing', None, None))
        self.assertTrue(r['rates']['source_url'].startswith('https://home.treasury.gov/'))

    def test_served_in_the_read_with_provenance_and_not_scored(self):
        with patch.object(regime, 'rules', return_value=RULES):
            r = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs=inputs(), now=self.SAT)
            without = regime.build(INTEL, ACCOUNT, PLAN, {}, HEDGE, CARDS, inputs={**inputs(), 'rates': None}, now=self.SAT)
        self.assertEqual((r['rates']['status'], r['rates']['as_of']), ('ok', '2026-09-25'))
        src = [x for x in r['sources'] if 'Treasury' in x['name']][0]
        self.assertEqual((src['as_of'], src['ok'], src['error'], src['url']), ('2026-09-25', True, None, r['rates']['source_url']))
        self.assertEqual(r['regime'], without['regime'])  # context only: the score's inputs and weights are unchanged
        self.assertEqual(regime.declared_components(), [('vix', 'VIX'), ('vix_term', 'VIX/VIX3M'), ('credit', 'HYG/IEF'), ('breadth', 'RSP/SPY'),
                                                        ('small_caps', 'IWM/SPY'), ('rates', 'SPY/TLT'), ('dollar', 'UUP'),
                                                        ('gold', 'GLD/SPY'), ('crypto', 'BTC/USD')])  # the scored inputs, as before
        tlt = [x for x in r['today']['leanings'] if x['asset'] == 'TLT'][0]
        self.assertEqual(tlt['name'], 'Treasuries 20y+')  # TLT stays the bond ETF, not a yield


# ------------------------------------------------------------------ critic round 1: market-read-truth (ranks 5, 9, 19, 20, 26)

# The served z-scores of the 2026-10-07 production read (critic evidence market_read.json): nine scored, oil shown only.
def dec(x) -> Fraction:
    """A served 2-decimal number as its exact decimal value, so sums of served values compare exactly."""
    return Fraction(repr(x))


TODAY_Z = {'vix': 1.0, 'vix_term': 0.46, 'credit': 1.01, 'breadth': -1.52, 'small_caps': -2.25, 'rates': 2.09, 'dollar': -2.61,
           'gold': 1.29, 'crypto': 0.74}
SLEEVE_ETFS = ('DBC', 'EEM', 'EFA', 'IEF', 'LQD', 'VNQ')
PLAN_SLEEVES = {'status': 'preview', 'session_at': '2026-09-28T09:30:00-04:00', 'computed_at': '2026-09-25T16:00:00+00:00',
                'orders': [{'symbol': 'VNQ', 'side': 'sell', 'qty': '5',
                            'why': 'etf-sma-trend: -5.6% below 150d SMA, below exit band, exits at monthly rebalance ~2026-10-30'}],
                'sleeves': {'etf-sma-trend': {'weights': {'SPY': 0.25, 'EFA': 0.25, 'DBC': 0.25, 'VNQ': 0.25},
                                              'shares': {'SPY': 10, 'EFA': 50, 'DBC': 200, 'VNQ': 60}},
                            'etf-tsmom-ls': {'weights': {'EEM': 0.1, 'LQD': -0.1, 'IEF': 0.1, 'TLT': 0.1},
                                             'shares': {'EEM': 20, 'LQD': -8, 'IEF': 10, 'TLT': 5}},
                            'etf-skipped': {'skipped': 'stale_data', 'symbols': ['XLE']}},
                'crypto': {'session_at': '2026-09-26T00:10:00+00:00', 'orders': [],
                           'sleeves': {'crypto-trend': {'weights': {'BTC/USD': 0.5}, 'notional': {'BTC/USD': 5000}}}}}


def sleeve_market():
    b = market(up=True)
    for i, s in enumerate(('DBC', 'EEM', 'EFA', 'LQD', 'VNQ')):
        b[s] = bars(trend(40 + 10 * i, (-1) ** i * 0.0008))
    return b


class MarketReadTruth(unittest.TestCase):
    """Critic round 1, slice market-read-truth: the market read is reconcilable (served contributions, dispersion, the
    distance to ±25, the prior session's score), covers the live sleeves' ETFs, gives each order one reason and prints
    every number under one rounding rule."""

    def build(self, plan=PLAN, **kw):
        with patch.object(regime, 'rules', return_value=RULES):
            return regime.build(INTEL, ACCOUNT, plan, {}, HEDGE, CARDS, **{'inputs': inputs(), 'now': NOW, **kw})

    # rank 9: contributions, dispersion, distance to ±25
    def test_contributions_reconcile_the_served_score_on_todays_z_set(self):
        comps = [{'key': k, 'z': z, 'scored': True} for k, z in TODAY_Z.items()] + [{'key': 'oil', 'z': -0.29, 'scored': False}]
        s, label = regime.score(comps)
        self.assertEqual((s, label), (5, 'neutral'))
        r = regime.reconcile(comps, s)
        by = {c['key']: c for c in comps}
        self.assertEqual(r['score_unrounded'], 5.44)  # 50 × mean(clipped z): +5.44 with credit, served as +5
        self.assertEqual(by['credit']['contribution_pts'], 5.61)
        self.assertEqual(regime.fmt_num(by['credit']['contribution_pts'], 1, True), '+5.6')
        self.assertEqual((by['small_caps']['z_clipped'], by['rates']['z_clipped'], by['dollar']['z_clipped']), (-2.0, 2.0, -2.0))
        self.assertEqual(by['small_caps']['contribution_pts'], -11.11)
        self.assertEqual((by['oil']['contribution_pts'], by['oil']['z_clipped']), (None, None))  # shown, not scored
        total = sum(dec(c['contribution_pts']) for c in comps if c['contribution_pts'] is not None)
        self.assertEqual(total, dec(r['score_unrounded']))  # exactly: apportioned, not each rounded on its own
        self.assertLessEqual(abs(total - s), 0.5)
        self.assertEqual(by['vix']['contribution_pts'], 5.55)  # 5.5556 on its own would read 5.56; the sum would be 5.46
        self.assertEqual(r['dispersion'], 1.34)  # mean |clipped z|: 12.02 / 9
        self.assertEqual((r['distance_to_risk_on'], r['distance_to_risk_off'], r['thresholds']), (20, 30, {'risk_on': 25, 'risk_off': -25}))
        # a component left out of the score has no contribution and does not count in n
        stale = comps + [{'key': 'late', 'z': 1.9, 'scored': True, 'z_metric': {'status': 'stale', 'inputs': []}}]
        regime.reconcile(stale, regime.score(stale)[0])
        self.assertEqual({c['key']: c['contribution_pts'] for c in stale}['late'], None)
        self.assertEqual({c['key']: c['contribution_pts'] for c in stale}['credit'], 5.61)
        # no score: nothing contributes and nothing is reconciled
        few = [{'key': 'a', 'z': 1.0, 'scored': True}, {'key': 'b', 'z': 1.0, 'scored': True}]
        self.assertEqual(regime.reconcile(few, regime.score(few)[0])['score_unrounded'], None)
        self.assertEqual([c['contribution_pts'] for c in few], [None, None])

    def test_the_read_serves_the_reconciliation_beside_the_score(self):
        reg = self.build()['regime']
        counted = [c for c in reg['components'] if c['in_score']]
        self.assertTrue(len(counted) >= 3)
        self.assertTrue(all(isinstance(c['contribution_pts'], float) for c in counted))
        self.assertTrue(all(c['contribution_pts'] is None for c in reg['components'] if not c['in_score']))
        total = sum(dec(c['contribution_pts']) for c in counted)
        self.assertEqual(total, dec(reg['score_unrounded']))
        self.assertLessEqual(abs(total - reg['score']), Fraction(1, 2))
        self.assertEqual(reg['distance_to_risk_on'], 25 - reg['score'])
        self.assertEqual(reg['distance_to_risk_off'], reg['score'] + 25)
        self.assertGreater(reg['dispersion'], 0)
        for key in ('score_unrounded', 'dispersion', 'distance_to_risk_on', 'distance_to_risk_off', 'score_prev', 'score_prev_session',
                    'score_prev_reason', 'score_prev_label', 'score_change', 'thresholds'):
            self.assertIn(key, reg)
        with patch.object(regime, 'rules', return_value=RULES):
            off = regime.build(offline=True, now=NOW)['regime']
        self.assertEqual((off['score_unrounded'], off['dispersion'], off['distance_to_risk_on'], off['score_prev']), (None, None, None, None))
        self.assertTrue(off['score_prev_reason'])  # null with a reason

    def test_contributions_sum_exactly_to_the_unrounded_score_and_within_half_a_point_of_the_score(self):
        # review of #685: each contribution rounded on its own drifted up to 0.005 per component, so nine counted z
        # [0.17] + [0.08] × 8 (score 4.5 exactly, served 5) gave 0.94 + 0.44 × 8 = 4.46, 0.54 from the served score
        for sign in (1, -1):
            with self.subTest(sign=sign):
                comps = [{'key': 'a', 'z': sign * 0.17, 'scored': True}] + [{'key': f'b{i}', 'z': sign * 0.08, 'scored': True} for i in range(8)]
                s, _ = regime.score(comps)
                r = regime.reconcile(comps, s)
                pts = [c['contribution_pts'] for c in comps]
                self.assertEqual((s, r['score_unrounded']), (5 * sign, 4.5 * sign))
                self.assertEqual(sum(map(dec, pts)), dec(4.5 * sign))
                self.assertLessEqual(abs(sum(map(dec, pts)) - s), Fraction(1, 2))
                self.assertEqual(pts, [0.95 * sign] + [0.45 * sign] * 3 + [0.44 * sign] * 5)  # the largest remainders go up
        # the same two properties on random 2-decimal z sets, clipped and not, 3 to 10 counted; each part within 0.01
        import random
        rng = random.Random(685)
        for _ in range(3000):
            zs = [round(rng.uniform(-3, 3), 2) for _ in range(rng.randint(3, 10))]
            comps = [{'key': str(i), 'z': z, 'scored': True} for i, z in enumerate(zs)]
            s, _ = regime.score(comps)
            r = regime.reconcile(comps, s)
            total = sum(dec(c['contribution_pts']) for c in comps)
            self.assertEqual(total, dec(r['score_unrounded']), zs)
            self.assertLessEqual(abs(total - s), Fraction(1, 2), zs)
            for c in comps:
                self.assertLess(abs(dec(c['contribution_pts']) - 50 * regime._clip(c['z']) / len(zs)), Fraction(1, 100), zs)
        self.assertEqual(regime.apportion([Fraction(1, 3)] * 3), [0.34, 0.33, 0.33])  # a tie: the earlier part goes up
        self.assertEqual(regime.apportion([]), [])

    # rank 9: score_prev, the same method on the prior completed session
    def test_score_prev_is_the_same_method_on_the_prior_completed_session(self):
        r = self.build()  # Friday 12:30 ET: the VIX quote is Friday's, the bars run through Thursday
        reg = r['regime']
        self.assertEqual(reg['score_prev_session'], '2026-09-24')
        self.assertIsInstance(reg['score_prev'], int)
        self.assertIsNone(reg['score_prev_reason'])
        self.assertEqual(reg['score_change'], reg['score'] - reg['score_prev'])
        # the same method: a read built on Thursday evening from the same completed closes, with no live point or quote
        thu = self.build(inputs={**inputs(), 'vix_quotes': {}, 'live': {}}, now=et(2026, 9, 24, 20))
        self.assertEqual((reg['score_prev'], reg['score_prev_label']), (thu['regime']['score'], thu['regime']['label']))
        # before Friday's open the read is still Thursday's close: the prior completed session is Wednesday
        pre = self.build(inputs={**inputs(), 'vix_quotes': {}, 'live': {}}, now=et(2026, 9, 25, 8))
        self.assertEqual(pre['regime']['score_prev_session'], '2026-09-23')
        # history that stops before the prior session: null with the reason
        short = {s: [x for x in rows if x['d'] >= '2026-09-24'] for s, rows in inputs()['bars'].items()}
        hist = {k: v[-1:] for k, v in vix_hist().items()}
        gone = self.build(inputs={**inputs(), 'bars': short, 'vix_history': hist})['regime']
        self.assertEqual((gone['score_prev'], gone['score_prev_session']), (None, '2026-09-24'))
        self.assertIn('fewer than 3 components', gone['score_prev_reason'])

    # rank 5: the leanings universe is the live sleeves' plan
    def test_the_plans_etfs_get_leanings_with_every_signal_field(self):
        self.assertEqual(regime.plan_etfs(PLAN_SLEEVES), list(SLEEVE_ETFS))  # TLT and SPY are tracked already; crypto never
        self.assertEqual(regime.plan_etfs(PLAN), [])
        self.assertEqual(regime.plan_etfs(None), [])
        r = self.build(plan=PLAN_SLEEVES, inputs={**inputs(), 'bars': sleeve_market()})
        rows = {x['symbol']: x for x in r['today']['leanings']}
        self.assertEqual([x['asset'] for x in r['today']['leanings']][9:], list(SLEEVE_ETFS))
        for sym in SLEEVE_ETFS:
            x = rows[sym]
            sig = x['signals']
            self.assertEqual(x['universe'], 'sleeve', sym)
            for field in ('sma_distance_pct', 'band_pct', 'atr_pct', 'momentum_pct'):
                self.assertIsInstance(sig[field], float, (sym, field))
            self.assertTrue(sig['traded_by'], sym)
            self.assertEqual(set(x['bot']), {'position', 'action'})
        self.assertEqual(rows['VNQ']['signals']['traded_by'], ['etf-sma-trend'])
        self.assertEqual(rows['EEM']['signals']['traded_by'], ['etf-tsmom-ls'])
        self.assertEqual(rows['VNQ']['bot'], {'position': 'long 100 sh', 'action': 'sell 5 at the open, Mon Sep 28 09:30 ET'})
        self.assertEqual((rows['VNQ']['name'], rows['VNQ']['plan_sleeves']), ('US real estate (REITs)', ['etf-sma-trend']))
        self.assertEqual(rows['SPY']['universe'], 'tracked')
        self.assertEqual(rows['SPY']['plan_sleeves'], ['etf-sma-trend'])
        self.assertEqual(rows['TLT']['signals']['traded_by'], ['etf-tsmom-ls'])  # the plan's sleeve trades it
        self.assertEqual(rows['BTC/USD']['plan_sleeves'], ['crypto-trend'])
        self.assertNotIn('XLE', rows)  # a skipped sleeve covers nothing

    def test_the_plans_etfs_ride_in_the_same_sip_then_iex_bar_request(self):
        urls = []

        def fake(url, headers=None, timeout=None):
            urls.append(url)
            if 'feed=sip' in url:
                raise OSError('403 subscription does not permit SIP')
            row = {'t': '2026-09-24T04:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1}
            return json.dumps({'bars': {'SPY': [row], 'VNQ': [row]}, 'next_page_token': None}).encode()
        regime._CACHE.clear()
        regime._FEED.clear()
        with patch.object(regime, '_fetch', side_effect=fake), patch.object(regime, '_alpaca_headers', return_value={'k': 'v'}):
            out = regime.daily_bars(NOW, regime.plan_etfs(PLAN_SLEEVES))
            again = regime.daily_bars(NOW, regime.plan_etfs(PLAN_SLEEVES))
        stock = [u for u in urls if '/v2/stocks/bars' in u]
        self.assertEqual(len(stock), 2)  # SIP refused, IEX answered; the second read is cached
        for u in stock:
            symbols = urllib.parse.parse_qs(urllib.parse.urlparse(u).query)['symbols'][0].split(',')
            self.assertLessEqual(set(SLEEVE_ETFS) | {'SPY', 'XLK'}, set(symbols))
            self.assertEqual(len(symbols), len(set(symbols)))  # IEF is already a regime input: requested once
        self.assertEqual((out['VNQ'], again['VNQ']), ([{'d': '2026-09-24', 'o': 1, 'h': 1, 'l': 1, 'c': 1}],) * 2)
        regime._CACHE.clear()
        # build() asks gather for the plan's ETFs
        with patch.object(regime, 'gather', return_value={}) as g, patch.object(regime, 'rules', return_value=RULES):
            regime.build(INTEL, ACCOUNT, PLAN_SLEEVES, {}, HEDGE, CARDS, now=NOW)
        self.assertEqual(list(g.call_args.kwargs['extra']), list(SLEEVE_ETFS))

    # rank 19: one reason per order
    def test_an_order_keeps_its_own_why_verbatim(self):
        plan = {**PLAN, 'orders': PLAN['orders'] + [{'symbol': 'GLD', 'side': 'buy', 'qty': '4', 'why': 'etf-tsmom-ls: 126d momentum +9%'}],
                'crypto': {'session_at': '2026-09-26T00:10:00+00:00',
                           'orders': [{'symbol': 'ARB/USD', 'side': 'sell', 'qty': '594.414144619',
                                       'why': 'crypto-trend-basket: stopped out, waits for a fresh signal'},
                                      {'symbol': 'ETH/USD', 'side': 'buy', 'notional': '120'}],
                           'sleeves': {'crypto-trend-basket': {'notional': {'ARB/USD': 0, 'ETH/USD': 900},
                                                               'explain': {'ARB/USD': {'distance_pct': 0.145}, 'ETH/USD': {'distance_pct': 0.009}}}}}}
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '0'}):
            rows = {r['symbol']: r for r in regime.bot_plan(plan, ACCOUNT, {}, HEDGE, CARDS, None, NOW) if r['venue'] == 'alpaca'}
        self.assertEqual(rows['ARB/USD']['why'], 'crypto-trend-basket: stopped out, waits for a fresh signal')
        self.assertNotIn('vs its average', rows['ARB/USD']['why'])
        self.assertEqual(rows['GLD']['why'], 'etf-tsmom-ls: 126d momentum +9%')
        # without a why of its own, the sleeves' targets and signals are the reason, as before
        self.assertEqual(rows['ETH/USD']['why'], 'crypto-trend-basket target $900 (+0.9% vs its average)')
        self.assertIn('etf-sma-trend target 12 sh (+6.2% vs its average)', rows['SPY']['why'])

    def test_an_ai_idea_order_keeps_the_ai_label_beside_its_own_why(self):
        # review of #685: the own why (written by the real lab.trading.live.annotate_orders here) replaced the AI label, and an
        # AI exit, which has left the sleeve's targets, read as an orphan close. AGENTS.md: a labelled 5% paper sleeve,
        # judged as unproven.
        from lab.trading import live
        self.assertEqual((regime.AI_SLEEVE, live.AI_SLEEVE), ('ai-ideas', 'ai-ideas'))
        idea = lambda sym, status, thesis: {'symbol': sym, 'side': 'long', 'status': status, 'stop_pct': 6, 'horizon_days': 5,
                                            'thesis': thesis}
        book = {'ideas': {'nv': idea('NVDA', 'pending', 'capex guide raised'), 'am': idea('AMD', 'exiting', 'MI400 ramp'),
                          'sp': idea('SPY', 'exiting', 'soft landing')}}
        # the plan's own journal copy: pending ideas are the AI sleeve's targets, exiting ones are not (refresh_ai_sleeve)
        journal = {'sleeves': {'ai-ideas': {'shares': {'NVDA': 5}}, 'etf-sma-trend': {'shares': {'SPY': 12}}}, 'ai_ideas': book}
        orders = [{'symbol': 'NVDA', 'side': 'buy', 'qty': '5'}, {'symbol': 'AMD', 'side': 'sell', 'qty': '4'},
                  {'symbol': 'SPY', 'side': 'sell', 'qty': '3'}, {'symbol': 'TSLA', 'side': 'buy', 'qty': '2'},
                  {'symbol': 'MSFT', 'side': 'sell', 'qty': '3'}]
        live.annotate_orders(orders, journal, {}, 'shares')
        self.assertTrue(orders[1]['why'].startswith(regime.ORPHAN_WHY))  # what the exit's own why says
        self.assertTrue(orders[0]['why'].startswith('ai-ideas: long idea, stop 6%'))
        plan = {**PLAN, 'orders': orders, 'crypto': {}}
        account = {**ACCOUNT, 'ai_ideas': book, 'positions': ACCOUNT['positions'] + [{'symbol': 'AMD', 'qty': '4', 'side': 'long'}]}
        posted = {'items': [{'venue': 'alpaca', 'symbol': 'TSLA', 'side': 'long', 'stop_pct': 5, 'thesis': 'deliveries beat'}]}
        with patch.dict(os.environ, {'KALSHI_DEMO_TRADING': '0', 'KALSHI_HEDGE': '0'}):
            rows = [r for r in regime.bot_plan(plan, account, {}, HEDGE, CARDS, posted, NOW) if r['venue'] == 'alpaca']
        why = {r['symbol']: r['why'] for r in rows}
        self.assertEqual(why['NVDA'], 'AI idea (unproven, 5% paper sleeve, pending); ai-ideas: long idea, stop 6%: capex guide raised')
        self.assertEqual(why['AMD'], 'AI idea (unproven, 5% paper sleeve, exiting): MI400 ramp')
        self.assertEqual(why['SPY'], 'AI idea (unproven, 5% paper sleeve, exiting): soft landing; etf-sma-trend: keeps its last target')
        self.assertEqual(why['TSLA'], 'AI idea (unproven, 5% paper sleeve, new): deliveries beat')  # posted, not booked
        self.assertTrue(why['MSFT'].startswith(regime.ORPHAN_WHY))  # a real orphan keeps its own why, verbatim
        for sym in ('NVDA', 'AMD', 'SPY', 'TSLA'):
            self.assertEqual(sum(r['symbol'] == sym for r in rows), 1, sym)  # the order row is the idea's row

    # rank 26: one rounding rule
    def test_one_rounding_rule_half_away_from_zero(self):
        self.assertEqual([regime.fmt_pct(x) for x in (-0.25, 0.25, 0.35, -0.04, 0.0, -1.05, 1.15, -4.85)],
                         ['-0.3%', '+0.3%', '+0.4%', '+0.0%', '+0.0%', '-1.1%', '+1.2%', '-4.9%'])  # UI_SPEC's rule (String(x), half up)
        self.assertEqual((regime.half_up(-0.25, 1), regime.half_up(2.5), regime.half_up(-2.5), regime.half_up(None)), (-0.3, 3.0, -3.0, None))
        self.assertEqual((regime.fmt_pct(0.0025, 1, True, 100), regime.fmt_pct(0.145, 0, False, 100)), ('+0.3%', '15%'))
        self.assertEqual((regime.fmt_num(15.075, 1), regime.fmt_num(float('nan'))), ('15.1', 'n/a'))
        self.assertEqual(regime._bp(5.27, 4.79), 48.0)
        self.assertEqual(regime._pct(-0.0025123456, 4), -0.2512)
        # a 4-decimal move prints the terminal's digits in the headline: -0.25 is -0.3%, never Python's half-even -0.2%
        spy = {'asset': 'SPY', 'direction': 'up', 'today_pct': -0.25, 'today_basis': 'intraday', 'today_metric': {'status': 'ok'}}
        self.assertIn('S&P 500 -0.3%', regime.summarize({}, {}, [spy], [], [], [], {})[0])
        self.assertIn('VIX 15.1 (+0.2)', regime.summarize({}, {'vix': {'level': 15.08, 'change': 0.15}}, [], [], [], [], {})[0])
        # the score itself rounds half away from zero: 50 × 0.03 / 3 = 0.5 exactly
        self.assertEqual([regime.score([{'z': z, 'scored': True}, {'z': 0, 'scored': True}, {'z': 0, 'scored': True}])[0]
                          for z in (0.03, -0.03)], [1, -1])

    def test_leanings_serve_todays_move_at_four_decimals(self):
        up = market(up=True)
        last = up['SPY'][-1]['c']
        x = regime.leaning('SPY', 'SPY', 'S&P 500', up, {'SPY': {'price': last * (1 - 0.0025123), 'prev_close': last,
                                                                 'at': '2026-09-25T16:00:00Z'}}, RULES, {}, NOW)
        self.assertEqual(x['today_pct'], -0.2512)
        self.assertIn('Intraday, not part of the signal: -0.3% since the previous close', x['why'])  # the served value, once

    def test_catalysts_use_the_calendars_own_importance(self):
        cal = {'calendar': [{'label': 'Jobless claims', 'at': '2026-09-29T12:30:00Z', 'importance': 3},
                            {'label': 'CPI', 'at': '2026-09-29T12:31:00Z'},
                            {'label': 'GDP', 'at': '2026-09-29T12:32:00Z', 'importance': 'low'},
                            {'label': 'Core PCE', 'at': '2026-09-29T12:33:00Z', 'importance': 7},
                            {'label': 'Fed decision', 'at': '2026-09-29T12:34:00Z', 'importance': True}]}
        got = {c['event']: (c['importance'], c['importance_source']) for c in regime.catalysts(cal, NOW)}
        self.assertEqual(got, {'Jobless claims': (3, 'calendar'), 'CPI': (3, 'default'), 'GDP': (1, 'calendar'),
                               'Core PCE': (2, 'default'), 'Fed decision': (3, 'default')})
