"""lab/desk/pnl_calendar.py: the trading journal's realized P&L calendar and day view. Synthetic records only."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from lab.desk import pnl_calendar as pc

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=timezone.utc)


def trade(day, pnl, account='alpaca:strategy', symbol='SPY', hour=15):
    return {'account': account, 'account_label': pc.ACCOUNT_LABELS[account], 'venue': account.split(':')[0], 'symbol': symbol,
            'tag': 'strategy', 'direction': 'long', 'qty': 1.0, 'entry_price': 100.0, 'exit_price': 100.0 + pnl,
            'opened_at': '2026-09-30T14:00:00Z', 'closed_at': f'{day}T{hour:02d}:00:00Z', 'gross': pnl, 'fees': 0.0,
            'pnl': pnl, 'exit': 'fill'}


def fill(at, account='alpaca:strategy'):
    return {'account': account, 'account_label': pc.ACCOUNT_LABELS[account], 'venue': account.split(':')[0], 'symbol': 'SPY',
            'side': 'buy', 'qty': 1, 'price': 100, 'fee': 0, 'at': at, 'tag': 'strategy', 'id': at}


REC = {'trades': [trade('2026-10-01', 12.5), trade('2026-10-01', -2.5, 'kalshi:demo', 'KXBTCD'),
                  trade('2026-10-02', -7.0), trade('2026-09-30', 3.0)],
       'unmatched': [{'account': 'alpaca:strategy', 'account_label': 'Alpaca paper', 'venue': 'alpaca', 'symbol': 'QQQ',
                      'qty': 2, 'closed_at': '2026-10-02T15:00:00Z', 'reason': 'pre-ledger'}],
       'fills': [fill('2026-10-01T15:00:00Z'), fill('2026-10-01T23:30:00-04:00'), fill('2026-10-05T10:00:00Z')],
       'sources': [{'name': 'Alpaca paper', 'status': 'ok'}]}


class MonthView(unittest.TestCase):
    def test_days_and_totals(self):
        v = pc.month_view('2026-10', NOW, REC)
        self.assertEqual(v['tz'], 'UTC')
        self.assertEqual(set(v['days']), {'2026-10-01', '2026-10-02', '2026-10-05'})  # 23:30 -04:00 is 03:30Z on the 2nd
        d1 = v['days']['2026-10-01']
        self.assertEqual((d1['pnl'], d1['trades'], d1['wins'], d1['losses'], d1['fills']), (10.0, 2, 1, 1, 1))
        self.assertEqual(d1['by_account'], {'Alpaca paper': 12.5, 'Kalshi demo': -2.5})
        self.assertEqual(v['days']['2026-10-02']['fills'], 1)
        self.assertEqual(v['days']['2026-10-02']['unmatched'], 1)
        self.assertEqual(v['days']['2026-10-05']['trades'], 0)
        t = v['totals']
        self.assertEqual((t['pnl'], t['trades'], t['green_days'], t['red_days']), (3.0, 3, 1, 1))
        self.assertEqual(t['best'], {'day': '2026-10-01', 'pnl': 10.0})
        self.assertEqual(t['worst'], {'day': '2026-10-02', 'pnl': -7.0})
        self.assertEqual((v['first'], v['last']), ('2026-09', '2026-10'))

    def test_israel_days(self):
        v = pc.month_view('2026-10', NOW, REC, tz='Asia/Jerusalem')
        self.assertEqual(v['tz'], 'Asia/Jerusalem')
        # 2026-10-01T23:30-04:00 is 06:30 on the 2nd in Israel; 2026-09-30T15:00Z stays in September
        self.assertEqual(v['days']['2026-10-02']['fills'], 1)
        with self.assertRaises(ValueError):
            pc.month_view('2026-10', NOW, REC, tz='Europe/Paris')
        late = {**REC, 'trades': [trade('2026-10-31', 4.0, hour=22)], 'fills': [], 'unmatched': []}
        self.assertEqual(list(pc.month_view('2026-11', NOW, late, tz='Asia/Jerusalem')['days']), ['2026-11-01'])

    def test_default_month_and_empty(self):
        v = pc.month_view(None, NOW, {'trades': [], 'unmatched': [], 'fills': [], 'sources': []})
        self.assertEqual(v['month'], '2026-10')
        self.assertEqual(v['days'], {})
        self.assertIsNone(v['totals']['best'])
        self.assertIsNone(v['first'])

    def test_bad_month(self):
        for bad in ('2026-13', '2026-1', 'oct', ''):
            with self.assertRaises(ValueError):
                pc.month_view(bad, NOW, REC)


class DayView(unittest.TestCase):
    def test_day(self):
        with patch.object(pc, '_decisions', return_value=[{'kind': 'kill', 'text': 'x', 'link': None}]):
            v = pc.day_view('2026-10-01', NOW, REC)
        self.assertEqual(v['totals']['pnl'], 10.0)
        self.assertEqual([t['pnl'] for t in v['trades']], [12.5, -2.5])
        self.assertEqual(len(v['fills']), 1)
        self.assertEqual(v['decisions'][0]['kind'], 'kill')

    def test_bad_day(self):
        for bad in ('2026-02-30', '2026-10', 'today'):
            with self.assertRaises(ValueError):
                pc.day_view(bad, NOW, REC)


class Perps(unittest.TestCase):
    def row(self, i, side, coins, price, fee=0.1, ts=None, cur='USDT'):
        return {'fill_id': f'f{i}', 'ticker': 'BTC-USDT-SWAP', 'side': side, 'coins': coins, 'contracts': coins * 100,
                'price': price, 'fee': fee, 'fee_currency': cur, 'ts': ts or f'2026-10-0{i}T10:00:00Z', 'alpha': 'hedge'}

    def test_fifo_and_flip(self):
        rows = [self.row(1, 'buy', 1.0, 100.0), self.row(2, 'sell', 1.5, 110.0), self.row(3, 'buy', 0.5, 105.0)]
        trades, _, notes = pc.match_perps(rows, 'okx')
        self.assertEqual(notes, [])
        self.assertEqual(len(trades), 2)
        long_, short = trades
        self.assertEqual((long_['direction'], long_['qty'], long_['gross']), ('long', 1.0, 10.0))
        self.assertAlmostEqual(long_['fees'], 0.1 + 0.1 / 1.5)
        self.assertEqual((short['direction'], short['qty'], short['gross']), ('short', 0.5, 2.5))
        self.assertEqual(short['closed_at'], '2026-10-03T10:00:00Z')
        self.assertEqual(long_['account_label'], 'OKX demo')

    def test_the_closing_fills_reason_is_the_trips_reason(self):
        rows = [{**self.row(1, 'buy', 1.0, 100.0), 'reason': 'hedge'}, {**self.row(2, 'sell', 1.0, 110.0), 'reason': 'unwind'},
                self.row(3, 'buy', 1.0, 100.0), self.row(4, 'sell', 1.0, 101.0)]
        trades, _, _ = pc.match_perps(rows, 'okx')
        self.assertEqual([t['perps_reason'] for t in trades], ['unwind', None])  # a fill quoted before the reason: none

    def test_unknown_size_and_foreign_fee(self):
        rows = [self.row(1, 'buy', 1.0, 100.0, cur='BTC'), {**self.row(2, 'sell', 1.0, 90.0), 'coins': None}]
        trades, _, notes = pc.match_perps(rows, 'bybit')
        self.assertEqual(trades, [])
        self.assertEqual(len(notes), 2)


class Quality(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        import pandas as pd
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        idx = pd.DatetimeIndex(['2026-09-29', '2026-09-30', '2026-10-01', '2026-10-02'], name='date')
        pd.DataFrame({'open': [100, 101, 102, 103], 'high': [104, 106, 108, 110], 'low': [96, 95, 99, 90],
                      'close': [101, 102, 103, 104], 'volume': 1}, index=idx).to_parquet(Path(self.dir.name) / 'SPY.parquet')
        btc = pd.DatetimeIndex(['2026-10-01', '2026-10-02'], tz='UTC', name='date')
        pd.DataFrame({'open': 1, 'high': [66000, 70000], 'low': [62000, 61000], 'close': 1, 'volume': 1},
                     index=btc).to_parquet(Path(self.dir.name) / 'BTC-USD.parquet')
        p = patch('lab.data.loaders.CACHE', Path(self.dir.name))
        p.start()
        self.addCleanup(p.stop)

    def test_bar_symbols(self):
        sym = lambda venue, s: pc.bar_symbol({'venue': venue, 'symbol': s})  # noqa: E731
        self.assertEqual([sym('okx', 'BTC-USDT-SWAP'), sym('bybit', 'ETHUSDT'), sym('alpaca', 'BTC/USD'), sym('alpaca', 'SOLUSD'),
                          sym('alpaca', 'SPY'), sym('kalshi', 'KXBTCD-X'), sym('okx', 'NOPE-USDT-SWAP')],
                         ['BTC/USD', 'ETH/USD', 'BTC/USD', 'SOL/USD', 'SPY', None, None])

    def test_excursion_long_short_and_missing(self):
        long_ = trade('2026-10-01', 2.0)  # SPY long from 100, opened 2026-09-30: bars of 30 Sep and 1 Oct
        mae, mfe = pc.excursion(long_, {})
        self.assertAlmostEqual(mae, -0.05)
        self.assertAlmostEqual(mfe, 0.08)
        short = {**long_, 'direction': 'short'}
        self.assertEqual(tuple(round(x, 4) for x in pc.excursion(short, {})), (-0.08, 0.05))
        perp = {'venue': 'okx', 'symbol': 'BTC-USDT-SWAP', 'direction': 'long', 'entry_price': 64000.0,
                'opened_at': '2026-10-02T08:00:00Z', 'closed_at': '2026-10-02T09:00:00Z'}
        self.assertEqual(tuple(round(x, 4) for x in pc.excursion(perp, {})), (-0.0469, 0.0938))
        self.assertIsNone(pc.excursion({**long_, 'symbol': 'QQQ'}, {}))
        self.assertIsNone(pc.excursion({**long_, 'venue': 'kalshi'}, {}))
        self.assertIsNone(pc.excursion({**long_, 'entry_price': None}, {}))

    def test_strip(self):
        q = pc.quality([trade('2026-10-01', 12.0), trade('2026-10-01', 6.0), trade('2026-10-02', -4.0), {**trade('2026-10-02', -2.0), 'symbol': 'QQQ'}])
        self.assertEqual((q['trades'], q['win_rate'], q['profit_factor'], q['avg_win'], q['avg_loss'], q['expectancy']),
                         (4, 0.5, 3.0, 9.0, -3.0, 3.0))
        self.assertEqual(q['excursions'], 3)
        self.assertEqual(q['mae'], -0.05)
        self.assertIsNone(pc.quality([trade('2026-10-01', 5.0)])['profit_factor'])  # no losses: no ratio to show
        self.assertEqual(pc.quality([])['trades'], 0)

    def test_views_carry_it(self):
        v = pc.month_view('2026-10', NOW, REC)
        self.assertEqual(v['quality']['trades'], 3)
        with patch.object(pc, '_decisions', return_value=[]):
            d = pc.day_view('2026-10-01', NOW, REC)
        self.assertEqual(d['quality']['trades'], 2)
        self.assertEqual(d['trades'][-1]['mae'] if d['trades'][-1]['symbol'] == 'SPY' else d['trades'][0]['mae'], -0.05)


class Pack(unittest.TestCase):
    """The daily pack: the analyst's brief of the day, the P&L bridge and the settled-day reconciliation."""

    def setUp(self):
        import json
        import tempfile
        from pathlib import Path
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(__import__('shutil').rmtree, self.dir, True)
        (self.dir / 'analyst').mkdir()
        rows = [{'kind': 'brief', 'at': '2026-10-01T06:00:00+00:00', 'headline': 'Early', 'sentiment': 'Mixed', 'summary': 'a'},
                {'kind': 'ideas', 'at': '2026-10-01T09:00:00+00:00', 'items': []},
                {'kind': 'brief', 'at': '2026-10-01T16:30:00+00:00', 'headline': 'Late', 'sentiment': 'Bullish', 'summary': 'x' * 600},
                {'kind': 'brief', 'at': '2026-10-02T06:00:00+00:00', 'headline': 'Next day', 'sentiment': 'Mixed'}]
        (self.dir / 'analyst' / 'history.jsonl').write_text(''.join(json.dumps(r) + '\n' for r in rows) + 'not json\n')
        (self.dir / 'reconciliation').mkdir()
        (self.dir / 'reconciliation' / '2026-10-01.json').write_text(json.dumps(
            {'day': '2026-10-01', 'status': 'complete', 'clean': True, 'cash': {'residual': 0.0, 'balanced': True},
             'positions': {'symbols': 4, 'unbalanced': []}}))
        start = int(datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp())
        self.points = {'okx': [[start - 300, 1000.0], [start + 40000, 1004.0], [start + 86000, 1015.0]], 'bybit': [], 'kalshi': [[start + 600, 50.0]]}
        for p in (patch('lab.analyst.documents.STATE', self.dir / 'analyst'), patch('lab.accounting.reconcile.record_directory', return_value=self.dir / 'reconciliation'),
                  patch('lab.desk.book.history', side_effect=lambda v: self.points.get(v, []))):
            p.start()
            self.addCleanup(p.stop)

    def test_pack(self):
        trades = [{**trade('2026-10-01', 12.0, 'okx'), 'gross': 13.0, 'fees': 1.0}, {**trade('2026-10-01', -2.0), 'gross': -2.0, 'fees': 0.0}]
        p = pc.pack('2026-10-01', trades)
        self.assertEqual((p['brief']['headline'], p['brief']['sentiment']), ('Late', 'Bullish'))
        self.assertEqual(len(p['brief']['summary']), 450)
        self.assertEqual(p['bridge']['gross'], 11.0)
        self.assertEqual((p['bridge']['fees'], p['bridge']['realized']), (1.0, 10.0))
        okx, = p['bridge']['equity']  # Kalshi has no value at the day's start, so no bridge line
        self.assertEqual((okx['start'], okx['end'], okx['change'], okx['realized'], okx['other'], okx['partial']),
                         (1000.0, 1015.0, 15.0, 12.0, 3.0, False))
        self.assertEqual(p['reconciliation'], {'day': '2026-10-01', 'status': 'complete', 'clean': True, 'cash_residual': 0.0,
                                               'cash_balanced': True, 'unbalanced': [], 'symbols': 4})
        empty = pc.pack('2026-10-05', [])
        self.assertIsNone(empty['brief'])
        self.assertIsNone(empty['reconciliation'])
        self.assertEqual(empty['bridge']['realized'], 0.0)

    def test_day_view_carries_it(self):
        with patch.object(pc, '_decisions', return_value=[]):
            v = pc.day_view('2026-10-01', NOW, REC)
        self.assertEqual(v['pack']['brief']['headline'], 'Late')


