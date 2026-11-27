"""Book truth (expert critique round 1, ranks 1 and 6: BB-01, PPX-01, TV-06, TV-07, BB-05). A venue without an order
path (``lab.desk.book.REFERENCE_ONLY``: the Binance spot testnet, docs/architecture/venues.md "none: no order path") is served
reference-only, with no positions, no P&L and no exposure leg, only its seed drift; the Alpaca shares are netted by
asset class instead of one "US equity" line. The fixture is lab.desk.book's inputs from the production desk of 2026-10-07
(tests/fixtures/book). No network, no credentials."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from lab.desk import book
from lab.venues.ccxt_venue import CcxtVenue

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'book' / 'desk_2026-10-07.json'
NOW = datetime(2026, 10, 7, 20, 29, tzinfo=timezone.utc)
HEDGE_ENV = {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_VENUE': 'okx'}
NOTE = 'testnet balance change since the registered baseline; no order path; not P&L'
# The Binance-only coins that filled ranks 3-14 of the served exposure (QNT -$1,513 ... HIMSB +$506).
BINANCE_ONLY = {'QNT', 'MUBARAK', 'PHA', 'RLC', 'LSK', 'NEAR', 'MOVR', 'GTC', 'SYN', 'HPEB', 'HIMSB'}
# Advance widths (px) of the exposure panel's name font, 500 12.5px: the wider of Inter and the system-ui fallback per
# glyph, measured with canvas measureText on 2026-10-08. The sum ignores kerning, so it reads a little wide: 'US equity'
# sums to 58.3 against 58.1 measured, 'Intl developed' 85.8 against 84.7.
NAME_FONT_PX = dict(zip(
    ' ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz',
    (3.39, 8.75, 8.34, 9.2, 9.14, 7.54, 7.33, 9.37, 9.42, 3.53, 6.96, 8.42, 7.18, 11.23, 9.36, 9.67, 8.07, 9.67, 8.31, 8.09, 8.14,
     9.28, 8.75, 12.24, 8.67, 8.56, 8.3, 7.12, 7.83, 7.1, 7.83, 7.35, 4.69, 7.74, 7.53, 3.22, 3.22, 7.0, 3.31, 11.1, 7.47, 7.53,
     7.75, 7.74, 4.95, 6.7, 4.72, 7.45, 7.09, 10.32, 6.89, 7.09, 6.9)))
NAME_COLUMN_PX = 64  # terminal/static/v2.css `.lines .nm` at 640 px and below (76 px wider); overflow is cut with an ellipsis


def today() -> dict:
    return json.loads(FIXTURE.read_text())


def binance_snapshot(fx: dict) -> dict:
    """The venue_accounts job's snapshot of the testnet as ``read_binance`` builds it (rows keep ``coin`` and ``kind``)."""
    b = fx['binance_testnet']
    rows = [{'symbol': s, 'coin': s.split('/')[0], 'kind': 'spot', 'side': 'long' if q > 0 else 'short', 'qty': abs(q), 'avg': None,
             'mark': mark, 'value': value, 'pnl': None} for s, q, mark, value in b['rows']]
    return {'env': 'testnet', 'at': b['at'], 'equity': None, 'open_pl': None, 'baseline_pl': b['baseline_pl'], 'error': None, 'keys': True,
            'positions': rows}


