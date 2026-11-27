"""The book's risk (expert critique round 3, rank 8: R3-PPX-02, R3-TV-06, R3-BB-10): /api/desk served no vol, VaR,
beta or concentration figure, and the 20 basket alts had no ATR. ``lab.desk.risk.build`` serves them from daily bars of every
held symbol, paper Alpaca positions only.

Known answers: a deterministic two-asset fixture whose 60 returns have exactly the set vols and correlation reproduces
the analytic 1-day VaR, betas and scenarios; on the production positions of 2026-10-08 14:44 UTC
(tests/fixtures/book/desk_2026-10-08_1444.json) the top five lines are 44.9% of equity and every one of the 33 positions,
the 20 basket alts included, is covered when its bars exist. No network, no credentials: bars are built here.

Round 4 (ranks 3 and 4: R4-BB-08, R4-PPX-07, R4-TV-03, R4-PPX-08, R4-BB-04, R4-TV-04, R4-PPX-04): every evening the
coins' last return was a carried price (exactly 0), the scenarios hid that 'equities −3%' was mostly crypto, the view
valued ETFs at after-hours prints and described the book before the night's crypto session. ``EveningWindow`` and
``RecordedBars`` (real daily bars, tests/fixtures/book/risk_bars_2026-09-25.json) pin the window; ``Scenarios``,
``Evening2112`` (the 2026-10-08 21:12Z production inputs, tests/fixtures/book/risk_2026-10-08_2112.json) and
``RefreshReuse`` pin the scenario split, the tail, the valuation, the post-plan book, the overnight horizon and the
bar reuse a fill-owed run makes."""
from __future__ import annotations

import json
import math
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from lab.desk import risk

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'book' / 'desk_2026-10-08_1444.json'
NOW = datetime(2026, 10, 8, 14, 44, 49, tzinfo=timezone.utc)
Z95 = 1.6448536269514722


def weekdays(n: int, end: date = date(2026, 10, 7)) -> list[str]:
    """The last ``n`` weekdays through ``end``, oldest first (a session grid without holidays)."""
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def unit_vectors(n: int) -> tuple[list[float], list[float]]:
    """Two orthonormal, zero-mean vectors of length ``n`` (Gram-Schmidt on two fixed waves): deterministic."""
    a = [math.sin(2 * math.pi * 3 * t / n + 0.3) + 0.2 * math.cos(2 * math.pi * 11 * t / n) for t in range(n)]
    b = [math.cos(2 * math.pi * 7 * t / n + 0.1) + 0.3 * math.sin(2 * math.pi * 5 * t / n) for t in range(n)]
    center = lambda v: [x - sum(v) / n for x in v]
    norm = lambda v: [x / math.sqrt(sum(y * y for y in v)) for x in v]
    e1 = norm(center(a))
    b = center(b)
    dot = sum(x * y for x, y in zip(b, e1))
    e2 = norm([x - dot * y for x, y in zip(b, e1)])
    return e1, e2


def bars_from(returns: list[float], days: list[str], start: float = 100.0, spread: float = 0.01) -> list[dict]:
    """Daily bars (Alpaca's shape, ``t``) whose closes have exactly ``returns``; highs and lows ``spread`` around them."""
    closes = [start]
    for r in returns:
        closes.append(closes[-1] * (1 + r))
    return [{'t': f'{d}T04:00:00Z', 'o': c, 'h': c * (1 + spread), 'l': c * (1 - spread), 'c': c, 'v': 1000}
            for d, c in zip(days, closes)]


# The analytic fixture: SPY and BTC with daily vols of 1% and 3% and a correlation of 0.4 over exactly 60 returns.
S1, S2, RHO = 0.01, 0.03, 0.4
U_SPY, U_BTC, EQUITY = 10_000.0, -5_000.0, 50_000.0