class Sources(unittest.TestCase):
    def test_ledger_failure_is_named(self):
        with patch('lab.accounting.ledger._db', side_effect=OSError('no file')):
            trades, unmatched, fills, sources = pc._ledger_records()
        self.assertEqual((trades, fills), ([], []))
        self.assertEqual(sources[0]['status'], 'unavailable')


class BybitSpot(unittest.TestCase):
    """#3011: the Bybit demo spot account (the crypto sleeves' venue, ADR 0010) is in the Journal like the Alpaca and
    Kalshi accounts, its sleeve read from the order's split record (the ledger does not attribute that account)."""
    def test_bybit_spot_round_trip_with_its_sleeve(self):
        import tempfile
        from pathlib import Path
        from lab.accounting import fill_nav, ledger
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(ledger, 'DB', Path(tmp.name) / 'ledger.sqlite'):
            con = ledger._db()
            for fid, side, qty, price, fee, at in (('f1', 'buy', 0.5, 100_000.0, 12.5, '2026-11-16T00:10:30Z'),
                                                   ('f2', 'sell', 0.5, 101_000.0, 12.625, '2026-11-17T00:10:30Z')):
                con.execute(ledger.INSERT_FILL, (f'bybit:demo/{fid}', 'bybit', 'BTC/USDT', side, qty, price, fee, at,
                                                 f'bybit:demo/o{fid}', 'strategy', ledger.BYBIT_DEMO))
            con.commit()
            con.close()
            journal: dict = {}
            for fid, side in (('f1', 'buy'), ('f2', 'sell')):
                fill_nav.record_split(journal, {'client_order_id': f'lab-{fid}', 'symbol': 'BTCUSD', 'side': side},
                                      'coins', '2026-11-16T00:10:00+00:00', {'crypto-trend': 0.7, 'crypto-trend-basket': 0.3},
                                      result={'id': f'o{fid}', 'status': 'new'}, capture={'path': 'crypto_session'})
            fill_nav.flush_splits(journal, Path(tmp.name))
            trades, _, fills, sources = pc._ledger_records()
        mine = [t for t in trades if t['account'] == 'bybit:demo']
        self.assertEqual(len(mine), 1)
        t = mine[0]
        self.assertEqual((t['account_label'], t['venue'], t['symbol'], t['direction'], t['qty']),
                         ('Bybit demo', 'bybit', 'BTC/USDT', 'long', 0.5))
        self.assertEqual((t['entry_price'], t['exit_price'], t['fees']), (100_000.0, 101_000.0, 25.125))
        self.assertAlmostEqual(t['pnl'], 500.0 - 25.125)
        self.assertEqual((t['sleeve'], t['exit_path'], t['exit_cid']), ('crypto-trend', 'crypto_session', 'lab-f2'))
        self.assertEqual(sorted((f['side'], f['qty'], f['price'], f['fee']) for f in fills if f['account'] == 'bybit:demo'),
                         [('buy', 0.5, 100_000.0, 12.5), ('sell', 0.5, 101_000.0, 12.625)])
        self.assertIn({'name': 'Bybit demo', 'status': 'ok', 'trades': 1, 'fills': 2}, sources)


