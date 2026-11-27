"""Book classes and demo money (expert critique round 2, rank 11: R2-BB-06, R2-PPX-17, TV2-14). Crypto, the largest
class, was 22 coin lines and never one number, and the OKX demo perps were summed into the BTC and ETH paper net.
``book.exposure`` lines now carry ``asset_class``, ``paper_usd`` and ``demo_usd`` (``net_usd`` unchanged), and
``book.classes`` rolls them up per class with demo kept apart. The fixture is lab.desk.book's inputs from the production
desk of 2026-10-08 (tests/fixtures/book). No network, no credentials."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from lab.desk import book
from tests.desk.test_book_reference_only import NAME_COLUMN_PX, NAME_FONT_PX

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / 'tests' / 'fixtures' / 'book' / 'desk_2026-10-08.json'
# critique round 3: the same inputs at 14:44 UTC, the payload the round-3 findings were measured on
FIXTURE_1444 = ROOT / 'tests' / 'fixtures' / 'book' / 'desk_2026-10-08_1444.json'
HEDGE_ENV = {'KALSHI_HEDGE': '1', 'KALSHI_PERPS_TRADE': '0', 'PERPS_VENUE': 'okx'}


AT = '2026-10-08T06:43:17+00:00'
EMPTY_READ = {'env': 'demo', 'at': AT, 'equity': None, 'open_pl': None, 'baseline_pl': None, 'error': None, 'keys': True, 'positions': []}
# Every demo venue read and holding nothing (book.snapshots' accounts, the Kalshi job's value): a book_view whose legs a
# test gives directly gets these, so no venue is in book.pending.
READ, KALSHI_READ = {'okx_demo': EMPTY_READ, 'bybit_demo': EMPTY_READ}, {'at': AT, 'positions': []}


def todays_book(failed: tuple = (), unread: tuple = (), fixture: Path = FIXTURE) -> tuple[dict, dict, list]:
    """(fixture, book view, holdings) as terminal/service.py v2_views builds them from the jobs; each account key in
    ``failed`` is a failed read, and each in ``unread`` has no read yet: ``okx_demo`` (the hedge venue) before the hedge
    job's first run, ``bybit_demo`` after the venue_accounts job's first run failed as a whole, ``kalshi`` before the
    Kalshi job's first run. The fixture records the OKX read (the hedge job's); the served book held no Bybit or Kalshi
    leg, and those two reads are not in it, so they stand in as reads with no positions."""
    fx = json.loads(fixture.read_text())
    hedge_job = None if 'okx_demo' in unread else fx['hedge_job']
    accounts_job = ({'value': None, 'at': AT, 'error': 'RuntimeError: venue reads failed'} if 'bybit_demo' in unread else
                    {'value': {'at': AT, 'accounts': {'bybit_demo': EMPTY_READ}, 'bases': {}}, 'at': AT, 'error': None})
    kalshi = None if 'kalshi' in unread else KALSHI_READ
    with patch.dict(os.environ, HEDGE_ENV):
        snaps = book.snapshots(accounts_job, {'value': hedge_job, 'at': hedge_job and hedge_job['at'], 'error': None})
        snaps |= dict.fromkeys(failed, {'error': 'source failed', 'keys': True})
        items = book.holdings(fx['alpaca_positions'], fx['sleeves'], kalshi, None, snaps, hedge_job)
        view = book.book_view(items, None, hedge_job, fx['alpaca_positions'], snaps, kalshi)
    return fx, view, items


def merged(legs: list[dict]) -> list[dict]:
    """``legs`` as the book served them before they carried ``symbol``: one per venue, alpha and instrument."""
    out: dict[tuple, float] = {}
    for leg in legs:
        key = (leg['venue'], leg['alpha'], leg['instrument'])
        out[key] = round(out.get(key, 0.0) + leg['usd'], 2)
    return [{'venue': v, 'alpha': a, 'instrument': i, 'usd': usd} for (v, a, i), usd in out.items()]


def item(venue, underlying, usd, alpha=None, instrument='shares', symbol=None, **extra) -> dict:
    return {'venue': venue, 'alpha': alpha, 'symbol': symbol or underlying, 'underlying': underlying, 'instrument': instrument,
            'usd': usd, 'pnl': None, 'day_pnl': None, **extra}


# A book on every venue kind: Alpaca spot and shares (paper), OKX and Bybit perps, Kalshi crypto and event bets and the
# retired Kalshi demo perps (demo). SPY is shared by two sleeves; BMY is short.
MIXED = [item('alpaca', 'BTC', 5000.0, 'crypto-trend', 'spot', 'BTCUSD'),
         item('okx', 'BTC', 300.0, 'crypto-trend', 'perp', 'BTC-USDT-SWAP'),
         item('bybit', 'ETH', -100.0, None, 'perp', 'ETHUSDT'),
         item('kalshi', 'ETH', 6.0, 'crypto_fair', 'bets', 'KXETHD-26OCT0817-T2699.99', bet_coin='ETH'),
         item('kalshi', 'Events', 2.7, 'cross_venue', 'bets', 'KXPAYROLLS-26OCT-T100000'),
         item('alpaca', 'US equity', 9000.0, 'etf-sma-trend', symbol='SPY'),
         item('alpaca', 'US equity', 1000.0, 'etf-tsmom-ls', symbol='SPY'),
         item('alpaca', 'US equity', -2000.0, 'ai-ideas', symbol='BMY')]
# hedge.coins: +0.05 ETH of Kalshi bet delta, and 0.15 ETH short left on the retired Kalshi demo perps; ETH at $2,690
MIXED_HEDGE = [{'coin': 'ETH', 'bets': ['KXETHD-26OCT0817-T2699.99'], 'bet_coins': 0.05, 'perp_coins': -0.15, 'kalshi_perp_contracts': -150.0}]
PRICES = {'ETH': 2690.0}


class TodaysBookTests(unittest.TestCase):
    """The production desk of 2026-10-08: the acceptance figures of rank 11."""

    @classmethod
    def setUpClass(cls):
        cls.fx, cls.view, cls.items = todays_book()
        cls.lines = {e['underlying']: e for e in cls.view['exposure']}

    def test_the_okx_demo_perps_are_demo_not_paper(self):
        btc, eth = self.lines['BTC'], self.lines['ETH']
        self.assertEqual((btc['paper_usd'], btc['demo_usd']), (5663.77, 289.28))  # demo: the OKX legs 255.58 + 33.70
        self.assertEqual((eth['paper_usd'], eth['demo_usd']), (5461.00, 245.78))  # 217.15 + 28.63
        self.assertAlmostEqual(btc['demo_usd'], 290, delta=1)
        self.assertAlmostEqual(eth['demo_usd'], 246, delta=1)
        for line in (btc, eth):
            okx = [l['usd'] for l in line['legs'] if l['venue'] == 'okx']
            self.assertEqual(len(okx), 2)  # the mirror perp, split between the two crypto sleeves
            self.assertAlmostEqual(line['demo_usd'], sum(okx), places=6)

    def test_net_usd_and_the_legs_are_served_as_before(self):
        served = self.fx['exposure_served']
        # since critique round 3 (rank 10) a paper leg is one position's part and names it: summed back per venue, alpha
        # and instrument (and without ``symbol``), the legs are the served ones
        self.assertEqual([(e['underlying'], e['net_usd'], merged(e['legs'])) for e in self.view['exposure']],
                         [(e['underlying'], e['net_usd'], e['legs']) for e in served])
        self.assertEqual((self.lines['BTC']['net_usd'], self.lines['ETH']['net_usd']), (5953.05, 5706.78))
        for e in self.view['exposure']:  # paper + demo is the net, to the cent
            self.assertAlmostEqual(e['paper_usd'] + e['demo_usd'], e['net_usd'], places=6, msg=e['underlying'])

    def test_every_coin_line_is_crypto_and_every_other_line_is_its_own_class(self):
        coins = {u for u, e in self.lines.items() if e['asset_class'] == 'Crypto'}
        self.assertEqual(len(coins), 22)
        self.assertEqual(coins, {book.coin_of_alpaca(p['symbol']) for p in self.fx['alpaca_positions'] if p['asset_class'] == 'crypto'})
        for u, e in self.lines.items():
            if u not in coins:
                self.assertEqual(e['asset_class'], u)
                self.assertIn(u, book.ASSET_CLASSES)
                self.assertEqual(e['demo_usd'], 0.0)

    def test_classes_put_crypto_first_as_one_number(self):
        classes = self.view['classes']
        self.assertEqual([(c['asset_class'], c['paper_usd']) for c in classes],
                         [('Crypto', 17052.12), ('REIT', 9844.59), ('Intl equity', 9794.50), ('Commods', 9753.00), ('US equity', 7827.86),
                          ('Rates', -2954.55), ('Credit', -1633.60), ('EM equity', 399.96), ('Gold', -377.50)])
        crypto = classes[0]
        spot = [p['market_value'] for p in self.fx['alpaca_positions'] if p['asset_class'] == 'crypto']
        self.assertEqual(crypto['paper_usd'], round(sum(spot), 2))  # the Alpaca crypto market value, to the cent
        self.assertAlmostEqual(crypto['paper_usd'] / self.fx['alpaca_equity'], 0.172, places=3)
        self.assertEqual((crypto['lines_n'], crypto['demo_usd']), (22, 535.07))  # demo: the two OKX perps, apart
        self.assertEqual([(c['underlying'], c['paper_usd'], c['lines_n']) for c in crypto['children']],
                         [('BTC', 5663.77, 1), ('ETH', 5461.00, 1), ('Alts', 5927.34, 20)])
        alts = crypto['children'][2]
        self.assertEqual((alts['demo_usd'], len(alts['underlyings']), alts['underlyings'][0], alts['underlyings'][-1]), (0.0, 20, 'YFI', 'ARB'))
        self.assertFalse({'BTC', 'ETH'} & set(alts['underlyings']))
        for c in classes[1:]:
            self.assertEqual((c['demo_usd'], c['lines_n'], c['children']), (0.0, 1, []), c['asset_class'])
        self.assertEqual(sum(c['lines_n'] for c in classes), len(self.view['exposure']))

    def test_the_book_demo_total_is_the_classes_demo(self):
        self.assertEqual(self.view['demo_usd'], 535.07)
        self.assertEqual((self.view['missing'], self.view['pending']), ([], []))

    def test_gross_adds_longs_and_shorts_and_counts_a_shared_position_once(self):
        gross = {c['asset_class']: c['gross_usd'] for c in self.view['classes']}
        self.assertEqual(gross['US equity'], 11887.46)  # SPY 9,305.40 (two sleeves) + IWM 552.26 + BMY short 2,029.80
        self.assertEqual(gross['Crypto'], 17052.12)
        self.assertEqual(gross['Rates'], 2954.55)  # TLT and IEF, both short
        for c in self.view['classes']:
            self.assertGreaterEqual(c['gross_usd'] + 1e-9, abs(c['paper_usd']), c['asset_class'])


class DemoMoneyTests(unittest.TestCase):
    def view(self, items, hedge_rows=MIXED_HEDGE):
        net = book.netted(items, hedge_rows, None, PRICES)
        return book._lines(net), book.classes(net, items)

    def test_only_alpaca_is_paper_and_every_other_venue_is_demo(self):
        self.assertEqual(book.PAPER_VENUES, {'alpaca'})
        for venue in ('okx', 'bybit', 'kalshi', 'binance', 'deribit'):  # a venue added later is demo until listed
            self.assertFalse(book.is_paper(venue), venue)
        lines, _ = self.view(MIXED + [item('deribit', 'BTC', 50.0, None, 'perp', 'BTC-PERPETUAL')])
        self.assertEqual({e['underlying']: (e['paper_usd'], e['demo_usd']) for e in lines}['BTC'], (5000.0, 350.0))

    def test_perps_and_kalshi_bets_count_only_in_demo(self):
        lines, classes = self.view(MIXED)
        rows = {e['underlying']: e for e in lines}
        self.assertEqual((rows['BTC']['paper_usd'], rows['BTC']['demo_usd'], rows['BTC']['net_usd']), (5000.0, 300.0, 5300.0))
        # ETH: Bybit -100 + Kalshi bets 0.05 x 2,690 + the retired Kalshi perps -0.15 x 2,690, all demo
        self.assertEqual((rows['ETH']['paper_usd'], rows['ETH']['demo_usd'], rows['ETH']['net_usd']), (0.0, -369.0, -369.0))
        self.assertEqual(rows['ETH']['asset_class'], 'Crypto')
        self.assertEqual((rows['Events']['asset_class'], rows['Events']['paper_usd'], rows['Events']['demo_usd']), ('Events', 0.0, 2.7))
        self.assertEqual((rows['US equity']['paper_usd'], rows['US equity']['demo_usd']), (8000.0, 0.0))
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd'], c['gross_usd'], c['lines_n']) for c in classes],
                         [('US equity', 8000.0, 0.0, 12000.0, 1), ('Crypto', 5000.0, -69.0, 5000.0, 2), ('Events', 0.0, 2.7, 0.0, 1)])
        crypto = classes[1]
        self.assertEqual([(c['underlying'], c['paper_usd'], c['demo_usd']) for c in crypto['children']], [('BTC', 5000.0, 300.0), ('ETH', 0.0, -369.0)])
        self.assertEqual(classes[2]['children'], [])  # Events stays its own class

    def test_an_unknown_leg_makes_only_its_own_side_unknown(self):
        # a Kalshi crypto bet whose delta the hedge view has not computed yet: demo unknown, paper still known
        lines, classes = self.view(MIXED, hedge_rows=[])
        eth = {e['underlying']: e for e in lines}['ETH']
        self.assertEqual((eth['paper_usd'], eth['demo_usd'], eth['net_usd']), (0.0, None, None))
        crypto = {c['asset_class']: c for c in classes}['Crypto']
        self.assertEqual((crypto['paper_usd'], crypto['demo_usd']), (5000.0, None))
        # an Alpaca position without a market value: paper and gross unknown, demo still known
        lines, classes = self.view([item('alpaca', 'BTC', None, 'crypto-trend', 'spot', 'BTCUSD'), item('okx', 'BTC', 300.0, None, 'perp')], [])
        self.assertEqual({e['underlying']: (e['paper_usd'], e['demo_usd']) for e in lines}, {'BTC': (None, 300.0)})
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd'], c['gross_usd']) for c in classes], [('Crypto', None, 300.0, None)])

    def test_alts_fold_only_two_or_more_coins_outside_the_majors(self):
        def children(*coins):
            items = [item('alpaca', c, usd, 'crypto-trend-basket', 'spot', f'{c}USD') for c, usd in coins]
            return [(c['underlying'], c['lines_n']) for c in self.view(items, [])[1][0]['children']]
        self.assertEqual(children(('ETH', 100.0), ('BTC', 200.0)), [('BTC', 1), ('ETH', 1)])
        self.assertEqual(children(('BTC', 200.0), ('SOL', 300.0)), [('SOL', 1), ('BTC', 1)])  # one other coin keeps its name
        self.assertEqual(children(('BTC', 200.0), ('SOL', 300.0), ('ADA', 50.0)), [('BTC', 1), ('Alts', 2)])
        self.assertEqual(children(('SOL', 300.0), ('ADA', 50.0)), [('Alts', 2)])

    def test_a_coin_etf_is_crypto_paper(self):
        items = book.holdings([{'symbol': 'IBIT', 'asset_class': 'us_equity', 'market_value': 1200.0, 'owners': ['ai-ideas']}], {}, None, None, {}, None)
        lines, classes = self.view(items, [])
        self.assertEqual([(e['underlying'], e['asset_class'], e['paper_usd']) for e in lines], [('BTC', 'Crypto', 1200.0)])
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['gross_usd']) for c in classes], [('Crypto', 1200.0, 1200.0)])

    def test_a_reference_only_venue_adds_no_line_and_no_class(self):
        qnt = item('binance', 'QNT', -1512.9, None, 'spot', 'QNT/USDT')
        view = book.book_view([qnt], None, None, None, READ, KALSHI_READ)
        self.assertEqual(view, {'exposure': [], 'classes': [], 'demo_usd': 0.0, 'missing': [], 'pending': []})
        self.assertEqual(book.classes(book.netted([qnt], None, None), [qnt]), [])

    def test_the_new_labels_fit_the_exposure_name_column(self):
        width = lambda label: sum(NAME_FONT_PX[c] for c in label)
        self.assertEqual({u: round(width(u), 1) for u in (book.CRYPTO_CLASS, book.ALTS) if width(u) > NAME_COLUMN_PX - 2}, {})



class FailedReadTests(unittest.TestCase):
    """Critic of PR #700: a venue in ``book.missing`` has no legs in the netting, and its classes' demo figure read a
    known $0.00. It is null (unknown) on every line, class and child that venue feeds (``book.FEEDS``), and on the book's
    demo total; the paper figures stay known, and ``net_usd`` and the legs are served as before."""

    def test_a_failed_demo_perps_read_leaves_the_crypto_demo_figures_unknown_not_zero(self):
        _, healthy, _ = todays_book()
        for key, venue in (('okx_demo', 'okx'), ('bybit_demo', 'bybit')):
            with self.subTest(venue):
                fx, view, _ = todays_book(failed=(key,))
                self.assertEqual(view['missing'], [venue])
                lines = {e['underlying']: e for e in view['exposure']}
                self.assertEqual((lines['BTC']['paper_usd'], lines['BTC']['demo_usd']), (5663.77, None))
                self.assertEqual((lines['ETH']['paper_usd'], lines['ETH']['demo_usd']), (5461.00, None))
                for e in view['exposure']:
                    self.assertEqual(e['demo_usd'], None if e['asset_class'] == 'Crypto' else 0.0, e['underlying'])
                crypto = view['classes'][0]
                self.assertEqual((crypto['asset_class'], crypto['paper_usd'], crypto['demo_usd'], crypto['gross_usd']),
                                 ('Crypto', 17052.12, None, 17052.12))
                self.assertEqual([(c['underlying'], c['paper_usd'], c['demo_usd']) for c in crypto['children']],
                                 [('BTC', 5663.77, None), ('ETH', 5461.00, None), ('Alts', 5927.34, None)])
                for c in view['classes'][1:]:  # a share class has no demo leg on any venue: still a known 0
                    self.assertEqual(c['demo_usd'], 0.0, c['asset_class'])
                self.assertIsNone(view['demo_usd'])
                # every paper figure is the healthy book's
                self.assertEqual([(c['asset_class'], c['paper_usd'], c['gross_usd']) for c in view['classes']],
                                 [(c['asset_class'], c['paper_usd'], c['gross_usd']) for c in healthy['classes']])
        # net_usd and the legs are served as before: the listed legs' sum, and book.missing says a net is incomplete
        fx, view, _ = todays_book(failed=('okx_demo',))
        self.assertEqual({e['underlying']: e['net_usd'] for e in view['exposure']}['BTC'], 5663.77)
        self.assertFalse([l for e in view['exposure'] for l in e['legs'] if l['venue'] == 'okx'])

    def test_a_failed_kalshi_read_leaves_crypto_and_events_demo_unknown(self):
        items = [i for i in MIXED if i['venue'] != 'kalshi']  # holdings gives no Kalshi item after a failed read
        view = book.book_view(items, {'coins': MIXED_HEDGE}, {'spots': PRICES}, [], READ, {'error': 'kalshi 500'})
        self.assertEqual(view['missing'], ['kalshi'])
        lines = {e['underlying']: e for e in view['exposure']}
        self.assertNotIn('Events', lines)
        self.assertEqual({u: (e['paper_usd'], e['demo_usd']) for u, e in lines.items()},
                         {'BTC': (5000.0, None), 'ETH': (0.0, None), 'US equity': (8000.0, 0.0)})
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd'], c['gross_usd']) for c in view['classes']],
                         [('US equity', 8000.0, 0.0, 12000.0), ('Crypto', 5000.0, None, 5000.0)])
        self.assertIsNone(view['demo_usd'])  # the Events bets are unknown too, though Events has no line to say so

    def test_the_demo_total_is_unknown_even_when_the_failed_venue_has_no_line(self):
        spy = item('alpaca', 'US equity', 9000.0, 'etf-sma-trend', symbol='SPY')
        view = book.book_view([spy], None, None, [], READ | {'okx_demo': {'error': 'source failed', 'keys': True}}, KALSHI_READ)
        self.assertEqual(view['missing'], ['okx'])
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd']) for c in view['classes']], [('US equity', 9000.0, 0.0)])
        self.assertIsNone(view['demo_usd'])  # the OKX perps may hold coins no other venue does
        healthy = book.book_view([spy], None, None, [], READ, KALSHI_READ)
        self.assertEqual((healthy['missing'], healthy['demo_usd']), ([], 0.0))

    def test_the_demo_total_sums_every_demo_leg(self):
        view = book.book_view(MIXED, {'coins': MIXED_HEDGE}, {'spots': PRICES}, [], READ, KALSHI_READ)
        self.assertEqual(view['missing'], [])
        self.assertEqual(view['demo_usd'], -66.3)  # OKX 300 + ETH -369 + Events 2.7
        self.assertEqual(view['demo_usd'], round(sum(c['demo_usd'] for c in view['classes']), 2))

    def test_what_each_failed_venue_leaves_unknown(self):
        self.assertEqual(book.unread([]), {True: frozenset(), False: frozenset()})
        self.assertEqual(book.unread(['okx']), {True: frozenset(), False: {'Crypto'}})
        self.assertEqual(book.unread(['bybit', 'kalshi']), {True: frozenset(), False: {'Crypto', 'Events'}})
        # a paper venue's failed read leaves its classes' paper figure unknown; a venue not in FEEDS could feed any class
        self.assertEqual(book.unread(['alpaca']), {True: {'Crypto', *book.ASSET_CLASSES}, False: frozenset()})
        self.assertEqual(book.unread(['deribit'])[False], {'Crypto', 'Events', *book.ASSET_CLASSES})
        net = book.netted(MIXED, MIXED_HEDGE, None, PRICES)
        lines = {e['underlying']: e for e in book._lines(net, ['alpaca'])}
        self.assertEqual((lines['BTC']['paper_usd'], lines['BTC']['demo_usd'], lines['Events']['paper_usd']), (None, 300.0, 0.0))
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd'], c['gross_usd']) for c in book.classes(net, MIXED, ['alpaca'])],
                         [('US equity', None, 0.0, None), ('Crypto', None, -69.0, None), ('Events', 0.0, 2.7, 0.0)])


class UnreadVenueTests(unittest.TestCase):
    """Re-review of PR #700: a demo venue with no read yet has no legs in the netting either (a cold desk, the hedge venue
    before the hedge job's first run, the venue_accounts job's venues after its first run failed as a whole, Kalshi before
    the Kalshi job's first run), and ``book.demo_usd`` read a known $0.00 on a cold desk. Like a failed read, it leaves the
    demo figure of every line, class and child it feeds and the demo total null; ``book.pending`` names it."""

    def test_a_cold_book_serves_the_demo_total_unknown_not_zero(self):
        self.assertEqual(book.book_view([], None, None, None, {}, None),
                         {'exposure': [], 'classes': [], 'demo_usd': None, 'missing': [], 'pending': ['bybit', 'okx', 'kalshi']})
        spy = item('alpaca', 'US equity', 9000.0, 'etf-sma-trend', symbol='SPY')
        view = book.book_view([spy], None, None, [], {}, None)
        self.assertEqual([(c['asset_class'], c['paper_usd'], c['demo_usd']) for c in view['classes']], [('US equity', 9000.0, 0.0)])
        self.assertIsNone(view['demo_usd'])
        # every demo venue read and holding nothing is a known 0; a venue without keys is read (it holds nothing), and a
        # reference-only venue (Binance, not in READ) is never waited for
        for snaps in (READ, READ | {'bybit_demo': book.no_keys_view('demo')}):
            self.assertEqual(book.book_view([spy], None, None, [], snaps, KALSHI_READ)['demo_usd'], 0.0)
            self.assertEqual(book.book_view([spy], None, None, [], snaps, KALSHI_READ)['pending'], [])

    def test_each_venue_not_read_yet_leaves_the_demo_figures_it_feeds_unknown(self):
        _, healthy, _ = todays_book()
        for key, venue in (('okx_demo', 'okx'), ('bybit_demo', 'bybit'), ('kalshi', 'kalshi')):
            with self.subTest(venue):
                _, view, _ = todays_book(unread=(key,))
                self.assertEqual((view['missing'], view['pending']), ([], [venue]))
                self.assertIsNone(view['demo_usd'])
                for e in view['exposure']:
                    self.assertEqual(e['demo_usd'], None if e['asset_class'] == 'Crypto' else 0.0, e['underlying'])
                crypto = view['classes'][0]
                self.assertEqual((crypto['asset_class'], crypto['demo_usd']), ('Crypto', None))
                self.assertEqual([(c['underlying'], c['demo_usd']) for c in crypto['children']], [('BTC', None), ('ETH', None), ('Alts', None)])
                for c in view['classes'][1:]:  # a share class has no demo leg on any venue: still a known 0
                    self.assertEqual(c['demo_usd'], 0.0, c['asset_class'])
                # every paper figure is the healthy book's
                self.assertEqual([(c['asset_class'], c['paper_usd'], c['gross_usd']) for c in view['classes']],
                                 [(c['asset_class'], c['paper_usd'], c['gross_usd']) for c in healthy['classes']])
                self.assertEqual({e['underlying']: e['paper_usd'] for e in view['exposure']},
                                 {e['underlying']: e['paper_usd'] for e in healthy['exposure']})

    def test_the_venue_accounts_jobs_failed_first_run_leaves_its_venues_not_read_yet(self):
        # no earlier value: the job cannot tell a venue without keys from one whose read failed, so its accounts stay
        # absent (null in the payload, not read yet) and the book waits for them in pending, not missing
        fx = json.loads(FIXTURE.read_text())
        with patch.dict(os.environ, HEDGE_ENV):
            snaps = book.snapshots({'value': None, 'at': AT, 'error': 'RuntimeError: venue reads failed'},
                                   {'value': fx['hedge_job'], 'at': AT, 'error': None})
        self.assertEqual(set(snaps), {'okx_demo'})
        view = book.book_view([item('okx', 'BTC', 300.0, 'crypto-trend', 'perp', 'BTC-USDT-SWAP')], None, None, [], snaps, KALSHI_READ)
        self.assertEqual((view['missing'], view['pending'], view['demo_usd']), ([], ['bybit'], None))
        self.assertEqual([(e['underlying'], e['net_usd'], e['demo_usd']) for e in view['exposure']], [('BTC', 300.0, None)])



class LegSymbolTests(unittest.TestCase):
    """Critique round 3, rank 10 (R3-BB-07, R3-PPX-04, R3-TV-13): By strategy was blank for both PASS ETF sleeves, since
    the UI matched a position to its legs by coin and the ETF legs named only their class (REIT: etf-sma-trend 9,007.62
    and etf-tsmom-ls 794.79, no symbol). Every leg now carries ``symbol`` (additive)."""

    @classmethod
    def setUpClass(cls):
        cls.fx, cls.view, cls.items = todays_book(fixture=FIXTURE_1444)
        cls.lines = {e['underlying']: e for e in cls.view['exposure']}

    def test_the_reit_line_names_vnq_on_both_sleeves_legs(self):
        self.assertEqual(self.lines['REIT']['legs'], [
            {'venue': 'alpaca', 'alpha': 'etf-sma-trend', 'instrument': 'shares', 'usd': 9007.62, 'symbol': 'VNQ'},
            {'venue': 'alpaca', 'alpha': 'etf-tsmom-ls', 'instrument': 'shares', 'usd': 794.79, 'symbol': 'VNQ'}])
        self.assertEqual(self.lines['REIT']['net_usd'], 9802.41)

    def test_a_class_with_two_etfs_of_one_sleeve_has_a_leg_for_each(self):
        us = [(l['alpha'], l['symbol'], l['usd']) for l in self.lines['US equity']['legs']]
        self.assertEqual(sorted(us, key=str), sorted([('ai-ideas', 'BMY', -2009.09), ('etf-tsmom-ls', 'IWM', 551.7),
                                                      ('etf-sma-trend', 'SPY', 8535.34), ('etf-tsmom-ls', 'SPY', 775.94)], key=str))
        self.assertEqual(sorted((l['symbol'], l['usd']) for l in self.lines['Rates']['legs']), [('IEF', -1958.88), ('TLT', -1004.71)])

    def test_the_served_book_is_unchanged_but_for_the_symbol(self):
        served = self.fx['exposure_served']  # /api/desk at 14:44 UTC, before legs carried symbol
        self.assertEqual([(e['underlying'], e['net_usd'], e['paper_usd'], e['demo_usd'], merged(e['legs'])) for e in self.view['exposure']],
                         [(e['underlying'], e['net_usd'], e['paper_usd'], e['demo_usd'], e['legs']) for e in served])
        self.assertEqual(self.view['demo_usd'], 531.26)

    def test_every_paper_leg_names_its_position_and_they_add_up_to_it(self):
        for fixture in (FIXTURE, FIXTURE_1444):
            fx, view, _ = todays_book(fixture=fixture)
            parts: dict[str, float] = {}
            for e in view['exposure']:
                for leg in e['legs']:
                    if leg['venue'] == 'alpaca':
                        parts[leg['symbol']] = parts.get(leg['symbol'], 0.0) + leg['usd']
            held = {p['symbol']: p['market_value'] for p in fx['alpaca_positions']}
            self.assertEqual(set(parts), set(held), fixture.name)
            for sym, usd in held.items():
                self.assertAlmostEqual(parts[sym], usd, delta=0.011, msg=(fixture.name, sym))

    def test_a_demo_leg_names_its_one_instrument_else_none(self):
        okx = [l for e in self.view['exposure'] for l in e['legs'] if l['venue'] == 'okx']
        self.assertEqual({(l['alpha'], l['symbol']) for l in okx}, {('crypto-trend', 'BTC-USDT-SWAP'), ('crypto-trend-basket', 'BTC-USDT-SWAP'),
                                                                     ('crypto-trend', 'ETH-USDT-SWAP'), ('crypto-trend-basket', 'ETH-USDT-SWAP')})
        bets = [item('kalshi', 'Events', 2.7, 'cross_venue', 'bets', 'KXPAYROLLS-26OCT-T100000'),
                item('kalshi', 'Events', 1.3, 'cross_venue', 'bets', 'KXCPI-26OCT-T0.3'),
                item('kalshi', 'Events', 4.0, 'weather_fair', 'bets', 'KXHIGHNY-26OCT08-B70'),
                item('kalshi', 'ETH', 6.0, 'crypto_fair', 'bets', 'KXETHD-26OCT0817-T2699.99', bet_coin='ETH'),
                item('kalshi', 'BTC', 3.0, 'crypto_fair', 'bets', 'KXBTCD-26OCT0817-T80000', bet_coin='BTC'),
                item('kalshi', 'BTC', 2.0, 'crypto_fair', 'bets', 'KXBTCD-26OCT0817-T81000', bet_coin='BTC')]
        rows = [{'coin': 'ETH', 'bets': ['KXETHD-26OCT0817-T2699.99'], 'bet_coins': 0.05},
                {'coin': 'BTC', 'bets': ['KXBTCD-26OCT0817-T80000', 'KXBTCD-26OCT0817-T81000'], 'bet_coins': 0.001}]
        lines = {e['underlying']: e for e in book._lines(book.netted(bets, rows, None, {'ETH': 2690.0, 'BTC': 82000.0}))}
        self.assertEqual([(l['alpha'], l['usd'], l['symbol']) for l in lines['Events']['legs']],
                         [('cross_venue', 4.0, None), ('weather_fair', 4.0, 'KXHIGHNY-26OCT08-B70')])  # two tickers: one leg, no symbol
        self.assertEqual([(l['usd'], l['symbol']) for l in lines['ETH']['legs']], [(134.5, 'KXETHD-26OCT0817-T2699.99')])
        self.assertEqual([(l['usd'], l['symbol']) for l in lines['BTC']['legs']], [(82.0, None)])  # the delta of two bets

    def test_the_docstrings_say_kalshi_is_pending_before_its_jobs_first_run(self):
        # #716 (#700 item): a not-configured or failed Kalshi job is a failed read (book.missing), not pending
        self.assertIn("Kalshi before the Kalshi job's first run", ' '.join(book.__doc__.split()))
        self.assertIn("Kalshi before the Kalshi job's first run", ' '.join(book.pending.__doc__.split()))
        for text in (book.__doc__, book.pending.__doc__):
            self.assertNotIn('has no value', ' '.join(text.split()))
        self.assertEqual(book.pending({'okx_demo': READ['okx_demo'], 'bybit_demo': READ['bybit_demo']}, {'error': 'not_configured'}), [])

    def test_the_ui_spec_says_kalshi_is_pending_before_its_jobs_first_run_and_never_that_nothing_failed(self):
        """#716 (#700 items), the UI_SPEC side of the test above: its ``book.pending`` paragraph said Kalshi is pending
        "while the Kalshi job has no value" (a not-configured or failed Kalshi job is in ``book.missing``) and that
        "nothing failed", though a ``venue_accounts`` job that has failed every run so far is pending too."""
        spec = ' '.join((ROOT / 'docs' / 'product' / 'ui-contract.md').read_text().split())
        start = spec.index('`book.pending[]` lists the venues with no read yet')
        paragraph = spec[start:spec.index(' - ', start)]
        self.assertIn("`kalshi` before the Kalshi job's first run", paragraph)
        self.assertNotIn('has no value', paragraph)
        self.assertNotIn('nothing failed', paragraph)
        failed_every_run = {'okx_demo': READ['okx_demo']}  # venue_accounts failed as a whole: no Bybit snapshot yet
        self.assertEqual(book.pending(failed_every_run, KALSHI_READ), ['bybit'])
        self.assertEqual(book.pending(READ, None), ['kalshi'])  # before the Kalshi job's first run


if __name__ == '__main__':
    unittest.main()