def two_assets() -> tuple[dict, dict]:
    n = risk.WINDOW
    e1, e2 = unit_vectors(n)
    k = math.sqrt(n - 1)  # a zero-mean unit vector times sigma x sqrt(n - 1) has sample variance sigma^2
    r1 = [S1 * k * x for x in e1]
    r2 = [S2 * k * (RHO * x + math.sqrt(1 - RHO ** 2) * y) for x, y in zip(e1, e2)]
    days = weekdays(n + 1)
    bars = {'SPY': bars_from(r1, days, 600.0), 'BTC/USD': bars_from(r2, days, 80_000.0)}
    account = {'account': {'status': 'current', 'equity': EQUITY},
               'sleeves': {'etf-sma-trend': {'capital': 20_000.0, 'shares': {'SPY': 16}},
                           'crypto-trend': {'capital': 10_000.0, 'kind': 'crypto', 'notional': {'BTC/USD': -5_000.0}}},
               'positions': [{'symbol': 'SPY', 'asset_class': 'us_equity', 'market_value': str(U_SPY), 'owners': ['etf-sma-trend']},
                             {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': U_BTC, 'owners': ['crypto-trend']}]}
    return account, bars


class AnalyticKnownAnswer(unittest.TestCase):
    """Parametric VaR from the 60-day covariance against the closed form."""

    @classmethod
    def setUpClass(cls):
        account, bars = two_assets()
        cls.view = risk.build(account, bars, NOW)
        cls.sigma = math.sqrt(U_SPY ** 2 * S1 ** 2 + U_BTC ** 2 * S2 ** 2 + 2 * RHO * U_SPY * U_BTC * S1 * S2)

    def test_the_book_var_is_the_analytic_one_within_one_percent(self):
        book = self.view['book']
        self.assertAlmostEqual(self.sigma, math.sqrt(20_500), places=9)  # 143.18: 10,000 + 22,500 - 12,000
        self.assertAlmostEqual(book['vol_1d_usd'] / self.sigma, 1, delta=0.01)
        self.assertAlmostEqual(book['var95_1d_usd'] / (Z95 * self.sigma), 1, delta=0.01)
        self.assertEqual((book['vol_1d_usd'], book['var95_1d_usd']), (round(self.sigma, 2), round(Z95 * self.sigma, 2)))  # exact
        self.assertEqual(self.view['window'], {'returns': 60, 'first': weekdays(61)[0], 'last': '2026-10-07', 'grid': 'nyse',
                                               'through': {'stocks': '2026-10-07', 'crypto': '2026-10-07'}, 'excluded': [],
                                               'rule': 'ends on the last date every class has completed'})
        self.assertEqual(self.view['bars_through'], '2026-10-07')

    def test_each_position_and_sleeve_carries_its_own_vol(self):
        rows = {p['symbol']: p for p in self.view['positions']}
        self.assertEqual([p['symbol'] for p in self.view['positions']], ['SPY', 'BTCUSD'])  # largest first
        self.assertAlmostEqual(rows['SPY']['vol_1d'], S1, places=6)
        self.assertAlmostEqual(rows['BTCUSD']['vol_1d'], S2, places=6)
        self.assertAlmostEqual(rows['SPY']['vol_60d'], S1 * math.sqrt(252), places=4)
        self.assertEqual((rows['SPY']['risk_1d_usd'], rows['BTCUSD']['risk_1d_usd']), (100.0, 150.0))  # |usd| x vol
        sleeves = {s['sleeve']: s for s in self.view['sleeves']}
        self.assertEqual((sleeves['etf-sma-trend']['vol_1d_usd'], sleeves['etf-sma-trend']['var95_1d_usd']), (100.0, round(Z95 * 100, 2)))
        self.assertEqual((sleeves['crypto-trend']['vol_1d_usd'], sleeves['crypto-trend']['var95_1d_usd']), (150.0, round(Z95 * 150, 2)))
        self.assertEqual((sleeves['etf-sma-trend']['usd'], sleeves['crypto-trend']['usd']), (10_000.0, -5_000.0))

    def test_betas_are_the_analytic_ones(self):
        b_btc_spy, b_spy_btc = RHO * S2 / S1, RHO * S1 / S2  # 1.2 and 0.1333
        rows = {p['symbol']: p for p in self.view['positions']}
        self.assertEqual((rows['SPY']['beta_spy'], rows['BTCUSD']['beta_btc']), (1.0, 1.0))
        self.assertAlmostEqual(rows['BTCUSD']['beta_spy'], b_btc_spy, places=4)
        self.assertAlmostEqual(rows['SPY']['beta_btc'], b_spy_btc, places=4)
        book = self.view['book']
        self.assertAlmostEqual(book['beta_spy_usd'], U_SPY + U_BTC * b_btc_spy, places=2)  # 4,000 SPY-equivalent dollars
        self.assertAlmostEqual(book['beta_spy'], (U_SPY + U_BTC * b_btc_spy) / EQUITY, places=4)  # over the equity: 0.08
        self.assertAlmostEqual(book['beta_btc'], (U_SPY * b_spy_btc + U_BTC) / EQUITY, places=4)
        sleeves = {s['sleeve']: s for s in self.view['sleeves']}
        self.assertAlmostEqual(sleeves['etf-sma-trend']['beta_spy'], U_SPY / 20_000, places=4)  # over the sleeve's capital
        self.assertAlmostEqual(sleeves['crypto-trend']['beta_btc'], U_BTC / 10_000, places=4)

    def test_class_risk_is_each_class_contribution_to_the_book_vol(self):
        classes = {c['asset_class']: c for c in self.view['classes']}
        cov = RHO * S1 * S2
        spy = U_SPY * (U_SPY * S1 ** 2 + U_BTC * cov) / self.sigma
        btc = U_BTC * (U_BTC * S2 ** 2 + U_SPY * cov) / self.sigma
        self.assertAlmostEqual(classes['US equity']['risk_1d_usd'], spy, places=2)
        self.assertAlmostEqual(classes['Crypto']['risk_1d_usd'], btc, places=2)
        self.assertAlmostEqual(sum(c['risk_1d_usd'] for c in self.view['classes']), self.view['book']['vol_1d_usd'], places=1)
        self.assertAlmostEqual(sum(c['share'] for c in self.view['classes']), 1.0, places=3)
        self.assertEqual([c['asset_class'] for c in self.view['classes']], ['Crypto', 'US equity'])  # largest risk first

    def test_the_scenarios_move_each_position_by_its_beta(self):
        rows = {s['name']: s for s in self.view['scenarios']}
        spy, btc, tlt = (f'{x} (all positions via 60-day beta)' for x in ('SPY −3%', 'BTC −10%', 'TLT −2%'))
        own = ['SPY −3% (US equity only, via 60-day beta)', 'BTC −10% (Crypto only, via 60-day beta)',
               'TLT −2% (Rates only, via 60-day beta)']
        self.assertEqual(list(rows), [spy, btc, tlt, *own])  # the name says how the shock reaches each position
        self.assertAlmostEqual(rows[spy]['pnl_usd'], -0.03 * (U_SPY + U_BTC * RHO * S2 / S1), places=2)  # -120.00
        self.assertAlmostEqual(rows[btc]['pnl_usd'], -0.10 * (U_SPY * RHO * S1 / S2 + U_BTC), places=2)  # +366.67
        self.assertEqual((rows[spy]['factor'], rows[btc]['factor'], rows[tlt]['factor']), ('SPY', 'BTCUSD', 'TLT'))
        # by asset class: the SPY shock's crypto part comes through BTC's beta to SPY (1.2)
        self.assertEqual(rows[spy]['by_class'], [{'asset_class': 'US equity', 'pnl_usd': -300.0}, {'asset_class': 'Crypto', 'pnl_usd': 180.0}])
        # the direct variant moves only the factor's own class
        self.assertEqual((rows[own[0]]['pnl_usd'], rows[own[0]]['by_class']), (-300.0, [{'asset_class': 'US equity', 'pnl_usd': -300.0}]))
        self.assertEqual((rows[own[1]]['pnl_usd'], rows[own[1]]['applies_to'], rows[own[1]]['transmission']), (500.0, 'Crypto', 'beta_own_class'))
        self.assertEqual((rows[spy]['applies_to'], rows[spy]['transmission']), ('all', 'beta'))
        # no TLT bars in this fixture: the scenario is unknown, never $0
        self.assertEqual((rows[tlt]['pnl_usd'], rows[tlt]['uncovered']), (None, ['TLT']))
        self.assertEqual(rows[tlt]['by_class'], [{'asset_class': 'Crypto', 'pnl_usd': None}, {'asset_class': 'US equity', 'pnl_usd': None}])
        self.assertEqual((rows[own[2]]['pnl_usd'], rows[own[2]]['by_class'], rows[own[2]]['uncovered']), (0.0, [], ['TLT']))  # holds no Rates

    def test_the_tail_es_and_the_worst_day_of_todays_positions(self):
        book = self.view['book']
        self.assertEqual(book['es97_5_1d_usd'], round(2.3378027922014186 * self.sigma, 2))  # normal ES 97.5%: 2.338 sigma
        account, bars = two_assets()
        closes = {k: [r['c'] for r in v] for k, v in bars.items()}
        pnl = [U_SPY * (closes['SPY'][t + 1] / closes['SPY'][t] - 1) + U_BTC * (closes['BTC/USD'][t + 1] / closes['BTC/USD'][t] - 1)
               for t in range(risk.WINDOW)]
        t = min(range(risk.WINDOW), key=pnl.__getitem__)
        self.assertEqual((book['hist_worst_1d_usd'], book['hist_worst_date']), (round(-pnl[t], 2), weekdays(61)[t + 1]))
        self.assertGreater(book['hist_worst_1d_usd'], 0)  # a loss, served positive like the VaR

    def test_the_atr_is_the_average_true_range_over_the_last_close(self):
        days = weekdays(30)
        flat = [{'t': d, 'o': 100.0, 'h': 101.0, 'l': 99.0, 'c': 100.0} for d in days]
        self.assertAlmostEqual(risk.atr_pct(risk._rows({'X': flat})['X']), 0.02, places=12)
        self.assertIsNone(risk.atr_pct(risk._rows({'X': flat[:20]})['X']))  # 21 bars needed for 20 true ranges
        gap = flat[:-1] + [{'t': days[-1], 'o': 110.0, 'h': 111.0, 'l': 109.0, 'c': 110.0}]  # last range: 111 - 100 = 11
        self.assertAlmostEqual(risk.atr_pct(risk._rows({'X': gap})['X']), (19 * 2 + 11) / 20 / 110, places=12)
        rows = {p['symbol']: p for p in self.view['positions']}
        self.assertTrue(0.02 < rows['SPY']['atr_pct'] < 0.04)  # the fixture's 1% spread each side plus its moves

    def test_scope_is_paper_positions_and_the_demo_legs_are_named(self):
        self.assertIn('Paper Alpaca positions only', self.view['scope'])
        for name in ('OKX and Bybit demo perps', 'Kalshi demo bets', 'retired Kalshi demo perps'):
            self.assertIn(name, self.view['scope'])
        self.assertEqual(self.view['coverage'], {'positions': 2, 'with_bars': 2, 'uncovered': []})


def fixture_bars(fx: dict, drop: tuple = (), short: tuple = ()) -> dict:
    """Deterministic daily bars for every symbol of the fixture plus the benchmarks: weekdays for shares, every day for
    coins; ``drop`` gets none, ``short`` only 30."""
    days = [(date(2026, 10, 7) - timedelta(days=i)) for i in range(140)][::-1]
    out = {}
    symbols = {p['symbol']: p['asset_class'] == 'crypto' for p in fx['alpaca_positions']} | {'SPY': False, 'TLT': False, 'BTCUSD': True}
    for sym, crypto in symbols.items():
        if sym in drop:
            continue
        k = sum(map(ord, sym))
        price, rows = 50.0 + k % 50, []
        for i, d in enumerate(days):
            if not crypto and d.weekday() >= 5:
                continue
            price *= 1 + 0.006 * (1 + k % 4) * math.sin(i * (1 + k % 7) / 3.0 + k) + 0.003 * math.sin(i / 5.0)
            rows.append({'t': f'{d.isoformat()}T{"00" if crypto else "04"}:00:00Z', 'o': price, 'h': price * 1.01, 'l': price * 0.99, 'c': price})
        out[risk.data_symbol(sym, crypto)] = rows[-30:] if sym in short else rows
    return out


class TodaysBook(unittest.TestCase):
    """The production positions of 2026-10-08 14:44 UTC with synthetic bars for every symbol."""

    @classmethod
    def setUpClass(cls):
        cls.fx = json.loads(FIXTURE.read_text())
        cls.account = {'account': {'status': 'current', 'equity': cls.fx['alpaca_equity']}, 'sleeves': cls.fx['sleeves'],
                       'positions': cls.fx['alpaca_positions']}
        cls.view = risk.build(cls.account, fixture_bars(cls.fx), NOW)

    def test_the_top_five_lines_are_45_percent_of_equity(self):
        book = self.view['book']
        self.assertEqual(book['top5'], ['DBC', 'VNQ', 'EFA', 'SPY', 'BTCUSD'])
        self.assertAlmostEqual(book['top5_pct_equity'], 0.449, places=3)  # $44,447.84 of $98,906.55
        self.assertEqual((book['equity_usd'], book['usd']), (98906.55, round(sum(p['market_value'] for p in self.fx['alpaca_positions']), 2)))

    def test_coverage_counts_the_20_basket_alts_when_their_bars_exist(self):
        alts = [p['symbol'] for p in self.fx['alpaca_positions'] if p['owners'] == ['crypto-trend-basket']]
        self.assertEqual(len(alts), 20)
        self.assertEqual(self.view['coverage'], {'positions': 33, 'with_bars': 33, 'uncovered': []})
        rows = {p['symbol']: p for p in self.view['positions']}
        for sym in alts:
            self.assertIsNotNone(rows[sym]['vol_60d'], sym)
            self.assertIsNotNone(rows[sym]['atr_pct'], sym)
            self.assertGreater(rows[sym]['risk_1d_usd'], 0, sym)
        self.assertIsNotNone(self.view['book']['var95_1d_usd'])

    def test_sleeves_split_shared_positions_by_target_and_hold_no_demo_leg(self):
        sleeves = {s['sleeve']: s for s in self.view['sleeves']}
        self.assertEqual(sleeves['etf-sma-trend']['usd'], 36000.88)  # SPY, EFA, DBC and VNQ, split with etf-tsmom-ls by target
        # paper only: the OKX demo perps (469.36 here) are not in the sleeve, which /api/desk alphas[] served as 10,240.31
        self.assertEqual(sleeves['crypto-trend']['usd'], 9770.95)
        self.assertEqual(sleeves['crypto-trend-basket']['usd'], 7194.52)
        self.assertAlmostEqual(sum(s['usd'] for s in self.view['sleeves']), self.view['book']['usd'], delta=0.05)
        self.assertNotIn('unattributed', sleeves)
        self.assertEqual(sleeves['etf-sma-trend']['capital_usd'], 55345.52)
        for s in self.view['sleeves']:
            self.assertIsNotNone(s['vol_1d_usd'], s['sleeve'])
            self.assertAlmostEqual(s['var95_1d_usd'], Z95 * s['vol_1d_usd'], delta=0.01)

    def test_classes_add_up_to_the_book_vol(self):
        classes = self.view['classes']
        self.assertEqual({c['asset_class'] for c in classes}, {'Crypto', 'REIT', 'Intl equity', 'Commods', 'US equity', 'Rates', 'Credit',
                                                               'EM equity', 'Gold'})
        self.assertAlmostEqual(sum(c['risk_1d_usd'] for c in classes), self.view['book']['vol_1d_usd'], delta=0.05)
        crypto = next(c for c in classes if c['asset_class'] == 'Crypto')
        self.assertEqual(crypto['usd'], 16965.47)  # the 22 coins, paper only

    def test_a_symbol_without_bars_is_uncovered_and_never_zero_risk(self):
        view = risk.build(self.account, fixture_bars(self.fx, drop=('ARBUSD',), short=('BCHUSD',)), NOW)
        self.assertEqual(view['coverage']['positions'], 33)
        self.assertEqual(view['coverage']['with_bars'], 31)
        self.assertEqual(sorted((u['symbol'], u['reason']) for u in view['coverage']['uncovered']),
                         [('ARBUSD', 'no_bars'), ('BCHUSD', 'short_history')])
        rows = {p['symbol']: p for p in view['positions']}
        for sym in ('ARBUSD', 'BCHUSD'):
            self.assertEqual((rows[sym]['vol_1d'], rows[sym]['vol_60d'], rows[sym]['risk_1d_usd']), (None, None, None), sym)
        self.assertIsNotNone(rows['BCHUSD']['atr_pct'])  # 30 bars: enough for its own ATR, not for 60 returns
        self.assertIsNone(rows['ARBUSD']['atr_pct'])
        # every figure they feed is unknown, never computed as if they carried no risk
        book = view['book']
        self.assertEqual((book['vol_1d_usd'], book['var95_1d_usd'], book['beta_spy'], book['beta_btc']), (None, None, None, None))
        crypto = next(c for c in view['classes'] if c['asset_class'] == 'Crypto')
        self.assertEqual((crypto['risk_1d_usd'], crypto['share'], crypto['uncovered']), (None, None, ['ARBUSD', 'BCHUSD']))
        sleeves = {s['sleeve']: s for s in view['sleeves']}
        self.assertEqual((sleeves['crypto-trend-basket']['vol_1d_usd'], sleeves['crypto-trend-basket']['uncovered']), (None, ['ARBUSD', 'BCHUSD']))
        self.assertIsNotNone(sleeves['crypto-trend']['vol_1d_usd'])  # holds neither: still known
        self.assertIsNotNone(sleeves['etf-sma-trend']['var95_1d_usd'])
        for s in view['scenarios']:  # every scenario they are in; the US-equity-only and Rates-only ones hold neither
            if s['applies_to'] in ('all', 'Crypto'):
                self.assertEqual((s['pnl_usd'], s['uncovered']), (None, ['ARBUSD', 'BCHUSD']), s['name'])
                crypto = next(c for c in s['by_class'] if c['asset_class'] == 'Crypto')
                self.assertIsNone(crypto['pnl_usd'], s['name'])
            else:
                self.assertIsNotNone(s['pnl_usd'], s['name'])
                self.assertEqual(s['uncovered'], [], s['name'])
        self.assertAlmostEqual(book['top5_pct_equity'], 0.449, places=3)  # needs no bars

    def test_a_position_without_a_market_value_is_uncovered(self):
        account = {**self.account, 'positions': [{**p, 'market_value': None} if p['symbol'] == 'GLD' else p for p in self.fx['alpaca_positions']]}
        view = risk.build(account, fixture_bars(self.fx), NOW)
        self.assertEqual(view['coverage']['uncovered'], [{'symbol': 'GLD', 'usd': None, 'reason': 'no_market_value'}])
        self.assertEqual((view['book']['vol_1d_usd'], view['book']['top5_pct_equity'], view['book']['usd']), (None, None, None))


class Refresh(unittest.TestCase):
    """The job's read: one request per asset class, SIP ending 15 minutes back with an IEX fallback, completed bars only."""

    def setUp(self):
        self.account, bars = two_assets()
        days = weekdays(61) + ['2026-10-08']  # today's session is in progress at 14:44 UTC (10:44 ET)
        self.stock_rows = bars['SPY'] + [{'t': '2026-10-08T04:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1}]
        self.coin_rows = bars['BTC/USD'] + [{'t': '2026-10-08T00:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1}]
        self.assertEqual(len(days), len(self.stock_rows))
        self.urls, self.sip = [], None

    def fetch(self, url, headers):
        self.urls.append(url)
        path, query = url.split('?')
        q = dict(urllib.parse.parse_qsl(query))
        if path.endswith('/v2/stocks/bars'):
            if q['feed'] == 'sip' and self.sip:
                raise self.sip
            return {'bars': {s: self.stock_rows for s in q['symbols'].split(',')}, 'next_page_token': None}
        return {'bars': {s: self.coin_rows for s in q['symbols'].split(',')}, 'next_page_token': None}

    def query(self, i):
        return dict(urllib.parse.parse_qsl(self.urls[i].split('?')[1]))

    def test_one_request_per_class_sip_bounded_15_minutes_back(self):
        view = risk.refresh(self.account, NOW, headers={'APCA-API-KEY-ID': 'PKTEST'}, fetch=self.fetch)
        self.assertEqual(len(self.urls), 2)
        stocks, coins = self.query(0), self.query(1)
        self.assertTrue(self.urls[0].startswith('https://data.alpaca.markets/v2/stocks/bars?'))
        self.assertEqual((stocks['symbols'], stocks['feed'], stocks['adjustment'], stocks['timeframe']), ('SPY,TLT', 'sip', 'all', '1Day'))
        self.assertEqual(stocks['end'], '2026-10-08T14:29:49Z')  # now - 15 min
        self.assertTrue(self.urls[1].startswith('https://data.alpaca.markets/v1beta3/crypto/us/bars?'))
        self.assertEqual(coins['symbols'], 'BTC/USD')  # the benchmarks ride along: SPY, TLT and BTC
        read = {'read_at': '2026-10-08T14:44:49Z', 'window_last': '2026-10-07'}  # when read, and the window's end
        self.assertEqual(view['sources'], {'stocks': {'symbols': 2, 'through': '2026-10-07', 'feed': 'sip', 'end': '2026-10-08T14:29:49Z', **read},
                                           'crypto': {'symbols': 1, 'through': '2026-10-07', 'feed': 'crypto', **read}})
        # today's bars are unfinished: dropped, so the window and the VaR are the analytic fixture's
        self.assertEqual(view['bars_through'], '2026-10-07')
        self.assertEqual(view['book']['vol_1d_usd'], round(math.sqrt(20_500), 2))

    def test_the_nyse_session_completes_when_its_bar_has_settled_as_the_market_read_counts_it(self):
        """#760 (#749 item): the shares' session counted as complete 15 minutes after the close (``SIP_DELAY``), so at
        16:15:05 ET the read requested SIP through 16:00:05 ET and kept that session's bar, 5 minutes before the repo's
        own bar-settle rule (``lab.desk.regime.bars_through``: ``BAR_SETTLE['nyse']``, 20 minutes), and the scheduler's
        session trigger (``risk_session``) fired on it. It now counts at the market read's moment: at 16:15:05 ET the
        session's bar is dropped (the shares keep their last trade, labelled 'extended_hours_last'), at 16:20 ET it is
        read. The SIP request still ends ``SIP_DELAY`` back, and the coins' UTC day is unchanged."""
        from lab.desk import regime
        early = datetime(2026, 10, 8, 20, 15, 5, tzinfo=timezone.utc)  # 16:15:05 ET
        settled = datetime(2026, 10, 8, 20, 20, tzinfo=timezone.utc)  # 16:20 ET
        self.assertEqual(risk.sessions_through(early), {'stocks': '2026-10-07', 'crypto': '2026-10-07'})
        self.assertEqual(risk.sessions_through(settled), {'stocks': '2026-10-08', 'crypto': '2026-10-07'})
        # every minute around a full day's close and an early close (13:00 ET on 2026-11-27) agrees with the market read
        for close in (datetime(2026, 10, 8, 20, tzinfo=timezone.utc), datetime(2026, 11, 27, 18, tzinfo=timezone.utc)):
            for m in range(-5, 30):
                at = close + timedelta(minutes=m, seconds=5)
                self.assertEqual(risk.sessions_through(at)['stocks'], regime.bars_through(at), at)
        spy = {**self.account['positions'][0], 'qty': '16', 'current_price': '626.0'}
        account = {**self.account, 'positions': [spy, self.account['positions'][1]]}
        view = risk.refresh(account, early, headers={'k': 'v'}, fetch=self.fetch)
        self.assertEqual(self.query(0)['end'], '2026-10-08T20:00:05Z')  # now - 15 min, as before
        mark = lambda v: next((p['mark_basis'], p['mark_session']) for p in v['positions'] if p['symbol'] == 'SPY')  # noqa: E731
        through = lambda v: (v['sources']['stocks']['through'], v['window']['through']['stocks'])  # noqa: E731
        self.assertEqual((through(view), mark(view)), (('2026-10-07', '2026-10-07'), ('extended_hours_last', None)))
        view = risk.refresh(account, settled, headers={'k': 'v'}, fetch=self.fetch)
        self.assertEqual((through(view), mark(view)), (('2026-10-08', '2026-10-08'), ('session_close', '2026-10-08')))

    def test_sip_refused_falls_back_to_iex(self):
        self.sip = urllib.error.HTTPError('https://data.alpaca.markets/v2/stocks/bars', 403, 'Forbidden', {}, None)
        view = risk.refresh(self.account, NOW, headers={'APCA-API-KEY-ID': 'PKTEST'}, fetch=self.fetch)
        iex = self.query(1)
        self.assertEqual((iex['feed'], iex['adjustment']), ('iex', 'all'))
        self.assertNotIn('end', iex)
        self.assertEqual(view['sources']['stocks']['feed'], 'iex')
        self.assertEqual(view['sources']['stocks']['sip_error'], 'HTTPError: HTTP Error 403: Forbidden')
        self.assertEqual(view['book']['vol_1d_usd'], round(math.sqrt(20_500), 2))

    def test_a_failed_class_leaves_its_positions_uncovered(self):
        def fetch(url, headers):
            if 'crypto' in url:
                raise urllib.error.URLError('down')
            return self.fetch(url, headers)
        view = risk.refresh(self.account, NOW, headers={'k': 'v'}, fetch=fetch)
        self.assertEqual(view['sources']['crypto']['error'], 'URLError: <urlopen error down>')
        self.assertEqual(view['coverage']['uncovered'], [{'symbol': 'BTCUSD', 'usd': -5000.0, 'reason': 'no_bars'}])
        self.assertIsNone(view['book']['var95_1d_usd'])

        def nothing(url, headers):
            raise urllib.error.URLError('down')
        with self.assertRaises(risk.Unavailable) as caught:
            risk.refresh(self.account, NOW, headers={'k': 'v'}, fetch=nothing)
        # the view's own read failed, not the account's: the scheduler does not rerun it before its hour
        self.assertNotIsInstance(caught.exception, risk.NoAccount)

    def test_no_current_account_read_reads_no_bars(self):
        """No account read, one without positions, or a failed one (lab.trading.live.status's ``account: {status: 'failed'}``,
        even holding positions read before the failing call): ``NoAccount``, an ``Unavailable``, before any bar is read.
        The scheduler reruns the job on the first pass whose account read is current (``account_current``)."""
        failed = {'account': {'status': 'failed', 'error': 'timeout'}, 'positions': self.account['positions']}
        for account in (None, {'sleeves': {}}, {'account': {'status': 'failed', 'error': 'timeout'}, 'positions': []}, failed):
            self.assertFalse(risk.account_current(account))
            with self.assertRaises(risk.NoAccount):
                risk.refresh(account, NOW, headers={'k': 'v'}, fetch=self.fetch)
        self.assertEqual(self.urls, [])
        self.assertTrue(issubclass(risk.NoAccount, risk.Unavailable))
        self.assertTrue(risk.account_current(self.account))
        self.assertTrue(risk.account_current({'account': {'status': 'current'}, 'positions': []}))  # a flat book is current



# ------------------------------------------------------------------ round 4: the evening window (rank 3)

EVENING = datetime(2026, 10, 8, 21, 12, 47, tzinfo=timezone.utc)  # 17:12 ET: SIP holds 10-08, the coins' UTC day runs


class EveningWindow(unittest.TestCase):
    """The analytic two-asset fixture as the 21:12Z read delivers it: SPY's 2026-10-08 session is complete, BTC's UTC
    2026-10-08 is not (``fetch_bars`` keeps the coins through 10-07). Before round 4 the grid was SPY's dates through
    10-08 and BTC was priced on 10-08 at its 10-07 close: its last return entered the covariance as exactly 0."""

    def setUp(self):
        self.account, self.bars = two_assets()
        spy = self.bars['SPY']
        self.bars['SPY'] = spy + [{**spy[-1], 't': '2026-10-08T04:00:00Z', 'c': spy[-1]['c'] * 1.01}]

    def test_the_window_ends_on_the_last_date_every_class_has_completed(self):
        view = risk.build(self.account, self.bars, EVENING)
        self.assertEqual(view['window'], {'returns': 60, 'first': weekdays(61)[0], 'last': '2026-10-07', 'grid': 'nyse',
                                          'through': {'stocks': '2026-10-08', 'crypto': '2026-10-07'},
                                          'excluded': ['2026-10-08'], 'rule': 'ends on the last date every class has completed'})
        self.assertEqual(view['bars_through'], '2026-10-07')
        # the 60 analytic returns, so the analytic VaR: a carried BTC price on 10-08 would change both
        self.assertEqual(view['book']['vol_1d_usd'], round(math.sqrt(20_500), 2))
        self.assertEqual(view['book']['var95_1d_usd'], round(Z95 * math.sqrt(20_500), 2))

    def test_no_coin_return_is_a_carried_price(self):
        view = risk.build(self.account, self.bars, EVENING)
        rows = risk._rows(self.bars)
        dates = risk.grid(rows, view['window']['last'])[0]
        self.assertEqual((dates[0], dates[-1]), (view['window']['first'], view['window']['last']))
        btc = risk.returns_on(rows['BTCUSD'], dates)
        self.assertEqual(len(btc), 60)
        self.assertNotIn(0.0, btc)  # every coin return is between two completed closes
        # what the forward fill did: the grid through SPY's 10-08 prices BTC there at its 10-07 close
        carried = risk.returns_on(rows['BTCUSD'], risk.grid(rows)[0])
        self.assertEqual(carried[-1], 0.0)
        cov = risk.Cov({'SPY': risk.returns_on(rows['SPY'], risk.grid(rows)[0]), 'BTCUSD': carried})
        self.assertNotEqual(round(math.sqrt(cov.variance({'SPY': U_SPY, 'BTCUSD': U_BTC})), 2), view['book']['vol_1d_usd'])

    def test_the_read_says_which_session_waits(self):
        def fetch(url, headers):
            q = dict(urllib.parse.parse_qsl(url.split('?')[1]))
            if '/v2/stocks/bars' in url:
                return {'bars': {s: self.bars[s] for s in q['symbols'].split(',') if s in self.bars}}
            partial = {'t': '2026-10-08T00:00:00Z', 'o': 1, 'h': 1, 'l': 1, 'c': 1}  # the UTC day in progress
            return {'bars': {s: self.bars[s] + [partial] for s in q['symbols'].split(',') if s in self.bars}}
        view = risk.refresh(self.account, EVENING, headers={'k': 'v'}, fetch=fetch)
        self.assertEqual({k: (v['through'], v['window_last']) for k, v in view['sources'].items()},
                         {'stocks': ('2026-10-08', '2026-10-07'), 'crypto': ('2026-10-07', '2026-10-07')})
        self.assertEqual(view['window']['excluded'], ['2026-10-08'])
        self.assertEqual(view['book']['vol_1d_usd'], round(math.sqrt(20_500), 2))


RECORDED = ROOT / 'tests' / 'fixtures' / 'book' / 'risk_bars_2026-09-25.json'
FRIDAY_EVENING = datetime(2026, 9, 25, 21, 12, tzinfo=timezone.utc)  # 17:12 ET Friday: stocks through 09-25, coins 09-24
REAL_BOOK = {'SPY': 10_000.0, 'TLT': -3_000.0, 'DBC': 5_000.0, 'BTCUSD': 6_000.0, 'ETHUSD': 1_000.0, 'ADAUSD': 500.0}


class RecordedBars(unittest.TestCase):
    """A known answer on recorded real daily bars (lab.data.loaders's cache: Yahoo ETFs, Binance coins), read as the 21:12Z
    Friday job would: the shares through 2026-09-25, the coins through 2026-09-24. The expected figures are computed
    here independently (aligned closes, sample covariance) and pinned."""

    @classmethod
    def setUpClass(cls):
        cls.rec = json.loads(RECORDED.read_text())['bars']
        cls.bars = {k: (risk.completed(v, '2026-09-24') if '/' in k else v) for k, v in cls.rec.items()}
        cls.account = {'account': {'status': 'current', 'equity': 50_000.0}, 'sleeves': {},
                       'positions': [{'symbol': s, 'asset_class': 'crypto' if s.endswith('USD') else 'us_equity',
                                      'market_value': x, 'owners': ['x']} for s, x in REAL_BOOK.items()]}
        cls.view = risk.build(cls.account, cls.bars, FRIDAY_EVENING)
        cls.close = {k.replace('/', ''): {r['d']: r['c'] for r in v} for k, v in cls.rec.items()}

    def independent(self, dates, symbols):
        """Returns on ``dates`` (every symbol has a close on each) and their sample covariance, by hand."""
        r = {s: [self.close[s][b] / self.close[s][a] - 1 for a, b in zip(dates, dates[1:])] for s in symbols}
        n = len(dates) - 1
        mean = {s: sum(x) / n for s, x in r.items()}
        cov = {(a, b): sum((x - mean[a]) * (y - mean[b]) for x, y in zip(r[a], r[b])) / (n - 1) for a in symbols for b in symbols}
        return r, cov

    def test_the_known_answer(self):
        window = self.view['window']
        self.assertEqual((window['first'], window['last'], window['through'], window['excluded']),
                         ('2026-06-30', '2026-09-24', {'stocks': '2026-09-25', 'crypto': '2026-09-24'}, ['2026-09-25']))
        dates = [d for d in sorted(self.close['SPY']) if d <= '2026-09-24'][-61:]
        r, cov = self.independent(dates, list(REAL_BOOK))
        vol = math.sqrt(sum(REAL_BOOK[a] * REAL_BOOK[b] * cov[a, b] for a in REAL_BOOK for b in REAL_BOOK))
        pnl = [sum(REAL_BOOK[s] * r[s][t] for s in REAL_BOOK) for t in range(60)]
        book = self.view['book']
        self.assertEqual((book['vol_1d_usd'], book['var95_1d_usd'], book['es97_5_1d_usd']), (225.12, 370.29, 526.28))
        self.assertEqual((book['vol_1d_usd'], book['var95_1d_usd']), (round(vol, 2), round(Z95 * vol, 2)))
        self.assertEqual((book['hist_worst_1d_usd'], book['hist_worst_date']), (256.89, '2026-08-28'))
        self.assertEqual(book['hist_worst_1d_usd'], round(-min(pnl), 2))
        # BTC's last return is its real 09-23 -> 09-24 move, never a 0 carried onto Friday's session
        self.assertEqual(r['BTCUSD'][-1], self.close['BTCUSD']['2026-09-24'] / self.close['BTCUSD']['2026-09-23'] - 1)
        self.assertNotEqual(r['BTCUSD'][-1], 0.0)
        rows = {p['symbol']: p for p in self.view['positions']}
        self.assertAlmostEqual(rows['ADAUSD']['beta_spy'], cov['ADAUSD', 'SPY'] / cov['SPY', 'SPY'], places=4)  # 3.27
        self.assertEqual((rows['ADAUSD']['beta_spy'], rows['ADAUSD']['beta_unstable']), (3.2745, True))
        self.assertEqual((rows['TLT']['beta_tlt'], rows['DBC']['beta_spy'], rows['DBC']['beta_unstable']), (1.0, -0.9435, False))

    def test_the_overnight_horizon_runs_to_monday_open_on_the_coins_calendar_vol(self):
        horizon = self.view['horizons']
        days = [d for d in sorted(self.close['BTCUSD']) if d <= '2026-09-24'][-61:]
        coins = ['BTCUSD', 'ETHUSD', 'ADAUSD']
        _, cov = self.independent(days, coins)
        vol = math.sqrt(sum(REAL_BOOK[a] * REAL_BOOK[b] * cov[a, b] for a in coins for b in coins))
        self.assertEqual(horizon['crypto_grid'], {'returns': 60, 'first': days[0], 'last': '2026-09-24', 'grid': 'calendar'})
        self.assertEqual(horizon['crypto_vol_1d_usd'], round(vol, 2))  # 183.68: every UTC day, weekends included
        opens = horizon['to_us_open']
        self.assertEqual((opens['at'], opens['hours']), ('2026-09-28T13:30:00+00:00', 64.3))  # Friday 21:12Z to Monday 09:30 ET
        self.assertEqual(opens['crypto_var95_usd'], round(Z95 * vol * math.sqrt((64 + 18 / 60) / 24), 2))  # 494.53
        self.assertIsNone(self.view['post_plan'])  # no plan given
        self.assertEqual((opens['crypto_var95_post_plan_usd'], opens['crypto_session_at']), (None, None))


# ------------------------------------------------------------------ round 4: scenarios, valuation, post-plan (ranks 3, 4)

EVENING_FIXTURE = ROOT / 'tests' / 'fixtures' / 'book' / 'risk_2026-10-08_2112.json'


def evening_bars(fx: dict, coins_through: date = date(2026, 10, 7)) -> dict:
    """Deterministic daily bars of every symbol of the 21:12Z fixture plus the benchmarks, the shares through their
    2026-10-08 session (closing at the fixture's session closes; BMY, which the planner does not explain, at its 21:12
    mark) and the coins through ``coins_through``."""
    days = [(date(2026, 10, 8) - timedelta(days=i)) for i in range(140)][::-1]
    closes = fx['session_closes']['2026-10-08']
    marks = {p['symbol']: p['current_price'] for p in fx['account']['positions']}
    out = {}
    for sym, crypto in ({p['symbol']: p['asset_class'] == 'crypto' for p in fx['account']['positions']}
                        | {'SPY': False, 'TLT': False, 'BTCUSD': True}).items():
        k = sum(map(ord, sym))
        price, rows = 50.0 + k % 50, []
        for i, d in enumerate(days):
            if (not crypto and d.weekday() >= 5) or (crypto and d > coins_through):
                continue
            price *= 1 + 0.006 * (1 + k % 4) * math.sin(i * (1 + k % 7) / 3.0 + k) + 0.003 * math.sin(i / 5.0)
            rows.append({'t': f'{d.isoformat()}T04:00:00Z', 'o': price, 'h': price * 1.01, 'l': price * 0.99, 'c': price})
        if not crypto:
            f = (closes.get(sym) or marks[sym]) / rows[-1]['c']
            rows = [{**r, 'o': r['o'] * f, 'h': r['h'] * f, 'l': r['l'] * f, 'c': r['c'] * f} for r in rows]
        out[risk.data_symbol(sym, crypto)] = rows
    return out


class Scenarios(unittest.TestCase):
    """Each scenario names its transmission, splits its P&L by asset class, and has a direct variant on the factor's own
    class; positions serve their beta to TLT and flag a beta above 2 in size."""

    @classmethod
    def setUpClass(cls):
        cls.fx = json.loads(EVENING_FIXTURE.read_text())
        cls.view = risk.build(cls.fx['account'], evening_bars(cls.fx), EVENING, plan=cls.fx['plan'])
        today = json.loads(FIXTURE.read_text())
        cls.today = risk.build({'account': {'status': 'current', 'equity': today['alpaca_equity']}, 'sleeves': today['sleeves'],
                                'positions': today['alpaca_positions']}, fixture_bars(today), NOW)

    def test_the_served_2112_scenario_splits_into_its_known_parts(self):
        """R4-BB-08: the 21:12Z 'equities −3%' (−$829.60) recomputed from positions[].usd x beta_spy x −0.03: crypto
        −$525.19 through the coins' 60-day betas to SPY, DBC +$266.52 on its beta of −0.90."""
        served = self.fx['served']
        self.assertEqual([s['pnl_usd'] for s in served['scenarios']], [-829.6, -1531.35, -255.56])
        pnl, parts = risk.scenario(served['positions'], 'SPY', -0.03)
        parts = {c['asset_class']: c['pnl_usd'] for c in parts}
        self.assertAlmostEqual(parts['Crypto'], -525.19, delta=1)
        self.assertAlmostEqual(parts['Commods'], 266.52, delta=1)  # DBC is the only commodity line
        self.assertAlmostEqual(pnl, -829.6, delta=0.05)
        self.assertAlmostEqual(sum(parts.values()), pnl, delta=0.01)
        own, only = risk.scenario(served['positions'], 'SPY', -0.03, 'US equity')
        self.assertEqual([c['asset_class'] for c in only], ['US equity'])
        self.assertAlmostEqual(own, parts['US equity'], delta=0.005)

    def test_every_scenario_names_its_transmission_and_its_parts_add_up(self):
        for view in (self.view, self.today):
            self.assertEqual(len(view['scenarios']), 6)
            for s in view['scenarios']:
                self.assertIsNotNone(s['pnl_usd'], s['name'])
                self.assertAlmostEqual(sum(c['pnl_usd'] for c in s['by_class']), s['pnl_usd'], delta=0.01)
                if s['transmission'] == 'beta':
                    self.assertTrue(s['name'].endswith('(all positions via 60-day beta)'), s['name'])
                    self.assertEqual(s['applies_to'], 'all')
                else:
                    self.assertEqual(s['transmission'], 'beta_own_class')
                    self.assertTrue(s['name'].endswith(f"({s['applies_to']} only, via 60-day beta)"), s['name'])
                    self.assertEqual({c['asset_class'] for c in s['by_class']}, {s['applies_to']})
                    every = next(x for x in view['scenarios'] if x['factor'] == s['factor'] and x['transmission'] == 'beta')
                    part = next(c['pnl_usd'] for c in every['by_class'] if c['asset_class'] == s['applies_to'])
                    self.assertEqual(s['pnl_usd'], part, s['name'])  # the direct variant is that class's part
        self.assertEqual({s['applies_to'] for s in self.view['scenarios']}, {'all', 'US equity', 'Crypto', 'Rates'})

    def test_positions_serve_their_beta_to_tlt_and_flag_an_unstable_beta(self):
        rows = {p['symbol']: p for p in self.view['positions']}
        self.assertEqual(rows['TLT']['beta_tlt'], 1.0)
        for r in self.view['positions']:
            betas = [abs(r[k]) for k in ('beta_spy', 'beta_btc', 'beta_tlt')]
            self.assertEqual(r['beta_unstable'], max(betas) > 2, r['symbol'])
        self.assertTrue(any(r['beta_unstable'] for r in self.view['positions']))
        self.assertFalse(rows['TLT']['beta_unstable'])


class Evening2112(unittest.TestCase):
    """The 2026-10-08 21:12:47Z production inputs (33 positions, the 21:11 plan) with deterministic bars: after-hours
    valuation, the post-plan book and the overnight horizon."""

    @classmethod
    def setUpClass(cls):
        cls.fx = json.loads(EVENING_FIXTURE.read_text())
        cls.bars = evening_bars(cls.fx)
        cls.view = risk.build(cls.fx['account'], cls.bars, EVENING, plan=cls.fx['plan'])
        cls.rows = {p['symbol']: p for p in cls.view['positions']}

    def test_outside_regular_hours_a_share_is_valued_at_the_session_close(self):
        vnq = self.rows['VNQ']
        self.assertEqual(self.fx['account']['positions'][0]['current_price'], 89.88)  # the after-hours print at 21:12Z
        self.assertEqual((vnq['mark'], vnq['mark_basis'], vnq['mark_session']), (89.35, 'session_close', '2026-10-08'))
        self.assertEqual(vnq['usd'], round(111 * 89.35, 2))  # 9,917.85, not 9,976.68
        for p in self.view['positions']:
            crypto = p['asset_class'] == 'Crypto' and p['symbol'].endswith('USD')
            self.assertEqual(p['mark_basis'], 'crypto_last' if crypto else 'session_close', p['symbol'])
        self.assertEqual(self.rows['BTCUSD']['usd'], 5598.97)  # a coin keeps its last trade

    def test_inside_regular_hours_the_last_trade_and_before_the_close_is_readable_an_extended_hours_label(self):
        """Inside regular hours the broker's last trade is the mark ('last_trade'). From the close until the session's
        bar has settled (16:00-16:20 ET) it is the only price, and it may be an after-hours print: review of #749, it is
        labelled 'extended_hours_last', never 'last_trade' (the scheduler runs the job again once the bar is readable:
        tests/test_scheduler_overnight.py ``SessionOwesRisk``)."""
        inside = risk.build(self.fx['account'], self.bars, datetime(2026, 10, 8, 18, 0, tzinfo=timezone.utc))  # 14:00 ET
        vnq = next(p for p in inside['positions'] if p['symbol'] == 'VNQ')
        self.assertEqual((vnq['mark'], vnq['mark_basis'], vnq['usd']), (89.88, 'last_trade', 9976.68))
        unread = {k: [r for r in v if r['t'][:10] < '2026-10-08'] for k, v in self.bars.items()}  # 16:05 ET: not read yet
        gap = risk.build(self.fx['account'], unread, datetime(2026, 10, 8, 20, 5, tzinfo=timezone.utc))
        vnq = next(p for p in gap['positions'] if p['symbol'] == 'VNQ')
        self.assertEqual((vnq['mark'], vnq['mark_basis'], vnq['mark_session'], vnq['usd']),
                         (89.88, 'extended_hours_last', None, 9976.68))
        self.assertEqual({p['mark_basis'] for p in gap['positions'] if p['asset_class'] != 'Crypto' or not p['symbol'].endswith('USD')},
                         {'extended_hours_last'})
        morning = risk.build(self.fx['account'], self.bars, datetime(2026, 10, 9, 12, 0, tzinfo=timezone.utc))  # 08:00 ET
        vnq = next(p for p in morning['positions'] if p['symbol'] == 'VNQ')
        self.assertEqual((vnq['mark_basis'], vnq['mark_session']), ('session_close', '2026-10-08'))

    def test_the_post_plan_book_applies_tonights_crypto_and_tomorrows_us_orders(self):
        post = self.view['post_plan']
        crypto_now = sum(p['market_value'] for p in self.fx['account']['positions'] if p['asset_class'] == 'crypto')
        marks = {p['symbol']: p['current_price'] for p in self.fx['account']['positions']}
        orders = self.fx['plan']['crypto']['orders']
        sells = sum(float(o['qty']) * marks[o['symbol'].replace('/', '')] for o in orders if o['side'] == 'sell')
        buys = sum(float(o['notional']) for o in orders if o['side'] == 'buy')
        self.assertAlmostEqual(crypto_now, 11814.03, delta=0.01)
        self.assertAlmostEqual(sells, 4442.37, delta=0.01)  # 13 sells
        self.assertEqual(buys, 71.09)  # DOT
        self.assertAlmostEqual(post['crypto_usd'], 11814.03 - 4442.37 + 71.09, delta=1)  # about $11.8k − $4.45k + $71
        self.assertEqual(post['orders'], {'us': 2, 'crypto': 14})
        self.assertEqual(post['sessions'], {'us': '2026-10-09T10:00:00-04:00', 'crypto': '2026-10-09T00:10:00+00:00'})
        self.assertEqual(post['plan_at'], '2026-10-08T21:11:49.422467+00:00')
        # the US orders at the session close: sell 18 VNQ, buy 1 IEF
        us = -18 * 89.35 + 1 * 89.45
        self.assertAlmostEqual(post['usd'], self.view['book']['usd'] - sells + buys + us, delta=0.05)
        self.assertLess(post['gross_usd'], self.view['book']['gross_usd'])
        self.assertIsNotNone(post['var95_1d_usd'])
        self.assertLess(post['var95_1d_usd'], self.view['book']['var95_1d_usd'])
        self.assertEqual((post['uncovered'], post['unpriced']), ([], []))

    def test_a_session_that_has_begun_is_never_applied_again(self):
        after = risk.build(self.fx['account'], self.bars, datetime(2026, 10, 9, 0, 20, tzinfo=timezone.utc), plan=self.fx['plan'])
        post = after['post_plan']
        self.assertEqual(post['orders'], {'us': 2, 'crypto': 0})
        self.assertEqual(post['sessions']['crypto'], None)
        self.assertAlmostEqual(post['crypto_usd'], 11814.03, delta=0.01)
        self.assertIsNone(risk.build(self.fx['account'], self.bars, EVENING, plan={'status': 'no_upcoming_session'})['post_plan'])

    def test_a_crypto_block_without_a_plan_is_no_session_with_zero_orders(self):
        # #3049: while the Bybit baseline is missing the preview's crypto block carries ``error`` and ``orders: []``
        # (lab/trading/live_view.py). The post-plan book was the coins unchanged and a crypto session of 0 orders;
        # its orders are unknown, so no total and no post-plan crypto VaR
        plan = json.loads(json.dumps(self.fx['plan']))
        plan['crypto'] = {'session_at': '2026-10-09T00:10:00+00:00', 'orders': [], 'sleeves': {},
                          'status': 'waiting_baseline', 'error': 'waiting for the bybit baseline: no crypto plan until then'}
        view = risk.build(self.fx['account'], self.bars, EVENING, plan=plan)
        post = view['post_plan']
        self.assertEqual(post['sessions'], {'us': '2026-10-09T10:00:00-04:00', 'crypto': None})
        self.assertEqual(post['crypto_unavailable'], 'waiting for the bybit baseline: no crypto plan until then')
        self.assertEqual((post['usd'], post['gross_usd'], post['crypto_usd'], post['var95_1d_usd']), (None, None, None, None))
        self.assertEqual(post['orders'], {'us': 2, 'crypto': 0})
        self.assertIsNone(view['horizons']['crypto_vol_1d_post_plan_usd'])
        self.assertIsNone(view['horizons']['to_us_open']['crypto_var95_post_plan_usd'])
        self.assertIsNone(self.view['post_plan']['crypto_unavailable'])  # a usable block names nothing

    def test_an_order_is_never_priced_at_a_close_at_or_below_zero(self):
        plan = json.loads(json.dumps(self.fx['plan']))
        plan['orders'].append({'symbol': 'XYZ', 'side': 'buy', 'qty': '10', 'type': 'market'})  # not held, no bars
        plan['sleeves']['etf-sma-trend']['explain']['XYZ'] = {'close': 0.0}
        plan['sleeves']['etf-sma-trend']['explain']['VNQ'] = {'close': 0.0}
        post = risk.build(self.fx['account'], self.bars, EVENING, plan=plan)['post_plan']
        self.assertEqual(post['unpriced'], ['XYZ'])
        self.assertEqual((post['usd'], post['gross_usd'], post['crypto_usd'], post['var95_1d_usd']), (None, None, None, None))
        self.assertEqual(post['orders'], {'us': 2, 'crypto': 14})  # VNQ is still priced, at its mark
        plan['sleeves']['etf-sma-trend']['explain']['XYZ'] = {'close': 50.0}  # a positive close prices it
        post = risk.build(self.fx['account'], self.bars, EVENING, plan=plan)['post_plan']
        self.assertEqual((post['unpriced'], post['uncovered']), ([], ['XYZ']))
        self.assertAlmostEqual(post['usd'], self.view['post_plan']['usd'] + 500, delta=0.01)
        self.assertIsNone(post['var95_1d_usd'])  # XYZ has no bars: no VaR, never one without it

    def test_the_overnight_horizon_holds_the_coins_until_the_session_and_the_post_plan_coins_after(self):
        h = self.view['horizons']
        opens = h['to_us_open']
        self.assertEqual((opens['at'], opens['hours'], opens['crypto_session_at']),
                         ('2026-10-09T13:30:00+00:00', 16.29, '2026-10-09T00:10:00+00:00'))
        hours = (datetime(2026, 10, 9, 13, 30, tzinfo=timezone.utc) - EVENING).total_seconds() / 3600
        before = (datetime(2026, 10, 9, 0, 10, tzinfo=timezone.utc) - EVENING).total_seconds() / 3600
        self.assertAlmostEqual(opens['crypto_var95_usd'], Z95 * h['crypto_vol_1d_usd'] * math.sqrt(hours / 24), delta=0.02)
        both = Z95 * math.sqrt((h['crypto_vol_1d_usd'] ** 2 * before + h['crypto_vol_1d_post_plan_usd'] ** 2 * (hours - before)) / 24)
        self.assertAlmostEqual(opens['crypto_var95_post_plan_usd'], both, delta=0.02)
        self.assertLess(h['crypto_vol_1d_post_plan_usd'], h['crypto_vol_1d_usd'])  # the session sells 38% of the coins
        self.assertEqual(h['crypto_grid']['last'], '2026-10-07')

    def test_the_book_serves_its_tail(self):
        book = self.view['book']
        self.assertAlmostEqual(book['es97_5_1d_usd'] / book['var95_1d_usd'], 2.3378027922014186 / Z95, delta=0.001)
        self.assertGreater(book['hist_worst_1d_usd'], 0)
        self.assertRegex(book['hist_worst_date'], r'^2026-\d\d-\d\d$')


class RefreshReuse(unittest.TestCase):
    """A run owed to a fill reuses the job's last read when it reached the same completed sessions and holds every
    symbol; a new symbol, a new UTC day or a failed class reads again. The plan's symbols are read with the book's."""

    def setUp(self):
        self.account, self.bars = two_assets()
        self.urls = []

    def fetch(self, url, headers):
        self.urls.append(url)
        q = dict(urllib.parse.parse_qsl(url.split('?')[1]))
        keys = {k.replace('/', ''): k for k in self.bars}
        return {'bars': {s: self.bars[keys[s.replace('/', '')]] for s in q['symbols'].split(',') if s.replace('/', '') in keys}}

    def test_a_fill_owed_run_reuses_that_days_bars(self):
        cache = {}
        first = risk.refresh(self.account, NOW, headers={'k': 'v'}, fetch=self.fetch, cache=cache)
        self.assertEqual(len(self.urls), 2)
        filled = {**self.account, 'positions': [{**self.account['positions'][0], 'qty': 20, 'market_value': 12_000.0},
                                                self.account['positions'][1]]}
        later = NOW + timedelta(minutes=40)
        view = risk.refresh(filled, later, headers={'k': 'v'}, fetch=self.fetch, cache=cache, reuse=True)
        self.assertEqual(len(self.urls), 2)  # no new request
        self.assertEqual(view['sources']['stocks']['read_at'], '2026-10-08T14:44:49Z')  # read 40 minutes earlier
        self.assertEqual(view['as_of'], '2026-10-08T15:24:49+00:00')
        self.assertEqual(view['book']['usd'], 7_000.0)  # the new positions
        self.assertEqual(first['book']['usd'], 5_000.0)
        risk.refresh(filled, later, headers={'k': 'v'}, fetch=self.fetch, cache=cache)  # an hourly run reads again
        self.assertEqual(len(self.urls), 4)

    def test_a_new_symbol_a_new_day_or_a_failed_class_reads_again(self):
        cache = {}
        risk.refresh(self.account, EVENING, headers={'k': 'v'}, fetch=self.fetch, cache=cache)
        self.assertEqual(cache['through'], {'stocks': '2026-10-08', 'crypto': '2026-10-07'})
        plan = {'status': 'preview', 'session_at': '2026-10-09T14:00:00+00:00', 'orders': [],
                'crypto': {'session_at': '2026-10-09T00:10:00+00:00',
                           'orders': [{'symbol': 'DOT/USD', 'side': 'buy', 'notional': '71.09'}]}}
        risk.refresh(self.account, EVENING + timedelta(minutes=1), headers={'k': 'v'}, fetch=self.fetch, cache=cache,
                     plan=plan, reuse=True)
        self.assertEqual(len(self.urls), 4)  # DOT is not in the last read
        self.assertIn('symbols=BTC/USD,DOT/USD&', self.urls[-1])  # the plan's coin is read with the book's
        after = datetime(2026, 10, 9, 0, 20, tzinfo=timezone.utc)  # the coins completed 10-08; no NYSE session closed
        self.assertEqual(risk.sessions_through(after), {'stocks': '2026-10-08', 'crypto': '2026-10-08'})
        risk.refresh(self.account, after, headers={'k': 'v'}, fetch=self.fetch, cache=cache, plan=plan, reuse=True)
        self.assertEqual(len(self.urls), 6)  # a new UTC day: read again, though every symbol is in the last read
        self.assertTrue(risk.reusable(cache, [('SPY', False)], after + timedelta(minutes=1)))
        cache['sources'] = {**cache['sources'], 'crypto': {**cache['sources']['crypto'], 'error': 'HTTP 500'}}
        self.assertFalse(risk.reusable(cache, [('SPY', False)], after + timedelta(minutes=1)))
        self.assertFalse(risk.reusable({}, [('SPY', False)], NOW))

    def test_a_reused_read_still_knows_a_coin_the_session_sold_is_a_coin(self):
        """Review of #749: a fill-owed run reuses a read that holds the bars of a coin the session sold. Keyed without
        its '/', that coin was neither held nor planned, so it counted as a stock: at Monday 00:11Z (stocks through
        Friday, coins through Saturday) ``window.through.stocks`` read Saturday. The read keys a coin by its data symbol
        (``BTC/USD``), so the bars themselves say which symbols are coins."""
        spy, btc = self.bars['SPY'], self.bars['BTC/USD']
        week = weekdays(len(spy), date(2026, 10, 9))  # the fixture's closes on the sessions through Friday 10-09
        redate = lambda rows, days: [{**r, 't': f'{d}T04:00:00Z'} for r, d in zip(rows, days)]  # noqa: E731
        saturday = lambda rows: rows + [{**rows[-1], 't': '2026-10-10T00:00:00Z', 'c': rows[-1]['c'] * 1.02}]  # noqa: E731
        self.bars = {'SPY': redate(spy, week), 'BTC/USD': saturday(redate(btc, week)),
                     'ADA/USD': saturday(redate([{**r, **{k: r[k] / 100_000 for k in 'ohlc'}} for r in btc], week))}
        ada = {'symbol': 'ADAUSD', 'asset_class': 'crypto', 'market_value': 500.0, 'owners': ['crypto-trend']}
        holding = {**self.account, 'positions': self.account['positions'] + [ada]}
        cache, sunday = {}, datetime(2026, 10, 11, 23, 50, tzinfo=timezone.utc)
        first = risk.refresh(holding, sunday, headers={'k': 'v'}, fetch=self.fetch, cache=cache)
        sold = risk.refresh(self.account, datetime(2026, 10, 12, 0, 11, tzinfo=timezone.utc), headers={'k': 'v'},
                            fetch=self.fetch, cache=cache, reuse=True)
        self.assertEqual(len(self.urls), 2)  # the 00:10 session's fill reused Sunday's read, ADA's bars included
        expected = {'stocks': '2026-10-09', 'crypto': '2026-10-10'}  # never a Saturday for the stocks
        self.assertEqual((first['window']['through'], sold['window']['through']), (expected, expected))
        self.assertIn('ADA/USD', cache['bars'])  # a coin keyed by its data symbol
        self.assertEqual(sold['window']['last'], '2026-10-09')
        self.assertEqual([p['symbol'] for p in sold['positions']], ['SPY', 'BTCUSD'])

if __name__ == '__main__':
    unittest.main()


class Replays(unittest.TestCase):
    """Real days replayed on today's positions: each symbol moved by its own return that day, read once and kept."""

    def bars(self, day: str, prev_close: float, close: float) -> list[dict]:
        d = date.fromisoformat(day)
        prev = d - timedelta(days=3 if d.weekday() == 0 else 1)
        return [{'t': f'{prev}T04:00:00Z', 'c': prev_close}, {'t': f'{day}T04:00:00Z', 'c': close}]

    def fetch(self, url, headers):
        self.urls.append(url)
        q = dict(urllib.parse.parse_qsl(url.split('?')[1]))
        day = (date.fromisoformat(q['end'][:10]) - timedelta(days=1)).isoformat()
        out = {}
        for s in q['symbols'].split(','):
            if s == 'BTC/USD' and day == '2020-03-16':
                continue  # no coin bar that day: the replay says so instead of counting it as flat
            out[s] = self.bars(day, 100.0, 90.0 if s == 'SPY' else 95.0)
        return {'bars': out, 'next_page_token': None}

    def setUp(self):
        self.urls = []

    def test_day_returns_reads_the_close_over_the_prior_close_within_a_holiday_gap(self):
        self.assertAlmostEqual(risk.day_returns(self.bars('2020-03-16', 100, 88), '2020-03-16'), -0.12)
        self.assertIsNone(risk.day_returns([{'t': '2020-03-16', 'c': 90}], '2020-03-16'))
        self.assertIsNone(risk.day_returns([{'t': '2020-03-01', 'c': 100}, {'t': '2020-03-16', 'c': 90}], '2020-03-16'))

    def test_a_replay_totals_only_when_every_position_had_a_bar(self):
        rows = [{'symbol': 'SPY', 'asset_class': 'US equity', 'usd': 1000.0},
                {'symbol': 'BTCUSD', 'asset_class': 'Crypto', 'usd': 500.0}]
        whole = risk.replay(rows, {'SPY': -0.1, 'BTCUSD': -0.05})
        self.assertEqual((whole['pnl_usd'], whole['covered_share'], whole['uncovered']), (-125.0, 1.0, []))
        self.assertEqual(whole['by_class'][0], {'asset_class': 'US equity', 'pnl_usd': -100.0})
        part = risk.replay(rows, {'SPY': -0.1, 'BTCUSD': None})
        self.assertEqual((part['pnl_usd'], part['covered_pnl_usd'], part['uncovered']), (None, -100.0, ['BTCUSD']))
        self.assertAlmostEqual(part['covered_share'], 0.6667)

    def test_refresh_adds_the_replays_and_reads_each_day_once(self):
        account, _ = two_assets()
        base = Refresh()  # the window's bar read, from the Refresh fixture; the replay days are all before 2026
        base.setUp()

        def fetch(url, headers):
            return base.fetch(url, headers) if '2026' in url else self.fetch(url, headers)
        cache = {}
        view = risk.refresh(account, NOW, headers={'k': 'v'}, fetch=fetch, replays=cache)
        names = [r['name'] for r in view['replays']]
        self.assertEqual(names, ['Covid crash', 'CPI shock', 'Yen carry unwind', 'Tariff shock'])
        covid = view['replays'][0]
        self.assertIsNone(covid['pnl_usd'])  # the coin had no bar that day
        self.assertEqual(covid['uncovered'], ['BTCUSD'])
        self.assertIsNotNone(view['replays'][1]['pnl_usd'])
        self.assertIn('History, not a forecast', view['replay_method'])
        first = len(self.urls)
        self.assertEqual(first, 8)  # one stocks and one coins request per day
        risk.refresh(account, NOW, headers={'k': 'v'}, fetch=fetch, replays=cache)
        self.assertEqual(len(self.urls), first)  # known history is never read again
        self.assertNotIn('replays', risk.refresh(account, NOW, headers={'k': 'v'}, fetch=fetch))

    def test_a_failed_replay_read_is_named_and_tried_again(self):
        account, _ = two_assets()
        base = Refresh()
        base.setUp()
        calls = {'n': 0}

        def fetch(url, headers):
            if '2026' in url:
                return base.fetch(url, headers)
            calls['n'] += 1
            raise urllib.error.URLError('down')
        cache = {}
        view = risk.refresh(account, NOW, headers={'k': 'v'}, fetch=fetch, replays=cache)
        self.assertEqual(len(view['replay_errors']), 8)
        self.assertTrue(all(r['pnl_usd'] is None for r in view['replays']))
        risk.refresh(account, NOW, headers={'k': 'v'}, fetch=fetch, replays=cache)
        self.assertEqual(calls['n'], 16)