class Totals(unittest.TestCase):
    def test_totals_equal_the_sum_of_the_days_shown(self):
        # #3011: rounding the raw sum once gave 2.01 against days of 1.00 + 1.00; the totals sum the rounded days
        rec = {'trades': [{**trade('2026-10-01', 1.004), 'fees': 0.004}, {**trade('2026-10-02', 1.004), 'fees': 0.004}],
               'unmatched': [], 'fills': [], 'sources': []}
        v = pc.month_view('2026-10', NOW, rec)
        days = v['days'].values()
        self.assertEqual(v['totals']['pnl'], round(sum(d['pnl'] for d in days), 2))
        self.assertEqual((v['totals']['pnl'], v['totals']['fees']), (2.0, 0.0))
        self.assertEqual(v['totals']['by_account'], {'Alpaca paper': 2.0})


class TradeWhy(unittest.TestCase):
    """Each closed trade names the sleeve whose fill opened it and the path that sent its closing order."""
    def test_sleeve_and_exit_path_from_split_records(self):
        import sqlite3
        from lab.accounting import ledger
        con = sqlite3.connect(':memory:')
        for sql in (ledger.BASE_TABLES[0], *ledger.V3_TABLES[:3]):
            con.execute(sql)
        con.execute("INSERT INTO fills(id, venue, symbol, order_id, tag) VALUES('in', 'alpaca', 'BTC/USD', 'o-in', 'strategy'), "
                    "('out', 'alpaca', 'BTC/USD', 'o-out', 'strategy')")
        con.execute("INSERT INTO fill_meta(fill_id, attribution_status, split_path, split_cid) "
                    "VALUES('in', 'split', 'crypto_session', 'lab-in'), ('out', 'split', 'intraday_stop', 'lab-stop-1')")
        con.execute("INSERT INTO fill_alloc VALUES('in', 'crypto-trend', 0.8, 1, 'split'), ('in', 'crypto-carry', 0.2, 1, 'split')")
        why = pc._fill_why(con, ['in', 'out', 'in', 'gone'])
        self.assertEqual(set(why), {'in', 'out'})
        self.assertEqual({k: why['in'][k] for k in ('sleeve', 'share', 'path', 'client_order_id', 'order_id')},
                         {'sleeve': 'crypto-trend', 'share': 0.8, 'path': 'crypto_session', 'client_order_id': 'lab-in', 'order_id': 'o-in'})
        self.assertEqual((why['out']['sleeve'], why['out']['attribution']), (None, 'unattributed'))
        t = pc._trade('alpaca:strategy', 'Alpaca paper', {'venue': 'alpaca', 'symbol': 'BTC/USD', 'direction': 'long', 'qty': 1,
                                                           'entry_fill': 'in', 'exit_fill': 'out'}, why)
        self.assertEqual((t['sleeve'], t['attribution'], t['exit_path'], t['exit_cid'], t['entry_order'], t['exit_order']),
                         ('crypto-trend', 'split', 'intraday_stop', 'lab-stop-1', 'o-in', 'o-out'))
        bare = pc._trade('alpaca:strategy', 'Alpaca paper', {'venue': 'alpaca', 'symbol': 'SPY', 'direction': 'long', 'qty': 1})
        self.assertEqual((bare['sleeve'], bare['attribution'], bare['exit_path'], bare['exit_cid']), (None, 'unattributed', None, None))
        self.assertEqual(pc._fill_why(sqlite3.connect(':memory:'), ['in']), {})  # a ledger without split records