def okx_snapshot(fx: dict) -> dict:
    o = fx['okx_demo']
    return {'env': 'demo', 'at': o['at'], 'equity': o['equity'], 'open_pl': None, 'baseline_pl': None, 'error': None, 'keys': True,
            'positions': [{**p, 'coin': p['symbol'].split('-')[0], 'kind': 'perp'} for p in o['positions']]}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [patch.object(book, 'HISTORY_DIR', Path(self.dir.name) / 'venue_equity'), patch.dict(os.environ, HEDGE_ENV)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()


class SeededTestnet:
    """A Binance spot testnet the venue pre-funded with 270 coins (and USDT), whose balances have since moved: even
    coins +10, odd coins -12, each at $2. Only the reads a balance and price read need exist: an order call (or any
    other) fails the test, and every call is recorded."""
    COINS = [f'C{i:03d}' for i in range(270)]

    def __init__(self):
        self.calls = []
        self.markets = {f'{c}/USDT': {'id': f'{c}USDT', 'symbol': f'{c}/USDT', 'base': c, 'quote': 'USDT', 'type': 'spot', 'spot': True}
                        for c in self.COINS}
        self.baseline = {c: 1000.0 for c in self.COINS} | {'USDT': 10000.0}
        self.totals = {c: 1000.0 + (10.0 if i % 2 == 0 else -12.0) for i, c in enumerate(self.COINS)} | {'USDT': 10000.0}

    def __getattr__(self, name):
        raise AssertionError(f'the read called {name}: a reference-only read only reads balances and prices')

    def load_markets(self):
        self.calls.append('load_markets')
        return self.markets

    def fetch_balance(self):
        self.calls.append('fetch_balance')
        return {'total': dict(self.totals)}

    def fetch_tickers(self, symbols):
        self.calls.append('fetch_tickers')
        return {s: {'last': 2.0} for s in symbols}


class ReferenceOnlyTests(Case):
    def seeded_venue(self):
        ex = SeededTestnet()
        base_dir = Path(self.dir.name) / 'baselines'
        base_dir.mkdir()
        doc = {'venue': 'binance', 'env': 'testnet', 'at': '2026-09-26T08:00:00+00:00', 'registration': 'explicit_register',
               'balances': ex.baseline}
        (base_dir / 'binance-testnet-baseline.json').write_text(json.dumps(doc))
        venue = CcxtVenue('binance', exchange=ex, cache_dir=Path(self.dir.name) / 'cache', baseline_dir=base_dir)
        return ex, venue, base_dir / 'binance-testnet-baseline.json'

    def test_a_seeded_testnet_with_270_balance_deltas_and_no_orders_is_reference_only(self):
        ex, venue, baseline = self.seeded_venue()
        recorded = baseline.read_bytes()
        out = book.job(None, None, None, NOW, {'binance_testnet': lambda: book.read_binance(venue)})
        self.assertEqual(len(out['accounts']['binance_testnet']['positions']), 270)  # the read itself is unchanged
        self.assertEqual(book.history('binance'), [[int(NOW.timestamp()), -540.0]])  # the drift is still charted
        self.assertEqual(baseline.read_bytes(), recorded)  # the baseline is never re-registered
        self.assertEqual(set(ex.calls), {'load_markets', 'fetch_balance', 'fetch_tickers'})  # no order path was touched
        snaps = book.snapshots({'value': out}, None)
        view = book.account_views(snaps, out['bases'], None, {}, now=NOW)['binance_testnet']
        self.assertEqual(view, {'env': 'testnet', 'at': NOW.isoformat(), 'status': 'reference_only', 'equity': None, 'day_pl': None,
                                'open_pl': None, 'baseline_pl': None, 'error': None, 'keys': True, 'positions': [],
                                'seed_drift': {'usd': -540.0, 'coins': 270, 'note': NOTE}})
        items = book.holdings(None, {}, None, None, snaps, None)
        self.assertEqual(items, [])
        # Binance (reference-only) is never in book.pending; the demo venues this test leaves unread are, so demo is unknown
        self.assertEqual(book.book_view(items, None, None, None, snaps, None),
                         {'exposure': [], 'classes': [], 'demo_usd': None, 'missing': [], 'pending': ['bybit', 'okx', 'kalshi']})

    def test_a_reference_only_item_handed_to_exposure_is_never_a_leg(self):
        qnt = {'venue': 'binance', 'alpha': None, 'symbol': 'QNT/USDT', 'underlying': 'QNT', 'instrument': 'spot', 'usd': -1512.9}
        spy = {'venue': 'alpaca', 'alpha': 'etf-sma-trend', 'symbol': 'SPY', 'underlying': 'US equity', 'instrument': 'shares', 'usd': 100.0}
        self.assertEqual(book.exposure([qnt], None, None), [])
        self.assertEqual([e['underlying'] for e in book.exposure([qnt, spy], None, None)], ['US equity'])

    def test_a_failed_read_keeps_the_failure_shape_and_never_marks_the_net_incomplete(self):
        failed = book.failed_view('testnet', 'TimeoutError: read timed out', NOW.isoformat(), '2026-10-07T20:28:00+00:00')
        snaps = {'binance_testnet': failed, 'bybit_demo': book.failed_view('demo', 'TimeoutError', NOW.isoformat())}
        view = book.account_views(snaps, {}, None, {})['binance_testnet']
        self.assertEqual(view, {'env': 'testnet', 'keys': True, 'error': 'TimeoutError: read timed out', 'failed_at': NOW.isoformat(),
                                'last_ok_at': '2026-10-07T20:28:00+00:00'})
        self.assertEqual(book.book_view([], None, None, None, snaps, None)['missing'], ['bybit'])  # no Binance leg can be missing
        nokeys = book.account_views({'binance_testnet': book.no_keys_view('testnet')}, {}, None, {})['binance_testnet']
        self.assertEqual(nokeys, book.no_keys_view('testnet'))

    def test_the_equity_curve_of_a_reference_only_venue_says_it_is_not_p_and_l(self):
        """Critic on #680: /api/equity?venue=binance served series 'baseline_pl', which the UI charts as "P&L since
        baseline". The view now says what the curve is; the other venues' views are unchanged."""
        book.record_history('binance', NOW.isoformat(), -16553.82, now=NOW)
        view = book.equity_view('binance', '1D', NOW)
        self.assertEqual((view['series'], view['status'], view['note']), ('baseline_pl', 'reference_only', NOTE))
        self.assertEqual(view['points'], [[int(NOW.timestamp()), -16553.82]])
        for venue in ('okx', 'bybit', 'kalshi'):
            self.assertFalse({'status', 'note'} & set(book.equity_view(venue, '1D', NOW)), venue)

    def test_only_the_venue_without_an_order_path_is_reference_only(self):
        self.assertEqual(book.REFERENCE_ONLY, {'binance'})
        okx = {'env': 'demo', 'at': NOW.isoformat(), 'equity': 5000.0, 'open_pl': 0.16, 'baseline_pl': None, 'error': None, 'keys': True,
               'positions': [{'symbol': 'BTC-USDT-SWAP', 'coin': 'BTC', 'kind': 'perp', 'side': 'long', 'qty': 0.0035, 'avg': 83919.9,
                              'mark': 84000.0, 'value': 294.0, 'pnl': 0.16}]}
        with patch.dict(os.environ, {'KALSHI_HEDGE': '0'}):
            view = book.account_views({'okx_demo': okx}, {}, None, {})['okx_demo']
        self.assertNotIn('status', view)
        self.assertEqual(len(view['positions']), 1)


@unittest.skipUnless(shutil.which('node'), 'node is not installed')
class HeaderIdleRuleTests(Case):
    """The served shape against the header's own rule (terminal/static/v2-model.js accountChips): a readable
    reference-only Binance is not a chip at all (#690); the shape served before keeps its chip."""

    def chips(self, binance: dict) -> dict:
        desk = {'accounts': {'alpaca_strategy': {'status': 'current', 'asOf': NOW.isoformat(), 'equity': 100000.0},
                             'kalshi_demo': {'env': 'demo', 'at': NOW.isoformat(), 'balance': {'equity_usd': 900.0}, 'positions': []},
                             'binance_testnet': binance},
                'venues': [today()['venues_binance']]}
        model = (ROOT / 'terminal' / 'static' / 'v2-model.js').as_uri()
        script = (f"const M = await import({json.dumps(model)});"
                  f"const chips = M.accountChips({json.dumps(desk)}, null);"
                  "process.stdout.write(JSON.stringify(Object.fromEntries(chips.map(c => [c.venue, c.idle]))));")
        run = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    def test_the_served_testnet_is_never_a_money_chip(self):
        # Since #690 the header drops a readable reference-only Binance entirely (stricter than folding it into
        # "+N idle"); either way its seed drift never shows as money.
        snaps = {'binance_testnet': binance_snapshot(today())}
        view = book.account_views(snaps, {}, None, {}, now=NOW)['binance_testnet']
        self.assertEqual((view['positions'], view['baseline_pl'], view['day_pl']), ([], None, None))
        self.assertEqual(self.chips(view), {'alpaca': False, 'kalshi': False})

    def test_the_shape_served_before_kept_the_chip(self):
        fx = today()['binance_testnet']
        before = {'env': 'testnet', 'at': fx['at'], 'equity': None, 'day_pl': fx['day_pl'], 'open_pl': None, 'baseline_pl': fx['baseline_pl'],
                  'error': None, 'keys': True, 'positions': [{'symbol': 'QNT/USDT', 'side': 'short', 'qty': 21.0, 'avg': None, 'mark': 72.04,
                                                              'value': -1512.9, 'pnl': None, 'alpha': None, 'owners': []}]}
        self.assertFalse(self.chips(before)['binance'])


class AssetClassTests(Case):
    def test_the_table_maps_the_traded_etfs_and_any_other_symbol_is_us_equity(self):
        want = {'SPY': 'US equity', 'IWM': 'US equity', 'QQQ': 'US equity', 'DIA': 'US equity',
                'EFA': 'Intl equity', 'EWA': 'Intl equity', 'EWC': 'Intl equity', 'EWG': 'Intl equity', 'EWJ': 'Intl equity',
                'EWU': 'Intl equity', 'EEM': 'EM equity', 'VNQ': 'REIT', 'DBC': 'Commods', 'USO': 'Commods', 'GLD': 'Gold',
                'TLT': 'Rates', 'IEF': 'Rates', 'BIL': 'Rates', 'LQD': 'Credit', 'HYG': 'Credit', 'SVXY': 'Short vol',
                **{s: 'US equity' for s in ('XLB', 'XLE', 'XLF', 'XLI', 'XLK', 'XLP', 'XLU', 'XLV', 'XLY')},
                **{s: 'BTC' for s in ('IBIT', 'FBTC', 'GBTC', 'BITO')}, **{s: 'ETH' for s in ('ETHA', 'FETH', 'ETHE')}}
        self.assertEqual({s: book.asset_class(s) for s in want}, want)
        for unknown in ('BMY', 'MSFT', 'ZZZZ', '', None):
            self.assertEqual(book.asset_class(unknown), 'US equity', unknown)
        self.assertEqual((book.asset_class(' vnq '), book.asset_class('ibit')), ('REIT', 'BTC'))
        self.assertEqual(set(book.ASSET_CLASS.values()), set(book.ASSET_CLASSES))

    def test_every_registry_etf_is_classified(self):
        """Critic on #680: the table claimed the registry's ETFs, yet IBIT and SVXY fell back to US equity, so an IBIT
        holding would have sat in the US equity line, not with BTC. A new registry ETF must be placed here too."""
        from lab.research import registry
        self.assertEqual(sorted(registry.ETFS - set(book.ASSET_CLASS) - set(book.CRYPTO_ETF)), [])
        self.assertFalse(set(book.ASSET_CLASS) & set(book.CRYPTO_ETF))

    def test_a_coin_etf_nets_in_its_coins_row(self):
        positions = [{'symbol': 'IBIT', 'asset_class': 'us_equity', 'market_value': 1200.0, 'owners': ['ai-ideas']},
                     {'symbol': 'BTCUSD', 'asset_class': 'crypto', 'market_value': 5000.0, 'owners': ['crypto-trend']},
                     {'symbol': 'SVXY', 'asset_class': 'us_equity', 'market_value': -300.0, 'owners': ['ai-ideas']}]
        rows = {e['underlying']: e for e in book.exposure(book.holdings(positions, {}, None, None, {}, None), None, None)}
        self.assertEqual(list(rows), ['BTC', 'Short vol'])
        self.assertEqual(rows['BTC']['net_usd'], 6200.0)
        self.assertEqual(rows['BTC']['legs'], [{'venue': 'alpaca', 'alpha': 'ai-ideas', 'instrument': 'shares', 'usd': 1200.0, 'symbol': 'IBIT'},
                                               {'venue': 'alpaca', 'alpha': 'crypto-trend', 'instrument': 'spot', 'usd': 5000.0, 'symbol': 'BTCUSD'}])

    def test_every_label_fits_the_exposure_name_column(self):
        """Critic on #680: 'Intl developed' (84.7 px) and 'Commodities' (79.0 px) showed as "Intl devel…" and
        "Commoditi…" at every width. Each share line's label now fits the phone column, with 2 px to spare."""
        width = lambda label: sum(NAME_FONT_PX[c] for c in label)
        self.assertGreater(min(width('Intl developed'), width('Commodities')), NAME_COLUMN_PX)  # the table sees the cut
        wide = {u: round(width(u), 1) for u in (*book.ASSET_CLASSES, book.EVENTS_UNDERLYING) if width(u) > NAME_COLUMN_PX - 2}
        self.assertEqual(wide, {})

    def test_todays_shares_net_by_asset_class(self):
        fx = today()
        items = book.holdings(fx['alpaca_positions'], fx['sleeves'], None, None, {}, None)
        lines = {e['underlying']: e for e in book.exposure(items, None, None) if e['underlying'] in book.ASSET_CLASSES}
        self.assertEqual({u: round(e['net_usd']) for u, e in lines.items()},
                         {'REIT': 9845, 'Intl equity': 9798, 'Commods': 9753, 'US equity': 7851, 'Rates': -2963, 'Credit': -1634,
                          'Gold': -377, 'EM equity': 404})
        self.assertAlmostEqual(sum(e['net_usd'] for e in lines.values()), 32677.80, places=2)  # the old one line: nothing lost
        # BMY (a single stock, ai-ideas) is US equity; SPY splits 11:1 by the two ETF sleeves' targets; IWM is tsmom's.
        # Since critique round 3 (rank 10) each paper leg is one position's part and names it: tsmom's IWM and SPY were
        # one leg of 1,332.61, its IEF and TLT one of -2,963.30.
        self.assertEqual(lines['US equity']['legs'], [{'venue': 'alpaca', 'alpha': 'ai-ideas', 'instrument': 'shares', 'usd': -2029.8, 'symbol': 'BMY'},
                                                      {'venue': 'alpaca', 'alpha': 'etf-tsmom-ls', 'instrument': 'shares', 'usd': 555.48, 'symbol': 'IWM'},
                                                      {'venue': 'alpaca', 'alpha': 'etf-sma-trend', 'instrument': 'shares', 'usd': 8548.43, 'symbol': 'SPY'},
                                                      {'venue': 'alpaca', 'alpha': 'etf-tsmom-ls', 'instrument': 'shares', 'usd': 777.13, 'symbol': 'SPY'}])
        self.assertEqual(lines['Rates']['legs'], [{'venue': 'alpaca', 'alpha': 'etf-tsmom-ls', 'instrument': 'shares', 'usd': -1960.85, 'symbol': 'IEF'},
                                                  {'venue': 'alpaca', 'alpha': 'etf-tsmom-ls', 'instrument': 'shares', 'usd': -1002.45, 'symbol': 'TLT'}])

    def test_coins_come_first_then_the_asset_classes_then_events(self):
        fx = today()
        kalshi = {'positions': [{'ticker': 'KXPAYROLLS-26SEP-T100000', 'value': 2.7, 'pnl': -1.0}]}
        items = book.holdings(fx['alpaca_positions'], fx['sleeves'], kalshi, {}, {}, None)
        order = [e['underlying'] for e in book.exposure(items, None, None)]
        classes = [u for u in order if u in book.ASSET_CLASSES]
        self.assertEqual(order[-1], 'Events')
        self.assertEqual(order[-1 - len(classes):-1], classes)
        self.assertEqual(classes, ['REIT', 'Intl equity', 'Commods', 'US equity', 'Rates', 'Credit', 'EM equity', 'Gold'])
        self.assertEqual(order[0], 'BTC')


class TodaysPayloadTests(Case):
    def test_todays_book_has_about_30_lines_and_none_for_the_binance_only_coins(self):
        fx = today()
        snaps = {'binance_testnet': binance_snapshot(fx), 'okx_demo': okx_snapshot(fx)}
        items = book.holdings(fx['alpaca_positions'], fx['sleeves'], None, None, snaps, None)
        view = book.book_view(items, None, None, fx['alpaca_positions'], snaps, None)
        lines = {e['underlying']: e for e in view['exposure']}
        self.assertEqual(fx['exposure_lines_served'], 281)
        self.assertEqual(len(lines), 33)  # 25 coins and 8 asset classes
        self.assertFalse(BINANCE_ONLY & set(lines))
        self.assertFalse([l for e in view['exposure'] for l in e['legs'] if l['venue'] == 'binance'])
        self.assertEqual(lines['CRV']['net_usd'], 337.07)  # the Alpaca leg alone (+17.49 of testnet drift was netted in)
        self.assertEqual(view['missing'], [])
        account = book.account_views(snaps, {}, None, {}, now=NOW)['binance_testnet']
        self.assertEqual((account['positions'], account['seed_drift']), ([], {'usd': -16553.82, 'coins': 270, 'note': NOTE}))


if __name__ == '__main__':
    unittest.main()