class ByClosingOrder(unittest.TestCase):
    def test_lots_one_order_closed_are_one_trade(self):
        lot = {'account': 'a', 'account_label': 'A', 'venue': 'alpaca', 'symbol': 'UPS', 'direction': 'long', 'tag': 'ai', 'qty': 1.0,
               'entry_price': 100.0, 'exit_price': 110.0, 'gross': 10.0, 'fees': 0.5, 'pnl': 9.5,
               'opened_at': '2026-10-28T14:00:00+00:00', 'closed_at': '2026-11-02T15:03:10+00:00'}
        out = pc.by_closing_order([lot, {**lot, 'qty': 3.0, 'entry_price': 104.0, 'gross': 18.0, 'fees': 1.5, 'pnl': 16.5,
                                         'opened_at': '2026-10-27T14:00:00+00:00', 'closed_at': '2026-11-02T15:03:40+00:00'}])
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]['qty'], out[0]['pnl'], out[0]['fees'], out[0]['entry_price'], out[0]['exit_price']), (4.0, 26.0, 2.0, 103.0, 110.0))
        self.assertEqual((out[0]['opened_at'][:10], out[0]['closed_at'][17:19]), ('2026-10-27', '40'))

    def test_another_minute_or_symbol_stays_apart(self):
        lot = {'account': 'a', 'symbol': 'UPS', 'qty': 1.0, 'pnl': 1.0, 'closed_at': '2026-11-02T15:03:10+00:00'}
        self.assertEqual(len(pc.by_closing_order([lot, {**lot, 'closed_at': '2026-11-02T15:04:10+00:00'}, {**lot, 'symbol': 'T'}])), 3)


if __name__ == '__main__':
    unittest.main()
